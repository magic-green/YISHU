"""回忆录时间线 · 查询 / 详情 / 人工核对

排序规则固定（写死在这里，别在接口层另写一套）：
    COALESCE(year_start, 9999) → COALESCE(month_start, 0) → 时间精度排序 → created_at

「记不清年份」的事件 year_start=NULL 是**合法状态**，统一沉到时间线末尾，
绝不为了让排序好看而填一个猜测年份。
"""
from typing import Any, Dict, List, Optional

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import (
    MemoirEvent,
    MemoirEventPerson,
    MemoirEventRecording,
    MemoirPerson,
    MemoirPerspective,
    MemoirPlace,
    MemoirRecording,
)

TIME_PRECISIONS = ("day", "month", "season", "year", "decade", "range", "fuzzy")
EVENT_STATUSES = ("pending", "confirmed", "conflict", "archived", "invalid")

# 可人工修改的字段白名单（禁止接口层随手改 status/id/pair_id）
EDITABLE_FIELDS = (
    "time_label",
    "year_start",
    "year_end",
    "month_start",
    "time_precision",
    "kind",
    "place_id",
    "summary",
    "content",
    "original_quote",
    "emotion",
    "chapter",
    "topic",
    "story_title",
)

_PRECISION_RANK = case(
    (MemoirEvent.time_precision == "day", 1),
    (MemoirEvent.time_precision == "month", 2),
    (MemoirEvent.time_precision == "season", 3),
    (MemoirEvent.time_precision == "year", 4),
    (MemoirEvent.time_precision == "decade", 5),
    # 语义换算出来的区间：比 decade 粗、比 fuzzy 细
    (MemoirEvent.time_precision == "range", 6),
    else_=7,
)

TIMELINE_ORDER = (
    func.coalesce(MemoirEvent.year_start, 9999).asc(),
    func.coalesce(MemoirEvent.month_start, 0).asc(),
    _PRECISION_RANK.asc(),
    MemoirEvent.created_at.asc(),
)

# 「最近讲的」：按**录音时间**（用户讲这段话的时刻，= 录音文件名里的时间）倒序。
# 🔴 2026-11-27 用户纠正：不能用 created_at（那是 LLM 整理入库时刻，晚几小时甚至几天，
#    而且是 UTC）。准确的录入时间在关联录音的 MemoirRecording.recorded_at。
_REC_RECORDED_AT = (
    select(func.min(MemoirRecording.recorded_at))
    .where(
        MemoirEventRecording.event_id == MemoirEvent.id,
        MemoirEventRecording.recording_id == MemoirRecording.id,
    )
    .correlate(MemoirEvent)
    .scalar_subquery()
)
RECENT_ORDER = (
    func.coalesce(_REC_RECORDED_AT, MemoirEvent.created_at).desc(),
    MemoirEvent.id.desc(),
)

# 结构树里的事件顺序（2026-12-01 owner 定）：
#   「在结构设计里各个事件的时间排序是很重要的，如果没有特殊明确的时间先后，
#     就应该以录入的时间先后为准。」
# 第一排序键是**录入时间**（他讲话的先后，来自录音 recorded_at），
# 同一段录音里再用明确的事情时间（年/月/精度）排；没有明确时间的事件
# 不会被 TIMELINE_ORDER 那样一股脑甩到队尾，而是待在他讲它的位置。
STRUCTURE_ORDER = (
    func.coalesce(_REC_RECORDED_AT, MemoirEvent.created_at).asc(),
    func.coalesce(MemoirEvent.year_start, 9999).asc(),
    func.coalesce(MemoirEvent.month_start, 0).asc(),
    _PRECISION_RANK.asc(),
    MemoirEvent.created_at.asc(),
)


def _iso(dt) -> Optional[str]:
    return dt.isoformat() if dt else None


def _display(e: MemoirEvent) -> str:
    """统一时间展示文本：优先用结构字段拼，旧行（新字段为 NULL）回退 time_label。"""
    try:
        from .ingest import _build_time_display
        source = getattr(e, "time_source", None)
        if source:
            return _build_time_display(getattr(e, "time_raw", None), e.year_start, e.year_end,
                                       e.time_precision or "year", source,
                                       getattr(e, "time_confidence", None))
    except Exception:
        pass
    return e.time_label or ""


