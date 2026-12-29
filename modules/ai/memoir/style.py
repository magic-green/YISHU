"""回忆录·文笔风格训练（个人语料 → 可执行的写作指令）

为什么要有这一层：
    同一个模型写「我这一生」，写谁都一样。想让成文像**本人**说的话，
    唯一可靠的办法不是形容词堆砌（"请写得朴实一点"），而是给模型
    一份**从本人语料里归纳出的可执行约束**：句多长、用哪个人称、
    爱不爱用比喻、有哪些口头语、哪些词他从来不说。

两条训练来源，默认以录音为主：
    voice  口述原话（memoir_events.original_quote）—— 这是**他真实说出来的话**，
           权重最高，也是默认训练源（用户不用额外做什么，录音多了画像自然准）
    text   用户主动上传的日记/文章/书信 —— 用来校准**书面语**，属于补充

铁律（与抽取层一致）：
    1. 画像必须来自样本归纳，每条都能指出依据；禁止"你很文艺""情感真挚"这类空话
    2. 样本原文不改写、不入模型以外的任何地方、不删（用户可自行删）
    3. 蒸馏失败不覆盖旧画像——旧版永远可回溯（version 递增）
"""
import hashlib
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import (
    MemoirEvent,
    MemoirEventPerson,
    MemoirStyleProfile,
    MemoirStyleSample,
)

from .lane import LLM_ENABLED, chat as llm_chat

# 画像字段：**固定这 9 项**，前端按这个顺序渲染，成文按这个顺序拼提示词。
# 少一项就等于放弃一个维度的控制；多一项模型就开始写空话。
PROFILE_KEYS = (
    "sentence_length",   # 句长分布
    "person",            # 人称与称呼习惯
    "rhythm",            # 叙述节奏（先说什么、后说什么）
    "spoken_habits",     # 口头语 / 语气词（列表）
    "metaphor",          # 比喻密度与取材范围
    "punctuation",       # 标点习惯
    "structure",         # 结构偏好（顺叙/插叙/总分）
    "vocabulary",        # 高频实词、方言词、行业词（列表）
    "avoid",             # 明确不用的东西（列表）
)

LIST_KEYS = ("spoken_habits", "vocabulary", "avoid")

# 画像口径（2026-11-21 加）：
#   口述版和书面版是**两套并存**的画像，不能混在一起蒸馏——
#   混出来的结果是「既不口语也不书面」，两边都不像（实测 11-21：融合画像反而丢了语气词、
#   还自造比喻）。所以按来源分开蒸馏，成文时按文风选项各取一套。
SCOPE_LABELS = {
    "both": "口述+书面（融合）",
    "voice": "口述（录音原话）",
    "text": "书面（日记/书信）",
}

KIND_LABELS = {
    "diary": "日记",
    "article": "文章",
    "letter": "书信",
    "other": "其他",
}

# 蒸馏时喂给模型的总字数上限（超了按文档均匀取样，不是简单截断）
MAX_PROMPT_CHARS = 7000
MAX_QUOTES = 60

STYLE_PROMPT_FALLBACK = """你在做「个人文笔画像」归纳，不是文学评论。

输入是同一个人的两类语料：
  A 口述原话（他真实说出来的话，最能代表语气，权重最高）
  B 他写的文字（日记/文章/书信，代表书面语习惯）

请归纳他的**可执行写作特征**，输出 JSON：
{"sentence_length":"一句话描述句长习惯，含具体字数区间",
 "person":"用哪个人称、怎么称呼家人（举实例）",
 "rhythm":"叙述节奏：先讲什么、再讲什么、结尾怎么收",
 "spoken_habits":["口头语/语气词，原样摘抄，最多 6 条"],
 "metaphor":"用不用比喻、取材范围（农事/天气/机器…）",
 "punctuation":"标点习惯：爱用逗号长句、还是短句句号、用不用破折号",
 "structure":"结构偏好：顺叙/插叙/总分/倒叙",
 "vocabulary":["高频实词、方言词、行业词，原样摘抄，最多 10 个"],
 "avoid":["从语料能推出的禁忌，如『不用成语』『不说网络用语』，最多 5 条"],
 "summary":"120 字以内的人话总结，给本人看的，不要夸奖"},
 "evidence":"每条判断的依据（简要）"}

硬性要求：
1. 每一条都必须有语料依据；语料里看不出来的维度写 "语料不足，未归纳"，禁止编。
2. 禁止出现"文笔优美""情感真挚""朴实无华"这类没有操作性的评价词。
3. spoken_habits / vocabulary 必须**原样摘抄**语料里的词，不要改写、不要概括。
4. 只输出 JSON。"""


