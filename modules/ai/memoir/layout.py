# -*- coding: utf-8 -*-
"""分段：把一节的一大坨字切成读得下去的自然段。

owner 2026-12-02 的原话：「每一个小节都是一大段很不便于阅读。」
病根在流水线里——誊清的输出规格写的是「正文，一个自然段」，
所以每节天生就是一坨。以前靠人工切，这次做成一步代码。

切法用动态规划，不用均分：
    均分会在半句话中间断，也会把「后来」「另一个」这种转折留在段中，
    读起来还是一坨。DP 是给每个可能的断点打分，取整段总成本最低那套。

成本两项：
    长度项 —— 一段太短或太长都扣分，目标 135 字上下
    转折项 —— 下一句要是以「后来」「到三年级」「另一个」开头，
              在这儿断开就奖励，因为它本来就是话题缝

一个硬约束：只在句子边界下刀。句子由句号问号叹号切开，
不改动任何字，只决定在哪里空一行。
"""
from __future__ import annotations

import re
from typing import List

__all__ = ["split_paragraphs", "TARGET"]

# 2026-12-08 按 owner 反馈重调：「一段一两百字为宜」。
# 原来 TARGET=135 / MAX_PARA=320，加上「已有空行就原样认下」，
# 精修稿里每节 400~800 字的大段会一直保留 —— 网页读起来是一堵墙。
TARGET = 175          # 一段的理想字数（读起来约 4~6 行）
MIN_PARA = 95         # 短于这个基本不让成段（除非整节就这么长）
MAX_PARA = 250        # 超过这个必须重切（原来的 320 放过了太多大段）
# 长度罚分的分母。越小越挑剔长度、段落越整齐；太小时转折奖励压不住，
# 会为了一句「后来」把段劈碎（2026-12-02 用人工切好的 120 段做基准调过：
# 78 会切出 138 段，55 正好 120 段）
_TOL = 55.0

# 强转折：这些词开头，八成就是换了一件事 / 换了一段时间
_STRONG = (
    "后来", "后来就", "那时候", "那时", "当时", "到了", "到了后来",
    "现在", "现在回想", "如今", "起先", "起初", "一开始", "最初",
    "有一次", "有一天", "有一阵", "那天", "那年", "那时候",
    "另一个", "还有", "另外", "除此之外", "除了",
    "小学", "幼儿园", "初中", "中学", "毕业", "上学", "放学",
    "说到", "说完", "回到", "至于", "结果", "最后", "后来",
)
# 中转折：断开可以，但不如强转折值得
_MED = (
    "不过", "但是", "可是", "所以", "因此", "于是", "因为", "只是",
    "我记得", "我印象", "我的印象", "我那时", "我小时候", "我们", "他们",
    "爸妈", "父母", "妈妈", "爸爸", "老师", "同学",
)

_END = re.compile(r"(?<=[。！？])")


def _sentences(text: str) -> List[str]:
    """按句界切，保留原字不动。已有的换行先抹平，避免双重分段。"""
    flat = re.sub(r"\s*\n\s*", "", text.strip())
    return [s for s in _END.split(flat) if s.strip()]


def _bonus(sent: str) -> float:
    for w in _STRONG:
        if sent.startswith(w):
            return 1.6
    for w in _MED:
        if sent.startswith(w):
            return 0.7
    return 0.0


def _shape(n: int, target: int = TARGET) -> float:
    """一段长度 n 的扣分。抛物线，宁短勿长（长段最伤阅读）。"""
    if n <= 0:
        return 1e9
    if n < MIN_PARA:
        return 260.0 * (1.0 - n / MIN_PARA) ** 2 + 40
    if n > MAX_PARA:
        return 6.0 * ((n - MAX_PARA) / 45.0) ** 2 + 40
    return ((n - target) / _TOL) ** 2


def _split_by_sentences(text: str, target: int) -> List[str]:
    """在一节内部按句界做 DP 切分，只在句子边界下刀，不改一个字。"""
    sents = _sentences(text)
    if not sents:
        return []
    if len(sents) == 1:
        return sents

    n = len(sents)
    lens = [len(s) for s in sents]

    # prefix[j] = 前 j 句总字数，用来 O(1) 求区间长度
    prefix = [0] * (n + 1)
    for i, L in enumerate(lens):
        prefix[i + 1] = prefix[i] + L

    INF = 1e18
    dp = [INF] * (n + 1)
    back = [0] * (n + 1)
    dp[n] = 0.0
    for i in range(n - 1, -1, -1):
        for j in range(i + 1, n + 1):
            if prefix[j] - prefix[i] > MAX_PARA * 1.6:
                break
            cost = dp[j] + _shape(prefix[j] - prefix[i], target) - _bonus(sents[i])
            if cost < dp[i]:
                dp[i], back[i] = cost, j
    out, i = [], 0
    while i < n:
        j = back[i] or (i + 1)
        out.append("".join(sents[i:j]))
        i = j
    return out


def split_paragraphs(text: str, *, target: int | None = None) -> List[str]:
    """返回自然段列表。text 为空返回空列表。

    2026-12-08 改：原来「正文里已经有空行就原样认下」，精修稿每节 400~800 字
    的大段因此一直不被重切。现在改成——空行仍算人工切分点、保留，
    但**超过 MAX_PARA 的块照样按句界重切**，网页阅读和 PDF 都不再是一堵墙。
    只在句子边界下刀，一个字都不改。
    """
    if not text or not text.strip():
        return []
    raw = text.strip()
    tg = target or TARGET

    blocks = [b.strip() for b in re.split(r"\n\s*\n", raw) if b.strip()]
    if not blocks:
        return []
    if len(blocks) == 1:
        return _split_by_sentences(blocks[0], tg)

    out: List[str] = []
    for b in blocks:
        if len(b) > MAX_PARA:
            out.extend(_split_by_sentences(b, tg))
        else:
            out.append(b)
    return out
