"""采访引导 · 传记记者式对话（2026-12-17）

把录音采集做成一次有记忆的采访：
  - 按账号(pair)持久化当前话题 / 备选话题 / 已讲完话题 / 对话记录；
  - 每次打开先复述「上次讲到哪」，只有用户明确确认「讲完了」才推进下一个话题；
  - 话题建议结合最近录音转写 + 历史事实 + 书稿缺口；LLM 不可用时用人生阶段题库兜底；
  - 记者语音：小米 MiMo TTS（合成结果按文本哈希缓存 + 句子时间戳用于同步高亮）；
  - 实时字幕：小米 MiMo ASR（分段音频快转，后台正式转写仍走本机 ASR，互不干扰）。

状态只写书稿目录下的 interview.json（不新增数据库表）；多账号按 pair 隔离。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.models.db_models import MemoirAccount, MemoirApp, MemoirEvent, MemoirRecording

from . import bookbuild

MIMO_BASE = "https://api.xiaomimimo.com/v1"
MIMO_ASR_MODEL = "mimo-v2.5-asr"
MIMO_TTS_MODEL = "mimo-v2.5-tts"
MIMO_TTS_VOICE = "白桦"
TTS_STYLE_PROMPT = "语气亲切稳重、语速稍慢，像一位温和的传记记者在对长辈说话。"

CACHE_DIR = bookbuild.REPO / "data" / "agent_workspace" / "_interview_cache"
MAX_TTS_CHARS = 600
MAX_HISTORY = 60

CONFIRM_TEXT = "这个话题您讲完了吗？讲完了我就问下一个；还想补充就接着来。"

# 人生阶段通用题库：没有历史/LLM 不可用时的兜底。question 都是开放式、一次只问一件。
TOPIC_BANK: List[Dict[str, str]] = [
    {
        "title": "小时候的家",
        "question": "您小时候住的地方和生活是什么样的？在那里过日子，有什么印象深的事吗？",
        "hint": "可以从住的环境、家里人和当时的日常日子讲起。",
        "reason": "从最早的生活说起",
    },
    {
        "title": "爸爸妈妈和家人",
        "question": "您小时候，爸爸妈妈和家里的人是什么样的？家里过日子有什么让您记得的事吗？",
        "hint": "讲讲家里人的性格、相处，还有一起生活的那些年。",
        "reason": "聊聊家里的人",
    },
    {
        "title": "上学那些年",
        "question": "您上学的时候，学校生活是什么样的？有没有哪件事让您一直记得？",
        "hint": "可以整体讲讲学校生活、同学和那时候的日子。",
        "reason": "回顾求学阶段",
    },
    {
        "title": "小时候的玩伴",
        "question": "关于小时候一起玩的小伙伴，您还记得哪些人和事？",
        "hint": "说说那些伙伴，还有你们一起度过的日子。",
        "reason": "聊聊童年伙伴",
    },
    {
        "title": "年轻工作时",
        "question": "您刚开始工作的时候做什么？那时候的日子是怎么过的？",
        "hint": "可以从工作内容、同事师傅和当时的生活讲起。",
        "reason": "进入工作阶段",
    },
    {
        "title": "成家那些年",
        "question": "您成家前后那段日子是怎么过的？有什么印象深刻的事吗？",
        "hint": "讲讲那时候的生活、家里的人和日常日子。",
        "reason": "回顾成家阶段",
    },
    {
        "title": "有孩子以后",
        "question": "有了孩子以后，家里的日子是什么样的？有什么让您难忘的事吗？",
        "hint": "说说当父母后的生活，还有家里发生的变化。",
        "reason": "回顾做父母的岁月",
    },
    {
        "title": "印象最深的一段日子",
        "question": "这么多年里，有没有哪一段日子让您觉得特别不一样？那时候发生了什么？",
        "hint": "先说说大概是什么时候，再讲讲那段时间的生活和变化。",
        "reason": "整体回顾一段时期",
    },
    {
        "title": "一次重要的变化",
        "question": "关于您人生中一次重要的变化或转折，您想讲讲吗？",
        "hint": "可以整体说说前后发生了什么、生活有什么不同。",
        "reason": "回顾重要转折",
    },
    {
        "title": "现在的生活",
        "question": "您现在的生活平时是怎么过的？有什么常做的事或惦记的人吗？",
        "hint": "讲讲现在的日常、常做的事和身边的人。",
        "reason": "聊聊现在的日子",
    },
]

# 话题口径版本（2026-12-18）：话题必须是宏观范围/阶段/人物（如“关于小时候住的地方”），
# 不许细碎到单个物品、单个瞬间或某一天。旧状态 topic_style < 当前值会自动迁移重建。
TOPIC_STYLE = 3

_LLM_PROMPT = """你是一位温和、有经验的人物传记记者，正在陪长辈口述回忆录。请根据下面的背景（尤其是【最近一次录音转写】），给出 3 个接下来适合聊的话题。