# ── 样本管理 ────────────────────────────────────────────────────────────

def _sha(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def sample_brief(s: MemoirStyleSample, *, with_content: bool = False) -> Dict[str, Any]:
    out = {
        "id": s.id,
        "kind": s.kind,
        "kind_label": KIND_LABELS.get(s.kind or "other", "其他"),
        "title": s.title,
        "chars": s.chars or 0,
        "written_at": s.written_at.isoformat() if s.written_at else None,
        "source": s.source,
        "used_in_version": s.used_in_version,
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }
    if with_content:
        out["content"] = s.content or ""
    return out


async def add_sample(
    session: AsyncSession,
    pair_id: int,
    content: str,
    *,
    kind: str = "diary",
    title: Optional[str] = None,
    written_at: Optional[datetime] = None,
    source: str = "upload",
) -> Dict[str, Any]:
    """存一篇训练样本。同一 pair 下正文完全相同视为重复，直接返回旧的。"""
    text = (content or "").strip()
    if len(text) < 20:
        raise ValueError("样本太短（不足 20 字），不足以体现文笔")
    if kind not in KIND_LABELS:
        kind = "other"

    sha = _sha(text)
    dup = (await session.execute(
        select(MemoirStyleSample).where(
            MemoirStyleSample.pair_id == pair_id,
            MemoirStyleSample.content_sha == sha,
        )
    )).scalar_one_or_none()
    if dup:
        return {**sample_brief(dup), "duplicate": True}

    row = MemoirStyleSample(
        id=uuid.uuid4().hex,
        pair_id=pair_id,
        kind=kind,
        title=(title or text[:20].replace("\n", " ")).strip()[:200],
        content=text,
        chars=len(text),
        written_at=written_at,
        source=source,
        content_sha=sha,
    )
    session.add(row)
    await session.commit()
    return {**sample_brief(row), "duplicate": False}


async def list_samples(
    session: AsyncSession,
    pair_id: int,
    *,
    kind: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> Dict[str, Any]:
    q = select(MemoirStyleSample).where(MemoirStyleSample.pair_id == pair_id)
    if kind:
        q = q.where(MemoirStyleSample.kind == kind)
    total = int((await session.execute(
        select(func.count()).select_from(q.subquery())
    )).scalar() or 0)
    rows = (await session.execute(
        q.order_by(MemoirStyleSample.created_at.desc()).limit(limit).offset(offset)
    )).scalars().all()
    chars = int((await session.execute(
        select(func.sum(MemoirStyleSample.chars)).where(MemoirStyleSample.pair_id == pair_id)
    )).scalar() or 0)
    return {"total": total, "total_chars": chars, "items": [sample_brief(s) for s in rows]}


async def get_sample(session: AsyncSession, sample_id: str) -> Optional[Dict[str, Any]]:
    s = (await session.execute(
        select(MemoirStyleSample).where(MemoirStyleSample.id == sample_id)
    )).scalar_one_or_none()
    return sample_brief(s, with_content=True) if s else None


async def delete_sample(session: AsyncSession, pair_id: int, sample_id: str) -> bool:
    s = (await session.execute(
        select(MemoirStyleSample).where(
            MemoirStyleSample.id == sample_id, MemoirStyleSample.pair_id == pair_id
        )
    )).scalar_one_or_none()
    if not s:
        return False
    await session.delete(s)
    await session.commit()
    return True


# ── 训练取材 ────────────────────────────────────────────────────────────

async def _voice_quotes(session: AsyncSession, pair_id: int) -> List[Dict[str, Any]]:
    """取口述原话。优先 confirmed，不足再补 pending（用户还没逐条确认时要能用）。"""
    rows = (await session.execute(
        select(MemoirEvent.original_quote, MemoirEvent.year_start, MemoirEvent.status)
        .where(
            MemoirEvent.pair_id == pair_id,
            MemoirEvent.original_quote.isnot(None),
            MemoirEvent.status.in_(("confirmed", "pending")),
        )
        .order_by(MemoirEvent.status, MemoirEvent.year_start)
        .limit(MAX_QUOTES * 3)
    )).all()

    quotes: List[Dict[str, Any]] = []
    seen = set()
    for quote, year, status in rows:
        q = (quote or "").strip()
        if len(q) < 8 or q in seen:
            continue
        seen.add(q)
        quotes.append({"quote": q, "year": year, "status": status})
        if len(quotes) >= MAX_QUOTES:
            break
    # confirmed 排前面（status 排序已保证），再按年份
    return quotes


def _even_slice(text: str, budget: int) -> str:
    """超长文本按头/中/尾各取一段，避免只看开头。"""
    if len(text) <= budget:
        return text
    part = max(200, budget // 3)
    mid = len(text) // 2
    return (text[:part].rstrip()
            + "\n……\n" + text[mid:mid + part].strip()
            + "\n……\n" + text[-part:].lstrip())


async def collect_training(session: AsyncSession, pair_id: int, *, scope: str = "both") -> Dict[str, Any]:
    """汇总语料，返回 {texts, quotes, sample_count, chars}。

    scope=voice 只用口述原话；scope=text 只用上传的书面样本；both 混合。
    口径决定后，另一侧语料**完全不参与**——这就是「两套文风」能分开的根。
    """
    scope = scope if scope in SCOPE_LABELS else "both"
    samples = (await session.execute(
        select(MemoirStyleSample)
        .where(MemoirStyleSample.pair_id == pair_id)
        .order_by(MemoirStyleSample.created_at)
    )).scalars().all() if scope in ("both", "text") else []

    texts = []
    used_chars = 0
    for s in samples:
        body = (s.content or "").strip()
        if not body:
            continue
        budget = max(300, min(2500, MAX_PROMPT_CHARS - used_chars))
        piece = _even_slice(body, budget)
        texts.append({"id": s.id, "kind": s.kind, "title": s.title, "text": piece})
        used_chars += len(piece)
        if used_chars >= MAX_PROMPT_CHARS:
            break

    quotes = await _voice_quotes(session, pair_id) if scope in ("both", "voice") else []
    quote_chars = sum(len(q["quote"]) for q in quotes)
    return {
        "scope": scope,
        "texts": texts,
        "quotes": quotes,
        "sample_count": len(samples),
        "sample_chars": sum(int(s.chars or 0) for s in samples),
        "text_prompt_chars": used_chars,
        "quote_chars": quote_chars,
        "total_prompt_chars": used_chars + quote_chars,
    }


def _build_prompt(materials: Dict[str, Any]) -> str:
    blocks: List[str] = []
    scope = materials.get("scope") or "both"
    if materials["quotes"]:
        lines = [f"[{i}] {q['quote']}" for i, q in enumerate(materials["quotes"], 1)]
        blocks.append("【A 口述原话（权重最高，代表他真实的说话方式）】\n" + "\n".join(lines))
    elif scope in ("both", "voice"):
        blocks.append("【A 口述原话】暂无（用户还没有足够录音）")
    if materials["texts"]:
        parts = []
        for i, t in enumerate(materials["texts"], 1):
            parts.append(f"[B{i}] （{KIND_LABELS.get(t['kind'], '其他')}：{t['title'] or ''}）\n{t['text']}")
        blocks.append("【B 他写的文字（代表书面语习惯）】\n" + "\n\n".join(parts))
    elif scope in ("both", "text"):
        blocks.append("【B 他写的文字】暂无（用户还没上传日记/文章）")
    if scope == "voice":
        blocks.append("【口径】本次只要**口述**画像：只看 A，不要参考任何书面表达习惯。"
                      "spoken_habits 要尽量多摘原话里的语气词。")
    elif scope == "text":
        blocks.append("【口径】本次只要**书面**画像：只看 B，不要参考口语习惯。"
                      "sentence_length / punctuation / structure 按书面文字归纳，"
                      "spoken_habits 若书面语里没有就写 []。")
    return "\n\n".join(blocks)


# ── 蒸馏 ────────────────────────────────────────────────────────────────

def _load_prompt() -> str:
    from pathlib import Path
    p = Path(__file__).resolve().parent.parent / "prompts" / "memoir_style.md"
    try:
        text = p.read_text(encoding="utf-8").strip()
        return text or STYLE_PROMPT_FALLBACK
    except Exception:
        return STYLE_PROMPT_FALLBACK


def _parse_json(text: str) -> Dict[str, Any]:
    import json
    import re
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


def sanitize_profile(raw: Dict[str, Any]) -> Dict[str, Any]:
    """只保留 9 个固定维度，过滤空话与超长字段（模型爱自由发挥）。"""
    out: Dict[str, Any] = {}
    for k in PROFILE_KEYS:
        v = raw.get(k)
        if k in LIST_KEYS:
            if isinstance(v, str):
                v = [x.strip() for x in v.replace("、", ",").split(",")]
            if not isinstance(v, list):
                v = []
            cleaned = []
            for item in v:
                s = str(item).strip()
                if s and s not in cleaned:
                    cleaned.append(s[:40])
            out[k] = cleaned[:10]
        else:
            out[k] = (str(v).strip()[:300] if v else "")
    return out


def build_prompt_block(profile: Dict[str, Any], *, source_mix: Dict[str, Any],
                       quotes: Optional[List[str]] = None) -> str:
    """把画像拼成**可执行**的提示词片段。空字段跳过，不占模型注意力。"""
    labels = {
        "sentence_length": "句长",
        "person": "人称与称呼",
        "rhythm": "叙述节奏",
        "spoken_habits": "口头语（可自然带出，不要每段都塞）",
        "metaphor": "比喻",
        "punctuation": "标点",
        "structure": "结构",
        "vocabulary": "常用词",
        "avoid": "禁止",
    }
    lines: List[str] = []
    for k in PROFILE_KEYS:
        v = profile.get(k)
        if isinstance(v, list):
            if not v:
                continue
            v = "、".join(v)
        if not v:
            continue
        lines.append(f"- {labels[k]}：{v}")

    scope = source_mix.get("scope") or "both"
    head = (f"【本人文笔画像 v{source_mix.get('version', 1)}·{SCOPE_LABELS.get(scope, '')}"
            f"（由 {source_mix.get('text', 0)} 篇文字 + "
            f"{source_mix.get('voice', 0)} 句口述原话归纳，必须遵守）】")
    body = "\n".join(lines)

    tail = ""
    if quotes:
        picked = [q for q in quotes[:3] if q]
        if picked:
            tail = "\n【他说话的样子（模仿语气，不要抄内容）】\n" + "\n".join(f"「{q}」" for q in picked)
    return f"{head}\n{body}{tail}"


async def distill(
    session: AsyncSession,
    pair_id: int,
    *,
    policy: Optional[str] = None,
    job_id: Optional[str] = None,
    scope: str = "both",
) -> Dict[str, Any]:
    """蒸馏一版画像。失败不落库，旧版保持可读。

    scope=business 口径：voice=只用口述原话（口述版）、text=只用书面样本（书面版）、
    both=两者融合。同一 pair 下三套画像并存，版本号全局递增（互不覆盖）。
    """
    if not LLM_ENABLED:
        raise RuntimeError(
            "文笔蒸馏默认关闭：需要设置 MEMOIR_LLM_ENABLED=1 并重启服务。"
        )

    scope = scope if scope in SCOPE_LABELS else "both"
    materials = await collect_training(session, pair_id, scope=scope)
    if not materials["quotes"] and not materials["texts"]:
        if scope == "voice":
            raise ValueError("还没有口述语料：先在手机 APP 录几段音，事件抽取后原话就能用来蒸馏")
        if scope == "text":
            raise ValueError("还没有书面语料：先在「文笔画像」页粘贴一篇自己的日记/书信/旧稿，再做书面版蒸馏")
        raise ValueError("没有训练语料：先录几段音（或上传日记/文章）再蒸馏")
    if scope == "voice" and not materials["quotes"]:
        raise ValueError("没有可用的口述原话（录音转写后原话至少 8 字才算），先补录")
    if scope == "text" and not materials["texts"]:
        raise ValueError("没有可用的书面样本，先上传日记/书信")

    reply = await llm_chat(
        "compose",   # 归纳质量优先，走 compose 那条链路（云端优先）
        [
            {"role": "system", "content": _load_prompt()},
            {"role": "user", "content": _build_prompt(materials)},
        ],
        pair_id=pair_id, job_id=job_id, policy=policy,
        temperature=0.3, max_tokens=1600, session=session,
    )
    parsed = _parse_json(reply["text"])
    if not parsed:
        raise ValueError("模型没有返回可解析的 JSON，未落版（旧画像保持不变）")

    profile = sanitize_profile(parsed)
    if not any(profile.get(k) for k in PROFILE_KEYS):
        raise ValueError("画像全为空，未落版")

    source_mix = {
        "scope": scope,
        "text": len(materials["texts"]),
        "voice": len(materials["quotes"]),
        "text_chars": materials["text_prompt_chars"],
        "voice_chars": materials["quote_chars"],
    }
    # 版本号在整个 pair 内全局递增（UniqueConstraint 是 pair_id+version），
    # 三套口径靠 source_mix.scope 区分，不做「每口径各自从 1 开始」。
    prev = int((await session.execute(
        select(func.max(MemoirStyleProfile.version))
        .where(MemoirStyleProfile.pair_id == pair_id)
    )).scalar() or 0)
    version = prev + 1
    prompt_block = build_prompt_block(
        profile,
        source_mix={**source_mix, "version": version},
        quotes=[q["quote"] for q in materials["quotes"]],
    )

    row = MemoirStyleProfile(
        id=uuid.uuid4().hex,
        pair_id=pair_id,
        version=version,
        profile=profile,
        summary=(str(parsed.get("summary") or "").strip()[:600] or None),
        prompt_block=prompt_block,
        sample_count=len(materials["texts"]),
        sample_chars=materials["text_prompt_chars"],
        voice_quote_count=len(materials["quotes"]),
        source_mix=source_mix,
        lane=reply.get("lane"),
        model=reply.get("model"),
    )
    session.add(row)

    # 标记这些样本参与过哪一版（便于回答"这版画像用了哪些文字"）
    if materials["texts"]:
        ids = [t["id"] for t in materials["texts"]]
        for s in (await session.execute(
            select(MemoirStyleSample).where(MemoirStyleSample.id.in_(ids))
        )).scalars().all():
            s.used_in_version = version

    await session.commit()
    return {
        "version": version,
        "scope": scope,
        "scope_label": SCOPE_LABELS[scope],
        "profile": profile,
        "summary": row.summary,
        "prompt_block": prompt_block,
        "source_mix": source_mix,
        "lane": reply.get("lane"),
        "model": reply.get("model"),
        "evidence": parsed.get("evidence"),
    }


# ── 读取 ────────────────────────────────────────────────────────────────

def _row_scope(p: MemoirStyleProfile) -> str:
    """老画像（11-21 之前蒸馏的）source_mix 里没有 scope，按 both 对待。"""
    mix = p.source_mix or {}
    s = mix.get("scope") if isinstance(mix, dict) else None
    return s if s in SCOPE_LABELS else "both"


async def _latest_row(
    session: AsyncSession, pair_id: int, scope: Optional[str] = None
) -> Optional[MemoirStyleProfile]:
    """取指定口径的最新画像。

    scope=None  → 任意口径的最新一版
    scope="both" → 优先融合口径，没有就退回任意口径（兼容 11-21 之前的旧画像）
    scope=voice/text → 必须精确匹配，没有就返回 None（不拿混口径冒充，否则两版没差别）
    """
    rows = (await session.execute(
        select(MemoirStyleProfile)
        .where(MemoirStyleProfile.pair_id == pair_id)
        .order_by(MemoirStyleProfile.version.desc())
        .limit(50)
    )).scalars().all()
    if not rows:
        return None
    if scope is None:
        return rows[0]
    exact = [r for r in rows if _row_scope(r) == scope]
    if exact:
        return exact[0]
    if scope == "both":
        return rows[0]
    return None


async def latest(session: AsyncSession, pair_id: int, scope: Optional[str] = None) -> Optional[Dict[str, Any]]:
    row = await _latest_row(session, pair_id, scope)
    return profile_detail(row) if row else None


def profile_detail(p: MemoirStyleProfile) -> Dict[str, Any]:
    return {
        "id": p.id,
        "version": p.version,
        "scope": _row_scope(p),
        "scope_label": SCOPE_LABELS.get(_row_scope(p), ""),
        "profile": p.profile or {},
        "summary": p.summary,
        "prompt_block": p.prompt_block,
        "sample_count": p.sample_count,
        "sample_chars": p.sample_chars,
        "voice_quote_count": p.voice_quote_count,
        "source_mix": p.source_mix or {},
        "lane": p.lane,
        "model": p.model,
        "created_at": p.created_at.isoformat() if p.created_at else None,
    }


async def list_versions(session: AsyncSession, pair_id: int, limit: int = 20) -> List[Dict[str, Any]]:
    rows = (await session.execute(
        select(MemoirStyleProfile)
        .where(MemoirStyleProfile.pair_id == pair_id)
        .order_by(MemoirStyleProfile.version.desc())
        .limit(limit)
    )).scalars().all()
    return [{"version": p.version, "scope": _row_scope(p),
             "scope_label": SCOPE_LABELS.get(_row_scope(p), ""),
             "summary": p.summary, "created_at":
             p.created_at.isoformat() if p.created_at else None} for p in rows]


async def style_block(
    session: AsyncSession, pair_id: int, scope: str = "both"
) -> Tuple[str, Optional[str]]:
    """成文用：按口径取画像的提示词片段。

    返回 (提示词片段, 实际用的口径)。没有画像返回 ("", None)，由调用方决定是报错还是降级——
    口述版/书面版**不允许**拿另一套画像顶替，否则两个选项写出来一模一样。
    """
    row = await _latest_row(session, pair_id, scope if scope in SCOPE_LABELS else "both")
    if not row or not (row.prompt_block or "").strip():
        return "", None
    return row.prompt_block or "", _row_scope(row)


async def stats(session: AsyncSession, pair_id: int) -> Dict[str, Any]:
    """给前端一个「训练到什么程度」的概览。"""
    m = await collect_training(session, pair_id)
    latest_row = await latest(session, pair_id)
    v = await _latest_row(session, pair_id, "voice")
    t = await _latest_row(session, pair_id, "text")
    b = await _latest_row(session, pair_id, "both")
    return {
        "samples": m["sample_count"],
        "sample_chars": m["sample_chars"],
        "voice_quotes": len(m["quotes"]),
        "ready": bool(m["quotes"] or m["texts"]),
        "profile_version": latest_row["version"] if latest_row else 0,
        "profile_at": latest_row["created_at"] if latest_row else None,
        "scopes": {
            "voice": {"version": v.version if v else 0, "ready": bool(m["quotes"])},
            "text": {"version": t.version if t else 0, "ready": bool(m["texts"])},
            "both": {"version": b.version if b else 0,
                     "ready": bool(m["quotes"] or m["texts"])},
        },
        "note": ("可以直接蒸馏" if (m["quotes"] or m["texts"])
                 else "先录几段音或上传一篇日记，才有语料可归纳"),
    }