def event_brief(e: MemoirEvent, people: Optional[List[Dict]] = None,
                place_name: Optional[str] = None) -> Dict[str, Any]:
    """事件的行摘要（时间线列表用）"""
    return {
        "id": e.id,
        "time_label": e.time_label,
        # 方案 B/C：time_display 是新读取方唯一该用的展示字段（由结构字段拼，不读后缀）
        "time_raw": getattr(e, "time_raw", None),
        "time_source": getattr(e, "time_source", None),
        "time_confidence": getattr(e, "time_confidence", None),
        "time_display": _display(e),
        "kind": getattr(e, "kind", None) or "episode",
        "year_start": e.year_start,
        "year_end": e.year_end,
        "month_start": e.month_start,
        "time_precision": e.time_precision,
        "summary": e.summary,
        "emotion": e.emotion,
        "chapter": e.chapter,
        # 2026-11-26：topic 是横切主题（闭集 8 类），story 是同一条口述里的一段往事。
        # chapter 说「人生哪个阶段」，topic 说「这件事属于哪种生活」，两个维度不互相替代。
        "topic": e.topic,
        "story_id": e.story_id,
        "story_title": e.story_title,
        "status": e.status,
        "place": place_name,
        "people": people or [],
        # 🔴 2026-11-27：「录入时间」= 用户讲这段话的时刻，取关联录音的 recorded_at
        #（手机文件名 r_YYYYMMDD_HHMMSS 的同一时刻）。created_at 是整理入库时刻，
        # 不是录入时间——老客户端只认 created_at，仍返回，但手机应优先用 recorded_at。
        "recorded_at": None,  # 由 list_timeline 批量回填（详情见 sources[].recorded_at）
        "created_at": _iso(e.created_at),
        "updated_at": _iso(e.updated_at),
    }


async def _recording_time_map(session: AsyncSession, event_ids: List[str]) -> Dict[str, str]:
    """事件 → 录入时间（关联录音的 recorded_at，= 手机文件名里的时间）。

    一条事件可能关联多段录音，取最早那段作为「什么时候讲的」。
    关联全库实证 48/48 条都有，历史数据不需要迁移。
    """
    if not event_ids:
        return {}
    rows = (await session.execute(
        select(MemoirEventRecording.event_id, MemoirRecording.recorded_at)
        .join(MemoirRecording, MemoirRecording.id == MemoirEventRecording.recording_id)
        .where(MemoirEventRecording.event_id.in_(event_ids))
    )).all()
    out: Dict[str, str] = {}
    for eid, at in rows:
        if at and (eid not in out or at.isoformat() < out[eid]):
            out[eid] = at.isoformat()
    return out


async def _people_map(session: AsyncSession, event_ids: List[str]) -> Dict[str, List[Dict]]:
    if not event_ids:
        return {}
    rows = (
        await session.execute(
            select(
                MemoirEventPerson.event_id,
                MemoirPerson.id,
                MemoirPerson.name,
                MemoirPerson.relation,
                MemoirEventPerson.role,
                MemoirEventPerson.is_primary,
            )
            .join(MemoirPerson, MemoirPerson.id == MemoirEventPerson.person_id)
            .where(MemoirEventPerson.event_id.in_(event_ids))
        )
    ).all()

    out: Dict[str, List[Dict]] = {}
    for event_id, pid, name, relation, role, is_primary in rows:
        out.setdefault(event_id, []).append(
            {
                "id": pid,
                "name": name,
                "relation": relation,
                "role": role,
                "is_primary": bool(is_primary),
            }
        )
    return out


async def _place_map(session: AsyncSession, place_ids: List[str]) -> Dict[str, str]:
    ids = [p for p in set(place_ids) if p]
    if not ids:
        return {}
    rows = (await session.execute(
        select(MemoirPlace.id, MemoirPlace.name).where(MemoirPlace.id.in_(ids))
    )).all()
    return {pid: name for pid, name in rows}


