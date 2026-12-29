"""回忆录成文 · 分章生成 + 版本留存

取数原则（对应 specs/memoir-database.md 2.8）：
    只喂**已 confirmed 的结构化事件**，不喂原始转写稿。
    每条事件带 经过 / 原话 / 情绪 / 地点 / 涉及人物；人物背景补到首次出场处。

版本策略：
    同一 (pair_id, doc_type, title) 每生成一次 version+1，旧版不删——
    回忆录是要给家里人看的，改坏了必须能找回上一版。

LLM 开关与抽取共用（MEMOIR_LLM_ENABLED），默认关闭。
"""
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import MemoirDoc, MemoirEvent, MemoirEventPerson, MemoirPerson, MemoirPlace
from .lane import LLM_ENABLED, chat as llm_chat, tokens_add, tokens_label
from .timeline import TIMELINE_ORDER

CHAPTER_PROMPT_FALLBACK = """你是回忆录写作助手。用户给一位老人某段人生的素材（已核对的事件条目，每条拆成编号细节 D1.1…），写成回忆录正文。

## 这是书的一节，没有字数上限
素材有多少细节就写多长。写得长是对的，但每句都要落在具体的事上，不许注水。

## 底线：真实
只用素材。素材里没有的人物、对话、天气、景物、心理活动一律不写。

## 语言：去掉口述的毛边
素材来自口述转写，带「呃」「嗯」「这个」「那个」「就是说」等填充词和重复。
这些词一个都不许出现在正文里。要保留的是表达习惯（句子长短、叙述顺序、爱用的实词），不是说话的毛边。

## 原话
素材里的「原话」只用来看事实和口吻，**不要整段抄进正文**、不要加引号照搬；
用叙述语言把同一件事讲出来。原话里的错字、口头禅、转写噪音都不要带。

## 细节保全
编号细节每一条都要写进去：时间地点人物写明确，经过里的动作物品数字不许合并成概括，
感受要写但不许拔高成人身感悟。禁止用「那些年日子过得苦」这类总结句替代具体细节。

## 其他
按时间顺序、第一人称、不写小标题、不复述前情。文风只改变句子怎么组织，不改变写哪些内容。
只输出正文，不要标题，不要说明。"""

# ── 素材门槛（2026-11-19 实测后加）──────────────────────────────────
# 实测：一条 28 字的口述（含姓名、出生日期、出生地）做成 600 字一章时，
# 模型只有两条路——守"不虚构"就交 73 字残篇，想凑够字数就开始编（"城墙、钟楼、护城河"
# "母亲说我落地那天…"）。这不是模型能力问题，是**素材量与字数目标不匹配**。
# 处理原则：宁可拒绝生成并说清差多少，也不产出编造的"回忆录"。
MIN_EVENTS = 2            # 少于 2 条事件不成章
MIN_MATERIAL_CHARS = 240  # 素材文本（时间/地点/事件/经过/原话拼装后）少于这么多字不成章
# 2026-11-21 用户改口径：回忆录是**上万字的长篇**，不是一次一篇短文，所以**不设字数上限**。
# 生成量由素材细节量决定（prompt 里明确「没有字数上限」）。旧的 MATERIAL_TO_TARGET /
# DETAIL_WORD_RATIO 只保留给 detail_level="normal" 的旧行为用，不再参与 full 模式。
MATERIAL_TO_TARGET = 2.0
# 分段生成：整本上万字必须分多次调用（单次输出装不下，且长连接会被 Cloudflare 空闲超时掐断）。
# 每段喂多少条事件——15 条事件约 3200 字素材，按 6 条一段约 3 段、段均 1300 字素材，
# 出来的一段正文 1000~2000 字，是模型单次输出比较稳的量。
LONGFORM_EVENTS_PER_SEGMENT = 6
LONGFORM_MATERIAL_PER_SEGMENT = 1800   # 或者素材超过这么多字就切段，两个条件先到先切
LONGFORM_MAX_TOKENS = 8000             # 单段输出上限（差不多 5000 汉字，够一段用）
# 🔴 2026-12-01：写作用**非推理模型**。deepseek-flash 是推理模型，思考过程同样吃
#   max_tokens，一章写长时会出现「思考写完、正文空、finish_reason=length」，
#   然后被判失败并降级到一堆废平台（阿里额度尽 / 火山端点关闭 / 智谱 glm-4 欠费），
#   最后抛出的还是别人的错误。chat 拿 prompt 直接出正文，写作路径钉死它。
COMPOSE_MODEL = "deepseek-chat"


# ── 口述填充词清理（2026-11-21）───────────────────────────────────────
# 用户明确：口述里的「呃」「嗯」「这个」「那个」不许出现在回忆录里，文学版和口语版都一样。
# 光靠 prompt 不可靠（模型爱模仿素材语气），所以再加一道确定性清理：
# 只删**明确是填充词**的用法，不碰正常的「这个月」「那个人」。
_FILLER_RE = [
    # 呃/嗯/唔 一律是填充词
    (re.compile(r"呃+[，、。！？…\s]*"), ""),
    (re.compile(r"嗯+[，、。！？…\s]*"), ""),
    (re.compile(r"唔+[，、。！？…\s]*"), ""),
    # 「这个」「那个」「就是说」「然后呢」单独成顿、作停顿用时才删（保留前面那个标点）
    (re.compile(r"(?P<sep>^|[，。！？；：\s])(?:这个|那个|就是说|然后呢|这么说吧)[，、]\s*", re.M),
     r"\g<sep>"),
]
_PUNCT_DUP_RE = [
    (re.compile(r"[，、]{2,}"), "，"),
    (re.compile(r"，[。！？]"), lambda m: m.group(0)[-1]),
    (re.compile(r"([。！？])[，、]"), r"\1"),
    (re.compile(r"[ \t]{2,}"), " "),
    (re.compile(r"^[，、。\s]+", re.M), ""),
]


