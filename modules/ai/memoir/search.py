"""回忆录检索 · 关键词反查

一期实现：SQL LIKE（summary / content / original_quote / 人物名）。
不用 FTS5，理由见 specs/memoir-database.md 坑 5：
    默认 unicode61 分词器对中文等于不分词（整段一个 token），
    trigram 要 ≥3 字才命中、短词搜不到，还要额外维护同步。
数据量千级时 LIKE 足够，等实测变慢再上检索库（届时并入 retrieval_store）。

升级路径（P4 之后）：把 memoir_events 也灌进 capabilities/memory/retrieval_store，
和 memories 共用 BGE 向量，用语义检索替代 LIKE。
"""
from typing import Any, Dict, List, Optional

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import MemoirEvent, MemoirEventPerson, MemoirPerson
from .timeline import TIMELINE_ORDER, _people_map, _place_map, event_brief


async def search_events(
    session: AsyncSession,
    pair_id: int,
    q: str,
    *,
    include_pending: bool = True,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    if not q or not q.strip():
        return []
    kw = f"%{q.strip()}%"

    stmt = (
        select(MemoirEvent)
        .where(
            MemoirEvent.pair_id == pair_id,
            MemoirEvent.status.notin_(("archived", "merged", "invalid")),
            or_(
                MemoirEvent.summary.like(kw),
                MemoirEvent.content.like(kw),
                MemoirEvent.original_quote.like(kw),
                MemoirEvent.time_label.like(kw),
                MemoirEvent.id.in_(
                    select(MemoirEventPerson.event_id)
                    .join(MemoirPerson, MemoirPerson.id == MemoirEventPerson.person_id)
                    .where(MemoirPerson.pair_id == pair_id, MemoirPerson.name.like(kw))
                ),
            ),
        )
    )
    if not include_pending:
        stmt = stmt.where(MemoirEvent.status == "confirmed")
    stmt = stmt.order_by(*TIMELINE_ORDER).limit(limit)

    events = (await session.execute(stmt)).scalars().all()
    if not events:
        return []
    people = await _people_map(session, [e.id for e in events])
    places = await _place_map(session, [e.place_id for e in events])
    return [event_brief(e, people.get(e.id, []), places.get(e.place_id)) for e in events]