话题的粒度（非常重要）：
- 不要大而空的阶段概括（如“初中那几年”“上学那些年”“年轻工作时”）；
- 也不要钻到单个物品、单个瞬间、某一天、某顿饭、某张桌子这种细节（如“八仙桌的来历/颜色”）；
- 要抓住最近录音里讲到的【一段具体经历/故事线】：有起因、经过、结果或一个变化。比如“刚转学进八中的不适应和交朋友”“第一次摸底考试考了全班第三名”“和同桌去游戏厅然后被爸妈找回家”。一个话题 = 一段能展开讲的故事，标题 8~16 字，一眼能看出是哪段经历。
- question 用记者口吻：先用一句“上次您讲到……”复述这段经历的主线（可带一个关键事实或结果），再用开放式追问把话头递回去，比如“……然后发生了什么呢？”“后来怎么样了？”“这之后呢？”。不要一次追问多个细节，也不要列问题清单。
  示例：“上次您讲到刚进初中时有点孤单，后来很快和同学熟起来，第一次摸底考试还考了全班第三名，然后发生了什么呢？”
- hint 给 1~2 个宏观的展开方向（如“后来和同学、老师怎么相处”“这件事之后有什么变化”），不要列具体物件/细节清单；可为空。
- reason 10 字以内，说明为什么推荐（如“接着刚才的话往下聊”“这段还没讲完”“补一段后续”）。

