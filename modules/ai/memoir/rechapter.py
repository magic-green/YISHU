# -*- coding: utf-8 -*-
"""章节识别：把 book.json 那唯一一章，按内容重新分章（2026-12-09）

owner 原话：「最后再跑一遍章节识别，生成一版。现在所有的内容都是第一章。」

为什么会有这一章病：book.json 是**由成稿 md 反推**的（见 bookbuild.book_json_from_md），
而成稿是整本一次写出来的，md 里只有一句 `## 第一章 童年…`——
于是 8 个组、53 个节全被压在同一章底下，目录看上去就是「一本只有第一章的书」。

这一步只重排 **chapters 这一层**，一个字都不动：
    · 节标题、节正文原样搬；
    · 事件绑定（section_events.json 以节标题为键）不受影响，因为标题没变；
    · 写盘前把旧 book.json 备份成 `book.json.bak-<时间戳>`，随时能退回。

三种分法（mode）：
    group  组升章（默认）：现在的每个组各成一章 —— 出生 / 学龄前 / 住过的地方 /
           上学路上 / 小学 / 玩 / 体育和运动 / 家里的屏幕和声音，节直接挂章下。
           按当前材料覆盖的年份段分章，最贴内容。
    stage  按人生阶段分章：童年 / 求学 / 工作…，原来的组留在章里（仍是三级）。
           依据是事件自带的 chapter 字段，组里章节票数过半就归那一章。
    year   按年份段分章：出生与学龄前 / 小学 / 中学 / 大学 / 之后…
           依据是节里绑定事件的中位年份，认不出年份的归「年代待定」。

三种都保证：不丢节、不丢字、不重排节内顺序。
"""
from __future__ import annotations

import copy
import io
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import book as book_mod
from . import section_bind

def _book_dir():
    return section_bind.book_dir()


def _book_path():
    return section_bind.book_path()



MODES = ("group", "stage", "year")
_CN = "一二三四五六七八九十十一十二十三十四十五"

# 人生阶段的章名与年份段（按出生年推算，可用环境变量 MEMOIR_BIRTH_YEAR 覆盖）
import os as _os
_BIRTH = int(_os.getenv("MEMOIR_BIRTH_YEAR", "1980"))
_BANDS: List[Tuple[str, int, int]] = [
    ("出生与学龄前", _BIRTH, _BIRTH + 6),
    ("小学", _BIRTH + 6, _BIRTH + 12),
    ("中学", _BIRTH + 12, _BIRTH + 15),
    ("大学", _BIRTH + 15, _BIRTH + 19),
    ("工作以后", _BIRTH + 19, 2100),
]


def _cn_num(n: int) -> str:
    return _CN[n - 1] if 1 <= n <= len(_CN) else str(n)


def _strip_prefix(title: str) -> str:
    """去掉目录编号：「一 出生」/「第一章 出生」→「出生」。

    必须能吃掉「第X章 」：工作台上的按钮是要反复点的，第二次跑时
    ch 已经是「第一章 出生」，不剥掉就成了「第一章 第一章 出生」。
    """
    t = (title or "").strip()
    parts = t.split(" ", 1)
    if len(parts) != 2:
        return t
    head = parts[0]
    if head in ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二"):
        return parts[1].strip()
    if head.startswith("第") and head.endswith("章"):
        return parts[1].strip()
    if head.startswith("第") and head.endswith("节"):
        return parts[1].strip()
    return t


def _band_of(year: Optional[int]) -> str:
    if year is None:
        return "年代待定"
    for name, lo, hi in _BANDS:
        if lo <= year < hi:
            return name
    return "年代待定"


def _read_book() -> Dict[str, Any]:
    return json.loads(io.open(_book_path(), encoding="utf-8").read())


def _backup() -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = _book_path().with_name(f"book.json.bak-{stamp}")
    shutil.copy2(_book_path(), dst)
    return dst.name