async def list_timeline(
    session: AsyncSession,
    pair_id: int,
    *,
    status: Optional[str] = None,
    include_pending: bool = False,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    chapter: Optional[str] = None,
    topic: Optional[str] = None,
    story_id: Optional[str] = None,
    person_id: Optional[str] = None,
    place_id: Optional[str] = None,
    kind: Optional[str] = None,
    timeline_only: bool = False,
    limit: int = 200,
    offset: int = 0,
    sort: str = "time",
) -> List[Dict[str, Any]]:
    """时间线列表。默认只出 confirmed（pending 是待核对候选，不污染正式时间线）。

    sort="time"（默认）：按故事里的年代顺序，做时间轴用。
    sort="recent"：按「录入时间」（关联录音 recorded_at）倒序，记录页/图谱页用。
    """
    q = select(MemoirEvent).where(MemoirEvent.pair_id == pair_id)

    if status:
        q = q.where(MemoirEvent.status == status)
    elif not include_pending:
        q = q.where(MemoirEvent.status == "confirmed")
    else:
        q = q.where(MemoirEvent.status.notin_(("archived", "merged", "invalid")))

    # 年份区间：按"事件跨度与查询区间有交集"判断；年份未知(Null)时被自动排除
    if year_from is not None:
        q = q.where(func.coalesce(MemoirEvent.year_end, MemoirEvent.year_start) >= year_from)
    if year_to is not None:
        q = q.where(func.coalesce(MemoirEvent.year_start, MemoirEvent.year_end) <= year_to)

    if chapter:
        q = q.where(MemoirEvent.chapter == chapter)
    if topic:
        q = q.where(MemoirEvent.topic == topic)
    if story_id:
        q = q.where(MemoirEvent.story_id == story_id)
    if place_id:
        q = q.where(MemoirEvent.place_id == place_id)
    if kind:
        q = q.where(MemoirEvent.kind == kind)
    if timeline_only:
        # 方案 C：habit/setting 不是时间线上的点，默认查询不排除（兼容旧调用），
        # 显式 timeline_only=True 才只取 episode。
        q = q.where(MemoirEvent.kind.in_(("episode", None)))
    if person_id:
        q = q.where(
            MemoirEvent.id.in_(
                select(MemoirEventPerson.event_id).where(MemoirEventPerson.person_id == person_id)
            )
        )

    q = q.order_by(*(RECENT_ORDER if sort == "recent" else TIMELINE_ORDER)).limit(limit).offset(offset)
    events = (await session.execute(q)).scalars().all()
    if not events:
        return []

    ids = [e.id for e in events]
    people = await _people_map(session, ids)
    places = await _place_map(session, [e.place_id for e in events])
    rec_times = await _recording_time_map(session, ids)
    items = [event_brief(e, people.get(e.id, []), places.get(e.place_id)) for e in events]
    for it in items:
        it["recorded_at"] = rec_times.get(it["id"])
    return items


async def get_event(session: AsyncSession, event_id: str) -> Optional[Dict[str, Any]]:
    """事件详情：带人物、地点、来源录音、多视角。"""
    e = (await session.execute(
        select(MemoirEvent).where(MemoirEvent.id == event_id)
    )).scalar_one_or_none()
    if not e:
        return None

    detail = event_brief(e)
    detail.update(
        {
            "pair_id": e.pair_id,
            "content": e.content,
            "original_quote": e.original_quote,
            "quote_offset": e.quote_offset,
            "place_id": e.place_id,
            "created_at": _iso(e.created_at),
            "updated_at": _iso(e.updated_at),
        }
    )

    # 人物
    rows = (
        await session.execute(
            select(MemoirPerson.id, MemoirPerson.name, MemoirPerson.relation,
                   MemoirPerson.background, MemoirEventPerson.role, MemoirEventPerson.is_primary)
            .join(MemoirPerson, MemoirPerson.id == MemoirEventPerson.person_id)
            .where(MemoirEventPerson.event_id == event_id)
        )
    ).all()
    detail["people_detail"] = [
        {"id": r[0], "name": r[1], "relation": r[2], "background": r[3],
         "role": r[4], "is_primary": bool(r[5])}
        for r in rows
    ]

    # 来源录音（可回溯）
    rec_rows = (
        await session.execute(
            select(MemoirRecording.id, MemoirRecording.transcript_path,
                   MemoirRecording.audio_path, MemoirRecording.recorded_at)
            .join(MemoirEventRecording, MemoirEventRecording.recording_id == MemoirRecording.id)
            .where(MemoirEventRecording.event_id == event_id)
        )
    ).all()
    detail["sources"] = [
        {"recording_id": r[0], "transcript_path": r[1], "audio_path": r[2],
         "recorded_at": _iso(r[3])}
        for r in rec_rows
    ]

    # 多视角
    persp = (await session.execute(
        select(MemoirPerspective).where(MemoirPerspective.event_id == event_id)
    )).scalars().all()
    detail["perspectives"] = [
        {"id": p.id, "contributor": p.contributor, "content": p.content,
         "conflict_with_event": bool(p.conflict_with_event), "created_at": _iso(p.created_at)}
        for p in persp
    ]

    # 同一条故事线里的其他几条（2026-11-26）
    # 为什么要给这个：一次口述里连着讲的同一段往事会被拆成 3~5 条事件，
    # 点开其中一条时如果不把其余几条列出来，用户看到的就是「串不完整」的半截话。
    detail["story_siblings"] = []
    if e.story_id:
        sib_rows = (await session.execute(
            select(MemoirEvent)
            .where(
                MemoirEvent.pair_id == e.pair_id,
                MemoirEvent.story_id == e.story_id,
                MemoirEvent.id != e.id,
                MemoirEvent.status.notin_(("archived", "merged", "invalid")),
            )
            .order_by(*TIMELINE_ORDER)
        )).scalars().all()
        detail["story_siblings"] = [
            {"id": s.id, "time_label": s.time_label, "year_start": s.year_start,
             "summary": s.summary, "topic": s.topic}
            for s in sib_rows
        ]
    return detail


