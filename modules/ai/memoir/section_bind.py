# -*- coding: utf-8 -*-
"""结构设计器：章节树 ↔ 事件绑定的读写层（2026-12-08）

两条真源分开，互不污染：
  * `_book/book.json`        —— 章/组/节结构与节正文（原有唯一结构真源）
  * `_book/section_events.json` —— 节 → 事件绑定（键为节标题，全书唯一）

这样「按节重写」读结构走 book.json，读事件走绑定表；
手工校正只写绑定表，不会碰正文；改结构只写 book.json，不会丢绑定。
"""
from __future__ import annotations

import importlib.util
import io
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import bookbuild

# 2026-12-14 B1：路径随当前 pair 动态解析（函数；老代码访问 BOOK_DIR/BOOK_PATH/
# BIND_PATH 仍兼容，由文件末尾 __getattr__ 返回当前 pair 的值）
def book_dir() -> Path:
    return bookbuild.book_dir()


def book_path() -> Path:
    return book_dir() / "book.json"


def bind_path() -> Path:
    return book_dir() / "section_events.json"

__all__ = ["structure", "save_structure", "load_bindings", "save_bindings",
           "auto_match", "events_brief", "unbound_events"]


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(io.open(path, encoding="utf-8").read())
    except Exception:
        return default


def _atomic_write(path: Path, data: Any) -> None:
    if path.exists():
        shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_bindings() -> Dict[str, Any]:
    d = _read_json(bind_path(), {})
    if not isinstance(d, dict) or not isinstance(d.get("sections"), dict):
        return {"version": 2, "sections": {}}
    return d


def save_bindings(data: Dict[str, Any]) -> Dict[str, Any]:
    out = {
        "version": int(data.get("version") or 2),
        "pair_id": data.get("pair_id"),
        "generated_at": data.get("generated_at") or datetime.now().isoformat(timespec="seconds"),
        "method": data.get("method") or "manual",
        "sections": data.get("sections") or {},
    }
    _atomic_write(bind_path(), out)
    return out


def _sid(ci: int, gi: int, si: int) -> str:
    return f"c{ci}-g{gi}-s{si}"


def structure() -> Dict[str, Any]:
    """给结构设计器用：章/组/节树，每节带正文、绑定与候选。"""
    from . import chapter_lock, material as material_mod

    cfg = _read_json(book_path(), {})
    binds = load_bindings().get("sections", {})
    mats = material_mod.map_all()          # 「这一节的正文是从哪几段录音誊出来的」
    raw_chapters = cfg.get("chapters") or []
    # 冻结是状态不是结构：藏在 chapter_freeze.json，按章标题锚定（见 chapter_lock）
    frozen_set = set(chapter_lock.records().keys())
    by_chapter = chapter_lock.section_owner(raw_chapters)
    active_ci = next((i for i, ch in enumerate(raw_chapters)
                      if isinstance(ch, list) and ch and str(ch[0]) not in frozen_set), None)
    chapters: List[Dict[str, Any]] = []
    for ci, ch in enumerate(cfg.get("chapters") or []):
        try:
            ch_title, raw_groups = ch[0], ch[1]
        except Exception:
            continue
        groups: List[Dict[str, Any]] = []
        for gi, grp in enumerate(raw_groups or []):
            try:
                g_title, raw_secs = grp[0], grp[1]
            except Exception:
                continue
            # 章节识别生成的无名组在 book.json 里是 null；JSON null 存回来会让
            # _validate_chapters 报「组格式不对」，所以统一归一成空字符串。
            if g_title is None:
                g_title = ""
            secs: List[Dict[str, Any]] = []
            for si, sec in enumerate(raw_secs or []):
                try:
                    title, body = sec[0], sec[1]
                except Exception:
                    continue
                if not isinstance(body, str):
                    body = ""
                b = binds.get(title) or {}
                m = mats.get(title) or {}
                sec_frozen = by_chapter.get(title) in frozen_set
                secs.append({
                    "sid": _sid(ci, gi, si),
                    "title": title,
                    "text": body,
                    "chars": len(body),
                    "frozen": sec_frozen,
                    "bound": list(b.get("bound") or []),
                    "confirmed": bool(b.get("confirmed")),
                    "candidates": (b.get("candidates") or [])[:8],
                    # 素材锚：节 ← 场景（scenes.json 的誊清段），没有就是空
                    "material": (m.get("scenes") or [])[:3],
                    "material_score": m.get("score") or 0,
                    "material_review": bool(m.get("need_review")),
                })
            groups.append({"gi": gi, "title": g_title, "sections": secs})
        c_title = str(ch_title)
        chapters.append({"ci": ci, "title": ch_title,
                         "frozen": c_title in frozen_set,
                         "active": ci == active_ci,
                         "groups": groups})
    return {
        "title": cfg.get("title") or "",
        "subtitle": cfg.get("subtitle") or "",
        "chapters": chapters,
        "freeze": chapter_lock.status(raw_chapters),
        # 当前工作章（第一个未冻结章）—— 新节 / 漏段补节默认落这里
        "active_title": next((str(ch[0]) for ch in raw_chapters
                              if isinstance(ch, list) and ch
                              and str(ch[0]) not in frozen_set), ""),
        # 有素材但没进结构的录音段（结构漏内容）：游泳就是这样漏的
        "orphans": material_mod.orphans(),
        "bindings_meta": {
            "generated_at": load_bindings().get("generated_at"),
            "method": load_bindings().get("method"),
        },
    }