async def _section_meta(pair_id: int) -> Dict[str, Dict[str, Any]]:
    """节标题 → {year, stage, events}：年份取绑定事件的中位年份，阶段取票数最多的 chapter。"""
    from sqlalchemy import select

    from core.database import AsyncSessionLocal
    from core.models.db_models import MemoirEvent

    binds = section_bind.load_bindings().get("sections", {})
    ids = set()
    for rec in binds.values():
        ids.update(rec.get("bound") or [])
    years: Dict[str, int] = {}
    stages: Dict[str, str] = {}
    if ids:
        async with AsyncSessionLocal() as s:
            rows = (await s.execute(
                select(MemoirEvent.id, MemoirEvent.year_start, MemoirEvent.chapter)
                .where(MemoirEvent.id.in_(list(ids)))
            )).all()
        for eid, year, chapter in rows:
            if year is not None:
                years[eid] = int(year)
            if chapter:
                stages[eid] = chapter

    out: Dict[str, Dict[str, Any]] = {}
    for title, rec in binds.items():
        bound = rec.get("bound") or []
        ys = sorted(years[i] for i in bound if i in years)
        cnt: Dict[str, int] = {}
        for i in bound:
            st = stages.get(i)
            if st:
                cnt[st] = cnt.get(st, 0) + 1
        stage = max(cnt, key=cnt.get) if cnt else ""
        out[title] = {
            "year": ys[len(ys) // 2] if ys else None,
            "stage": stage,
            "events": len(bound),
        }
    return out


def _flat_sections(book: Dict[str, Any]) -> List[Dict[str, Any]]:
    """按 book._shape 的口径摊平：每条 = {ch, group, title, text, raw}。"""
    out: List[Dict[str, Any]] = []
    for ch_title, groups in book_mod._shape(book.get("chapters") or []):
        for g_title, secs in groups:
            for raw in secs:
                title = raw[0]
                text = raw[1] if len(raw) > 1 else ""
                out.append({"ch": ch_title, "group": g_title, "title": title,
                            "text": text if isinstance(text, str) else "", "raw": raw})
    return out


def _chapter_title(idx: int, name: str, span: Optional[Tuple[Optional[int], Optional[int]]]) -> str:
    head = f"第{_cn_num(idx)}章 {name}"
    if span and span[0] and span[1]:
        head += f"（{span[0]}—{span[1]}）" if span[0] != span[1] else f"（{span[0]}）"
    return head


def _span(years: List[int]) -> Optional[Tuple[Optional[int], Optional[int]]]:
    ys = [y for y in years if y]
    return (min(ys), max(ys)) if ys else None


def build(book: Dict[str, Any], meta: Dict[str, Dict[str, Any]], mode: str) -> Dict[str, Any]:
    """返回新的 chapters（book.json 那种 [标题, [ ... ]] 结构）与一份报告。"""
    if mode not in MODES:
        mode = "group"
    secs = _flat_sections(book)

    def years_of(items: List[Dict[str, Any]]) -> List[int]:
        return [meta.get(it["title"], {}).get("year") for it in items if meta.get(it["title"], {}).get("year")]

    chapters: List[Any] = []
    report: List[Dict[str, Any]] = []

    if mode == "group":
        # 组升章；同名的组合并（正常不会重名）
        order: List[str] = []
        buckets: Dict[str, List[Dict[str, Any]]] = {}
        for it in secs:
            key = _strip_prefix(it["group"] or it["ch"] or "未分组")
            if key not in buckets:
                buckets[key] = []
                order.append(key)
            buckets[key].append(it)
        for i, name in enumerate(order, 1):
            items = buckets[name]
            # 组升章的章名保持干净：年份是模型推的，带上去反而误导（「小学 1989—1997」）
            chapters.append([_chapter_title(i, name, None),
                             [["", [[it["title"], it["text"]] for it in items]]]])
            report.append({"chapter": chapters[-1][0], "sections": len(items),
                           "chars": sum(len(it["text"] or "") for it in items)})

    elif mode == "year":
        order = ["出生与学龄前", "小学", "中学", "大学", "工作以后", "年代待定"]
        buckets = {k: [] for k in order}
        for it in secs:
            buckets[_band_of(meta.get(it["title"], {}).get("year"))].append(it)
        for name in order:
            items = buckets[name]
            if not items:
                continue
            chapters.append([_chapter_title(len(chapters) + 1, name, _span(years_of(items))),
                             [["", [[it["title"], it["text"]] for it in items]]]])
            report.append({"chapter": chapters[-1][0], "sections": len(items),
                           "chars": sum(len(it["text"] or "") for it in items)})

    else:  # stage：章=人生阶段，组保留
        order = []
        buckets: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
        for it in secs:
            stage = meta.get(it["title"], {}).get("stage") or it["ch"] or "未分阶段"
            stage = _strip_prefix(stage)
            if stage not in buckets:
                buckets[stage] = {}
                order.append(stage)
            gname = it["group"] or "（无组）"
            buckets[stage].setdefault(gname, []).append(it)
        # 按固定人生顺序排，认不出的排在后面
        order.sort(key=lambda s: (book_mod_stage_rank(s), order.index(s)))
        for name in order:
            items = [x for g in buckets[name].values() for x in g]
            groups = [[gname, [[it["title"], it["text"]] for it in items2]]
                      for gname, items2 in buckets[name].items()]
            chapters.append([_chapter_title(len(chapters) + 1, name, _span(years_of(items))), groups])
            report.append({"chapter": chapters[-1][0], "sections": len(items),
                           "groups": len(groups),
                           "chars": sum(len(it["text"] or "") for it in items)})

    return {"chapters": chapters, "report": report, "mode": mode,
            "sections": len(secs),
            "chars": sum(len(it["text"] or "") for it in secs)}


def book_mod_stage_rank(name: str) -> int:
    """复用 outline.STAGE_ORDER 的人生顺序（认不出给 99）。"""
    from .outline import STAGE_ORDER
    best: Optional[int] = None
    for word, rank in STAGE_ORDER.items():
        if word in (name or ""):
            best = rank if best is None else min(best, rank)
    return 99 if best is None else best


async def rechapter(pair_id: int, mode: str = "group", dry: bool = False) -> Dict[str, Any]:
    """跑一遍章节识别并落盘（dry=True 只算不写）。

    冻结章不参与重排：整段原样留在最前面，剩下的节才按 mode 重新分章，
    章号从冻结章之后接着数 —— 否则一按「章节识别」，刚定稿的第一章就被改名了。
    """
    if not _book_path().exists():
        raise FileNotFoundError(f"没有 {_book_path()}")
    book = _read_book()
    meta = await _section_meta(pair_id)

    from . import chapter_lock

    frozen_recs = chapter_lock.records()
    all_chs = [c for c in (book.get("chapters") or []) if isinstance(c, list) and c]
    frozen_chs = [c for c in all_chs if str(c[0]) in frozen_recs]
    kept_titles = [str(c[0]) for c in frozen_chs]
    rest = {"chapters": [c for c in all_chs if str(c[0]) not in frozen_recs]}
    built = build(rest, meta, mode)

    if frozen_chs:
        offset = len(frozen_chs)
        for ch in built["chapters"]:
            ch[0] = f"第{_cn_num(offset + 1)}章 {_strip_prefix(str(ch[0]))}"
            offset += 1
        for row in built["report"]:
            row["chapter"] = _strip_prefix(str(row.get("chapter") or ""))
        built["chapters"] = frozen_chs + built["chapters"]
        built["report"] = ([{"chapter": t, "frozen": True} for t in kept_titles]
                           + built["report"])
        built["frozen_kept"] = kept_titles

    before = [c[0] for c in (book.get("chapters") or [])]
    out = copy.deepcopy(book)
    out["chapters"] = built["chapters"]
    out["note"] = (book.get("note") or "") + \
        f"｜{datetime.now():%Y-%m-%d %H:%M} 章节识别重排（mode={mode}" + \
        (f"，跳过冻结章 {len(frozen_chs)} 个" if frozen_chs else "") + "）"

    result = {
        "mode": mode,
        "before_chapters": before,
        "after_chapters": [c[0] for c in built["chapters"]],
        "report": built["report"],
        "frozen_kept": built.get("frozen_kept") or [],
        "sections": built["sections"],
        "chars": built["chars"],
        "written": False,
        "backup": None,
    }
    if not dry:
        result["backup"] = _backup()
        section_bind._atomic_write(_book_path(), out)
        result["written"] = True
    return result


__all__ = ["rechapter", "build", "MODES"]