def clean_fillers(text: str) -> Tuple[str, int]:
    """删掉口述填充词与重复标点。返回 (清理后文本, 删掉的字符数)。"""
    if not text:
        return text, 0
    before = text
    out = text
    for pat, rep in _FILLER_RE:
        out = pat.sub(rep, out)
    for pat, rep in _PUNCT_DUP_RE:
        out = pat.sub(rep, out)
    out = out.strip()
    return out, max(0, len(before) - len(out))



STYLE_META: Dict[str, Dict[str, Any]] = {
    # ── 本人：口述 / 书面 / 融合，三套并存 ────────────────────────────
    # scope 指向 style.py 蒸馏出来的画像口径：
    #   voice = 只用语录音口述原话训练；text = 只用上传的日记书信；both = 混合
    "spoken": {
        "label": "口述版（录音白话）",
        "tag": "口述版",
        "group": "本人",
        "scope": "voice",
        "hint": (
            "照他平时说话的口气写：句子短、可以啰嗦，允许半句停住，用词尽量用他常用的那些词。"
            "「呃」「嗯」「这个」「那个」这类填充词**必须清掉**——保留的是他的语序和用词习惯，"
            "不是说话的毛边。口语的松散感指的是句子短、不打磨，不是把口头禅搬进去。"
        ),
    },
    "written": {
        "label": "书面版（书信日记）",
        "tag": "书面版",
        "group": "本人",
        "scope": "text",
        "hint": (
            "照他写日记、写信的笔法写：句子完整、用词偏书面，段落结构清楚。"
            "可以比口述版更讲究，但不能变成文学创作——事实、细节一条不动。"
        ),
    },
    "personal": {
        "label": "本人风格（文笔画像+口述）",
        "tag": "本人风格",
        "group": "本人",
        "scope": "both",
        "hint": "按下面「本人文笔画像」执笔，像他本人说话写字的样子，不要写成通用散文。",
    },
    # ── 通用 ──────────────────────────────────────────────────────────
    "elegant": {
        "label": "文学性（通用）",
        "tag": "文学性",
        "group": "通用",
        "scope": None,
        "hint": "文字优美克制，有文学性，但不堆砌辞藻。",
    },
    "plain": {
        "label": "通用口述",
        "tag": "通用口述",
        "group": "通用",
        "scope": None,
        "hint": "朴实自然，像跟家人聊天那样直白。",
    },
    # ── 名家文风（附加玩法）───────────────────────────────────────────
    # writer=True：不注入本人画像（画像和名家腔会打架），但保留全部事实约束。
    "luxun": {
        "label": "鲁迅风",
        "tag": "鲁迅风",
        "group": "名家",
        "scope": None,
        "writer": True,
        "hint": (
            "冷峻克制，短句和白描为主；叙述者站得稍远，细节看得清但不抒情；"
            "偶尔一句反讽，点到即止；可用少量文白相间的词（如「然而」「罢了」「原也不算什么」），"
            "但不能通篇文言。"
        ),
    },
    "laoshe": {
        "label": "老舍风",
        "tag": "老舍风",
        "group": "名家",
        "scope": None,
        "writer": True,
        "hint": (
            "北京口语做底子，句子松弛，爱用儿化和短促的对话；幽默藏在细节里的自嘲，不抖机灵；"
            "比喻取自市井生活（胡同、饭菜、手艺活），要具体可感，不许抽象抒情。"
        ),
    },
    "zhuziqing": {
        "label": "朱自清风",
        "tag": "朱自清风",
        "group": "名家",
        "scope": None,
        "writer": True,
        "hint": (
            "温润细腻，长句铺陈，节奏慢；写人写景重视觉与触觉细节，"
            "情感压在叙述里不直接说破；用词雅净，不用生僻字，不许煽情。"
        ),
    },
    "shencongwen": {
        "label": "沈从文风",
        "tag": "沈从文风",
        "group": "名家",
        "scope": None,
        "writer": True,
        "hint": (
            "清淡素净，句子短而匀；像给远方的朋友讲家乡的人和事，语气平静克制；"
            "水、船、集市这类乡土意象自然带出，不刻意营造诗意。"
        ),
    },
    "wangzengqi": {
        "label": "汪曾祺风",
        "tag": "汪曾祺风",
        "group": "名家",
        "scope": None,
        "writer": True,
        "hint": (
            "散淡从容，句子短，爱用日常口语和白描；写吃食、手艺、草木特别细致；"
            "不下判断、不抒情，趣味留在细节本身。"
        ),
    },
}

# 兼容旧调用点（外面有 import STYLE_HINT 的地方）
STYLE_HINT = {k: v["hint"] for k, v in STYLE_META.items()}

# 名家文风必须守住的红线：腔调可以借，事实和原话不许动
WRITER_GUARD = (
    "【名家文风的边界】你模仿的只是句法、节奏、意象取材和用词习惯，不是事实。"
    "素材里没有的人、事、对话、景物一律不许新增；"
    "标了「原话」的句子必须逐字保留，不得改成文言腔或书面腔——那是老人自己的声音，改了就废了。"
)


# 先只开放两档：有文笔画像用「本人风格」，没有就回退「通用口述」。
# 其他文风（口头版/书面版/文学性/名家）后端仍保留 key 兼容旧调用，只是不在下拉里露出。
ACTIVE_STYLES = ("personal", "plain")


def styles_catalog() -> List[Dict[str, Any]]:
    """给前端渲染文风下拉用（含分组与所需画像口径）。"""
    return [
        {"key": k, "label": STYLE_META[k]["label"], "group": STYLE_META[k]["group"],
         "scope": STYLE_META[k].get("scope"), "writer": bool(STYLE_META[k].get("writer"))}
        for k in ACTIVE_STYLES if k in STYLE_META
    ]



def _load_prompt(name: str, fallback: str) -> str:
    p = Path(__file__).resolve().parent.parent / "prompts" / name
    try:
        text = p.read_text(encoding="utf-8").strip()
        return text or fallback
    except Exception:
        return fallback


