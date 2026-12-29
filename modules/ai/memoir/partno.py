"""零件号：主题 / 话题 / 节 / 事件的稳定编号（2026-12-09）

owner 原话：「所有事件、话题、主题都带上编号，就像零件号一样，这样组装编排更方便」
owner 补充：「编号不能实时生成，每次手动点击刷新才能变，否则跟着事件走。」

口径：
    TH-01            主题（章）
    TP-01-01         话题（组）
    SC-01-01-01      节
    EV-0001          事件

🔴 编号**只用于结构设计里称呼和组装编排，一个字符都不进生成正文**。
🔴 事件号按 event id 落到 partnos.json，新建的才追加下一个号。
🔴 节号的落盘键**不是槽位号 sid**（c5-g0-s3 会被后面的节顶替），而是节标题：
   删节/合并/拖动后，keep 标题的节号不变，被并节的标题消失→号自然不在，其余节号不动。
   主题用章标题作锚，话题用「章标题::组标题」（无名组用「章标题::#组序号」，
   组本身不随节合并/拖动移动，序号稳定）作锚。
🔴 章/组/节号**不随结构变化实时重排**：平时 codes() 只按锚查已存的号；新节点留空串
   ""，等用户手动点「刷新编号」。只有 rebuild() 才会按当前槽位重算并落盘。
🔴 首次升级：老 partnos.json 完全没有 sections/topics/themes 三个字段时，
   按当前槽位一次性播种并写盘，之后不再自动变。
"""
from __future__ import annotations

import io
import json
from datetime import datetime
from typing import Any, Dict, Iterable, Optional

from . import bookbuild

def path():
    return bookbuild.book_dir() / "partnos.json"


def __getattr__(name):
    if name == "PATH":
        return path()
    raise AttributeError(name)


def load() -> Dict[str, Any]:
    p = path()
    if not p.exists():
        return {"version": 1, "events": {}, "next": 1}
    try:
        d = json.load(io.open(p, encoding="utf-8"))
        if not isinstance(d, dict):
            raise ValueError
        d.setdefault("events", {})
        d.setdefault("next", 1)
        return d
    except Exception:
        return {"version": 1, "events": {}, "next": 1}


def save(d: Dict[str, Any]) -> None:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        try:
            bak = p.with_suffix(".json.bak")
            bak.write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
        except Exception:
            pass
    d["updated_at"] = datetime.now().isoformat(timespec="seconds")
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def ensure_events(ids: Iterable[str]) -> Dict[str, str]:
    """给新事件补号；已有的号原样保留（这是"零件号"能拿来沟通的前提）。"""
    d = load()
    ev = dict(d.get("events") or {})
    nxt = int(d.get("next") or 1)
    changed = False
    for eid in ids:
        if eid and eid not in ev:
            while f"EV-{nxt:04d}" in ev.values():
                nxt += 1
            ev[eid] = f"EV-{nxt:04d}"
            nxt += 1
            changed = True
    # 只改 events / next，保留 d 的其他键（updated_at、锚映射等）
    d["events"] = ev
    d["next"] = nxt
    if changed:
        save(d)
    return ev


def event_id_by_code(code: str) -> str:
    """按 EV-0284 反查 event id（记忆库检索用）。查不到返回空串。"""
    want = str(code or "").strip().upper()
    if not want:
        return ""
    for eid, c in (load().get("events") or {}).items():
        if str(c).strip().upper() == want:
            return str(eid)
    return ""


def _anchor_section(sec: Dict[str, Any]) -> str:
    """节的落盘锚：标题。sid 会被后面的节顶替，绝不能当键。"""
    return str(sec.get("title") or "")


def _anchor_topic(ch: Dict[str, Any], grp: Dict[str, Any]) -> str:
    """话题的落盘锚：章标题::组标题；无名组用「章标题::#组序号」（组序号稳定）。"""
    ch_title = str(ch.get("title") or "")
    g_title = str(grp.get("title") or "")
    if g_title:
        return f"{ch_title}::{g_title}"
    return f"{ch_title}::#{grp.get('gi', 0)}"


def _anchor_theme(ch: Dict[str, Any]) -> str:
    """主题的落盘锚：章标题。"""
    return str(ch.get("title") or "")


def _slot_maps(structure: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    """按当前槽位算一套「锚 key → 编号」，用于一次性播种与手动重建。"""
    themes: Dict[str, str] = {}
    topics: Dict[str, str] = {}
    sections: Dict[str, str] = {}
    for ci, ch in enumerate(structure.get("chapters") or []):
        themes[_anchor_theme(ch)] = f"TH-{ci + 1:02d}"
        for gi, g in enumerate(ch.get("groups") or []):
            topics[_anchor_topic(ch, g)] = f"TP-{ci + 1:02d}-{gi + 1:02d}"
            for si, s in enumerate(g.get("sections") or []):
                sections[_anchor_section(s)] = \
                    f"SC-{ci + 1:02d}-{gi + 1:02d}-{si + 1:02d}"
    return {"themes": themes, "topics": topics, "sections": sections}


def codes(structure: Dict[str, Any], events: Dict[str, str],
          anchors: Optional[Dict[str, Dict[str, str]]] = None) -> Dict[str, Any]:
    """按锚查已落盘的号返回给前端；不实时重排，新节点留空串。

    返回的字典键仍用前端可查的 sid / `ci:gi` / `ci`，只是值来自落盘的锚映射。
    """
    d = load()
    if anchors is None:
        # 兼容首次升级：老文件完全没有三个锚字段时，按当前槽位一次性播种并写盘
        if all(k not in d for k in ("sections", "topics", "themes")):
            maps = _slot_maps(structure)
            d["sections"] = maps["sections"]
            d["topics"] = maps["topics"]
            d["themes"] = maps["themes"]
            save(d)
        anchors = {k: dict(d.get(k) or {}) for k in ("sections", "topics", "themes")}

    th_map = anchors.get("themes") or {}
    tp_map = anchors.get("topics") or {}
    sc_map = anchors.get("sections") or {}
    themes: Dict[str, str] = {}
    topics: Dict[str, str] = {}
    sections: Dict[str, str] = {}
    for ci, ch in enumerate(structure.get("chapters") or []):
        themes[str(ci)] = th_map.get(_anchor_theme(ch), "")
        for gi, g in enumerate(ch.get("groups") or []):
            topics[f"{ci}:{gi}"] = tp_map.get(_anchor_topic(ch, g), "")
            for si, s in enumerate(g.get("sections") or []):
                sections[str(s.get("sid") or f"{ci}:{gi}:{si}")] = \
                    sc_map.get(_anchor_section(s), "")
    return {"themes": themes, "topics": topics, "sections": sections,
            "events": dict(events or {})}


def rebuild(structure: Dict[str, Any], events: Dict[str, str]) -> Dict[str, Any]:
    """仅用户手动点「刷新编号」时调用：按当前槽位重算一套新号，以锚 key 落盘。"""
    d = load()
    maps = _slot_maps(structure)
    d["sections"] = maps["sections"]
    d["topics"] = maps["topics"]
    d["themes"] = maps["themes"]
    save(d)
    return codes(structure, events)
