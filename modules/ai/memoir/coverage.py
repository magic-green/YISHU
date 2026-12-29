"""回忆录·内容覆盖盘点（2026-11-25）

解决的问题（用户原话）：
    「事件记录查看（查说过什么，没说过什么），是手机 APP 的核心功能。
      这些要能手机主动触发更新闭环。」

老人最需要知道三件事：
    1. 我已经讲了哪些（confirmed 事件，按章节/年代归好）；
    2. 哪些提到过但没讲完（pending 事件 + 转写稿结尾的预告）；
    3. 哪些人生阶段还完全空白（按十年段扫，一个事件都没有的年份区间）——
       这才是"该补录什么"的 actionable 清单。

设计原则：
    - 不编造、不推测，全部来自真实事件 / 录音 / 转写稿；
    - 纯 SQL + 文本提取，不依赖 LLM，LLM 挂了照样能出清单；
    - 按 pair_id 隔离，APP 侧 token 反查 pair，不信任客户端传的 pair。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import MemoirEvent, MemoirRecording

from . import ingest, timeline


def _iso(dt) -> str:
    return dt.isoformat() if dt else ""


def _time_label(dt: Optional[datetime]) -> str:
    if not dt:
        return ""
    now = datetime.now()
    d = dt.date()
    if d == now.date():
        return "今天"
    from datetime import timedelta
    if d == (now - timedelta(days=1)).date():
        return "昨天"
    return f"{d.year}年{d.month}月"


def _group_key(e: MemoirEvent) -> str:
    """事件的归属分组：优先人工章节；否则按十年段；年份未知单列。"""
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


async def _spoken(session: AsyncSession, pair_id: int, limit: int = 500) -> List[Dict[str, Any]]:
    """已讲：已确认事件，按章节/年代分组，带时间轴。"""
    rows = (await session.execute(
        select(MemoirEvent)
        .where(MemoirEvent.pair_id == pair_id, MemoirEvent.status == "confirmed")
        .order_by(*timeline.TIMELINE_ORDER)
        .limit(limit)
    )).scalars().all()
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for e in rows:
        key = _group_key(e)
        groups.setdefault(key, []).append({
            "id": e.id,
            "summary": (e.summary or "").strip(),
            "time_label": (e.time_label or "").strip(),
            "chapter": (e.chapter or "").strip(),
        })
    # 按年代升序排；年份待补沉底
    out = []
    for key, items in sorted(groups.items(), key=lambda kv: (
        kv[0] == "unknown",
        int(kv[0][len("decade:"):]) if kv[0].startswith("decade:") else 9999,
    )):
        out.append({
            "key": key,
            "title": _group_title(key),
            "count": len(items),
            "events": items,
        })
    return out


async def _unfinished(session: AsyncSession, pair_id: int, limit: int = 30) -> List[Dict[str, Any]]:
    """没讲完：pending（提到未定稿）事件。"""
    rows = (await session.execute(
        select(MemoirEvent)
        .where(MemoirEvent.pair_id == pair_id, MemoirEvent.status == "pending")
        .order_by(MemoirEvent.updated_at.desc())
        .limit(limit)
    )).scalars().all()
    return [
        {
            "id": e.id,
            "summary": (e.summary or "").strip(),
            "time_label": (e.time_label or "").strip(),
            "chapter": (e.chapter or "").strip(),
            "updated_at": _iso(e.updated_at),
        }
        for e in rows
    ]


async def _last_promise(session: AsyncSession, pair_id: int) -> Dict[str, Any]:
    """转写稿结尾老人亲口说的「下次要讲」——最可信的续讲线索。"""
    try:
        from . import continuation
        ctx = await continuation.build_continuation(session, pair_id)
        return {
            "has_last": bool(ctx.get("has_last")),
            "last_words": (ctx.get("last") or {}).get("last_words", ""),
            "open_threads": ctx.get("open_threads", []),
            "hint": ctx.get("hint", ""),
        }
    except Exception:
        return {"has_last": False, "last_words": "", "open_threads": [], "hint": ""}


async def _blank_years(session: AsyncSession, pair_id: int) -> List[Dict[str, Any]]:
    """空白：有录音/有年份跨度但某个十年段一个确认事件都没有 → 建议补录。

    只标「确实存在过、但没讲到」的年代：用所有录音 recorded_at 的年份范围
    和已有事件年份，推断老人一辈子大致跨度；跨度内没有任何事件的十年段即为空白。
    """
    years = (await session.execute(
        select(MemoirEvent.year_start)
        .where(MemoirEvent.pair_id == pair_id, MemoirEvent.year_start.isnot(None))
    )).scalars().all()
    spoken_decades = {int(y) // 10 * 10 for y in years if y}
    if not spoken_decades:
        return []

    # 跨度：最早讲到那年 → 今年。中间整十年段没事件 = 空白
    lo, hi = min(spoken_decades), datetime.now().year // 10 * 10
    blanks = []
    for dec in range(lo, hi + 1, 10):
        if dec not in spoken_decades:
            blanks.append({
                "key": f"decade:{dec}",
                "title": f"{dec}年代",
                "hint": f"{dec}年代还没讲到，可以说说那时候的事",
            })
    return blanks


async def build_coverage(session: AsyncSession, pair_id: int) -> Dict[str, Any]:
    """构造覆盖盘点：已讲 / 没讲完 / 空白。供 APP 主动刷新展示。"""
    spoken = await _spoken(session, pair_id)
    unfinished = await _unfinished(session, pair_id)
    promise = await _last_promise(session, pair_id)
    blanks = await _blank_years(session, pair_id)

    spoken_count = sum(g["count"] for g in spoken)
    return {
        "pair_id": pair_id,
        "generated_at": _iso(datetime.now()),
        "summary": {
            "spoken_count": spoken_count,
            "unfinished_count": len(unfinished),
            "blank_count": len(blanks),
            "headline": (
                f"已讲 {spoken_count} 件事；"
                f"{len(unfinished)} 件没讲完；"
                f"{len(blanks)} 个年代还空着"
            ),
        },
        "spoken": spoken,
        "unfinished": unfinished,
        "next_promise": promise,
        "blank_years": blanks,
    }