def _validate_chapters(chapters: Any) -> List[Any]:
    if not isinstance(chapters, list) or not chapters:
        raise ValueError("章节结构不能为空")
    out = []
    for ci, ch in enumerate(chapters):
        if not isinstance(ch, list) or len(ch) < 2 or not isinstance(ch[0], str):
            raise ValueError(f"第 {ci + 1} 章格式不对：应为 [章标题, [组...]]")
        groups = []
        for gi, grp in enumerate(ch[1] or []):
            # null 组名（章节识别留下的无名组）当空字符串存，不报错；
            # 真的坏数据才报，而且带上"第几章第几组"，别让人对着一句笼统提示猜。
            if isinstance(grp, list) and len(grp) >= 2 and grp[0] is None:
                grp = ["", grp[1]]
            if not isinstance(grp, list) or len(grp) < 2 or not isinstance(grp[0], str):
                raise ValueError(f"第 {ci + 1} 章第 {gi + 1} 组格式不对：应为 [组标题, [节...]]")
            secs = []
            for sec in grp[1] or []:
                if not isinstance(sec, list) or len(sec) < 2 or not isinstance(sec[0], str):
                    raise ValueError("节格式不对：应为 [节标题, 正文]")
                body = sec[1]
                if not isinstance(body, str):
                    raise ValueError(f"节「{sec[0]}」正文不是文本")
                secs.append([sec[0], body])
            groups.append([grp[0], secs])
        out.append([ch[0], groups])
    return out


