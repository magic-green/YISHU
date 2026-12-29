"""章节冻结：定稿的章封存，后续录音只进「当前工作章」（2026-12-12 owner 定）。

owner 原话：

    现在上传的这些都属于第一章，童年。这个章节整理完之后要有冻结章节功能，
    以后我的录音就是下一个章节了，我一次只处理一个章节。

落点 `_book/chapter_freeze.json`，按**章标题**锚定 —— 理由和零件号一样：
`sid` 是槽位号，删节 / 重排之后会被顶替，标题才是人能认、也稳定的锚。

冻结不是隐藏，是「不再被自动流程改动」：

* 保存结构：已冻结章的章名 / 组 / 节标题 / 正文必须原样，改了就拒绝（要改先解冻）；
* 绑定 / 候选 / 合并 / 素材归因：不碰冻结章的节；
* 章节识别：冻结章整段原样留在前面，只重排剩下的节，编号从冻结章之后接着数；
* 生成门禁：冻结章里的事件不再追问（已经成书，再追问只是骚扰）；
* 新节 / 漏段补节：默认落到「当前工作章」＝第一个未冻结章。

只写这一个 JSON，不动 book.json —— 冻结是状态，不是结构，`book.render()` 与
`parse_md()` 都不需要认它，正文存盘不会把结构冲掉。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from . import bookbuild

def path() -> Path:
    return bookbuild.book_dir() / "chapter_freeze.json"


def __getattr__(name):
    if name == "PATH":
        return path()
    raise AttributeError(name)


# ── 读写 ────────────────────────────────────────────────────────────────
def _read() -> Dict[str, Any]:
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
    except Exception:
        return {"version": 1, "frozen": [], "updated_at": None}
    if not isinstance(data, dict):
        return {"version": 1, "frozen": [], "updated_at": None}
    data.setdefault("version", 1)
    if not isinstance(data.get("frozen"), list):
        data["frozen"] = []
    return data


def _write(data: Dict[str, Any]) -> Dict[str, Any]:
    from .section_bind import _atomic_write      # 复用同一套「先备份再写」口径

    data["version"] = data.get("version") or 1
    data["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _atomic_write(path(), data)
    return data


def load() -> Dict[str, Any]:
    return _read()


def records() -> Dict[str, Dict[str, Any]]:
    """{章标题: 冻结记录}，顺带把脏数据清掉。"""
    out: Dict[str, Dict[str, Any]] = {}
    for rec in _read().get("frozen") or []:
        if not isinstance(rec, dict):
            continue
        title = str(rec.get("title") or "").strip()
        if not title:
            continue
        out[title] = rec
    return out


# ── 结构口径 ────────────────────────────────────────────────────────────
def chapters_of(cfg_or_chapters: Any) -> List[Any]:
    """接受 book.json 整份（dict）或 chapters 列表，统一给 chapters。"""
    if isinstance(cfg_or_chapters, dict):
        return list(cfg_or_chapters.get("chapters") or [])
    if isinstance(cfg_or_chapters, list):
        return list(cfg_or_chapters)
    return []


def chapter_titles(chapters: Any) -> List[str]:
    return [str(ch[0]) for ch in chapters_of(chapters)
            if isinstance(ch, list) and len(ch) >= 1]


def section_owner(chapters: Any) -> Dict[str, str]:
    """{节标题: 章标题} —— 判断一节属于哪一章（冻结守卫到处要用）。"""
    out: Dict[str, str] = {}
    for ch in chapters_of(chapters):
        if not isinstance(ch, list) or len(ch) < 2:
            continue
        ctitle = str(ch[0])
        for grp in ch[1] or []:
            if not isinstance(grp, list) or len(grp) < 2:
                continue
            for sec in grp[1] or []:
                if isinstance(sec, list) and sec and isinstance(sec[0], str):
                    out[sec[0]] = ctitle
    return out


def _snapshot(chapters: Any, title: str) -> Dict[str, Any]:
    """冻结快照：章名 + 组名 + 每节标题与正文长度/指纹（用于比对是否被改过）。"""
    for ch in chapters_of(chapters):
        if not (isinstance(ch, list) and len(ch) >= 2 and str(ch[0]) == title):
            continue
        import hashlib

        groups: List[Dict[str, Any]] = []
        words = 0
        for grp in ch[1] or []:
            if not isinstance(grp, list) or len(grp) < 2:
                continue
            secs = []
            for sec in grp[1] or []:
                if not isinstance(sec, list) or not sec:
                    continue
                body = sec[1] if len(sec) > 1 and isinstance(sec[1], str) else ""
                words += len(body)
                secs.append({
                    "title": str(sec[0]),
                    "chars": len(body),
                    # 指纹只用来判「有没有被改」，不用来还原内容
                    "hash": hashlib.sha1(body.encode("utf-8")).hexdigest()[:12],
                })
            groups.append({"title": str(grp[0] or ""), "sections": secs})
        return {"title": title, "groups": groups, "words": words,
                "sections": [s["title"] for g in groups for s in g["sections"]]}
    return {}


def frozen_titles() -> List[str]:
    return list(records().keys())


def is_frozen(title: str) -> bool:
    return str(title or "").strip() in records()


def frozen_section_titles(chapters: Optional[Any] = None) -> Set[str]:
    """冻结章下所有节的标题（守卫「不许改这一节」用）。"""
    from . import section_bind

    if chapters is None:
        try:
            chapters = section_bind._read_json(bookbuild.paths()["book"], {}).get("chapters")
        except Exception:
            chapters = []
    by_ch = section_owner(chapters)
    frozen = set(records().keys())
    return {s for s, c in by_ch.items() if c in frozen}


def active_chapter(chapters: Optional[Any] = None) -> Optional[Dict[str, Any]]:
    """当前工作章 = 第一个还没冻结的章。全冻结了返回 None。"""
    from . import section_bind

    if chapters is None:
        try:
            chapters = section_bind._read_json(bookbuild.paths()["book"], {}).get("chapters")
        except Exception:
            chapters = []
    frozen = set(records().keys())
    for ci, ch in enumerate(chapters_of(chapters)):
        if not isinstance(ch, list) or not ch:
            continue
        title = str(ch[0])
        if title not in frozen:
            secs = sum(len(g[1] or []) for g in (ch[1] or [])
                       if isinstance(g, list) and len(g) > 1)
            return {"ci": ci, "title": title, "sections": secs,
                    "frozen": False, "index": ci + 1}
    return None


def active_index(chapters: Optional[Any] = None) -> Optional[int]:
    a = active_chapter(chapters)
    return a["ci"] if a else None


# ── 守卫 ────────────────────────────────────────────────────────────────
def check_structure(chapters: Any) -> None:
    """保存结构前的硬拦：已冻结章必须原样存在。

    只报第一处差异就够 —— 人一次只改一处，逐条列反而看不清。
    """
    recs = records()
    if not recs:
        return
    now = {}
    for ch in chapters_of(chapters):
        if isinstance(ch, list) and len(ch) >= 1:
            now[str(ch[0])] = ch

    for title, rec in recs.items():
        cur = now.get(title)
        if cur is None:
            raise ValueError(
                f"「{title}」已冻结：不能改名，也不能删除或并走。"
                "要改这一章，先点「🔓 解冻本章」。")
        want = _snapshot([cur], title)
        # 组 / 节 逐层比：先比组数与组名，再比每组节标题与正文指纹
        want_groups = rec.get("groups") or []
        now_groups = want.get("groups") or []
        if len(want_groups) != len(now_groups):
            raise ValueError(
                f"「{title}」已冻结：组数从 {len(want_groups)} 变成了 {len(now_groups)}。"
                "冻结章里不能增删组 / 节，要改先解冻。")
        for wi, (wg, ng) in enumerate(zip(want_groups, now_groups), 1):
            if str(wg.get("title") or "") != str(ng.get("title") or ""):
                raise ValueError(
                    f"「{title}」已冻结：第 {wi} 组的话题名不能改"
                    f"（冻结时是「{wg.get('title') or '（无名）'}」）。要改先解冻。")
            ws, ns = wg.get("sections") or [], ng.get("sections") or []
            if len(ws) != len(ns):
                raise ValueError(
                    f"「{title}」已冻结：第 {wi} 组的节数从 {len(ws)} 变成了 {len(ns)}。"
                    "冻结章里不能增删节，要改先解冻。")
            for x, y in zip(ws, ns):
                if str(x.get("title")) != str(y.get("title")):
                    raise ValueError(
                        f"「{title}」已冻结：节名不能改"
                        f"（冻结时是「{x.get('title')}」，现在叫「{y.get('title')}」）。"
                        "要改先解冻。")
                if str(x.get("hash")) != str(y.get("hash")):
                    raise ValueError(
                        f"「{title}」已冻结：节「{y.get('title')}」的正文被改过"
                        f"（冻结时 {x.get('chars')} 字，现在 {y.get('chars')} 字）。"
                        "要改先解冻。")


def guard_sections(titles: Any) -> None:
    """这些节不许动（改绑定 / 合并 / 认领素材）—— 属于冻结章就拒绝。"""
    from . import section_bind

    names = [str(t) for t in (titles or []) if t]
    if not names:
        return
    try:
        chapters = section_bind._read_json(bookbuild.paths()["book"], {}).get("chapters")
    except Exception:
        return
    by_ch = section_owner(chapters)
    recs = records()
    hit: Dict[str, List[str]] = {}
    for t in names:
        c = by_ch.get(t)
        if c and c in recs:
            hit.setdefault(c, []).append(t)
    if hit:
        parts = []
        for c, ss in hit.items():
            tail = "…" if len(ss) > 3 else ""
            parts.append("「{}」（{}{}）".format(c, "、".join(ss[:3]), tail))
        raise ValueError("这些节属于已冻结的章：" + "；".join(parts) +
                         "。冻结章只读，要改先点「🔓 解冻本章」。")


# ── 冻结 / 解冻 ─────────────────────────────────────────────────────────
def set_frozen(title: str, freeze: bool, chapters: Optional[Any] = None) -> Dict[str, Any]:
    """冻结或解冻一章。冻结时拍快照（章名 / 组 / 节 / 正文指纹）。"""
    from . import section_bind

    title = str(title or "").strip()
    if not title:
        raise ValueError("要冻结哪一章？章名不能为空")
    if chapters is None:
        chapters = section_bind._read_json(bookbuild.paths()["book"], {}).get("chapters")
    titles = chapter_titles(chapters)
    if title not in titles:
        raise ValueError(f"book.json 里没有「{title}」这一章")

    data = _read()
    recs = {str(r.get("title")): r for r in (data.get("frozen") or [])
            if isinstance(r, dict) and r.get("title")}
    if freeze:
        snap = _snapshot(chapters, title)
        snap["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        recs[title] = snap
    else:
        recs.pop(title, None)
    # 保持与书同序，读起来才不乱
    data["frozen"] = [recs[t] for t in titles if t in recs]
    _write(data)
    return status(chapters)


def status(chapters: Optional[Any] = None) -> Dict[str, Any]:
    """给工作台：每章冻结状态 + 当前工作章。"""
    from . import section_bind

    if chapters is None:
        chapters = section_bind._read_json(bookbuild.paths()["book"], {}).get("chapters")
    recs = records()
    rows = []
    for ci, ch in enumerate(chapters_of(chapters)):
        if not isinstance(ch, list) or not ch:
            continue
        title = str(ch[0])
        rec = recs.get(title) or {}
        secs = sum(len(g[1] or []) for g in (ch[1] or [])
                   if isinstance(g, list) and len(g) > 1)
        words = sum(len(s[1] or "") for g in (ch[1] or [])
                    if isinstance(g, list) and len(g) > 1
                    for s in (g[1] or []) if isinstance(s, list) and len(s) > 1
                    and isinstance(s[1], str))
        rows.append({"ci": ci, "index": ci + 1, "title": title,
                     "frozen": title in recs,
                     "frozen_at": rec.get("at") or "",
                     "sections": secs, "words": words})
    act = next((r for r in rows if not r["frozen"]), None)
    return {"chapters": rows, "active": act,
            "frozen_count": sum(1 for r in rows if r["frozen"]),
            "total": len(rows)}


__all__ = ["PATH", "load", "records", "frozen_titles", "is_frozen",
           "frozen_section_titles", "active_chapter", "active_index",
           "chapter_titles", "section_owner", "check_structure", "guard_sections",
           "set_frozen", "status"]
