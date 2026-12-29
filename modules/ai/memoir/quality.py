# -*- coding: utf-8 -*-
"""成书质量度量（2026-12-14 B2）：纯函数，不写库、不调模型。

被两处复用：
  · scripts/memoir_prompt_regression.py  离线/在线评测
  · 后续 B4 事实护栏 / B8 誊清重试 / B12 重写比对 / B13 覆盖报告

口径尽量用「标量对比」而不是 LLM 打分：可复跑、可回归、不花钱。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .clean import BANNED

_PUNCT_RE = re.compile(r"[\s，。！？、；：\"'“”‘’《》（）()\[\]【】<>—\-…·.,!?;:/\\|_~`*#]+")
_DIGIT_RE = re.compile(r"\d+(?:\.\d+)?")
_CN_NUM_ITEM_RE = re.compile(
    r"[零一二三四五六七八九十百千万两]+(?:年|个月|月|日|号|岁|年级|班|块|毛|分|斤|里|米|"
    r"层|楼|点|天|周|次|辆|台|架|本|件|条|张|口|间|个)"
)
_SENT_SPLIT = re.compile(r"(?<=[。！？!?])")

__all__ = [
    "normalize", "quote_hit", "extract_numbers", "dictionary_terms",
    "proper_noun_errors", "hallucinated_terms", "detail_coverage",
    "banned_hits", "sentence_stats", "text_similarity", "recording_metrics",
]


def normalize(s: str) -> str:
    """去掉空白和标点，只留字与数字——标点差异不算 quote 不命中。"""
    return _PUNCT_RE.sub("", s or "")


def quote_hit(quote: str, source: str) -> Tuple[bool, float]:
    """原话是否能在原文里找到。容忍标点/省略号/个别错字。

    返回 (是否命中, 覆盖率 0~1)。覆盖率 >= 0.8 算命中（B7 口径）。
    """
    q = normalize(quote)
    src = normalize(source)
    if not q:
        return False, 0.0
    if q in src:
        return True, 1.0
    # 省略号/截断：用最长公共子串长度占比近似
    import difflib
    sm = difflib.SequenceMatcher(None, q, src, autojunk=False)
    m = sm.find_longest_match(0, len(q), 0, len(src))
    ratio = m.size / len(q)
    return ratio >= 0.8, round(ratio, 3)


def extract_numbers(text: str) -> List[str]:
    """数字细节：阿拉伯数字 + 带量词的中文数字（「两毛」「三年级」「十四寸」）。"""
    out: List[str] = []
    for m in _DIGIT_RE.finditer(text or ""):
        out.append(m.group(0))
    for m in _CN_NUM_ITEM_RE.finditer(text or ""):
        out.append(m.group(0))
    return out


def dictionary_terms(mapping: Optional[Dict[str, str]] = None) -> List[str]:
    """专名词典里的全部词（旧名 + 规范名）。"""
    m = mapping or {}
    terms = set(m.keys()) | set(m.values())
    return sorted((t for t in terms if t and not t.startswith("_")), key=len, reverse=True)


def proper_noun_errors(text: str, mapping: Dict[str, str]) -> Dict[str, int]:
    """誊清/成稿里仍然残留的旧名（应被 terms.apply 替换掉的）。"""
    hits: Dict[str, int] = {}
    for old in mapping:
        if old and old in (text or ""):
            hits[old] = text.count(old)
    return hits


def hallucinated_terms(text: str, source_text: str,
                       mapping: Optional[Dict[str, str]] = None) -> List[str]:
    """成稿里出现了、但素材里没有的词典专名（幻觉高风险信号）。"""
    src = source_text or ""
    out = []
    for t in dictionary_terms(mapping):
        if t in (text or "") and t not in src:
            out.append(t)
    return out


def detail_coverage(source: str, output: str,
                    mapping: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """素材里的硬细节（数字 + 专名）有多少出现在成稿里。0~1，越高越忠实。"""
    nums = extract_numbers(source)
    terms = [t for t in dictionary_terms(mapping) if t in (source or "")]
    detail_items = [x for x in (nums + terms) if x]
    out_norm = normalize(output)
    src_norm = normalize(source)
    # 数字不做归一化里的全角处理，直接按字符串找；专名同样
    hit = [x for x in detail_items if x in (output or "")]
    total = len(detail_items)
    cov = (len(hit) / total) if total else 1.0
    return {
        "coverage": round(cov, 3),
        "details_total": total,
        "details_hit": len(hit),
        "details_missing": [x for x in detail_items if x not in hit][:30],
        "source_chars": len(src_norm),
        "output_chars": len(out_norm),
    }


def banned_hits(text: str) -> List[str]:
    return [w for w in BANNED if w in (text or "")]


def sentence_stats(text: str) -> Dict[str, Any]:
    sents = [s.strip() for s in _SENT_SPLIT.split(text or "") if s.strip()]
    n = len(sents)
    lens = [len(s) for s in sents]
    first = sum(1 for s in sents if "我" in s)
    return {
        "chars": len(text or ""),
        "sentences": n,
        "avg_sent_len": round(sum(lens) / n, 1) if n else 0.0,
        "first_person_ratio": round(first / n, 3) if n else 0.0,
        "banned": banned_hits(text),
    }


def text_similarity(a: str, b: str) -> float:
    """两段文本的字符集 Jaccard（够快，能对 59 节 × 55 场景做全量匹配）。"""
    sa, sb = set(normalize(a)), set(normalize(b))
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def recording_metrics(kept_items: List[Dict[str, Any]], source: str,
                      baseline_events: Optional[List[Dict[str, Any]]] = None,
                      mapping: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """抽取结果度量：quote 命中率、重复率、对旧版事件的召回率。"""
    items = kept_items or []
    n = len(items)
    quote_ok = 0
    quote_ratios = []
    for it in items:
        q = it.get("original_quote") or it.get("quote") or ""
        ok, r = quote_hit(q, source)
        quote_ok += 1 if ok else 0
        quote_ratios.append(r)
    # 重复：summary 字符集相似度 >= 0.75 的事件对
    dup_pairs = 0
    for i in range(n):
        for j in range(i + 1, n):
            si = it_sim(items[i].get("summary", ""), items[j].get("summary", ""))
            if si >= 0.75:
                dup_pairs += 1
    recall = None
    if baseline_events:
        matched = 0
        for be in baseline_events:
            bq = be.get("original_quote") or ""
            bs = be.get("summary") or ""
            hit = False
            for it in items:
                iq = it.get("original_quote") or ""
                if (bq and iq and (normalize(bq)[:40] in normalize(iq)
                                   or normalize(iq)[:40] in normalize(bq)
                                   or quote_hit(iq, bq)[0])) or \
                   it_sim(it.get("summary", ""), bs) >= 0.5:
                    hit = True
                    break
            matched += 1 if hit else 0
        recall = round(matched / len(baseline_events), 3)
    return {
        "kept": n,
        "quote_hit_rate": round(quote_ok / n, 3) if n else 0.0,
        "quote_avg_ratio": round(sum(quote_ratios) / len(quote_ratios), 3) if quote_ratios else 0.0,
        "duplicate_pairs": dup_pairs,
        "recall_vs_baseline": recall,
        "proper_noun_errors": sum(
            proper_noun_errors((it.get("summary") or "") + (it.get("content") or ""),
                               mapping or {}).values()
        ) if mapping else 0,
    }


def it_sim(a: str, b: str) -> float:
    sa, sb = set(normalize(a)), set(normalize(b))
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)