def save_structure(chapters: Any, bindings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """保存章节结构；bindings 按节标题传，若提供则一并落盘。"""
    from . import chapter_lock

    clean = _validate_chapters(chapters)
    # 🔴 已冻结章只读：章名 / 组 / 节 / 正文任何一处变了都拒绝（要改先解冻）
    chapter_lock.check_structure(clean)
    cfg = _read_json(book_path(), {})
    cfg["chapters"] = clean
    cfg["note"] = cfg.get("note") or "结构设计器编辑"
    _atomic_write(book_path(), cfg)
    if bindings is not None:
        if not isinstance(bindings, dict):
            raise ValueError("绑定表格式不对")
        old = load_bindings()
        merged = old.get("sections") or {}
        for title, rec in bindings.items():
            if not isinstance(title, str) or not isinstance(rec, dict):
                continue
            prev = merged.get(title) or {}
            merged[title] = {
                **prev,
                "bound": list(rec.get("bound") or prev.get("bound") or []),
                "confirmed": bool(rec.get("confirmed", prev.get("confirmed"))),
                "candidates": rec.get("candidates") or prev.get("candidates") or [],
            }
        save_bindings({"version": old.get("version") or 2,
                       "pair_id": old.get("pair_id"),
                       "generated_at": old.get("generated_at"),
                       "method": old.get("method"),
                       "sections": merged})
    return structure()


def update_bindings(pair_id: int, updates: Dict[str, Any]) -> Dict[str, Any]:
    """只改绑定，不动正文。updates: {节标题: {bound:[event_id], confirmed:bool}}"""
    from . import chapter_lock

    if not isinstance(updates, dict):
        raise ValueError("绑定表格式不对")
    # 冻结章的节只读：不许再改绑定 / 候选（要改先解冻）
    chapter_lock.guard_sections(list(updates.keys()))
    old = load_bindings()
    merged = old.get("sections") or {}
    for title, rec in updates.items():
        if not isinstance(title, str) or not isinstance(rec, dict):
            continue
        prev = merged.get(title) or {}
        merged[title] = {
            **prev,
            "bound": list(rec.get("bound") or []),
            "confirmed": bool(rec.get("confirmed", prev.get("confirmed"))),
            "candidates": rec.get("candidates") or prev.get("candidates") or [],
        }
    return save_bindings({"version": old.get("version") or 2,
                          "pair_id": pair_id,
                          "generated_at": old.get("generated_at"),
                          "method": old.get("method") or "auto+manual",
                          "sections": merged})


async def events_brief(session, pair_id: int) -> List[Dict[str, Any]]:
    """候选事件列表：只要前端挑得动的字段，别把整条事件详情拖过来。"""
    from . import terms, timeline

    # 🔴 展示口径：校对台的术语表必须对所有面板生效，不止成稿正文。
    # 原文（转写）一个字不动，这里只在读出来给它归一化的名字。
    mapping = terms.load()

    def _t(v):
        if not v or not isinstance(v, str) or not mapping:
            return v
        return terms.apply(v, mapping)[0]

    items = await timeline.list_timeline(session, pair_id, status="confirmed", limit=500)
    out = []
    for e in items or []:
        out.append({
            "id": e.get("id"),
            "summary": _t(e.get("summary")),
            "story_title": _t(e.get("story_title") or ""),
            "time_display": e.get("time_display") or "",
            "topic": e.get("topic") or "",
            "chapter": _t(e.get("chapter") or ""),
            "place": _t(e.get("place") or ""),
            "people": [_t(p.get("name")) for p in (e.get("people") or [])
                       if isinstance(p, dict) and p.get("name")],
            "status": e.get("status"),
        })
    return out


def unbound_events(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """未入编事件：有效事件里没被任何节正式绑定的，分两档看。

    owner 问「编排选择有了，有没有漏掉的部分」——答案分两种：
      * never         —— 既没进 bound 也没进 candidates，是真漏（从没被任何节认领）；
      * candidate_only —— 被某节列进候选但还没正式绑上，是「差一步确认」。

    items 是 events_brief 的精简事件（路由层已注入 pno），这里只做归类，
    不改事件本身字段；best_section 只给 candidate_only，取分数最高的提名节。
    """
    items = items or []
    binds = load_bindings().get("sections") or {}

    bound_ids: set = set()
    cand_ids: set = set()
    # 每个候选事件被哪些节提名过：event_id -> [{title, score}, ...]
    nominations: Dict[str, List[Dict[str, Any]]] = {}
    for title, rec in binds.items():
        if not isinstance(rec, dict):
            continue
        for eid in (rec.get("bound") or []):
            if eid:
                bound_ids.add(eid)
        for cand in (rec.get("candidates") or []):
            if not isinstance(cand, dict):
                continue
            eid = cand.get("event_id")
            if not eid:
                continue
            cand_ids.add(eid)
            try:
                score = float(cand.get("score") or 0)
            except (TypeError, ValueError):
                score = 0.0
            nominations.setdefault(eid, []).append({"title": title, "score": score})

    def _with_extra(ev: Dict[str, Any]) -> Dict[str, Any]:
        """原字段原样带上，只补 pno 与 best_section（never 没有提名，自然是 None）。"""
        best = None
        hits = nominations.get(ev.get("id"))
        if hits:
            best = max(hits, key=lambda h: h["score"])
        return {**ev, "pno": ev.get("pno") or "", "best_section": best}

    never: List[Dict[str, Any]] = []
    candidate_only: List[Dict[str, Any]] = []
    for ev in items:
        eid = ev.get("id")
        if eid in bound_ids:
            continue
        (candidate_only if eid in cand_ids else never).append(_with_extra(ev))

    # 按章节/时间线索排，sorted 稳定，同键保持原顺序兜底
    def _order(ev: Dict[str, Any]):
        return (str(ev.get("chapter") or ""), str(ev.get("time_display") or ""))

    never.sort(key=_order)
    candidate_only.sort(key=_order)

    return {
        "total": len(items),
        "bound": len(bound_ids),
        "never": never,
        "candidate_only": candidate_only,
        "counts": {
            "never": len(never),
            "candidate_only": len(candidate_only),
            "bound": len(bound_ids),
        },
    }


def auto_match(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """按当前 book.json 结构重算全部候选与自动绑定。"""
    script = bookbuild.BOOK_DIR.parent.parent.parent / "JS-companion" / "scripts" / "memoir_section_match.py"
    if not script.exists():
        script = Path(__file__).resolve().parents[3] / "scripts" / "memoir_section_match.py"
    spec = importlib.util.spec_from_file_location("memoir_section_match", str(script))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    cfg = _read_json(book_path(), {})
    # 🔴 冻结章的绑定与候选原样保留：自动匹配只跑剩下的节，跑完再把这些节的旧记录贴回去
    # （match 的返回值会整体覆盖绑定表，不贴回去＝冻结章的绑定被清空）
    from . import chapter_lock

    frozen = chapter_lock.frozen_section_titles(cfg.get("chapters") or [])
    sections = []
    for ci, ch in enumerate(cfg.get("chapters") or []):
        try:
            ch_title, groups = ch[0], ch[1]
        except Exception:
            continue
        for gi, grp in enumerate(groups or []):
            try:
                g_title, secs = grp[0], grp[1]
            except Exception:
                continue
            for si, sec in enumerate(secs or []):
                try:
                    sections.append({"sid": _sid(ci, gi, si), "chapter": ch_title,
                                     "group": g_title, "title": sec[0],
                                     "text": sec[1] if isinstance(sec[1], str) else ""})
                except Exception:
                    continue
    if frozen:
        sections = [s for s in sections if s["title"] not in frozen]
    out = mod.match(sections, events)
    if frozen:
        old_binds = load_bindings().get("sections") or {}
        bucket = out.get("sections") or {}
        for t in frozen:
            if t in old_binds:
                bucket[t] = old_binds[t]
        out["sections"] = bucket
    save_bindings(out)
    return out


def __getattr__(name):
    if name == 'BOOK_DIR':
        return book_dir()
    if name == 'BOOK_PATH':
        return book_path()
    if name == 'BIND_PATH':
        return bind_path()
    raise AttributeError(name)
