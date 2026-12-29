# -*- coding: utf-8 -*-
"""术语归一：他改过的名字，后面所有生成环节都得跟着改。

为什么必须有这一层：

    用户在 APP 里把一个人名从旧名改成了规范名，但转写原文里仍是旧名。
    纠错只改了一次数据库快照，下一批录音进来时，旧名又会重新被抽出来。
    所以生成链路需要在送模型前统一把旧名映射为规范名。

分工（两者缺一不可）：
    · `memoir_people.aliases` —— 抽取时按别名命中同一个人，不会新建一条档案
    · `terms.json`（本模块）  —— 生成时把旧名换成规范名，原文一个字不动

🔴 原文永远不改。转写是证据，改了就没有原话了。
"""
from __future__ import annotations

import io
import json
import os
from typing import Dict, Tuple

__all__ = ["path", "load", "apply", "one", "record"]

# 仓库根：memoir → ai → modules → 项目根
_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
_DEFAULT = os.path.join(_ROOT, "data", "agent_workspace", "_book", "terms.json")

# B6（2026-12-14）：通用高置信同音词（食物/方言），不依赖某个家庭自己的 terms.json；
# 单个 pair 的 terms.json 会覆盖同名条目。
BUILTIN: Dict[str, str] = {
    "净糕": "甑糕",
}


def path(explicit: str = "") -> str:
    # 纠错表随当前 pair 走
    if explicit:
        return explicit
    try:
        from . import bookbuild
        return str(bookbuild.book_dir() / "terms.json")
    except Exception:
        return _DEFAULT


def load(explicit: str = "") -> Dict[str, str]:
    """旧名 → 规范名。文件不在就当没有，不让生成流程挂掉。"""
    p = path(explicit)
    d = {}
    if os.path.exists(p):
        try:
            d = json.load(io.open(p, encoding="utf-8"))
        except Exception:
            d = {}
    merged = dict(BUILTIN)
    if isinstance(d, dict):
        merged.update({str(k): str(v) for k, v in d.items()
                       if k and v and k != v and not str(k).startswith("_")})
    return merged


def apply(text: str, mapping: Dict[str, str] = None) -> Tuple[str, Dict[str, int]]:
    """按最长优先替换，返回（新文本，各词命中次数）。

    长词优先是为了防「张三」和「张三的爸爸」这类嵌套被先截断。
    """
    if not text:
        return text, {}
    m = mapping if mapping is not None else load()
    if not m:
        return text, {}
    hits: Dict[str, int] = {}
    # 跑三轮直到不动：纠错表里可能有链（旧名→中间名→规范名），
    # 一轮替换出来的新写法自己也是旧名，得再轮到它。
    for _round in range(3):
        moved = False
        for old in sorted(m, key=len, reverse=True):
            if old in text:
                hits[old] = hits.get(old, 0) + text.count(old)
                text = text.replace(old, m[old])
                moved = True
        if not moved:
            break
    return text, hits


def one(text: str, old: str, new: str) -> str:
    return (text or "").replace(old, new)


def record(old: str, new: str, explicit: str = "", note: str = "") -> str:
    """记一条纠错，供 term/replace 调用。同一条重复改以最后一次为准。"""
    p = path(explicit)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    d = {}
    if os.path.exists(p):
        try:
            d = json.load(io.open(p, encoding="utf-8"))
        except Exception:
            d = {}
    d[old] = new
    if note:
        d.setdefault("_note", note)
    io.open(p, "w", encoding="utf-8").write(
        json.dumps(d, ensure_ascii=False, indent=1, sort_keys=True))
    return p


# ── 把术语表刷进已有文本（2026-12-09） ────────────────────────────────────
#
# 病因：term/replace 原来只改「此刻库里的**事件**文本」+ 记一条 terms.json。
# 成稿正文（book.json 里内嵌的节正文、memoir_docs 的 content）不在它的范围，
# 于是校对台改完，结构设计页里旧名照旧 —— owner：「校对台应该对文本回忆录之外
# 都要生效才对」。所以这里补一条「刷现有正文」的路：
#   · 节正文、节标题都过一遍术语表；
#   · 节标题改了，section_events.json / section_materials.json 这两个**以节标题
#     为键**的表必须跟着改键，否则绑定和素材锚全丢；
#   · 原文（转写文件）一个字不动 —— 它是证据。

def sweep_book() -> Dict[str, object]:
    """把术语表刷进 book.json（正文 + 节标题），并跟着重绑两张以标题为键的表。"""
    import shutil
    from collections import Counter

    from . import bookbuild

    mapping = load()
    p = bookbuild.paths()["book"]
    if not mapping or not os.path.exists(p):
        return {"sections": 0, "hits": {}, "retitled": {}, "changed": False}
    try:
        cfg = json.load(io.open(p, encoding="utf-8"))
    except Exception:
        return {"sections": 0, "hits": {}, "retitled": {}, "changed": False}

    hits: Counter = Counter()
    renamed: Dict[str, str] = {}
    touched = 0
    for ch in cfg.get("chapters") or []:
        for grp in (ch[1] if len(ch) > 1 else []) or []:
            for sec in (grp[1] if len(grp) > 1 else []) or []:
                if not isinstance(sec, list) or len(sec) < 2:
                    continue
                old_t, body = sec[0], sec[1]
                new_body, h1 = apply(body if isinstance(body, str) else "", mapping)
                new_t, h2 = apply(old_t if isinstance(old_t, str) else "", mapping)
                got = Counter(h1) + Counter(h2)
                if got:
                    touched += 1
                    hits.update(got)
                    sec[0], sec[1] = new_t, new_body
                    if new_t != old_t:
                        renamed[old_t] = new_t

    if not touched:
        return {"sections": 0, "hits": {}, "retitled": renamed, "changed": False}

    shutil.copy2(p, str(p) + ".bak-term")
    from . import section_bind
    section_bind._atomic_write(p, cfg)

    # 节标题变了 → 绑定表 / 素材表的键一起改（键是节标题，不改键等于把那节的绑定弄丢）
    if renamed:
        mp = bookbuild.book_dir() / "section_materials.json"
        for path_, wrap in ((section_bind.BIND_PATH, "sections"), (mp, "ready")):
            if not os.path.exists(path_):
                continue
            try:
                d = json.load(io.open(path_, encoding="utf-8"))
            except Exception:
                continue
            node = d.get(wrap) if wrap == "ready" else d
            if not isinstance(node, dict):
                continue
            box = node.get("sections") if wrap == "ready" else node
            if not isinstance(box, dict):
                continue
            for old_t, new_t in renamed.items():
                if old_t in box and new_t not in box:
                    box[new_t] = box.pop(old_t)
                    if isinstance(box[new_t], dict):
                        box[new_t]["title"] = new_t
            shutil.copy2(path_, str(path_) + ".bak-term")
            section_bind._atomic_write(path_, d)

    return {"sections": touched, "hits": dict(hits), "retitled": renamed, "changed": True}

