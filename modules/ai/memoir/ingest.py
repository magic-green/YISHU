"""回忆录抽取入库 · 转写稿 → 结构化事件/人物/地点

三层结构，故意把「模型输出」和「可信数据」隔开：

    ① LLM 抽取（extract_with_llm）  —— 不可信，一定有幻觉
    ② 校验层（validate_extraction） —— 纯函数、可离线单测，幻觉在这里被过滤
    ③ 事务写入（persist_extraction） —— 只写校验通过的数据

🔴 三条铁律（对应 specs/memoir-database.md 第六节坑 3/4）：
    1. quote 必须在原文里能 str.find() 命中，否则整条丢弃——这是唯一能机器验的防幻觉闸门
    2. 年份越界（不在 1900~今年）一律置 NULL + precision=fuzzy
    3. 人物关系 / 身份 / 情绪抽不出来就留空，绝不编
🔴 2026-11-27 用户改口径（时间）：没有口述年份的事件**要按语义换算发生时间**
    （「小学三年级」「二十岁那年」），精确不了就给区间；规则在 time_infer.py，
    抽取 prompt 只负责给出线索，最终年份由校验层确定性推断并标「约」。

默认不联网：需要显式设置 MEMOIR_EXTRACT_ENABLED=1 才允许调 LLM（D1 待 owner 拍板）。
"""
import json
import os
import re
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import (
    MemoirEvent,
    MemoirEventPerson,
    MemoirEventRecording,
    MemoirPerson,
    MemoirPlace,
    MemoirRecording,
)

# ── 开关（单一事实源在 lane.py）──────────────────────────────────────────
from .lane import LLM_ENABLED, chat as llm_chat  # noqa: E402
from . import topics as topics_svc  # noqa: E402
from . import time_infer  # noqa: E402
from . import person_names  # noqa: E402（方案 A：群体展开 + 唯一亲属归一）

EXTRACT_ENABLED = LLM_ENABLED          # 兼容旧变量名（router / CLI 引用这个）

# 单次送模型的字数上限：超长分段，避免丢尾。
# 🔴 2026-12-01 从 6000 降到 1600 —— 这不是调优，是修 bug：
#   4276 字那段（30 分钟录音）一次喂进去，模型输出 JSON 到 4000 tokens 被硬截断
#   （`completion_tokens` 正好 4000），`_parse_json` 找不到配对的花括号，
#   静默返回 {}，于是 raw_events=0、created=0，任务却标 done —— 手机上点
#   「更新记忆」转完圈什么也没多出来。字数越多产的事件越多、JSON 越长，
#   1600 字一块约出 8~14 件事，输出稳定在 3k tokens 以内。
MAX_CHARS_PER_CALL = 1600
# 单次调用的输出上限。DeepSeek 系上限 8192，给足余量（原 4000 就是被它卡死的）。
EXTRACT_MAX_TOKENS = 8000
# 单条转写稿最多产出的事件数（防模型刷条目）
# 🔴 2026-12-01 从 40 提到 60：30 分钟口述实测就是 41~42 件（黄河牌彩电那段），
#   卡 40 会把结尾的一两件事直接砍掉 —— 那是真实讲过的内容，不该因为防刷而丢。
#   分成 1600 字小块后，一块正常只出 8~14 件，刷条目的风险本来就没了。
MAX_EVENTS_PER_RECORDING = 60

TIME_PRECISIONS = ("day", "month", "season", "year", "decade", "range", "fuzzy")

# 自称别名：模型常把「我」当人物抽出来，会与图谱中心的 ego「我」重复。
# 本人是中心节点，不该再作为人物出现（否则图上出现两个「我」，人物数也多算一个）。
SELF_ALIASES = {
    "我", "本人", "自己", "俺", "咱", "我本人", "我自己", "本人自己",
    "作者", "口述人", "讲述人", "老人", "我这个人",
}


# =======================================================================
# ① 转写稿解析
# =======================================================================

_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.S)
# 原始转写（可信，可直接抽取）
_RAW_SECTION = re.compile(
    r"^##\s*(原文转录|原文|转写|口述原文|逐字稿)\s*$(.*?)(?=^##\s|\Z)", re.S | re.M)
# 二道加工的"转写存档"（模型已摘要过，原文已丢失 —— 只能降级使用）
_ARCHIVE_SECTION = re.compile(
    r"^##\s*(转写存档|存档|精修|摘要)\s*$(.*?)(?=^##\s|\Z)", re.S | re.M)


def read_transcript(path: str) -> Tuple[Dict[str, Any], str]:
    """读转写稿，拆出 frontmatter 元信息 + 正文。

    兼容两种转写稿格式：
        A 原始转写（56 份）—— `## 原文转录` 段，逐字稿，可直接抽取
        B 转写存档（184 份）—— `## 转写存档` 段，**已被上一环节 LLM 摘要过**，
           原文不可回溯，只能降级使用

    结果里的 `_section` / `_is_archive` 供上层决定是否可信（存档稿默认不参与抽取）。
    """
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        raw = f.read()

    meta: Dict[str, Any] = {"_section": None, "_is_archive": False}
    m = _FRONTMATTER.match(raw)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
        raw = raw[m.end():]

    sec = _RAW_SECTION.search(raw)
    if sec:
        meta["_section"] = sec.group(1)
        body = sec.group(2)
    else:
        sec = _ARCHIVE_SECTION.search(raw)
        if sec:
            meta["_section"] = sec.group(1)
            meta["_is_archive"] = True
            body = sec.group(2)
        else:
            body = raw

    # 去掉 markdown 标题行残留
    body = "\n".join(ln for ln in body.splitlines() if not ln.strip().startswith("#")).strip()
    return meta, body