async def _resolve_people(
    session: AsyncSession, pair_id: int, names: List[str]
) -> List[MemoirPerson]:
    """把用户填的人名/叫法解析成人物行：别名命中 → 唯一亲属归一 → 没有就新建。

    群体提及（爸妈）按 person_names 展开成多个唯一亲属，不合并成一个人。
    与 ingest.py 保持同一套口径，避免两条写入路径产出不同的人。
    """
    import uuid as _uuid

    from . import person_names

    rows = (await session.execute(
        select(MemoirPerson).where(MemoirPerson.pair_id == pair_id)
    )).scalars().all()
    people = list(rows)
    out: List[MemoirPerson] = []

    for raw in names:
        raw = (raw or "").strip()
        if not raw:
            continue
        expanded = person_names.expand_group(raw) or [raw]
        for name in expanded:
            canon = person_names.canonical_kin(name) or name
            hit = next(
                (p for p in people
                 if p.name == canon or name == p.name or name in (p.aliases or [])),
                None,
            )
            if hit is None:
                hit = MemoirPerson(
                    id=_uuid.uuid4().hex, pair_id=pair_id, name=canon,
                    aliases=[] if name == canon else [name], status="confirmed",
                )
                session.add(hit)
                people.append(hit)
                await session.flush()
            elif name != hit.name and name not in (hit.aliases or []):
                hit.aliases = list(hit.aliases or []) + [name]
            if all(x.id != hit.id for x in out):
                out.append(hit)
    return out


async def _resolve_place(session: AsyncSession, pair_id: int, name: str) -> Optional[str]:
    """按地名找/建地点，返回 place_id。空串表示「清掉地点」。"""
    import uuid as _uuid

    name = (name or "").strip()
    if not name:
        return None
    row = (await session.execute(
        select(MemoirPlace).where(MemoirPlace.pair_id == pair_id, MemoirPlace.name == name)
    )).scalars().first()
    if row:
        return row.id
    pid = _uuid.uuid4().hex
    session.add(MemoirPlace(id=pid, pair_id=pair_id, name=name))
    await session.flush()
    return pid


