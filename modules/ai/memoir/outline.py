"""回忆录·自传结构定义（可编辑大纲）（2026-11-25）

解决的问题（用户原话）：
    「自传生成是要重新整理回忆的内容，看能分成几个章节，几篇。不是单篇文章。
      自转生成部分要有一个结构定义的环节。」

核心概念：一本自传 = 若干「章(chapter)」→ 每章若干「篇(piece)」→ 每篇收录若干事件。
结构定义是一个**独立、可编辑、可留版**的环节：
    1. suggest()   按现有事件自动生成一份结构建议稿（不调 LLM，秒回）；
    2. save()      用户在 APP 上增删改后保存（version+1，旧版不删）；
    3. get/latest  读取当前大纲；
    4. list()      回看所有历史结构版本。

生成按大纲逐篇走 compose.generate_longform，每篇落一个 doc（doc_type=chapter，
title=「第X章·第Y篇 …」），不在本模块里做，由 jobs 层 _do_outline_book 调度。
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import MemoirEvent, MemoirOutline

from . import timeline, topics


def _iso(dt) -> Optional[str]:
    return dt.isoformat() if dt else None


# ── 回忆录的固定排布（2026-11-30 owner 要求）──────────────────────────
#
# owner 原话：「结构设计很不满意，分类太粗。同一个话题应该合并，同一类话题应该相邻。
#              作为回忆录，它的结构是有一般的固定格式或常见排布的。」
#
# 于是定了两层：
#   章 = 人生阶段，按下面这条**固定的人生顺序**排（不是按数据库里碰巧出现的顺序）；
#   节 = 话题簇，按 topics.TOPICS 的固定顺序排（同一类话题自然相邻），
#        同一话题的事件合并成一节；同一话题太大就顺着切（一）（二），
#        但**一条故事线（story_id）绝不被拆到两节**。
#
# 这正是传记/回忆录的常规目录长相：先「童年」「求学」「工作」，每章里
# 「家与亲人」「上学读书」「玩的事情」各占一节，而不是 53 件事糊成一坨。
STAGE_ORDER: Dict[str, int] = {
    "出生": 0,
    "家世": 1,
    "幼年": 2,
    "童年": 3,
    "少年": 4,
    "求学": 5,
    "上学": 5,
    "学校": 5,
    "工作": 6,
    "参加": 6,
    "事业": 6,
    "成家": 7,
    "婚姻": 7,
    "中年": 8,
    "晚年": 9,
    "退休": 9,
}

# 一节最多收多少件：再多才顺着切（一）（二）。
# 🔴 2026-11-30 第二轮：原来写 10，结果「玩的事情」23 件被硬切成
#    （一）（二）（三）——这又违反 owner 说的「同一个话题应该合并」。
#    节 = 话题，一个话题就该是一节；写不下是成文那一侧的事：
#    compose.plan_segments 本来就会把一节再切成若干段、逐段写再拼起来，
#    所以这里放宽到 30，只有某个话题真的过载时才分册。
SECTION_MAX = 30

_CN_NUM = "一二三四五六七八九十"


def _cn(n: int) -> str:
    return _CN_NUM[n - 1] if 1 <= n <= len(_CN_NUM) else str(n)


def _stage_rank(title: str) -> Optional[int]:
    """章名落到固定人生顺序上的位置；认不出返回 None（排在认得出来的后面）。"""
    t = (title or "").strip()
    if not t:
        return None
    best: Optional[int] = None
    for word, rank in STAGE_ORDER.items():
        if word in t:
            best = rank if best is None else min(best, rank)
    return best


def _topic_index(t: Optional[str]) -> int:
    """话题落到闭集里的下标（顺序即「同类相邻」的顺序）；认不出的归「其他」。"""
    t = (t or "").strip()
    if t in topics.TOPICS:
        return topics.TOPICS.index(t)
    return topics.TOPICS.index("其他")


def _group_key(e: MemoirEvent) -> str:
    if e.chapter:
        return f"chapter:{e.chapter}"
    if e.year_start is not None:
        return f"decade:{(int(e.year_start) // 10) * 10}"
    return "unknown"


def _group_title(key: str) -> str:
    if key.startswith("chapter:"):
        return key[len("chapter:"):]
    if key.startswith("decade:"):
        return f"{key[len('decade:'):]}年代"
    return "年份待补"


def _story_units(events: List[MemoirEvent]) -> List[List[MemoirEvent]]:
    """把同一话题里属于同一条故事线的事件合成一簇，保证不被拆到两节。

    同一条口述里的同一段往事可能被抽成 2~3 条事件（story_id 相同），
    切开就会出现「一节讲一半」，所以先把它们粘住再分节。
    """
    units: List[List[MemoirEvent]] = []
    index: Dict[str, int] = {}
    for e in events:
        sid = (e.story_id or "").strip()
        key = f"s:{sid}" if sid else f"e:{e.id}"
        hit = index.get(key)
        if hit is None:
            index[key] = len(units)
            units.append([e])
        else:
            units[hit].append(e)
    return units


def _split_sections(events: List[MemoirEvent], limit: int = SECTION_MAX) -> List[List[MemoirEvent]]:
    """按故事线成簇后，顺着切成不超过 limit 的若干节。"""
    out: List[List[MemoirEvent]] = []
    cur: List[MemoirEvent] = []
    for unit in _story_units(events):
        if cur and len(cur) + len(unit) > limit:
            out.append(cur)
            cur = []
        cur.extend(unit)
    if cur:
        out.append(cur)
    return out


def _piece(index: int, name: str, topic: str, bucket: List[MemoirEvent]) -> Dict[str, Any]:
    return {
        "id": f"p{index + 1}",
        "title": name,
        "topic": topic,
        "event_ids": [e.id for e in bucket],
        "word_count": max(800, min(4000, len(bucket) * 400)),
        "note": "、".join((e.summary or "")[:12] for e in bucket[:3]),
    }


async def suggest(
    session: AsyncSession, pair_id: int, *,
    per_piece: int = SECTION_MAX,
    order: str = "topic",
) -> Dict[str, Any]:
    """按现有事件生成结构建议稿（不调 LLM，秒回）。

    🔴 2026-12-01 owner：「结构琐碎；排序分类之后感觉可能更乱，还没有我的口述
       逻辑连贯性更强……增加一个选项，按照语音录入的顺序排布。」
       于是两种排法并存：
       - order=topic（按话题整理）：章 = 人生阶段（固定人生顺序），节 = 话题簇，
         同类相邻（11-30 口径）。
       - order=recorded（按录入顺序）：章 = 哪天讲的（日期先后），节 = 那天录的
         每一段（录音时间先后），段里的事件保持他讲话的先后。不做话题拆分，
         因为他口述本身就有连贯性，硬按话题重排反而碎。

    🔴 同一件事的排序（2026-12-01）：用 timeline.STRUCTURE_ORDER —— 先按录入时间，
       同一段录音里再按明确的事情时间；没有明确时间的事件不会被甩到队尾。

    🔴 2026-11-28 owner：「结构树是组织我自己的事件而形成章节……一定是以我的事件为基础」。
       所以不再只取 confirmed——待确认（pending）的也是本人讲的，先排进来，
       成书前再确认；只排除已作废（archived / rejected）。
    """
    if order not in ("topic", "recorded"):
        order = "topic"

    rows = (await session.execute(
        select(MemoirEvent)
        .where(
            MemoirEvent.pair_id == pair_id,
            MemoirEvent.status.notin_(("archived", "rejected", "merged", "invalid")),
        )
        .order_by(*timeline.STRUCTURE_ORDER)
        .limit(1000)
    )).scalars().all()

    pending_n = sum(1 for e in rows if (e.status or "") == "pending")
    total_events = len(rows)
    chapters: List[Dict[str, Any]] = []

    if order == "recorded":
        # ── 按录入顺序：哪天讲的一章，那天录的每一段一节 ──────────
        rec_map = await timeline._recording_time_map(session, [e.id for e in rows])
        by_day: Dict[str, Dict[str, List[MemoirEvent]]] = {}
        for e in rows:
            at = rec_map.get(e.id, "")
            day = at[:10] if len(at) >= 10 else ""
            slot = at[11:16] if len(at) >= 16 else ""
            by_day.setdefault(day, {}).setdefault(slot, []).append(e)

        for day in sorted(by_day):
            slots = by_day[day]
            pieces: List[Dict[str, Any]] = []
            for slot in sorted(slots):
                evs = slots[slot]
                buckets = _split_sections(evs, per_piece)
                for bi, bucket in enumerate(buckets):
                    base = f"{slot} 讲的那段" if slot else "时间待补"
                    name = base if len(buckets) == 1 else f"{base}（{_cn(bi + 1)}）"
                    pieces.append(_piece(len(pieces), name, "按录入顺序", bucket))
            if day:
                try:
                    title = f"{int(day[5:7])}月{int(day[8:10])}日 讲的"
                except ValueError:
                    title = f"{day} 讲的"
            else:
                title = "时间待补"
            chapters.append({
                "id": f"c{len(chapters) + 1}",
                "title": title,
                "group_key": f"recorded:{day or 'unknown'}",
                "pieces": pieces,
            })
        topic_used = ["按录入顺序"] if chapters else []
        hint = (
            f"这是按您**讲话的先后**排的草稿：哪天讲的就是一章，那天录的每一段就是一节；"
            f"段里的事件照您说的顺序摆，只有同一段里才按事情本身的先后微调。"
            f"没有明确时间的，一律按录入时间算，不会被丢到队尾"
            + (f"（其中 {pending_n} 件还没确认，也先算进来了）" if pending_n else "")
            + "。章名、节名都能改，事件也能拖，排好再保存。"
        )
    else:
        # ── 按话题整理：章 = 人生阶段，节 = 话题簇（11-30 口径）──
        groups: Dict[str, List[MemoirEvent]] = {}
        for e in rows:
            groups.setdefault(_group_key(e), []).append(e)

        first_seen = {k: i for i, k in enumerate(groups.keys())}

        def sort_key(kv):
            key = kv[0]
            if key == "unknown":
                return (2, 9999, first_seen[key])
            if key.startswith("decade:"):
                return (0, int(key[len("decade:"):]), first_seen[key])
            rank = _stage_rank(_group_title(key))
            return (0 if rank is not None else 1, rank if rank is not None else 9999, first_seen[key])

        for key, events in sorted(groups.items(), key=sort_key):
            title = _group_title(key)
            by_topic: Dict[int, List[MemoirEvent]] = {}
            for e in events:
                by_topic.setdefault(_topic_index(e.topic), []).append(e)

            pieces: List[Dict[str, Any]] = []
            for ti in sorted(by_topic):
                topic_name = topics.TOPICS[ti]
                buckets = _split_sections(by_topic[ti], per_piece)
                for bi, bucket in enumerate(buckets):
                    name = topic_name if len(buckets) == 1 else f"{topic_name}（{_cn(bi + 1)}）"
                    pieces.append(_piece(len(pieces), name, topic_name, bucket))

            chapters.append({
                "id": f"c{len(chapters) + 1}",
                "title": title,
                "group_key": key,
                "pieces": pieces,
            })
        topic_used = sorted({
            p["topic"] for c in chapters for p in c["pieces"] if p.get("topic")
        }, key=lambda t: topics.TOPICS.index(t) if t in topics.TOPICS else 99)
        hint = (
            f"这是把您讲过的 {total_events} 件事先排进来的草稿："
            f"按人生阶段分成 {len(chapters)} 章"
            + (f"，每章里再按「{'、'.join(topic_used)}」这些话题分节" if topic_used else "")
            + "。同一件事的几条会挨在一起，不会被拆到两节里；"
            "事件先后先按录入时间、同一段里再按明确的时间"
            + (f"（其中 {pending_n} 件还没确认，也先算进来了）" if pending_n else "")
            + "。上面可以切到「按录入顺序」，换成完全照您讲话的先后排。改完记得保存。"
        )

    return {
        "title": "我的回忆录",
        "order": order,
        "chapters": chapters,
        "stats": {
            "chapter_count": len(chapters),
            "piece_count": sum(len(c["pieces"]) for c in chapters),
            "event_count": total_events,
            "pending_count": pending_n,
            "topics": topic_used,
            "order": order,
        },
        "hint": hint,
    }


async def _next_version(session: AsyncSession, pair_id: int) -> int:
    row = (await session.execute(
        select(func.max(MemoirOutline.version)).where(MemoirOutline.pair_id == pair_id)
    )).scalar()
    return int(row or 0) + 1


def _row_dto(r: MemoirOutline) -> Dict[str, Any]:
    try:
        outline = json.loads(r.outline_json)
    except Exception:
        outline = {}
    return {
        "id": r.id,
        "pair_id": r.pair_id,
        "version": r.version,
        "title": r.title,
        "status": r.status,
        "outline": outline,
        "note": r.note or "",
        "created_at": _iso(r.created_at),
    }


async def save(session: AsyncSession, pair_id: int, *, outline: Dict[str, Any],
               title: Optional[str] = None, status: str = "draft",
               note: Optional[str] = None) -> Dict[str, Any]:
    """保存一份结构（version+1，旧版不删）。"""
    if status not in ("draft", "confirmed"):
        status = "draft"
    payload = json.dumps(outline, ensure_ascii=False)
    row = MemoirOutline(
        id=uuid.uuid4().hex,
        pair_id=pair_id,
        version=await _next_version(session, pair_id),
        title=(title or outline.get("title") or "我的回忆录")[:200],
        outline_json=payload,
        status=status,
        note=(note or "")[:200],
    )
    session.add(row)
    await session.commit()
    return _row_dto(row)


async def get(session: AsyncSession, pair_id: int, outline_id: str) -> Optional[Dict[str, Any]]:
    row = (await session.execute(
        select(MemoirOutline).where(
            MemoirOutline.id == outline_id, MemoirOutline.pair_id == pair_id
        )
    )).scalar_one_or_none()
    return _row_dto(row) if row else None


async def latest(session: AsyncSession, pair_id: int, *, confirmed_only: bool = False) -> Optional[Dict[str, Any]]:
    q = select(MemoirOutline).where(MemoirOutline.pair_id == pair_id)
    if confirmed_only:
        q = q.where(MemoirOutline.status == "confirmed")
    row = (await session.execute(q.order_by(MemoirOutline.version.desc()).limit(1))).scalar_one_or_none()
    return _row_dto(row) if row else None


async def list_versions(session: AsyncSession, pair_id: int, limit: int = 30) -> List[Dict[str, Any]]:
    rows = (await session.execute(
        select(MemoirOutline)
        .where(MemoirOutline.pair_id == pair_id)
        .order_by(MemoirOutline.version.desc())
        .limit(min(limit, 100))
    )).scalars().all()
    return [_row_dto(r) for r in rows]


def iter_pieces(outline: Dict[str, Any]):
    """供 jobs 层逐篇生成时遍历：(chapter_title, piece_title, event_ids, word_count)。"""
    for ch in outline.get("chapters") or []:
        for pc in ch.get("pieces") or []:
            yield (
                ch.get("title") or "",
                pc.get("title") or "",
                list(pc.get("event_ids") or []),
                int(pc.get("word_count") or 1200),
            )