# =======================================================================
# ② 校验层（纯函数，可离线测试）
# =======================================================================

def _salvage_events(t: str) -> List[Dict[str, Any]]:
    """从**被截断**的 JSON 里救回已经写完的事件对象。

    背景（2026-12-01）：模型输出被 max_tokens 硬切时，末尾那个事件是半截的，
    整体 `json.loads` 必失败。但前面几十条事件是完整的 —— 全丢掉等于白跑一次
    （30 分钟录音 8220 tokens 换回 0 条事件，用户那边看到的就是「点了没反应」）。
    这里按花括号配平（尊重字符串里的引号与转义）逐个切出 `{...}`，
    能解析一条就救一条，解析不了的直接跳。
    """
    i = t.find('"events"')
    if i < 0:
        i = t.find("[")
    else:
        i = t.find("[", i)
    if i < 0:
        return []

    out: List[Dict[str, Any]] = []
    depth = 0
    start = -1
    in_str = False
    esc = False
    for j in range(i + 1, len(t)):
        ch = t[j]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = j
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    try:
                        obj = json.loads(t[start:j + 1])
                        if isinstance(obj, dict):
                            out.append(obj)
                    except Exception:
                        pass
                    start = -1
        elif ch == "]" and depth == 0:
            break
    return out


def _parse_json(text: str) -> Dict[str, Any]:
    """从模型输出里抠 JSON（容忍 ```json 围栏、前后废话、以及**被截断**的尾巴）。"""
    if not text:
        return {}
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    start, end = t.find("{"), t.rfind("}")
    if start < 0:
        return {}
    if end > start:
        try:
            return json.loads(t[start:end + 1])
        except Exception:
            pass
    # 整体解析不通 → 大概是输出被 max_tokens 截断了，逐条救
    saved = _salvage_events(t[start:])
    if saved:
        return {"events": saved, "_salvaged": True}
    return {}


def _norm_year(v: Any, now_year: int) -> Optional[int]:
    """年份校验：越界/非数字一律 None（不猜）。"""
    if v is None or v == "":
        return None
    try:
        y = int(str(v).strip()[:4])
    except Exception:
        return None
    if 1900 <= y <= now_year:
        return y
    return None


def _build_time_display(time_raw: Optional[str], y0: Optional[int], y1: Optional[int],
                        precision: str, source: str, confidence: Optional[str]) -> str:
    """方案 B.2：由结构化字段拼展示文本，不读 time_label 的后缀。

    stated → 原话（若有年份且原话没写，补年份）；inferred → 原话 +（约…）。
    读取方切到这个字段后才有稳定的「约」标识，不受 time_label 双写/停写影响。
    """
    raw = (time_raw or "").strip()
    if source == "none" or (y0 is None and y1 is None):
        return raw
    if source == "stated":
        if y0 and y1 and y1 != y0:
            span = f"{y0}–{y1}年"
            return span if not raw or span in raw else f"{raw}（{span}）"
        if y0 and str(y0) not in raw:
            return f"{raw}{y0}年" if raw else f"{y0}年"
        return raw
    # inferred：按精度标「约」
    if y0 is not None and y1 is not None and y1 != y0:
        approx = f"约{y0}–{y1}年"
    elif y0 is not None:
        approx = f"约{y0}年"
    else:
        approx = "约"
    return f"{raw}（{approx}）" if raw else approx


_QUOTE_STRIP = re.compile(r"[\s，。！？、,.!?…—\-~\"'“”‘’：:；;()（）《》【】\[\]]")


def _norm_with_map(s: str) -> Tuple[str, List[int]]:
    chars: List[str] = []
    idx: List[int] = []
    for i, ch in enumerate(s or ""):
        if not _QUOTE_STRIP.match(ch):
            chars.append(ch)
            idx.append(i)
    return "".join(chars), idx


def _locate_quote(quote: str, transcript: str) -> Tuple[int, bool]:
    """B7：quote 校验容忍标点/省略号差异，返回 (原文偏移, 是否宽松命中)。"""
    off = transcript.find(quote)
    if off >= 0:
        return off, False
    nq, _ = _norm_with_map(quote)
    if not nq:
        return -1, False
    nt, imap = _norm_with_map(transcript)
    p = nt.find(nq)
    if p >= 0:
        return imap[p], True
    return -1, False


def _dedup_grams(s: str) -> set:
    s = _QUOTE_STRIP.sub("", s or "")
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _dedup_containment(a: str, b: str) -> float:
    """包含系数：短文本有多少二元组落在长文本里（改写只改措辞时比 Jaccard 稳）。"""
    ga, gb = _dedup_grams(a), _dedup_grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / min(len(ga), len(gb))