async def _load_materials(
    session: AsyncSession,
    pair_id: int,
    *,
    chapter: Optional[str] = None,
    event_ids: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    q = select(MemoirEvent).where(MemoirEvent.pair_id == pair_id, MemoirEvent.status == "confirmed")
    if event_ids:
        q = q.where(MemoirEvent.id.in_(event_ids))
    elif chapter:
        q = q.where(MemoirEvent.chapter == chapter)
    q = q.order_by(*TIMELINE_ORDER)

    events = (await session.execute(q)).scalars().all()
    if not events:
        return []

    ids = [e.id for e in events]
    # 人物（含背景）
    rows = (await session.execute(
        select(MemoirEventPerson.event_id, MemoirPerson.id, MemoirPerson.name,
               MemoirPerson.relation, MemoirPerson.background)
        .join(MemoirPerson, MemoirPerson.id == MemoirEventPerson.person_id)
        .where(MemoirEventPerson.event_id.in_(ids))
    )).all()
    people_by_event: Dict[str, List[Dict]] = {}
    for event_id, pid, name, relation, background in rows:
        people_by_event.setdefault(event_id, []).append(
            {"id": pid, "name": name, "relation": relation, "background": background}
        )

    places = {r[0]: r[1] for r in (await session.execute(
        select(MemoirPlace.id, MemoirPlace.name)
        .where(MemoirPlace.id.in_([e.place_id for e in events if e.place_id]))
    )).all()} if any(e.place_id for e in events) else {}

    # 人物背景只在**首次出场**注入，避免同一段背景反复出现
    seen: set = set()
    out: List[Dict[str, Any]] = []
    for e in events:
        ppl = []
        for p in people_by_event.get(e.id, []):
            intro = None
            if p["background"] and p["id"] not in seen:
                intro = p["background"]
            seen.add(p["id"])
            ppl.append({**p, "intro": intro})
        out.append({
            "id": e.id,
            "year": e.year_start,          # 结构化年份：标题/排序要用，别去解析 time 字符串
            "time": e.time_label or (f"{e.year_start}年" if e.year_start else "年份不详"),
            "place": places.get(e.place_id),
            "summary": e.summary,
            "content": e.content,
            "quote": e.original_quote,
            "emotion": e.emotion,
            "people": ppl,
        })
    return out


def build_material_text(materials: List[Dict[str, Any]]) -> str:
    """把结构化事件拼成给模型的素材块（人读也顺）。"""
    lines: List[str] = []
    for i, m in enumerate(materials, 1):
        head = f"[{i}] {m['time']}"
        if m.get("place"):
            head += f" · {m['place']}"
        lines.append(head)
        lines.append(f"事件：{m['summary']}")
        if m.get("content"):
            lines.append(f"经过：{m['content']}")
        if m.get("quote"):
            # 2026-11-21 改口径：原话不再当「必须逐字保留」的文本素材，只作事实与口吻参考。
            lines.append(f"原话（只用来看事实和口吻，不要照抄、不要保留口头禅）：{m['quote']}")
        if m.get("emotion"):
            lines.append(f"当时感受：{m['emotion']}")
        for p in m.get("people") or []:
            desc = f"人物：{p['name']}"
            if p.get("relation"):
                desc += f"（{p['relation']}）"
            if p.get("intro"):
                desc += f" —— {p['intro']}"
            lines.append(desc)
        lines.append("")
    return "\n".join(lines).strip()


# ── 细节清单与覆盖自检（2026-11-21 加）─────────────────────────────────
# 为什么要有编号：只写「细节要全」模型照样漏；给出 D1.1…D1.7 这种可勾选清单，
# 漏一条它自己看得见。落版后再按同一份编号反查正文，覆盖率是**客观数字**，
# 不是我说「写得不错」。这套清单完全由素材确定性生成，不额外花一次 LLM。

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def detail_items(materials: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把素材拆成「必须落到正文」的编号细节，供提示词与自检共用。"""
    items: List[Dict[str, Any]] = []
    for i, m in enumerate(materials, 1):
        n = 0

        def add(kind: str, text: str, probe: str, quote: str = ""):
            nonlocal n
            n += 1
            items.append({"id": f"D{i}.{n}", "kind": kind,
                          "text": text, "probe": probe, "quote": quote})

        if m.get("time"):
            add("time", f"时间：{m['time']}", str(m["time"]))
        if m.get("place"):
            add("place", f"地点：{m['place']}", str(m["place"]))
        for p in m.get("people") or []:
            t = f"人物：{p['name']}"
            if p.get("relation"):
                t += f"（{p['relation']}）"
            if p.get("intro"):
                t += f" —— {p['intro']}"
            add("person", t, p["name"])
        if m.get("summary"):
            add("gist", f"事件：{m['summary']}", m["summary"])
        if m.get("content"):
            add("gist", f"经过：{m['content']}", m["content"])
        # 原话**不进**必覆盖清单：正文不许照抄原话，真要反查逐字稿就是自相矛盾。
        # 原话仍然进素材块（build_material_text），只作事实与口吻参考。
        if m.get("emotion"):
            add("gist", f"当时感受：{m['emotion']}", m["emotion"])
    return items


def build_detail_text(items: List[Dict[str, Any]]) -> str:
    """编号细节块：正文必须逐条覆盖。"""
    return "\n".join(f"[{it['id']}] {it['text']}" for it in items)


# ── 段落大纲（2026-11-27）─────────────────────────────────────────────
# 用户要求「每版生成都配一个段落大纲放最前面，点击跳到对应段落」。
# 大纲在**读取时从正文确定性生成**，不新增表/列、不额外调模型：
#   ① 旧版本立刻也有目录（不用回填）；
#   ② 正文一改目录自动跟着改，不会出现「目录指错段」；
#   ③ 手机断网读缓存也能拿到同一份大纲。
_PARA_SPLIT_RE = re.compile(r"\n\s*\n|\n")
_OUTLINE_MAX_TITLE = 18
# 2026-12-06：目录改成「按标题」。原来按行切，正文每一行都算一条，
# 手机上出现 200 多条目录，而且书的开篇自带一份手写目录，于是
# 「47 是 ·收录机和鞠萍姐姐（手写目录末尾）」后面「49 又是一 出生（正文第一个章标题）」
# —— owner 报的「目录里有重复」就是这来的。现在只认 #~#### 标题：
#   一级标题＝书名，不进目录；二级＝章，三级往下＝节；多带一个 level 给前端缩进用。
_HEAD_RE = re.compile(r"^(#{1,4})[ \t]+(.+?)[ \t]*$", re.M)


def build_outline(content: Optional[str]) -> List[Dict[str, Any]]:
    """按 Markdown 标题生成 [{index,title,offset,chars,level}]。

    offset 是标题在正文里的起点；chars 是从本标题到下一个标题的长度。
    正文里没有二~四级标题时，退回按段落切的老办法。
    """
    if not content:
        return []
    heads = [
        (m.start(), len(m.group(1)), m.group(2).strip())
        for m in _HEAD_RE.finditer(content)
    ]
    body = [h for h in heads if h[1] >= 2]
    if not body:
        return _build_outline_paras(content)
    items: List[Dict[str, Any]] = []
    for i, (off, lvl, title) in enumerate(body):
        end = body[i + 1][0] if i + 1 < len(body) else len(content)
        items.append({
            "index": i + 1,
            "title": title[:40] or f"第 {i + 1} 节",
            "offset": off,
            "chars": max(0, end - off),
            "level": lvl,
        })
    return items


def _build_outline_paras(content: Optional[str]) -> List[Dict[str, Any]]:
    """老口径：按行切段，取每段第一句当标题。只给没有标题的旧稿兜底。"""
    items: List[Dict[str, Any]] = []
    start = 0
    idx = 0

    def add(seg: str, at: int) -> None:
        nonlocal idx
        text = seg.strip()
        if not text:
            return
        idx += 1
        # 取第一句当标题；句子太长就截断，避免目录本身比正文还长
        cut = -1
        for mark in "。！？":
            p = text.find(mark)
            if 0 <= p < _OUTLINE_MAX_TITLE and (cut < 0 or p < cut):
                cut = p
        if cut >= 0:
            # 第一句就是标题，完整保留（不加省略号）
            title = text[:cut + 1]
        else:
            title = text[:_OUTLINE_MAX_TITLE]
            if len(text) > _OUTLINE_MAX_TITLE:
                title = title.rstrip("，、；：") + "…"
        title = title.strip().lstrip("#").strip()
        items.append({"index": idx, "title": title[:40] or f"第 {idx} 段",
                      "offset": at, "chars": len(text)})

    for m in _PARA_SPLIT_RE.finditer(content):
        add(content[start:m.start()], start)
        start = m.end()
    add(content[start:], start)
    return items


def _norm(s: Any) -> str:
    return re.sub(r"\s+", "", str(s or ""))


def _grams(s: str, n: int = 3) -> set:
    t = _norm(s)
    if len(t) < n:
        return {t} if t else set()
    return {t[i:i + n] for i in range(len(t) - n + 1)}


def _detail_hit(kind: str, probe: str, out: str, out_grams: set) -> bool:
    """单条细节是否落进正文。

    判据是 2026-11-21 用 4 篇现成稿子标定出来的（n=3、阈值 0.30）：
    最早的 4-gram/0.25 + 地名整串匹配把大量**确实写进去的**改写判成遗漏
    （素材写「某某厂厂前区小平房」、正文写「厂前区的小平房」），覆盖率会系统性偏低，
    这个数字是给用户看的，不能这么撒谎。
    """
    p = _norm(probe)
    if not p:
        return True
    if kind == "person":
        return p in out
    if kind == "place":
        if p in out:
            return True
        # 地名允许省略前缀：只要末尾 2-4 字的地名核心词出现即算提到
        for L in range(min(4, len(p)), 1, -1):
            if p[-L:] in out:
                return True
        return False
    if kind == "quote":
        if p in out:
            return True
        segs = [s for s in re.split(r"[，。、；：！？…—\s]+", p) if len(s) >= 6]
        if not segs:
            return (p[:6] in out) if len(p) >= 6 else (p in out)
        hit = sum(1 for s in segs if s in out)
        return hit >= max(1, int(len(segs) * 0.6))
    if kind == "time":
        digits = re.findall(r"\d{2,4}", p)
        if digits:
            return all(d in out for d in digits[:2])
        # 无数字的时间说法（"上幼儿园时"）落到叙述重合度去判
    g = _grams(p)
    if not g:
        return True
    return len(g & out_grams) / len(g) >= 0.30


def detail_coverage(items: List[Dict[str, Any]], content: str) -> Dict[str, Any]:
    """反查正文覆盖了多少条细节。粗检，只为让「漏没漏」变成可看的数字。"""
    out = _norm(content)
    out_grams = _grams(content)
    missing = [it for it in items if not _detail_hit(it["kind"], it["probe"], out, out_grams)]
    total = len(items)
    hit = total - len(missing)
    return {
        "detail_total": total,
        "detail_hit": hit,
        "coverage": round(hit / total, 3) if total else 1.0,
        "missing_details": [
            {"id": it["id"], "kind": it["kind"], "text": it["text"][:80]} for it in missing
        ][:40],
    }



# ── 事实护栏（2026-12-14 B4）──────────────────────────────────────────
# 生成文本里的数字、年份、专名必须在素材里出现过；不在就是模型脑补。
_NUM_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:年|月|日|号|岁|年级|班|块|毛|分|斤|里|米|层|楼|个|条|张|台|辆|本|件|天|周|次|点)?")
_PROPER_RE = re.compile(
    r"[一-鿿]{2,6}(?:小学|中学|大学|附小|幼儿园|村|镇|县|市|省|区|路|街|巷|河|山|厂|公司|单位|医院|商场|市场|公园|车站)"
)


def _material_source_text(materials: List[Dict[str, Any]]) -> str:
    parts: List[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, str):
            parts.append(v)
        elif isinstance(v, (int, float)):
            parts.append(str(v))
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)

    walk(materials)
    return _norm("\n".join(parts))


def fact_violations(text: str, materials: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    """护栏检查：返回 {numbers, proper_nouns} 两类素材里没有的硬事实。"""
    src = _material_source_text(materials)
    out = _norm(text)
    bad_nums: List[str] = []
    for m in _NUM_RE.finditer(out):
        tok = _norm(m.group(0))
        pure = re.match(r"\d+(?:\.\d+)?", tok)
        if not pure:
            continue
        if pure.group(0) not in src and tok not in bad_nums:
            bad_nums.append(tok)
    bad_proper: List[str] = []
    for m in _PROPER_RE.finditer(out):
        tok = m.group(0)
        # 允许素材里只出现核心词（如「电厂」vs「某某电厂」）
        if tok not in src and tok[-3:] not in src and tok not in bad_proper:
            bad_proper.append(tok)
    # 术语表里的专名（旧名/规范名）若在正文出现但素材完全没有，也算
    try:
        from . import terms as _terms
        for t in _terms.load():
            if t and t in out and t not in src and t not in bad_proper:
                bad_proper.append(t)
    except Exception:
        pass
    return {"numbers": bad_nums[:20], "proper_nouns": bad_proper[:20]}


async def _next_version(session: AsyncSession, pair_id: int, doc_type: str, title: str) -> int:
    prev = (await session.execute(
        select(func.max(MemoirDoc.version)).where(
            MemoirDoc.pair_id == pair_id,
            MemoirDoc.doc_type == doc_type,
            MemoirDoc.title == title,
        )
    )).scalar()
    return int(prev or 0) + 1


async def _snapshot_for_doc(session: AsyncSession, pair_id: int, doc_id: str) -> None:
    """成文时把当时的关系图谱一起定格。

    快照是「锦上添花」：表还没建、数据为空、序列化出错，都不能让已经写好的正文失败。
    """
    try:
        from .graph import save_snapshot
        await save_snapshot(session, pair_id, doc_id=doc_id, note="成文自动留存")
    except Exception:
        try:
            await session.rollback()
        except Exception:
            pass


REPAIR_PROMPT = """下面是一篇已成稿的回忆录正文，还需要修一轮。会给你三类问题清单：

1) 遗漏的细节：素材里有、正文没写到的具体细节 —— 在合适位置补写进去，一条不漏；
2) 事实违规：正文里出现了素材中根本没有的数字/年份/人名/地名 —— 必须删掉或改回素材里的说法，严禁新增事实；
3) 禁词：正文里出现了禁用词/修辞句式 —— 改成平实的说法。