要求：
1. 三个话题都优先从【最近一次录音转写】里找，覆盖其中不同的故事线；如果其中某段故事明显还没讲完，优先把它作为第 1 个话题。
2. 第一条尽量接续最近录音里最后讲到的或最核心的那段经历，直接说“上次您讲到……然后……”或“后来……”。
3. 不许编造转写里没有的人物、地点、年份、事件；复述用口语，不要书面腔，不要空话。
只输出 JSON：{"topics":[{"title":"...","question":"...","hint":"...","reason":"..."}]}"""

# ── 路径与基础读写 ──────────────────────────────────────────────────────

def _state_path(pair_id: int) -> Path:
    d = bookbuild.book_dir(pair_id)
    d.mkdir(parents=True, exist_ok=True)
    return d / "interview.json"


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _load_state(pair_id: int) -> Dict[str, Any]:
    p = _state_path(pair_id)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(pair_id: int, state: Dict[str, Any]) -> None:
    p = _state_path(pair_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def _new_topic(title: str, question: str, hint: str = "", reason: str = "") -> Dict[str, Any]:
    return {
        "id": uuid.uuid4().hex[:12],
        "title": (title or "").strip()[:40],
        "question": (question or "").strip()[:160],
        "hint": (hint or "").strip()[:120],
        "reason": (reason or "").strip()[:24],
        "status": "active",
    }


def _norm_title(t: str) -> str:
    return re.sub(r"[\s，。！？、,.!?…—\-“”‘’\"'：:；;（）()《》【】\[\]]", "", t or "")


def _title_grams(t: str) -> set:
    t = _norm_title(t)
    if len(t) < 2:
        return {t} if t else set()
    return {t[i:i + 2] for i in range(len(t) - 1)}


def _title_dup(a: str, b: str) -> bool:
    """两个话题标题是不是在说同一主题（粗粒度包含/雅可比，挡“爸妈和家里那些年”≈“爸爸妈妈和家人”）。"""
    ga, gb = _title_grams(a), _title_grams(b)
    if not ga or not gb:
        return False
    inter = len(ga & gb)
    if inter / min(len(ga), len(gb)) >= 0.55:
        return True
    return inter / len(ga | gb) >= 0.4


def _exclude_titles(state: Dict[str, Any]) -> List[str]:
    out = [x for x in (state.get("done_titles") or []) if x]
    cur = state.get("current")
    if isinstance(cur, dict) and cur.get("title"):
        out.append(cur["title"])
    for a in (state.get("alternatives") or []):
        if isinstance(a, dict) and a.get("title"):
            out.append(a["title"])
    return out


# ── 账号信息 / 上下文 ────────────────────────────────────────────────────

async def _display_name(session: AsyncSession, pair_id: int) -> str:
    acc = (await session.execute(
        select(MemoirAccount.display_name, MemoirAccount.username)
        .where(MemoirAccount.pair_id == pair_id)
    )).first()
    if acc:
        name = (acc[0] or acc[1] or "").strip()
        if name:
            return name
    app = (await session.execute(
        select(MemoirApp.user_name).where(MemoirApp.pair_id == pair_id)
    )).first()
    if app and (app[0] or "").strip():
        return app[0].strip()
    return "您"


async def _latest_recording(session: AsyncSession, pair_id: int) -> Optional[MemoirRecording]:
    return (await session.execute(
        select(MemoirRecording)
        .where(MemoirRecording.pair_id == pair_id)
        .order_by(MemoirRecording.created_at.desc())
        .limit(1)
    )).scalar_one_or_none()


async def _build_context(session: AsyncSession, pair_id: int, state: Dict[str, Any]) -> Dict[str, Any]:
    """汇总最近录音内容 + 事件 + 书稿章节，作为话题生成的依据（尽量精简）。"""
    from . import ingest

    last_transcript = ""
    recs = (await session.execute(
        select(MemoirRecording)
        .where(MemoirRecording.pair_id == pair_id, MemoirRecording.transcript_path.isnot(None))
        .order_by(MemoirRecording.recorded_at.desc())
        .limit(3)
    )).scalars().all()
    for r in recs:
        try:
            _, text = ingest.read_transcript(r.transcript_path)
            text = (text or "").strip()
        except Exception:
            text = ""
        if len(text) >= 10:
            last_transcript = text[-2000:]
            break

    evs = (await session.execute(
        select(MemoirEvent.summary)
        .where(MemoirEvent.pair_id == pair_id,
               MemoirEvent.status.in_(("confirmed", "pending")))
        .order_by(MemoirEvent.updated_at.desc())
        .limit(18)
    )).scalars().all()
    summaries = [s.strip()[:70] for s in evs if s and s.strip()]

    sections: List[str] = []
    try:
        for path in bookbuild.paths(pair_id).values():
            if isinstance(path, (str, Path)) and str(path).endswith("book.json") and Path(path).exists():
                cfg = json.loads(Path(path).read_text(encoding="utf-8"))
                for ch in cfg.get("chapters") or []:
                    for grp in (ch[1] or [])[:3]:
                        for sec in grp[1] or []:
                            if isinstance(sec, list) and sec:
                                sections.append(str(sec[0]))
                break
    except Exception:
        sections = []

    return {
        "display_name": state.get("display_name") or "您",
        "current_title": (state.get("current") or {}).get("title", ""),
        "done_titles": list(state.get("done_titles") or [])[-20:],
        "last_transcript": last_transcript,
        "recent_events": summaries,
        "book_sections": sections[:30],
    }


def _context_block(ctx: Dict[str, Any]) -> str:
    parts = [f"【口述人】{ctx.get('display_name') or '您'}"]
    if ctx.get("current_title"):
        parts.append(f"【当前话题】{ctx['current_title']}")
    if ctx.get("done_titles"):
        parts.append("【已讲完（不要再推荐）】" + "、".join(ctx["done_titles"][-12:]))
    if ctx.get("last_transcript"):
        parts.append("【最近一次录音转写（最重要：话题要抓这里讲到的具体经历/故事线）】\n"
                     + ctx["last_transcript"])
    if ctx.get("recent_events"):
        parts.append("【最近记下的事实】\n" + "\n".join("- " + s for s in ctx["recent_events"]))
    if ctx.get("book_sections"):
        parts.append("【书稿已有小节】" + "、".join(ctx["book_sections"]))
    return "\n\n".join(parts)


# ── 话题生成 ─────────────────────────────────────────────────────────────

def _parse_json(text: str) -> Dict[str, Any]:
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        return json.loads(t[start:end + 1])
    except Exception:
        return {}


def _fallback_topics(state: Dict[str, Any], count: int = 3) -> List[Dict[str, Any]]:
    banned = {_norm_title(t) for t in _exclude_titles(state)}
    out: List[Dict[str, Any]] = []
    for item in TOPIC_BANK:
        if _norm_title(item["title"]) in banned:
            continue
        out.append(_new_topic(item["title"], item["question"], item["hint"], item["reason"]))
        if len(out) >= count:
            break
    return out


async def _llm_topics(session: AsyncSession, pair_id: int, state: Dict[str, Any],
                      count: int = 3) -> List[Dict[str, Any]]:
    from . import lane

    if not lane.LLM_ENABLED:
        return []
    try:
        ctx = await _build_context(session, pair_id, state)
        # 没有任何真实素材（新账号：没有录音转写、也没有已确认/待确认事实）时绝不调 LLM：
        # 否则模型会凭空编出“上次您讲到从乡下进城读书……”这种假往事（2026-12-19 新账号实测）。
        # 新账号一律走下面的通用开场题库。
        if not ctx.get("last_transcript") and not ctx.get("recent_events"):
            return []
        user_msg = (_context_block(ctx)
                    + f"\n\n请给出 {count} 个接下来适合聊的话题。只输出 JSON。")
        reply = await asyncio.wait_for(
            lane.chat(
                "compose",
                [
                    {"role": "system", "content": _LLM_PROMPT},
                    {"role": "user", "content": user_msg},
                ],
                pair_id=pair_id, temperature=0.4, max_tokens=2400, session=session,
            ),
            timeout=20.0,
        )
        parsed = _parse_json(reply.get("text") or "")
        banned = list(_exclude_titles(state))
        out: List[Dict[str, Any]] = []
        for t in parsed.get("topics") or []:
            if not isinstance(t, dict):
                continue
            title = str(t.get("title") or "").strip()
            question = str(t.get("question") or "").strip()
            if not title or not question:
                continue
            if any(_title_dup(title, bt) for bt in banned):
                continue
            out.append(_new_topic(
                title, question,
                str(t.get("hint") or ""), str(t.get("reason") or ""),
            ))
            banned.append(title)
            if len(out) >= count:
                break
        return out
    except Exception as e:
        print(f"[Interviewer] LLM 话题生成失败，降级题库：{type(e).__name__}: {e}")
        return []


async def _fill_alternatives(session: AsyncSession, pair_id: int, state: Dict[str, Any],
                             *, use_llm: bool = True, force_replace: bool = False) -> None:
    alts = list(state.get("alternatives") or [])
    need = 2 - len(alts)
    if force_replace:
        alts = []
        need = 2
    if need <= 0:
        return
    fresh: List[Dict[str, Any]] = []
    if use_llm:
        fresh = await _llm_topics(session, pair_id, state, count=need)
    if len(fresh) < need:
        # 先用 LLM 结果（如有），不够用题库补齐；题库可能被排除表挡完，允许忽略排除兜底
        banned = list(_exclude_titles(state)) + [x["title"] for x in fresh]
        for item in TOPIC_BANK:
            if len(fresh) >= need:
                break
            if any(_title_dup(item["title"], bt) for bt in banned):
                continue
            fresh.append(_new_topic(item["title"], item["question"], item["hint"], item["reason"]))
            banned.append(item["title"])
    state["alternatives"] = (alts + fresh)[:4]
    state["topics_at"] = _now_iso()


# ── 开场白与状态 ─────────────────────────────────────────────────────────

def _opening_text(state: Dict[str, Any], *, first_time: Optional[bool] = None) -> str:
    name = state.get("display_name") or "您"
    cur = state.get("current") or {}
    seen = (not first_time) if first_time is not None else bool(state.get("visited"))
    # 还没有任何真实对话/录音/讲完记录的新账号，不管打开过几次都用「第一次」开场白，
    # 不许说“上次咱们聊到…”（2026-12-19 新账号反馈）。
    has_talk = (bool(state.get("seen_recording_id")) or bool(state.get("done_titles"))
                or any(isinstance(d, dict) and d.get("role") == "user"
                       for d in (state.get("dialogue") or [])))
    if not has_talk:
        seen = False
    if not seen:
        return (
            f"{name}您好，我是忆述，您的传记记者，以后就由我陪您把这一生的故事慢慢聊出来。"
            "用法很简单：点一下「采访引导」，我会先跟您提一个话题，听到「滴」一声后您就开始讲；"
            "讲完了按「结束录音」，再告诉我这个话题讲完没有，我就带您聊下一个。"
            "想到哪儿说到哪儿，不用打草稿；不想听声音可以点右上角小喇叭，只看文字；"
            "也可以随时点「直接录」自己说。您说的内容只有您和家人能看到，不着急，咱们慢慢来。"
        )
    title = (cur.get("title") or "").strip()
    if title:
        return (f"{name}您好，我是忆述，您的传记记者。上次咱们聊到「{title}」，"
                "今天接着往下说，想到哪儿就说到哪儿。")
    return (f"{name}您好，我是忆述，您的传记记者。")

def _session_view(state: Dict[str, Any]) -> Dict[str, Any]:
    cur = state.get("current") or {}
    opening = state.get("opening") or _opening_text(state)
    speak = (opening + "\n" + (cur.get("question") or "")).strip()
    return {
        "pair_id": state.get("pair_id"),
        "display_name": state.get("display_name") or "您",
        "first_time": not bool(state.get("visited")),
        "opening": opening,
        "speak_text": speak,
        "confirm_text": CONFIRM_TEXT,
        "current": cur,
        "alternatives": list(state.get("alternatives") or []),
        "done_titles": list(state.get("done_titles") or []),
        "history": list(state.get("dialogue") or [])[-MAX_HISTORY:],
        "updated_at": state.get("updated_at"),
    }


def _append_dialogue(state: Dict[str, Any], role: str, text: str) -> None:
    text = (text or "").strip()
    if not text:
        return
    hist = list(state.get("dialogue") or [])
    hist.append({"role": role, "text": text[:500], "at": _now_iso()})
    state["dialogue"] = hist[-MAX_HISTORY:]


async def get_session(session: AsyncSession, pair_id: int, *,
                      use_llm: bool = True) -> Dict[str, Any]:
    state = _load_state(pair_id)
    changed = False
    if not state or state.get("pair_id") != pair_id:
        state = {
            "version": 1,
            "pair_id": pair_id,
            "created_at": _now_iso(),
            "visited": False,
            "display_name": await _display_name(session, pair_id),
            "opening": "",
            "current": None,
            "alternatives": [],
            "done_titles": [],
            "dialogue": [],
            "seen_recording_id": "",
            "seen_event_count": 0,
            "topic_style": TOPIC_STYLE,
        }
        changed = True
    if not state.get("display_name"):
        state["display_name"] = await _display_name(session, pair_id)
        changed = True

    # 旧版话题太细碎（单个物品/瞬间）→ 升级口径时重建当前与备选话题，保留已讲完记录与对话
    try:
        old_style = int(state.get("topic_style") or 1)
    except Exception:
        old_style = 1
    if old_style < TOPIC_STYLE:
        state["topic_style"] = TOPIC_STYLE
        state["current"] = None
        state["alternatives"] = []
        state.pop("topics_at", None)
        changed = True

    was_visited = bool(state.get("visited"))
    cur = state.get("current")
    if not isinstance(cur, dict) or not cur.get("title") or cur.get("status") == "done":
        alts = list(state.get("alternatives") or [])
        if alts:
            nxt, alts = alts[0], alts[1:]
        else:
            nxt = None
            if use_llm:
                fresh = await _llm_topics(session, pair_id, state, count=3)
                if fresh:
                    nxt, alts = fresh[0], fresh[1:]
            if nxt is None:
                bank = _fallback_topics(state, count=1)
                nxt = bank[0] if bank else _new_topic(
                    "最近的往事", "您最近有没有想起以前的一件什么事，愿意讲来听听？", "", "")
                alts = []
        state["current"] = nxt
        state["alternatives"] = alts
        changed = True

    # 备选话题不足时补齐（有冷却，避免首页打开反复调模型）
    if len(state.get("alternatives") or []) < 2:
        try:
            last_at = datetime.fromisoformat(state.get("topics_at"))
            cool = (datetime.now() - last_at).total_seconds() < 20
        except Exception:
            cool = False
        if not cool:
            await _fill_alternatives(session, pair_id, state, use_llm=use_llm)
            changed = True

    # 有新录音（转写完）时刷新备选话题：把最新内容纳入建议
    try:
        last_rec = await _latest_recording(session, pair_id)
    except Exception:
        last_rec = None
    rec_id = last_rec.id if last_rec else ""
    if rec_id and rec_id != state.get("seen_recording_id"):
        state["seen_recording_id"] = rec_id
        # 只有转写稿存在且时间够新才值得调 LLM 刷新建议
        recorded_at = getattr(last_rec, "recorded_at", None)
        fresh_enough = True
        if recorded_at and _seen_age_seconds(state) < 30:
            fresh_enough = False
        if fresh_enough:
            await _fill_alternatives(session, pair_id, state, use_llm=use_llm,
                                     force_replace=True)
        changed = True

    # 自动提取完成后事件数会变：后台切完不再等用户手动刷新，下次打开/刷新就换一批新备选话题
    try:
        ev_count = int((await session.execute(
            select(func.count(MemoirEvent.id)).where(
                MemoirEvent.pair_id == pair_id,
                MemoirEvent.status.in_(("confirmed", "pending")),
            )
        )).scalar() or 0)
    except Exception:
        ev_count = int(state.get("seen_event_count") or 0)
    if ev_count != int(state.get("seen_event_count") or 0):
        state["seen_event_count"] = ev_count
        changed = True
        if ev_count > 0:
            try:
                last_at = datetime.fromisoformat(state.get("topics_at"))
                cool = (datetime.now() - last_at).total_seconds() < 20
            except Exception:
                cool = False
            if not cool:
                await _fill_alternatives(session, pair_id, state, use_llm=use_llm,
                                         force_replace=True)

    # 开场白按「这次打开之前是否来过」生成；首次必须是自我介绍，而不是“上次聊到”
    opening = _opening_text(state, first_time=not was_visited)
    if not state.get("visited"):
        state["visited"] = True
        changed = True
    state["opening"] = opening
    if changed:
        state["updated_at"] = _now_iso()
        _save_state(pair_id, state)
    view = _session_view(state)
    has_talk = (bool(state.get("seen_recording_id")) or bool(state.get("done_titles"))
                or any(isinstance(d, dict) and d.get("role") == "user"
                       for d in (state.get("dialogue") or [])))
    view["first_time"] = not has_talk
    if changed and state.get("opening"):
        # 新生成的指导语留一条记者记录，历史里可回看
        _append_dialogue(state, "reporter", view["speak_text"])
        state["updated_at"] = _now_iso()
        _save_state(pair_id, state)
        view["history"] = list(state.get("dialogue") or [])[-MAX_HISTORY:]
    return view


def _seen_age_seconds(state: Dict[str, Any]) -> float:
    try:
        return (datetime.now() - datetime.fromisoformat(state.get("updated_at") or "")).total_seconds()
    except Exception:
        return 999.0


async def mark_topic_done(session: AsyncSession, pair_id: int,
                          topic_id: Optional[str] = None) -> Dict[str, Any]:
    state = _load_state(pair_id)
    if not state:
        state_view = await get_session(session, pair_id, use_llm=False)
        state = _load_state(pair_id)
    cur = state.get("current") or {}
    if topic_id and cur.get("id") and topic_id != cur.get("id"):
        # 客户端的当前话题过期：以服务端为准，不误标
        return await get_session(session, pair_id, use_llm=False)
    old_title = (cur.get("title") or "").strip()
    if cur.get("title"):
        done = list(state.get("done_titles") or [])
        if cur["title"] not in done:
            done.append(cur["title"])
        state["done_titles"] = done[-60:]
        _append_dialogue(state, "system", f"话题「{cur['title']}」已讲完")
    alts = list(state.get("alternatives") or [])
    if alts:
        nxt, alts = alts[0], alts[1:]
    else:
        bank = _fallback_topics(state, count=1)
        nxt = bank[0] if bank else _new_topic(
            "最近的往事", "您最近有没有想起以前的一件什么事，愿意讲来听听？", "", "")
    state["current"] = nxt
    state["alternatives"] = alts
    if len(alts) < 2:
        await _fill_alternatives(session, pair_id, state, use_llm=True)
    state["opening"] = _opening_text(state)
    next_speak = (state["opening"] + "\n" + (state["current"].get("question") or "")).strip()
    state["updated_at"] = _now_iso()
    _append_dialogue(state, "reporter", next_speak)
    _save_state(pair_id, state)
    view = _session_view(state)
    view["opening"] = state["opening"]
    view["speak_text"] = next_speak
    view["next_speak"] = next_speak
    return view


async def keep_topic(session: AsyncSession, pair_id: int) -> Dict[str, Any]:
    state = _load_state(pair_id)
    if not state:
        return await get_session(session, pair_id, use_llm=False)
    cur = state.get("current") or {}
    reply = ("好，那咱们还接着刚才这个话题说。"
             + (cur.get("question") or "您想到什么就说什么，慢慢讲。"))
    state["updated_at"] = _now_iso()
    _append_dialogue(state, "reporter", reply)
    _save_state(pair_id, state)
    view = _session_view(state)
    view["next_speak"] = reply
    return view


async def refresh_suggestions(session: AsyncSession, pair_id: int) -> Dict[str, Any]:
    state = _load_state(pair_id)
    if not state:
        await get_session(session, pair_id, use_llm=False)
        state = _load_state(pair_id)
    await _fill_alternatives(session, pair_id, state, use_llm=True, force_replace=True)
    state["updated_at"] = _now_iso()
    _save_state(pair_id, state)
    return _session_view(state)


async def add_dialogue(session: AsyncSession, pair_id: int, role: str, text: str) -> Dict[str, Any]:
    state = _load_state(pair_id)
    if not state:
        await get_session(session, pair_id, use_llm=False)
        state = _load_state(pair_id)
    role = "user" if role == "user" else ("system" if role == "system" else "reporter")
    _append_dialogue(state, role, text)
    state["updated_at"] = _now_iso()
    _save_state(pair_id, state)
    return _session_view(state)


# ── MiMo 在线 ASR / TTS ─────────────────────────────────────────────────

def _mimo_key() -> str:
    return (getattr(settings, "MIMO_API_KEY", "") or "").strip()


async def mimo_asr(audio_bytes: bytes, mime: str = "audio/wav") -> Dict[str, Any]:
    """在线快速 ASR（小米 MiMo，OpenAI 兼容 chat/completions + input_audio）。"""
    key = _mimo_key()
    if not key:
        return {"text": "", "error": "MIMO_API_KEY 未配置"}
    if not audio_bytes:
        return {"text": "", "error": "空音频"}
    if len(audio_bytes) > 7 * 1024 * 1024:
        return {"text": "", "error": "音频过长（>7MB）"}
    fmt = "audio/mpeg" if ("mp3" in mime or "mpeg" in mime) else "audio/wav"
    b64 = base64.b64encode(audio_bytes).decode("ascii")
    body = {
        "model": MIMO_ASR_MODEL,
        "messages": [{
            "role": "user",
            "content": [{
                "type": "input_audio",
                "input_audio": {"data": f"data:{fmt};base64,{b64}"},
            }],
        }],
        "asr_options": {"language": "zh"},
    }
    t0 = time.time()
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(
                f"{MIMO_BASE}/chat/completions",
                headers={"Authorization": f"Bearer {key}", "api-key": key},
                json=body,
            )
        if r.status_code >= 400:
            return {"text": "", "error": f"MiMo ASR HTTP {r.status_code}: {r.text[:160]}"}
        data = r.json()
        msg = ((data.get("choices") or [{}])[0].get("message") or {})
        text = (msg.get("content") or "").strip()
        return {"text": text, "engine": "mimo-v2.5-asr",
                "elapsed_ms": int((time.time() - t0) * 1000)}
    except Exception as e:
        return {"text": "", "error": f"MiMo ASR 调用失败：{type(e).__name__}: {e}"}


def _split_sentences(text: str) -> List[str]:
    parts = re.split(r"(?<=[。！？!?；;])", (text or "").strip())
    out = [p.strip() for p in parts if p and p.strip()]
    return out or ([text.strip()] if (text or "").strip() else [])


def _wav_duration_ms(wav: bytes) -> int:
    """解析 WAV 头里的 data 大小算时长（24kHz/16bit/mono 等按实际 byte_rate 算）。"""
    try:
        if len(wav) < 44 or wav[:4] != b"RIFF":
            return 0
        # 找 data chunk（标准 44 字节头为 0x24，但不硬假设）
        pos = 12
        byte_rate = 48000
        data_size = 0
        while pos + 8 <= len(wav):
            cid = wav[pos:pos + 4]
            csize = int.from_bytes(wav[pos + 4:pos + 8], "little")
            if cid == b"fmt " and pos + 8 + 16 <= len(wav):
                byte_rate = int.from_bytes(wav[pos + 16:pos + 20], "little") or byte_rate
            if cid == b"data":
                data_size = min(csize, len(wav) - (pos + 8))
                break
            pos += 8 + csize + (csize & 1)
        if not data_size:
            data_size = max(0, len(wav) - 44)
        return int(data_size * 1000 / byte_rate) if byte_rate else 0
    except Exception:
        return 0


def _segments_for(text: str, duration_ms: int) -> List[Dict[str, Any]]:
    sents = _split_sentences(text)
    if not sents:
        return []
    weights = [max(1, len(re.sub(r"\s", "", s))) for s in sents]
    total = sum(weights)
    dur = max(1, duration_ms or int(total * 260))  # 估算：约 3.8 字/秒
    out = []
    acc = 0
    for s, w in zip(sents, weights):
        start = int(acc * dur / total)
        acc += w
        end = int(acc * dur / total)
        out.append({"text": s, "start_ms": start, "end_ms": end})
    return out


async def mimo_tts(text: str) -> Dict[str, Any]:
    """记者语音合成：MiMo TTS，按文本哈希缓存 wav + 句子时间戳。"""
    text = (text or "").strip()[:MAX_TTS_CHARS]
    if not text:
        return {"ok": False, "error": "文本为空"}
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    audio_path = CACHE_DIR / f"{sha}.wav"
    meta_path = CACHE_DIR / f"{sha}.json"
    if audio_path.exists() and meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            wav = audio_path.read_bytes()
            return {
                "ok": True, "audio": base64.b64encode(wav).decode("ascii"),
                "mime": "audio/wav", "duration_ms": meta.get("duration_ms", 0),
                "segments": meta.get("segments") or [], "cached": True,
            }
        except Exception:
            pass

    key = _mimo_key()
    if not key:
        return {"ok": False, "error": "MIMO_API_KEY 未配置", "text": text}
    body = {
        "model": MIMO_TTS_MODEL,
        "messages": [
            {"role": "user", "content": TTS_STYLE_PROMPT},
            {"role": "assistant", "content": text},
        ],
        "audio": {"format": "wav", "voice": MIMO_TTS_VOICE},
    }
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.post(
                f"{MIMO_BASE}/chat/completions",
                headers={"Authorization": f"Bearer {key}", "api-key": key},
                json=body,
            )
        if r.status_code >= 400:
            return {"ok": False, "error": f"MiMo TTS HTTP {r.status_code}: {r.text[:160]}",
                    "text": text}
        data = r.json()
        msg = ((data.get("choices") or [{}])[0].get("message") or {})
        audio_b64 = (msg.get("audio") or {}).get("data") or ""
        if not audio_b64:
            return {"ok": False, "error": "MiMo TTS 没有返回音频", "text": text}
        wav = base64.b64decode(audio_b64)
        duration_ms = _wav_duration_ms(wav)
        segments = _segments_for(text, duration_ms)
        try:
            audio_path.write_bytes(wav)
            meta_path.write_text(json.dumps(
                {"text": text, "duration_ms": duration_ms, "segments": segments},
                ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        return {
            "ok": True, "audio": audio_b64, "mime": "audio/wav",
            "duration_ms": duration_ms, "segments": segments, "cached": False,
        }
    except Exception as e:
        return {"ok": False, "error": f"MiMo TTS 调用失败：{type(e).__name__}: {e}",
                "text": text}