def _is_duplicate_event(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """两条事件是否在讲同一件事（确定性去重，不依赖模型二遍审计）。

    2026-12-15：同一条录音被抽成两批（25 条里 12 条是同一件事的两种说法），
    审计 prompt 虽然写了「去重」，模型并不保证执行。这里用可复算的判据：
      1) 原话跨度重叠 ≥50%，且摘要或正文至少一边高度相似；
      2) 原话偏移相差 ≤80 字，且正文高度相似（同一句话被拆成两条）。
    """
    oa, ob = a.get("quote_offset"), b.get("quote_offset")
    qa, qb = a.get("original_quote") or "", b.get("original_quote") or ""
    span = 0.0
    if isinstance(oa, int) and isinstance(ob, int) and qa and qb:
        ea, eb = oa + len(qa), ob + len(qb)
        overlap = min(ea, eb) - max(oa, ob)
        if overlap > 0:
            span = overlap / max(1, min(len(qa), len(qb)))
    s = _dedup_containment(a.get("summary") or "", b.get("summary") or "")
    ca = a.get("content") or a.get("summary") or ""
    cb = b.get("content") or b.get("summary") or ""
    c = _dedup_containment(ca, cb)
    if span >= 0.5 and (s >= 0.5 or c >= 0.65):
        return True
    if isinstance(oa, int) and isinstance(ob, int) and abs(oa - ob) <= 80 and c >= 0.65:
        return True
    return False


def _join_distinct(a: Optional[str], b: Optional[str]) -> Optional[str]:
    a, b = (a or "").strip(), (b or "").strip()
    if not a:
        return b or None
    if not b or b in a:
        return a
    if a in b:
        return b
    return a + "\n\n" + b


def _merge_duplicate_into(keep: Dict[str, Any], dup: Dict[str, Any]) -> None:
    """把重复事件的独有信息并进保留项（与 merge.merge_events 同口径）。"""
    keep["content"] = _join_distinct(keep.get("content"), dup.get("content"))
    keep["original_quote"] = _join_distinct(
        keep.get("original_quote"), dup.get("original_quote"))
    if len(dup.get("summary") or "") > len(keep.get("summary") or ""):
        keep["summary"] = dup["summary"]
    for f in ("emotion", "chapter", "story_title", "time_label", "time_raw",
              "year_start", "year_end", "month_start", "time_precision",
              "time_source", "time_confidence", "kind", "place"):
        if keep.get(f) in (None, "") and dup.get(f) not in (None, ""):
            keep[f] = dup[f]
    oa, ob = keep.get("quote_offset"), dup.get("quote_offset")
    if isinstance(ob, int) and (not isinstance(oa, int) or ob < oa):
        keep["quote_offset"] = ob
    seen = {(p.get("name"), p.get("relation")) for p in (keep.get("people") or [])}
    for p in (dup.get("people") or []):
        key = (p.get("name"), p.get("relation"))
        if key not in seen:
            keep.setdefault("people", []).append(p)
            seen.add(key)


def dedupe_events(events: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    """同一批抽出的事件里合并重复项；保留首次出现的那条，返回 (列表, 合并数)。"""
    kept: List[Dict[str, Any]] = []
    merged = 0
    for ev in events:
        hit = next((k for k in kept if _is_duplicate_event(k, ev)), None)
        if hit is not None:
            _merge_duplicate_into(hit, ev)
            merged += 1
        else:
            kept.append(ev)
    return kept, merged


def validate_extraction(
    raw: Dict[str, Any],
    transcript_text: str,
    *,
    now_year: Optional[int] = None,
    birth: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """把 LLM 原始输出过滤成可入库的事件列表。

    返回 (events, stats)。stats 里的 dropped_* 用于验收与调 prompt，
    不做静默丢弃——每一条丢弃都要能说出原因。
    """
    now_year = now_year or datetime.now().year
    stats = {
        "raw_events": 0, "kept": 0,
        "dropped_no_quote": 0,      # 没给原话
        "dropped_quote_mismatch": 0,  # 原话在原文里找不到（幻觉主要出口）
        "dropped_no_summary": 0,
        "year_nulled": 0,           # 年份越界被置空
        "time_inferred": 0,         # 按语义推断出发生时间（2026-11-27）
        "time_anchor_propagated": 0,  # B7：同年锚点传播
        "time_conflict": 0,         # B7：年份与原文/锚点冲突
        "quote_tolerant": 0,        # B7：标点/省略号差异宽松命中
        "people_dropped": 0,
        "deduped": 0,               # 同批重复事件被并入保留项
    }

    out: List[Dict[str, Any]] = []
    events = raw.get("events") or []
    if not isinstance(events, list):
        return out, stats

    for item in events:
        if not isinstance(item, dict):
            continue
        stats["raw_events"] += 1
        if len(out) >= MAX_EVENTS_PER_RECORDING:
            break

        summary = (item.get("summary") or "").strip()
        if not summary:
            stats["dropped_no_summary"] += 1
            continue

        quote = (item.get("quote") or item.get("original_quote") or "").strip()
        if not quote:
            stats["dropped_no_quote"] += 1
            continue

        offset, tolerant = _locate_quote(quote, transcript_text)
        if offset < 0:
            # 模型改写了原话 —— 这是最典型的幻觉，直接丢
            stats["dropped_quote_mismatch"] += 1
            continue
        if tolerant:
            stats["quote_tolerant"] += 1

        year_start = _norm_year(item.get("year_start"), now_year)
        year_end = _norm_year(item.get("year_end"), now_year)
        time_label = (item.get("time_label") or "").strip()[:90]
        # 方案 B：原话只存 time_raw；time_label 暂保留后缀双写（兼容旧读取方）
        time_raw = time_label or None
        time_source = "none"
        time_confidence = None
        month_start = None
        precision = "fuzzy"
        if item.get("year_start") not in (None, "") and year_start is None:
            stats["year_nulled"] += 1
        if year_start is None:
            # 2026-11-27 用户要求：没有口述年份的事件按语义分配发生时间。
            # 只在有年龄/年级/学段/年代线索时换算，精确不了给区间，并标「约」。
            guess = time_infer.infer_time_from_parts(
                time_label, summary, item.get("content"), birth=birth, now_year=now_year
            )
            if guess:
                year_start = guess["year_start"]
                year_end = guess["year_end"]
                precision = guess["time_precision"]
                suffix = guess["time_label_suffix"]
                time_label = (f"{time_label}（{suffix}）" if time_label else suffix)[:90]
                time_source = guess.get("time_source") or "inferred"
                time_confidence = guess.get("time_confidence") or "low"
                stats["time_inferred"] += 1
        else:
            time_source = "stated"
            time_confidence = "high"
            if year_end is not None and year_end < year_start:
                year_end = year_start
            precision = (item.get("time_precision") or "year").strip().lower()
            if precision not in TIME_PRECISIONS:
                precision = "year"
            try:
                month_start = int(item.get("month_start"))
                if not 1 <= month_start <= 12:
                    month_start = None
            except Exception:
                month_start = None
            # 🔴 不变量：有月/日的事件不该是区间或年代精度（方案 B.3）
            if month_start is not None and precision in ("range", "decade", "fuzzy"):
                precision = "month"
                year_end = year_start

        people: List[Dict[str, Any]] = []
        for p in (item.get("people") or []):
            if isinstance(p, str):
                p = {"raw_name": p, "name": p}
            raw_name = (p.get("raw_name") or "").strip() if isinstance(p, dict) else ""
            appellation = (p.get("appellation") or "").strip() if isinstance(p, dict) else ""
            name = (p.get("name") or "").strip() if isinstance(p, dict) else ""
            name = name or appellation or raw_name
            raw_name = raw_name or name
            if not name or len(name) > 40:
                stats["people_dropped"] += 1
                continue
            # 「我」这类自称不建人物：本人由图谱中心节点 ego 表示
            if name in SELF_ALIASES:
                stats["people_dropped"] += 1
                continue
            people.append({
                "name": name,
                "raw_name": raw_name if raw_name != name else None,
                "appellation": appellation or None,
                "relation": (p.get("relation") or appellation or "").strip() or None,
                "role": (p.get("role") or "").strip() or None,
                "is_primary": 1 if p.get("is_primary") else 0,
            })

        # 方案 C：kind 不合法降级 episode，绝不因此丢整条事件
        kind = (item.get("kind") or "").strip().lower()
        if kind not in ("episode", "habit", "setting"):
            kind = "episode"

        out.append({
            "time_label": time_label or None,
            "time_raw": time_raw,
            "time_source": time_source,
            "time_confidence": time_confidence,
            "kind": kind,
            "year_start": year_start,
            "year_end": year_end,
            "month_start": month_start,
            "time_precision": precision,
            # time_display 供新读取方切换：始终由原始字段拼，不依赖 time_label 后缀
            "time_display": _build_time_display(time_raw, year_start, year_end, precision,
                                                time_source, time_confidence),
            "place": (item.get("place") or "").strip()[:180] or None,
            "summary": summary[:280],
            "content": (item.get("content") or "").strip() or None,
            "original_quote": quote,
            "quote_offset": offset,
            "emotion": (item.get("emotion") or "").strip()[:180] or None,
            "chapter": (item.get("chapter") or "").strip()[:40] or None,
            # topic 必须是闭集里的那 8 个；归不进去就落「其他」，绝不让模型自造类别
            "topic": topics_svc.normalize(item.get("topic")),
            # story 只是本批内的分组键，落库前会换成 story_id（见下方 _assign_story_ids）
            "story_title": (item.get("story") or item.get("story_title") or "").strip()[:60] or None,
            "people": people,
        })

    out, deduped = dedupe_events(out)
    stats["deduped"] = deduped
    _resolve_time_anchors(out, stats)
    _assign_story_ids(out)
    stats["kept"] = len(out)
    return out, stats


def _resolve_time_anchors(events: List[Dict[str, Any]], stats: Dict[str, Any]) -> None:
    """B7：同一条录音内只有一个明确年份锚点时，把没时间的条目传播成「约同年」；
    原文写了年份但与落库年份区间对不上的，标 time_conflict（落库 status=conflict）。"""
    stated = [ev.get("year_start") for ev in events
              if ev.get("time_source") == "stated" and isinstance(ev.get("year_start"), int)]
    if stated and len(set(stated)) == 1:
        y = stated[0]
        for ev in events:
            if ev.get("year_start") is None:
                ev["year_start"] = y
                ev["year_end"] = y
                ev["time_precision"] = "year"
                ev["time_source"] = "anchor"
                ev["time_confidence"] = "low"
                ev["time_label"] = (f"{ev['time_label']}（约同年）"
                                    if ev.get("time_label") else "约同年")
                ev["time_display"] = _build_time_display(
                    ev.get("time_raw"), y, y, "year", "anchor", "low")
                stats["time_anchor_propagated"] += 1
    for ev in events:
        m = re.search(r"(?:19|20)\d{2}", ev.get("time_raw") or "")
        conflict = False
        if m and ev.get("year_start") is not None:
            yr = int(m.group(0))
            y0 = ev["year_start"]
            y1 = ev.get("year_end") or y0
            if not (min(y0, y1) <= yr <= max(y0, y1)):
                conflict = True
        ev["time_conflict"] = conflict
        if conflict:
            stats["time_conflict"] += 1


def _title_sim(a: str, b: str) -> float:
    """故事线标题的字符二元组 Jaccard（B7：相近标题聚类，不用字面完全相同）。"""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    A = {a[i:i + 2] for i in range(len(a) - 1)} or {a}
    B = {b[i:i + 2] for i in range(len(b) - 1)} or {b}
    return len(A & B) / len(A | B)


def _assign_story_ids(events: List[Dict[str, Any]]) -> None:
    """把同一批里 story_title 相同或高度相似的几条串成一条故事线。

    为什么按批（=同一条录音）而不跨录音合并：同一个人在不同时候讲同一段往事，
    措辞不一样，机器合并很容易把两件事硬凑成一件；宁可分成两条故事，也不许串错。

    只有 ≥2 条才留故事线：单独一条本来就是一个事件，再给它挂个「故事线」名字，
    APP 里每行都会多出一句重复的标题，纯噪声。所以单条的把 story_title 清回 None。
    """
    groups: List[Dict[str, Any]] = []
    for ev in events:
        title = (ev.get("story_title") or "").strip()
        if not title:
            ev["story_id"] = None
            continue
        best, best_s = None, 0.0
        for g in groups:
            s = max(_title_sim(title, t) for t in g["titles"])
            if s > best_s:
                best, best_s = g, s
        if best is not None and best_s >= 0.5:
            best["members"].append(ev)
            best["titles"].add(title)
        else:
            groups.append({"titles": {title}, "members": [ev]})
    for g in groups:
        members = g["members"]
        if len(members) < 2:
            members[0]["story_title"] = None
            members[0]["story_id"] = None
            continue
        sid = uuid.uuid4().hex
        # 统一成组内最常见的标题（近似标题聚类后避免同组几个写法）
        counts: Dict[str, int] = {}
        for ev in members:
            t = ev.get("story_title") or ""
            counts[t] = counts.get(t, 0) + 1
        canon_title = max(counts, key=counts.get)
        for ev in members:
            ev["story_id"] = sid
            ev["story_title"] = canon_title


# =======================================================================
# ③ LLM 抽取
# =======================================================================

EXTRACT_PROMPT_FALLBACK = """你是口述史整理助手。用户会给你一段第一人称口述的转写原文。

请抽取其中的人生事件，输出 JSON：
{"events":[{"time_label":"原文的时间表述","year_start":1985,"year_end":null,"month_start":null,
  "time_precision":"year","place":"地点","summary":"一句话概括","content":"详细经过",
  "quote":"原文中支撑该事件的一整句，逐字复制","emotion":"当时情绪","chapter":"童年/求学/工作/成家/晚年",
  "topic":"见主题清单，只能原样挑一个","story":"这一段往事的短名，同一件事的几条要逐字相同",
  "people":[{"name":"规范名","raw_name":"原文称呼","appellation":"称谓","relation":"与本人关系","role":"当事人/见证人","is_primary":true}]}]}

硬性要求：
1. quote 必须逐字摘抄原文中的一整句，禁止改写、拼接、缩略——程序会校验，找不到就整条丢弃。
2. 原文没说年份但有年龄/年级/学段线索（如「小学三年级」「二十岁那年」），按出生年锚点换算填 year_start；精确不了就填 year_start/year_end 区间、precision=range。完全没时间线索才填 null，禁止凭空猜。
3. 原文没提到的人物关系、身份、情绪，不要补。
4. summary / content 里口述人本人一律写「我」，不许改写成「他 / 她 / 姓名」；这是第一人称口述。
5. 只输出 JSON。"""


def _load_prompt() -> str:
    from pathlib import Path
    p = Path(__file__).resolve().parent.parent / "prompts" / "memoir_extract.md"
    try:
        text = p.read_text(encoding="utf-8").strip()
        return text or EXTRACT_PROMPT_FALLBACK
    except Exception:
        return EXTRACT_PROMPT_FALLBACK


def _time_prompt_block() -> str:
    """把出生年锚点 + 换算规则注入抽取提示词，让模型也给出语义时间线索。"""
    b = time_infer.birth_year()
    return (
        f"【发生时间换算】口述人出生于 {b} 年。"
        "原文没说年份但有年龄/年级/学段线索时，在 year_start / year_end 填换算后的年份："
        f"「{b+8}年我八岁」「小学三年级」这类按年龄换算（小学一年级约6岁，每高一年级加一岁）；"
        f"只说「小学」填 {b+6} 与 {b+12} 作区间，time_precision=range；"
        "「二十岁那年」按出生年加 20。"
        "time_label 保留原文说法，不要把换算年份写进 time_label——程序会另标「约」。"
        "原文既没年份也没任何时间线索时，year_start/year_end 仍填 null，禁止凭空猜。"
    )


_SENT_END = "。！？!?…；;"


def _split_chunks(text: str, limit: int = MAX_CHARS_PER_CALL) -> List[str]:
    """按**句子边界**切块，硬切会把一句话劈成两半，模型抽出来的 quote 就对不上原文。

    优先在句末标点/换行处断开；一个超长句（转写稿没标点时整段就是一句）
    才退化成硬切，保证不超 limit。
    """
    text = text.strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]

    chunks: List[str] = []
    buf = ""
    for line in text.splitlines(keepends=True):
        # 先按行累加；行内再按句末标点细分
        pieces = [line] if len(line) <= limit else []
        if not pieces:
            seg = ""
            for ch in line:
                seg += ch
                if ch in _SENT_END and len(seg) >= limit // 3:
                    pieces.append(seg)
                    seg = ""
            if seg:
                pieces.append(seg)
        for p in pieces:
            while len(p) > limit:          # 单句仍超长 → 硬切
                if buf:
                    chunks.append(buf)
                    buf = ""
                chunks.append(p[:limit])
                p = p[limit:]
            if len(buf) + len(p) > limit:
                if buf.strip():
                    chunks.append(buf)
                buf = p
            else:
                buf += p
    if buf.strip():
        chunks.append(buf)
    return [c for c in chunks if c.strip()]


async def _extract_chunk(chunk: str, *, pair_id, job_id, policy, session) -> Dict[str, Any]:
    """抽一块，返回 {events, lane, truncated}。输出被截断时对半再试一次。"""
    reply = await llm_chat(
        "extract",
        [
            {"role": "system", "content": (
                _load_prompt() + "\n\n" + topics_svc.prompt_block()
                + "\n\n" + _time_prompt_block()
            )},
            {"role": "user", "content": chunk},
        ],
        pair_id=pair_id, job_id=job_id, policy=policy,
        temperature=0.2, max_tokens=EXTRACT_MAX_TOKENS, session=session,
        model="deepseek-chat",
    )
    parsed = _parse_json(reply["text"])
    events = parsed.get("events") or []
    # 被截断的表现：finish_reason=length（新版 lane 会带出来）或救回时打了标记
    truncated = bool(reply.get("truncated")) or bool(parsed.get("_salvaged"))
    lane = {k: reply.get(k) for k in
            ("lane", "model", "latency_ms", "fallback_from", "tokens")}
    return {"events": events, "lane": lane, "truncated": truncated}


AUDIT_PROMPT = """你在给口述史抽取结果做第二遍审计。输入是转写原文和第一遍抽出的事件 JSON。
只做三件事：
1. 补漏：原文里明确讲了、但事件列表漏掉的事，补成事件（字段格式同第一遍）。
2. 去重：同一件事被拆成多条或重复的，合并成一条。
3. 修正 quote：quote 必须是原文里逐字存在的一整句；有改写、缩略、标点差异的，按原文改回。
不要新增原文没有的事实，不要编年份，不要改主题闭集。输出完整 {"events":[...]}，只输出 JSON。"""


async def _audit_chunk(
    chunk: str, events: List[Dict[str, Any]], *,
    pair_id, job_id, policy, session,
) -> List[Dict[str, Any]]:
    """B7 二遍审计：补遗漏 / 去重复 / 修正 quote。失败则保留第一遍结果。"""
    try:
        reply = await llm_chat(
            "extract",
            [
                {"role": "system", "content": (
                    AUDIT_PROMPT + "\n\n" + topics_svc.prompt_block()
                    + "\n\n" + _time_prompt_block()
                )},
                {"role": "user", "content": (
                    chunk + "\n\n【第一遍事件】\n"
                    + json.dumps({"events": events}, ensure_ascii=False)
                )},
            ],
            pair_id=pair_id, job_id=job_id, policy=policy,
            temperature=0.1, max_tokens=EXTRACT_MAX_TOKENS, session=session,
            model="deepseek-chat",
        )
        parsed = _parse_json(reply["text"])
        evs = parsed.get("events")
        if isinstance(evs, list) and evs:
            return evs
    except Exception as e:
        print(f"[MemoirIngest] audit chunk 失败，保留第一遍：{type(e).__name__}: {e}")
    return events


async def extract_with_llm(
    transcript_text: str,
    *,
    pair_id: Optional[int] = None,
    job_id: Optional[str] = None,
    policy: Optional[str] = None,
    session: Optional[AsyncSession] = None,
) -> Dict[str, Any]:
    """调 LLM 抽事件。选路/降级/留痕全交给 lane.chat。"""
    if not LLM_ENABLED:
        raise RuntimeError(
            "回忆录抽取默认关闭：需 owner 拍板 D1（云端/本地）后设置 "
            "MEMOIR_LLM_ENABLED=1 才允许把口述原文送模型。"
        )

    results: List[Dict[str, Any]] = []
    used_lanes: List[Dict[str, Any]] = []
    text = transcript_text.strip()
    chunks = _split_chunks(text) or [""]
    salvaged = 0
    audited = 0

    pending = list(chunks)
    while pending:
        chunk = pending.pop(0)
        if len(chunk.strip()) < 20:
            continue
        r = await _extract_chunk(chunk, pair_id=pair_id, job_id=job_id,
                                 policy=policy, session=session)
        used_lanes.append(r["lane"])
        evs = r["events"]
        if r["truncated"] and len(chunk.strip()) > 400:
            salvaged += 1
            # 截断了就把块对半再跑一次，把没出完的尾巴补回来（只允许再分一层）。
            # 这一遍的残缺结果直接丢弃：两半重新抽会把前半段事件再入库一遍。
            mid = len(chunk) // 2
            cut = max(chunk.rfind(c, 0, mid) for c in _SENT_END)
            if cut > 200:
                pending[:0] = [chunk[:cut + 1], chunk[cut + 1:]]
            else:
                pending[:0] = [chunk[:mid], chunk[mid:]]
            continue
        if r["truncated"]:
            salvaged += 1
        if evs and len(chunk.strip()) >= 60:
            evs = await _audit_chunk(chunk, evs, pair_id=pair_id, job_id=job_id,
                                     policy=policy, session=session)
            audited += 1
        results.extend(evs)

    return {"events": results, "_lanes": used_lanes, "_salvaged_chunks": salvaged,
            "_audited": audited}


# =======================================================================
# ④ 事务写入
# =======================================================================

async def _get_or_create_place(session: AsyncSession, pair_id: int, name: str) -> str:
    row = (await session.execute(
        select(MemoirPlace).where(MemoirPlace.pair_id == pair_id, MemoirPlace.name == name)
    )).scalar_one_or_none()
    if row:
        return row.id
    pid = uuid.uuid4().hex
    session.add(MemoirPlace(id=pid, pair_id=pair_id, name=name))
    await session.flush()
    return pid


def _find_by_name_or_alias(rows: List[MemoirPerson], name: str) -> Optional[MemoirPerson]:
    """在一次查询出的候选里按 name 或 aliases 精确命中（别名终于有写入来源）。"""
    for row in rows:
        if (row.name or "").strip() == name:
            return row
        if name in (row.aliases or []):
            return row
    return None


def _append_alias(row: MemoirPerson, surface: str) -> bool:
    """把本次口述原字追加进 aliases（保留证据）；已存在则不动。返回是否新增。"""
    if not surface or surface == row.name:
        return False
    aliases = list(row.aliases or [])
    if surface in aliases:
        return False
    aliases.append(surface)
    row.aliases = aliases
    return True


async def _resolve_person(session: AsyncSession, pair_id: int,
                          name: str, relation: Optional[str],
                          cache: List[MemoirPerson], *,
                          raw_name: Optional[str] = None,
                          appellation: Optional[str] = None) -> MemoirPerson:
    """单条提及 → 人物行。顺序：唯一亲属按规范关系复用 → 别名命中 → 新建。

    群体提及的展开在调用方（persist_extraction）完成，本函数只处理一个人。
    cache 是本 pair 的人物全量列表，避免逐条查库；新建的行 flush 后追加进去。
    B7：raw_name / appellation 留痕进 aliases，relation 缺省用称谓。
    """
    canon = person_names.canonical_kin(name, relation) or person_names.canonical_kin(
        raw_name, appellation)
    if canon:
        # 唯一亲属：同 pair 内按规范名/别名找；命中即复用，并把本次原字记进 aliases
        for row in cache:
            if (row.status == "merged"):
                continue
            if row.name == canon or canon in (row.aliases or []) \
                    or (row.relation and person_names.canonical_kin(None, row.relation) == canon):
                _append_alias(row, name)
                _append_alias(row, raw_name or "")
                _append_alias(row, appellation or "")
                return row
        aliases = [x for x in (name, raw_name, appellation) if x and x != canon]
        row = MemoirPerson(
            id=uuid.uuid4().hex, pair_id=pair_id, name=canon,
            relation=canon, aliases=list(dict.fromkeys(aliases)), status="pending",
        )
        session.add(row)
        await session.flush()
        cache.append(row)
        return row

    hit = _find_by_name_or_alias(cache, name)
    if hit and hit.status != "merged":
        _append_alias(hit, relation)  # 关系原字也留痕（如「爸爸」是「父亲」的称呼）
        _append_alias(hit, raw_name or "")
        _append_alias(hit, appellation or "")
        if not hit.relation and (relation or appellation):
            hit.relation = relation or appellation
        return hit

    row = MemoirPerson(id=uuid.uuid4().hex, pair_id=pair_id, name=name,
                       relation=relation or appellation, aliases=[], status="pending")
    session.add(row)
    await session.flush()
    if raw_name:
        _append_alias(row, raw_name)
    if appellation:
        _append_alias(row, appellation)
    cache.append(row)
    return row


async def _get_or_create_people(session: AsyncSession, pair_id: int,
                                name: str, relation: Optional[str],
                                cache: List[MemoirPerson], *,
                                raw_name: Optional[str] = None,
                                appellation: Optional[str] = None) -> List[Tuple[MemoirPerson, str]]:
    """一条 people 提及 → [(人物行, 本次角色), ...]。

    群体提及（爸妈/爷爷奶奶）拆成多个唯一亲属；其余走 _resolve_person 得到一人。
    返回的 role 供调用方写 MemoirEventPerson.role（群体展开继承原 role）。
    """
    group = person_names.expand_group(name)
    if group:
        out = []
        for canon in group:
            person = await _resolve_person(session, pair_id, canon, canon, cache)
            out.append((person, canon))
        return out
    return [(await _resolve_person(session, pair_id, name, relation, cache,
                                   raw_name=raw_name, appellation=appellation), name)]


async def persist_extraction(
    session: AsyncSession,
    pair_id: int,
    recording_id: str,
    events: List[Dict[str, Any]],
    *,
    force: bool = False,
) -> Dict[str, Any]:
    """把校验通过的事件写库。同一录音重复抽取时，旧事件置 archived（不物理删）。"""
    rec = (await session.execute(
        select(MemoirRecording).where(MemoirRecording.id == recording_id)
    )).scalar_one_or_none()
    if not rec:
        raise ValueError(f"recording 不存在: {recording_id}")
    if rec.pair_id != pair_id:
        raise ValueError("recording 不属于该 pair（隔离边界）")
    if rec.status == "extracted" and not force:
        return {"skipped": "already_extracted", "recording_id": recording_id,
                "created": 0, "skipped_duplicates": 0}

    # 🔴 2026-12-01：**先确认抽到了东西，才允许动旧数据**。
    # 原顺序是先 archive 旧事件再写新的；一旦这次模型抽风返回 0 条
    # （30 分钟那段就是被 max_tokens 截断成 0），旧事件已被置 archived，
    # commit 之后等于把这段录音的成果清空了，而且没有任何报错。
    if not events:
        return {"skipped": "no_events", "recording_id": recording_id, "created": 0,
                "archived": 0, "note": "本次没抽出任何事件，旧事件保持不动"}

    linked = (await session.execute(
        select(MemoirEvent)
        .join(MemoirEventRecording, MemoirEventRecording.event_id == MemoirEvent.id)
        .where(MemoirEventRecording.recording_id == recording_id)
    )).scalars().all()
    archived = 0
    active_existing: List[Dict[str, Any]] = []
    for ev in linked:
        if force and ev.status not in ("confirmed", "merged"):   # 已确认/已归并的不动
            ev.status = "archived"
            archived += 1
        if ev.status not in ("archived", "merged"):
            active_existing.append({
                "summary": ev.summary, "content": ev.content,
                "original_quote": ev.original_quote, "quote_offset": ev.quote_offset,
            })

    # 方案 A：一次加载本 pair 人物全量作缓存，解析时复用 + 别名命中，避免逐条查库。
    people_cache = list((await session.execute(
        select(MemoirPerson).where(MemoirPerson.pair_id == pair_id)
    )).scalars().all())

    created = 0
    skipped_duplicates = 0
    seen_views = list(active_existing)
    # 术语归一：用户改过的专名（旧名→规范名）在写入前就换成规范名，
    # 免得新录音又把旧名写回来——2026-12-02 就是被这么覆盖过一次。
    from . import terms as _terms

    _tmap = _terms.load()

    for item in events:
        # 强制重抽时旧确认事件会保留；与它们重复的新事件不再另起一条。
        if any(_is_duplicate_event(v, item) for v in seen_views):
            skipped_duplicates += 1
            continue
        seen_views.append(item)
        if _tmap:
            for _f in ("summary", "content", "original_quote", "story_title"):
                if item.get(_f):
                    item[_f], _ = _terms.apply(item[_f], _tmap)
            for _p in item.get("people") or []:
                for _pf in ("name", "raw_name", "appellation"):
                    if _p.get(_pf):
                        _p[_pf], _ = _terms.apply(_p[_pf], _tmap)
        place_id = None
        if item.get("place"):
            place_id = await _get_or_create_place(session, pair_id, item["place"])

        eid = uuid.uuid4().hex
        session.add(MemoirEvent(
            id=eid,
            pair_id=pair_id,
            time_label=item.get("time_label"),
            # 方案 B/C：双写新字段（time_label 暂保留后缀兼容旧读取方）
            time_raw=item.get("time_raw"),
            time_source=item.get("time_source"),
            time_confidence=item.get("time_confidence"),
            kind=item.get("kind") or "episode",
            year_start=item.get("year_start"),
            year_end=item.get("year_end"),
            month_start=item.get("month_start"),
            time_precision=item.get("time_precision") or "year",
            place_id=place_id,
            summary=item["summary"],
            content=item.get("content"),
            original_quote=item.get("original_quote"),
            quote_offset=item.get("quote_offset"),
            emotion=item.get("emotion"),
            chapter=item.get("chapter"),
            topic=item.get("topic"),
            story_id=item.get("story_id"),
            story_title=item.get("story_title"),
            status="conflict" if item.get("time_conflict") else "pending",
        ))
        session.add(MemoirEventRecording(event_id=eid, recording_id=recording_id))

        for p in item.get("people") or []:
            resolved = await _get_or_create_people(
                session, pair_id, p["name"], p.get("relation"), people_cache,
                raw_name=p.get("raw_name"), appellation=p.get("appellation"),
            )
            # 同一事件内群体展开/别名命中可能指向同一人 → 去重，is_primary 取较大值
            primary_by_person: Dict[str, int] = {}
            role_by_person: Dict[str, Optional[str]] = {}
            for person, _surface in resolved:
                flag = 1 if p.get("is_primary") else 0
                primary_by_person[person.id] = max(primary_by_person.get(person.id, 0), flag)
                if role_by_person.get(person.id) is None and p.get("role"):
                    role_by_person[person.id] = p.get("role")
            for person_id, flag in primary_by_person.items():
                session.add(MemoirEventPerson(
                    event_id=eid, person_id=person_id,
                    role=role_by_person.get(person_id), is_primary=flag,
                ))
        created += 1

    # 只有真写进了事件才算「这段已经整理过」；0 条还标 extracted 会让它
    # 永远不再被抽取（上面的 already_extracted 早退）。
    if created > 0:
        rec.status = "extracted"
    await session.commit()
    return {"recording_id": recording_id, "created": created, "archived": archived,
            "skipped_duplicates": skipped_duplicates, "skipped": None}


async def ingest_recording(
    session: AsyncSession,
    pair_id: int,
    recording_id: str,
    *,
    force: bool = False,
    dry_run: bool = False,
    allow_archive: bool = False,
    job_id: Optional[str] = None,
    policy: Optional[str] = None,
) -> Dict[str, Any]:
    """单条录音的完整链路：读稿 → 抽取 → 校验 → 入库。"""
    rec = (await session.execute(
        select(MemoirRecording).where(MemoirRecording.id == recording_id)
    )).scalar_one_or_none()
    if not rec:
        raise ValueError(f"recording 不存在: {recording_id}")
    if not rec.transcript_path:
        raise ValueError("该录音没有 transcript_path")

    meta, text = read_transcript(rec.transcript_path)
    if meta.get("_is_archive") and not allow_archive:
        return {
            "recording_id": recording_id,
            "error": "转写稿是二次加工存档（原文已被上一步 LLM 摘要，不可逐字回溯），"
                     "默认不抽取；确需使用请显式 allow_archive",
            "created": 0,
        }
    if not text:
        return {"recording_id": recording_id, "error": "转写稿为空", "created": 0}

    # B6：ASR 后、抽取前做高置信同音/漏字校正（原文文件不改，只改送入模型的文本）
    from . import proper as _proper
    text = _proper.asr_correct(text)

    raw = await extract_with_llm(
        text, pair_id=pair_id, job_id=job_id, policy=policy, session=session
    )
    events, stats = validate_extraction(raw, text)

    result: Dict[str, Any] = {
        "recording_id": recording_id,
        "chars": len(text),
        "stats": stats,
        "lanes": raw.get("_lanes") or [],
        "salvaged_chunks": raw.get("_salvaged_chunks") or 0,
        "created": 0,
        "dry_run": dry_run,
    }
    if dry_run:
        result["preview"] = events
        return result

    # 🔴 2026-12-01：稿子够长却一条都没抽出来 = 真出事了，必须让上层看见。
    # 以前这里静默返回 created=0、任务标 done，手机上就是「点了更新记忆一直刷不出来」：
    # 用户不知道是没转写完、还是整理失败、还是前端卡住了。
    # 抛异常 → worker 记 error 并重试/标 failed → APP 能显示真实原因。
    if not events and len(text.strip()) >= 200:
        raise RuntimeError(
            f"这段 {len(text)} 字的转写稿一条事件都没抽出来"
            f"（模型输出可能被截断，salvaged={result['salvaged_chunks']}）——已保留原稿，可重试"
        )

    persisted = await persist_extraction(session, pair_id, recording_id, events, force=force)
    result.update(persisted)
    return result