请只做「修补」这一件事：
- 在合适的位置插入句子，把遗漏的细节写进去；
- 不改动已有句子里的事实、数字、人名、时间，不重写已有段落；
- 不许新增素材之外的人、事、对话、景物、天气、心理活动；
- 保持原有文风、人称、段落顺序；
- 不要出现「呃」「嗯」「这个」「那个」「就是说」这类口述填充词。

只输出修好之后的完整正文，不要说明，不要标注改了哪里。"""


def _style_profile_error(scope: Optional[str]) -> str:
    if scope == "voice":
        return ("还没有「口述」画像：先在文笔画像页点「蒸馏·口述版」，"
                "或改用 style=personal（口述+书面融合）。")
    if scope == "text":
        return ("还没有「书面」画像：先上传一篇自己的日记/书信（文笔画像页可粘贴），"
                "再点「蒸馏·书面版」。")
    return "还没有文笔画像：先调 /style/distill 蒸馏一版，或改用 style=elegant/plain"


# ── 共用：文风解析 / 提示词拼装 / 分段 ────────────────────────────────

async def _prepare_style(
    session: AsyncSession, pair_id: int, style: str, use_style: bool
) -> Dict[str, Any]:
    """解析文风选项 + 取对应口径的画像。单章与整本共用，避免两处逻辑漂移。"""
    style_key = style if style in STYLE_META else "personal"
    meta = STYLE_META[style_key]
    is_writer = bool(meta.get("writer"))
    profile_scope: Optional[str] = meta.get("scope")
    hint = meta["hint"]
    block, used = "", None

    if profile_scope and use_style and not is_writer:
        from . import style as style_svc
        try:
            block, used = await style_svc.style_block(session, pair_id, scope=profile_scope)
        except Exception:
            block, used = "", None
        if not block and style_key == "personal":
            # 没有文笔画像（也没传过文字样品）：回退通用口述，不拦住成文。
            style_key, meta, profile_scope = "plain", STYLE_META["plain"], None
            hint = meta["hint"]
        elif not block:
            raise ValueError(_style_profile_error(profile_scope))

    if is_writer:
        hint = f"{hint}\n\n{WRITER_GUARD}"
    if block:
        hint = f"{hint}\n\n{block}"
    return {
        "style_key": style_key, "meta": meta, "label": meta["label"],
        "is_writer": is_writer, "hint": hint,
        "profile_block": block, "profile_scope": used,
    }


def _build_user_msg(
    hint: str,
    materials: List[Dict[str, Any]],
    items: List[Dict[str, Any]],
    *,
    segmented: bool = False,
    seg_index: int = 1,
    seg_total: int = 1,
    prev_tail: str = "",
) -> str:
    """拼一次的 user 消息。整本模式会带上「第几段 / 上一段结尾」。"""
    material_text = build_material_text(materials)
    msg = f"文风要求：{hint}\n\n素材（结构化条目）：\n{material_text}"
    if items:
        msg += (f"\n\n必须逐条覆盖的编号细节（共 {len(items)} 条，一条不能漏）：\n"
                + build_detail_text(items))
    if segmented:
        msg += (f"\n\n本次是整本的第 {seg_index}/{seg_total} 段，只写这一段素材里的事。"
                "接着往下写，不复述前情、不总结前情、不写结语。")
        if prev_tail.strip():
            msg += f"\n\n上一段结尾（只用于接续语感，不要重复其内容）：\n…{prev_tail.strip()}"
    msg += "\n\n请按时间顺序写成正文。"
    return msg


def plan_segments(materials: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """把素材切成若干段，用于长篇分段生成（单次输出装不下万字）。

    两个条件先到先切：每段事件数不超过 LONGFORM_EVENTS_PER_SEGMENT，
    或该段素材字数超过 LONGFORM_MATERIAL_PER_SEGMENT。
    """
    segs: List[List[Dict[str, Any]]] = []
    cur: List[Dict[str, Any]] = []
    chars = 0
    for m in materials:
        one = len(build_material_text([m]))
        if cur and (len(cur) >= LONGFORM_EVENTS_PER_SEGMENT
                    or chars + one > LONGFORM_MATERIAL_PER_SEGMENT):
            segs.append(cur)
            cur, chars = [], 0
        cur.append(m)
        chars += one
    if cur:
        segs.append(cur)
    return segs


async def _compose_segment(
    session: AsyncSession,
    pair_id: int,
    prompt: str,
    materials: List[Dict[str, Any]],
    *,
    hint: str,
    policy: Optional[str],
    job_id: Optional[str],
    segmented: bool = False,
    seg_index: int = 1,
    seg_total: int = 1,
    prev_tail: str = "",
    repair: bool = True,
) -> Dict[str, Any]:
    """写一段：调一次模型 → 清理填充词 → 反查细节 → 漏得多补写一轮。"""
    items = detail_items(materials)
    user_msg = _build_user_msg(hint, materials, items, segmented=segmented,
                               seg_index=seg_index, seg_total=seg_total, prev_tail=prev_tail)
    reply = await llm_chat(
        "compose",
        [{"role": "system", "content": prompt}, {"role": "user", "content": user_msg}],
        pair_id=pair_id, job_id=job_id, policy=policy,
        temperature=0.85, max_tokens=LONGFORM_MAX_TOKENS, session=session,
        model=COMPOSE_MODEL,
    )
    text, removed = clean_fillers(reply["text"] or "")
    repaired = False
    rep_tokens = None

    cov = detail_coverage(items, text)
    vio = fact_violations(text, materials)
    from .clean import BANNED as _BANNED
    banned = [w for w in _BANNED if w in text]
    # B4（2026-12-14）：覆盖率阈值 0.70→0.85；事实违规/禁词也触发一轮 repair
    need_repair = (cov["coverage"] < 0.85 or vio["numbers"] or vio["proper_nouns"] or banned)
    if repair and need_repair:
        try:
            miss = "\n".join(f"[{d['id']}] {d['text']}" for d in cov["missing_details"])
            problem = f"遗漏的细节：\n{miss or '（无）'}"
            if vio["numbers"] or vio["proper_nouns"]:
                problem += ("\n\n事实违规（素材中没有，必须删改）：\n"
                            + "、".join(vio["numbers"] + vio["proper_nouns"]))
            if banned:
                problem += "\n\n禁词（必须改掉）：\n" + "、".join(banned)
            rep = await llm_chat(
                "compose",
                [{"role": "system", "content": REPAIR_PROMPT},
                 {"role": "user", "content": f"{problem}\n\n现有正文：\n{text}"}],
                pair_id=pair_id, job_id=job_id, policy=policy,
                temperature=0.5, max_tokens=LONGFORM_MAX_TOKENS, session=session,
                model=COMPOSE_MODEL,
            )
            # 补写即便没被采纳，token 也已经花掉了，统计要算进去
            rep_tokens = rep.get("tokens")
            rep_text, _ = clean_fillers((rep.get("text") or "").strip())
            if rep_text:
                new_cov = detail_coverage(items, rep_text)
                new_vio = fact_violations(rep_text, materials)
                new_bad = len(new_vio["numbers"]) + len(new_vio["proper_nouns"])
                old_bad = len(vio["numbers"]) + len(vio["proper_nouns"])
                better_cov = new_cov["coverage"] > cov["coverage"]
                no_worse = (new_cov["coverage"] >= cov["coverage"] - 0.02
                            and new_bad <= old_bad)
                if (better_cov or (need_repair and no_worse and old_bad > 0)
                        or (better_cov and no_worse)) and len(rep_text) >= len(text) * 0.8:
                    text, cov, vio, repaired = rep_text, new_cov, new_vio, True
                    banned = [w for w in _BANNED if w in text]
        except Exception:
            pass  # 补写失败不影响主产物

    return {"text": text, "coverage": cov, "repaired": repaired,
            "violations": vio, "banned": banned,
            "filler_removed": removed, "reply": reply,
            "tokens": tokens_add(reply.get("tokens"), rep_tokens),
            "detail_total": cov["detail_total"], "detail_hit": cov["detail_hit"]}



async def generate_chapter(
    session: AsyncSession,
    pair_id: int,
    *,
    chapter: Optional[str] = None,
    event_ids: Optional[List[str]] = None,
    title: Optional[str] = None,
    style: str = "personal",
    word_count: Optional[int] = None,
    policy: Optional[str] = None,
    job_id: Optional[str] = None,
    use_style: bool = True,
    detail_level: str = "full",
) -> Dict[str, Any]:
    """写一段（一章）并落版。

    ⚠️ 2026-11-21 起**没有字数约束**：回忆录是要成长篇的，写多长由素材细节量决定。
    word_count 参数仅为兼容旧调用方保留，**不再生效**（返回值里 note 说明）。
    要写整本上万字请用 generate_longform（内部分段，避免单次输出装不下）。
    """
    if not LLM_ENABLED:
        raise RuntimeError(
            "回忆录成文默认关闭：需 owner 拍板后设置 MEMOIR_LLM_ENABLED=1。"
        )

    st = await _prepare_style(session, pair_id, style, use_style)

    materials = await _load_materials(session, pair_id, chapter=chapter, event_ids=event_ids)
    if not materials:
        raise ValueError("没有可用的 confirmed 事件（pending 事件不能进自传）")

    material_text = build_material_text(materials)
    material_chars = len(material_text)
    if len(materials) < MIN_EVENTS or material_chars < MIN_MATERIAL_CHARS:
        raise ValueError(
            f"素材太少，写不成章：只有 {len(materials)} 条事件（{material_chars} 字素材），"
            f"至少需要 {MIN_EVENTS} 条、{MIN_MATERIAL_CHARS} 字。"
            "素材不足时模型只能靠编细节凑字数，宁可不写——建议再补录几段这段往事的经过。"
        )

    title = _book_title(title, chapter, materials, st)
    prompt = _load_prompt("memoir_chapter.md", CHAPTER_PROMPT_FALLBACK)

    seg = await _compose_segment(
        session, pair_id, prompt, materials, hint=st["hint"],
        policy=policy, job_id=job_id, repair=True,
    )
    content = seg["text"]
    cov = seg["coverage"]

    version = await _next_version(session, pair_id, "chapter", title)
    doc = MemoirDoc(
        id=uuid.uuid4().hex,
        pair_id=pair_id,
        doc_type="chapter",
        title=title,
        content=content,
        word_count=len(content or ""),
        source_event_ids=[m["id"] for m in materials],
        version=version,
    )
    session.add(doc)
    await session.commit()
    await _snapshot_for_doc(session, pair_id, doc.id)

    return {
        "doc_id": doc.id,
        "version": version,
        "title": title,
        "word_count": doc.word_count,
        "material_chars": material_chars,
        "event_count": len(materials),
        "target_word_count": None,
        "word_count_note": "无字数约束：写多长由素材细节量决定"
                           + (f"（传入的 {int(word_count)} 字已忽略）" if word_count else ""),
        "source_event_ids": doc.source_event_ids,
        "style": st["style_key"],
        "style_label": st["label"],
        "detail_level": "full" if str(detail_level or "full").lower() != "normal" else "normal",
        "outline": build_outline(content),
        "repaired": seg["repaired"],
        "filler_removed": seg["filler_removed"],
        **cov,
        "style_applied": bool(st["profile_block"]),
        "profile_scope": st["profile_scope"],
        "lane": seg["reply"].get("lane"),
        "model": seg["reply"].get("model"),
        "fallback_from": seg["reply"].get("fallback_from"),
        "tokens": seg.get("tokens"),
        "token_label": tokens_label(seg.get("tokens"), seg["reply"].get("model")),
    }


def _book_title(
    title: Optional[str], chapter: Optional[str],
    materials: List[Dict[str, Any]], st: Dict[str, Any],
) -> str:
    """标题：显式传 > 章名 > 年代跨度；非默认文风挂短标签，方便在列表里区分。"""
    base = title or chapter
    if not base:
        years = sorted({m["year"] for m in materials if m.get("year")})
        if years and len(years) > 1 and years[0] != years[-1]:
            base = f"{years[0]}—{years[-1]}"
        elif years:
            base = f"{years[0]}年"
        else:
            base = "未署年代的一段"
    if st["style_key"] in ("elegant", "personal"):
        return base
    suffix = st["meta"].get("tag") or st["label"]
    return base if suffix in base else f"{base}（{suffix}）"


async def generate_longform(
    session: AsyncSession,
    pair_id: int,
    *,
    chapter: Optional[str] = None,
    event_ids: Optional[List[str]] = None,
    title: Optional[str] = None,
    style: str = "personal",
    policy: Optional[str] = None,
    job_id: Optional[str] = None,
    use_style: bool = True,
    progress_cb=None,
) -> Dict[str, Any]:
    """写整本（万字级）：素材切段 → 逐段生成 → 拼成一篇文章落版。

    为什么必须分段：
      1. 单次输出装不下上万字；
      2. 一次跑几分钟的 HTTP 请求会被 Cloudflare 空闲超时掐断（上传 502 同一个坑），
         所以整本生成走后台 job，这里只负责写，进度靠 progress_cb 回写。
    与 generate_chapter 的差别：会带「第 i/N 段 + 上一段结尾」，让各段接得上。
    """
    if not LLM_ENABLED:
        raise RuntimeError(
            "回忆录成文默认关闭：需 owner 拍板后设置 MEMOIR_LLM_ENABLED=1。"
        )

    st = await _prepare_style(session, pair_id, style, use_style)
    materials = await _load_materials(session, pair_id, chapter=chapter, event_ids=event_ids)
    if not materials:
        raise ValueError("没有可用的 confirmed 事件（pending 事件不能进自传）")

    material_chars = len(build_material_text(materials))
    if len(materials) < MIN_EVENTS or material_chars < MIN_MATERIAL_CHARS:
        raise ValueError(
            f"素材太少，写不成书：只有 {len(materials)} 条事件（{material_chars} 字素材），"
            f"至少需要 {MIN_EVENTS} 条、{MIN_MATERIAL_CHARS} 字。"
        )

    prompt = _load_prompt("memoir_chapter.md", CHAPTER_PROMPT_FALLBACK)
    segs = plan_segments(materials)
    whole_title = _book_title(title or "我的回忆录", chapter, materials, st)

    parts: List[str] = []
    prev_tail = ""
    hit = total = 0
    repaired_any = False
    removed_total = 0
    last_reply: Dict[str, Any] = {}
    tokens_total: Dict[str, int] = {}

    for i, seg_materials in enumerate(segs, 1):
        seg = await _compose_segment(
            session, pair_id, prompt, seg_materials, hint=st["hint"],
            policy=policy, job_id=job_id,
            segmented=len(segs) > 1, seg_index=i, seg_total=len(segs),
            prev_tail=prev_tail, repair=True,
        )
        parts.append(seg["text"])
        prev_tail = seg["text"][-400:]
        hit += seg["detail_hit"]
        total += seg["detail_total"]
        repaired_any = repaired_any or seg["repaired"]
        removed_total += seg["filler_removed"]
        last_reply = seg["reply"]
        tokens_total = tokens_add(tokens_total, seg.get("tokens"))
        if progress_cb:
            try:
                await progress_cb(int(i * 100 / len(segs)))
            except Exception:
                pass

    content = "\n\n".join(p.strip() for p in parts if p and p.strip())
    content, extra_removed = clean_fillers(content)
    removed_total += extra_removed

    version = await _next_version(session, pair_id, "chapter", whole_title)
    doc = MemoirDoc(
        id=uuid.uuid4().hex,
        pair_id=pair_id,
        doc_type="chapter",
        title=whole_title,
        content=content,
        word_count=len(content or ""),
        source_event_ids=[m["id"] for m in materials],
        version=version,
    )
    session.add(doc)
    await session.commit()
    await _snapshot_for_doc(session, pair_id, doc.id)

    return {
        "doc_id": doc.id, "version": version, "title": whole_title,
        "word_count": doc.word_count,
        "material_chars": material_chars,
        "event_count": len(materials),
        "segments": len(segs),
        "outline": build_outline(content),
        "target_word_count": None,
        "word_count_note": "无字数约束：写多长由素材细节量决定",
        "source_event_ids": doc.source_event_ids,
        "style": st["style_key"], "style_label": st["label"],
        "detail_total": total, "detail_hit": hit,
        "coverage": round(hit / total, 3) if total else 1.0,
        "missing_details": [],
        "repaired": repaired_any,
        "filler_removed": removed_total,
        "style_applied": bool(st["profile_block"]),
        "profile_scope": st["profile_scope"],
        "lane": last_reply.get("lane"),
        "model": last_reply.get("model"),
        "tokens": tokens_total,
        "token_label": tokens_label(tokens_total, last_reply.get("model")),
    }


async def assemble_full(session: AsyncSession, pair_id: int, *, title: str = "我的回忆录") -> Dict[str, Any]:
    """把各章最新版拼成全本（不再调 LLM，纯装配，零成本、可反复重跑）。"""
    rows = (await session.execute(
        select(MemoirDoc).where(MemoirDoc.pair_id == pair_id, MemoirDoc.doc_type == "chapter")
        .order_by(MemoirDoc.title, MemoirDoc.version)
    )).scalars().all()
    if not rows:
        raise ValueError("还没有任何章节稿，先生成章节")

    latest: Dict[str, MemoirDoc] = {}
    for d in rows:
        latest[d.title] = d   # 按 version 升序遍历，最后即最新

    parts, event_ids = [], []
    for t, d in latest.items():
        parts.append(f"## {t}\n\n{(d.content or '').strip()}")
        event_ids.extend(d.source_event_ids or [])

    content = f"# {title}\n\n" + "\n\n".join(parts)
    version = await _next_version(session, pair_id, "full_autobiography", title)
    doc = MemoirDoc(
        id=uuid.uuid4().hex,
        pair_id=pair_id,
        doc_type="full_autobiography",
        title=title,
        content=content,
        word_count=len(content),
        source_event_ids=sorted(set(event_ids)),
        version=version,
    )
    session.add(doc)
    await session.commit()
    await _snapshot_for_doc(session, pair_id, doc.id)
    return {"doc_id": doc.id, "version": version, "chapters": len(latest),
            "word_count": doc.word_count, "source_events": len(doc.source_event_ids)}


async def list_docs(
    session: AsyncSession, pair_id: int, *,
    doc_type: Optional[str] = None, scope: str = "all",
) -> List[Dict[str, Any]]:
    """scope: all=全部版本 / latest=每个标题只留最新版 / history=只看旧版。"""
    q = select(MemoirDoc).where(MemoirDoc.pair_id == pair_id)
    if doc_type:
        q = q.where(MemoirDoc.doc_type == doc_type)
    q = q.order_by(MemoirDoc.created_at.desc())
    docs = (await session.execute(q)).scalars().all()

    if scope in ("latest", "history"):
        best: Dict[tuple, Any] = {}
        for d in docs:
            key = (d.doc_type, d.title or "")
            cur = best.get(key)
            if cur is None or (d.version or 0) > (cur.version or 0):
                best[key] = d
        latest_ids = {d.id for d in best.values()}
        if scope == "latest":
            docs = [d for d in docs if d.id in latest_ids]
        else:
            docs = [d for d in docs if d.id not in latest_ids]

    return [
        {"id": d.id, "doc_type": d.doc_type, "title": d.title, "version": d.version,
         "word_count": d.word_count, "reviewed": bool(d.reviewed),
         "source_event_count": len(d.source_event_ids or []),
         "created_at": d.created_at.isoformat() if d.created_at else None}
        for d in docs
    ]


async def get_doc(session: AsyncSession, doc_id: str) -> Optional[Dict[str, Any]]:
    d = (await session.execute(select(MemoirDoc).where(MemoirDoc.id == doc_id))).scalar_one_or_none()
    if not d:
        return None
    return {
        "id": d.id, "pair_id": d.pair_id, "doc_type": d.doc_type, "title": d.title,
        "content": d.content, "content_path": d.content_path, "version": d.version,
        "word_count": d.word_count, "reviewed": bool(d.reviewed),
        "source_event_ids": d.source_event_ids or [],
        "outline": build_outline(d.content),
        "created_at": d.created_at.isoformat() if d.created_at else None,
    }
