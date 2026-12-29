# -*- coding: utf-8 -*-
"""噪音录音自动过滤（2026-12-14 B9）。

判定在 ASR 落盘后、入抽取队列前：命中则 recording.status = "ignored"，
不进抽取（_do_extract 只选 transcribed）、不进成书（book.load_sources 已排除 ignored）。
只改状态，不删录音/音频/转写稿，owner 需要时可手工改回。

误伤控制：只拦「≤100 字」「车机串音占比过高」「去标点后几乎没有实义」三种，
正常短录音只要 >100 字且不是纯串音就放过。
"""
from __future__ import annotations

import re

from . import transcript_clean

MIN_CHARS = 100
_CORE_RE = re.compile(r"[\s，。！？、,.!?…—\-~\"'“”‘’：:；;（）()《》【】\[\]]")


def classify(text: str) -> str:
    """返回空串 = 有效；否则返回忽略原因。"""
    raw = (text or "").strip()
    if not raw:
        return "empty"
    if len(raw) <= MIN_CHARS:
        return "too_short"
    cleaned = transcript_clean.clean_text(raw).strip()
    if len(cleaned) <= MIN_CHARS and len(cleaned) < len(raw) * 0.6:
        return "crosstalk"
    core = _CORE_RE.sub("", cleaned)
    if len(core) < 10 or len(set(core)) < 5:
        return "meaningless"
    return ""


def is_noise(text: str) -> bool:
    return bool(classify(text))