async def update_event(session: AsyncSession, event_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """人工修正。只允许 EDITABLE_FIELDS 里的字段；people / place_name 走专门解析。"""
    from sqlalchemy import delete

    e = (await session.execute(
        select(MemoirEvent).where(MemoirEvent.id == event_id)
    )).scalar_one_or_none()
    if not e:
        return None

    fields = dict(fields or {})
    # 传人名数组 → 重建事件-人物关联；传空数组 = 清空人物
    people_names = fields.pop("people", None)
    # 传地名 → 按名找/建地点；传空串 = 清掉地点
    place_name = fields.pop("place_name", None)

    for k, v in fields.items():
        if k in EDITABLE_FIELDS:
            if k == "kind" and v is not None:
                v = str(v).strip().lower()
                if v not in ("episode", "habit", "setting"):
                    continue  # 非法 kind 直接忽略，不污染已有值
            setattr(e, k, v)

    if people_names is not None:
        await session.execute(
            delete(MemoirEventPerson).where(MemoirEventPerson.event_id == event_id))
        people = await _resolve_people(session, e.pair_id, people_names)
        for i, p in enumerate(people):
            session.add(MemoirEventPerson(
                event_id=event_id, person_id=p.id, role=None,
                is_primary=1 if i == 0 else 0,  # 第一个当核心人物
            ))

    if place_name is not None:
        # 空串 → 返回 None → 清掉地点；非空 → 找/建后落 id
        e.place_id = await _resolve_place(session, e.pair_id, place_name)

    if e.time_precision not in TIME_PRECISIONS:
        e.time_precision = "fuzzy"
    await session.commit()
    return await get_event(session, event_id)


async def set_event_status(session: AsyncSession, event_id: str, status: str) -> Optional[Dict[str, Any]]:
    if status not in EVENT_STATUSES:
        raise ValueError(f"status 必须是 {EVENT_STATUSES} 之一，收到 {status!r}")
    e = (await session.execute(
        select(MemoirEvent).where(MemoirEvent.id == event_id)
    )).scalar_one_or_none()
    if not e:
        return None
    e.status = status
    await session.commit()
    return await get_event(session, event_id)


async def list_people(
    session: AsyncSession,
    pair_id: int,
    *,
    status: Optional[str] = None,
    limit: int = 500,
) -> List[Dict[str, Any]]:
    """人物列表 + 各自出现的事件数（只统计非 archived 的事件）。"""
    q = (
        select(MemoirPerson, func.count(MemoirEventPerson.event_id))
        .outerjoin(MemoirEventPerson, MemoirEventPerson.person_id == MemoirPerson.id)
        .where(MemoirPerson.pair_id == pair_id)
        .group_by(MemoirPerson.id)
        .order_by(func.count(MemoirEventPerson.event_id).desc())
        .limit(limit)
    )
    if status:
        q = q.where(MemoirPerson.status == status)

    rows = (await session.execute(q)).all()
    return [
        {
            "id": p.id,
            "name": p.name,
            "aliases": p.aliases or [],
            "relation": p.relation,
            "background": p.background,
            "first_seen_year": p.first_seen_year,
            "status": p.status,
            "event_count": int(cnt or 0),
        }
        for p, cnt in rows
    ]


async def person_events(session: AsyncSession, person_id: str,
                        *, include_pending: bool = False) -> List[Dict[str, Any]]:
    q = (
        select(MemoirEvent)
        .join(MemoirEventPerson, MemoirEventPerson.event_id == MemoirEvent.id)
        .where(MemoirEventPerson.person_id == person_id)
    )
    if not include_pending:
        q = q.where(MemoirEvent.status == "confirmed")
    q = q.order_by(*TIMELINE_ORDER)

    events = (await session.execute(q)).scalars().all()
    if not events:
        return []
    people = await _people_map(session, [e.id for e in events])
    places = await _place_map(session, [e.place_id for e in events])
    return [event_brief(e, people.get(e.id, []), places.get(e.place_id)) for e in events]


async def chapters_overview(session: AsyncSession, pair_id: int) -> List[Dict[str, Any]]:
    """自传章节骨架：按 chapter 分组；未划章的事件按十年段自动聚。

    返回的是一份**建议稿**，章节名与归属允许人工改（PATCH event.chapter）。
    """
    rows = (
        await session.execute(
            select(
                MemoirEvent.chapter,
                MemoirEvent.year_start,
                func.count(MemoirEvent.id),
                func.min(func.coalesce(MemoirEvent.year_start, MemoirEvent.year_end)),
                func.max(func.coalesce(MemoirEvent.year_end, MemoirEvent.year_start)),
            )
            .where(MemoirEvent.pair_id == pair_id, MemoirEvent.status == "confirmed")
            .group_by(MemoirEvent.chapter, MemoirEvent.year_start)
        )
    ).all()

    buckets: Dict[str, Dict[str, Any]] = {}
    for chapter, year_start, cnt, ymin, ymax in rows:
        if chapter:
            key, title = f"chapter:{chapter}", chapter
        elif year_start is not None:
            decade = (int(year_start) // 10) * 10
            key, title = f"decade:{decade}", f"{decade}年代"
        else:
            key, title = "unknown", "年份待补"

        b = buckets.setdefault(
            key,
            {"key": key, "title": title, "event_count": 0,
             "year_from": None, "year_to": None, "suggested_words": 0},
        )
        b["event_count"] += int(cnt)
        for v, f in ((ymin, "min"), (ymax, "max")):
            if v is None:
                continue
            cur = b["year_from"] if f == "min" else b["year_to"]
            b["year_from"] = v if cur is None else min(cur, v)
            b["year_to"] = v if cur is None else max(cur, v)

    out = sorted(buckets.values(), key=lambda x: (x["year_from"] is None, x["year_from"] or 9999))
    for b in out:
        # 每事件约 350 字，下限 600 / 上限 4000
        b["suggested_words"] = max(600, min(4000, b["event_count"] * 350))
    return out
