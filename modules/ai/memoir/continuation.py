"""接续上次 · 口述连续性上下文

解决的问题：老人下次打开 APP 时，需要知道「上次讲到哪儿、有哪些话没说完」，
才能接得下去。这是口述回忆录的刚需——素材本身是连续的，一次录音往往
接着上一次讲（实测转写稿里老人自己会说「上回讲到我的幼儿园时光」「我明天
挨个把他们讲一遍」）。

设计原则（2026-11-24）：
  1. 不编造。所有内容都来自真实转写稿末尾 / 真实 pending 事件，LLM 不可用时
     照样能返回（纯文本提取兜底）。
  2. 取「最近一条有转写稿的录音」，不是最近一条录音——最新那条可能还在 ASR
     队列里，transcript_path 还是空的。
  3. 未结束话题有两个来源：
     a) 转写稿结尾的「下次要讲」句式（老人亲口预告，最可信）；
     b) 最近尚未确认（pending）的事件——提到了但还没定稿，适合接着讲。
  4. 全部按 pair_id 隔离，APP 侧凭 token 反查 pair_id，不信任客户端传的 pair。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import MemoirEvent, MemoirRecording

from . import ingest

# 结尾里「预告下次要讲」的信号句。命中就把整句摘出来当话题。
# 中文口语写法很多，用宽松匹配，宁可多摘一句也不要漏。
_NEXT_HINT = re.compile(
    r"[^。！？!?\n]{0,60}"
    r"(?:下次|下回|明天|改天|回头|接着(?:讲|说)|继续(?:讲|说)|"
    r"后面|待会|之后|再(?:讲|说)|挨个讲|慢慢讲|还没讲完|没说完|"
    r"回头再说|以后再讲|下集|接着聊)"
    r"[^。！？!?\n]{0,60}[。！？!?]?"
)

# 结尾的语气未完信号（没有明确"下次"词，但话明显悬着）
_DANGLING = re.compile(
    r"[^。！？!?\n]{0,50}"
    r"(?:就是|其实|然后|可是|但是|所以|因为|那个|这个|反正|说起来|"
    r"想起来|对了|还有|另外|最主要|关键是)"
    r"[^。！？!?\n]{0,50}$"
)


def _sentences(text: str) -> List[str]:
    """按中文句末标点切句，保留标点。"""
    parts = re.split(r"(?<=[。！？!?；;])", text)
    return [p.strip() for p in parts if p and p.strip()]


# 转写稿里偶尔混入车机/系统播报（录音时车载语音误触发），这类句子不是老人
# 说的话，展示在接续卡上会让人困惑。按句过滤掉。
_NOISE = re.compile(
    r"(控制方向|控方向|请控制|已退至|acc|车道偏离|前方雷达|请系好|导航|蓝牙已连接|请注意这些)"
)


def _pick_last_words(text: str, n: int = 220) -> str:
    """取末尾 n 字，从句子边界开始，避免切半句；顺手滤掉系统播报噪音。"""
    if len(text) <= n:
        candidate = text
    else:
        tail = text[-n:]
        candidate = tail
        # 丢掉开头被切断的半句
        for sep in ("。", "！", "？", "!", "?", "；", ";"):
            idx = tail.find(sep)
            if idx >= 0:
                candidate = tail[idx + 1:].strip()
                break
    sents = [s for s in _sentences(candidate) if not _NOISE.search(s)]
    return "".join(sents).strip() or candidate.strip()


def _extract_open_threads(tail: str, limit: int = 3) -> List[str]:
    """从结尾提取「还没讲完」的话题。返回老人原话句子，不做改写。"""
    sents = _sentences(tail)
    hits: List[str] = []
    for s in sents:
        if _NEXT_HINT.search(s):
            hits.append(s.strip())
    # 没有明确预告时，用悬而未结的最后一句兜底（只取一句，避免噪音）
    if not hits and sents:
        last = sents[-1].strip()
        if _DANGLING.search(last) or len(last) <= 40:
            hits.append(last)
    # 去重保序
    out: List[str] = []
    seen = set()
    for h in hits:
        key = h[:30]
        if key not in seen:
            seen.add(key)
            out.append(h)
    return out[:limit]


async def _pending_events(session: AsyncSession, pair_id: int, limit: int = 3) -> List[Dict[str, Any]]:
    """最近尚未确认的事件——提到了但还没定稿，适合下次接着讲。"""
    stmt = (
        select(MemoirEvent)
        .where(MemoirEvent.pair_id == pair_id, MemoirEvent.status == "pending")
        .order_by(MemoirEvent.updated_at.desc())
        .limit(limit)
    )
    rows = (await session.execute(stmt)).scalars().all()
    return [
        {
            "id": e.id,
            "summary": (e.summary or "").strip(),
            "time_label": (e.time_label or "").strip(),
            "chapter": (e.chapter or "").strip(),
        }
        for e in rows
    ]


async def _recent_events(
    session: AsyncSession, pair_id: int, limit: int = 5
) -> List[Dict[str, Any]]:
    """最近记录进来的几件事。

    🔴 2026-11-30 owner 要求：「首页的上次讲到这儿了这部分，适合多列几个最近记录的事件，
    而不是原文。」——贴一段转写原文，老人看不出「我说过哪些事」，还是一堆流水字。
    列事件才一眼知道他讲到哪儿、还差什么。作废的（archived/rejected）不算。
    """
    stmt = (
        select(MemoirEvent)
        .where(
            MemoirEvent.pair_id == pair_id,
            MemoirEvent.status.notin_(("archived", "rejected", "merged", "invalid")),
        )
        .order_by(MemoirEvent.created_at.desc())
        .limit(limit)
    )
    rows = (await session.execute(stmt)).scalars().all()
    return [
        {
            "id": e.id,
            "summary": (e.summary or "").strip(),
            "time_label": (e.time_label or "").strip(),
            "chapter": (e.chapter or "").strip(),
            "pending": (e.status or "") == "pending",
        }
        for e in rows
    ]


async def build_continuation(
    session: AsyncSession, pair_id: int
) -> Dict[str, Any]:
    """构造「接续上次」上下文。空数据返回 has_last=false，调用方不显示卡片。"""
    # 找最近一条「有转写稿」的录音：按录音时间倒序，逐条检查文件存在
    stmt = (
        select(MemoirRecording)
        .where(
            MemoirRecording.pair_id == pair_id,
            MemoirRecording.transcript_path.isnot(None),
        )
        .order_by(MemoirRecording.recorded_at.desc())
        .limit(12)
    )
    recs = (await session.execute(stmt)).scalars().all()

    last: Optional[MemoirRecording] = None
    body: str = ""
    for r in recs:
        if not r.transcript_path:
            continue
        try:
            _, text = ingest.read_transcript(r.transcript_path)
        except Exception:
            continue
        if text and len(text.strip()) >= 20:
            last, body = r, text.strip()
            break

    if last is None:
        # 没有转写稿也要把事件给出去：转写稿是文件、会被滚动清理，
        # 事件是成品（在库里），不能因为找不到文件就把整张卡藏掉。
        return {
            "has_last": False,
            "last": None,
            "open_threads": [],
            "pending_events": [],
            "recent_events": await _recent_events(session, pair_id),
            "hint": "",
        }

    tail = _pick_last_words(body, 220)
    threads = _extract_open_threads(tail)
    pend = await _pending_events(session, pair_id)
    recent = await _recent_events(session, pair_id)

    # 给用户看的一句话引导：优先用老人自己的预告原话，否则用中性提示
    hint = ""
    if threads:
        hint = "上次您说——接着讲了吗？"
    elif pend:
        hint = "还有几件上次提到、没来得及说完的事"

    return {
        "has_last": True,
        "last": {
            "id": last.id,
            "recorded_at": last.recorded_at.isoformat() if last.recorded_at else "",
            "time_label": _time_label(last.recorded_at),
            "duration": last.duration or 0,
            "chars": last.transcript_chars or len(body),
            "last_words": tail,
        },
        "open_threads": threads,
        "pending_events": pend,
        "recent_events": recent,
        "hint": hint,
    }


def _time_label(dt: Optional[datetime]) -> str:
    """把录音时间说成人话：今天 / 昨天 / 11月20日。APP 直接显示。

    🔴 2026-12-07 修：库里混着两种口径 —— 鸿蒙送 `new Date().toISOString()`（UTC），
       安卓送 `yyyy-MM-ddTHH:mm:ss`（本地时间），落库后都是 naive datetime。
       拿 UTC 值直接和 `datetime.now()` 比，会把当天早上录的显示成「昨天」
       （owner 实测 12-07 07:13 录的显示「昨天」，正是这个差 8 小时）。
       判别办法：值接近 utcnow → 是 UTC，转本地；差得很远 → 本来就是本地时间。
    """
    if not dt:
        return ""
    utcnow = datetime.utcnow()
    if abs((dt - utcnow).total_seconds()) <= 36 * 3600:
        dt = dt.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
    now = datetime.now()
    d = dt.date()
    if d == now.date():
        return "今天"
    if d == (now - timedelta(days=1)).date():
        return "昨天"
    return f"{d.month}月{d.day}日"
