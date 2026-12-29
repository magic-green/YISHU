# -*- coding: utf-8 -*-
"""接缝语义校验：切分只看字数会出三类错，这里逐缝检查并给出正确分界。

三类错（2026-12-01 实际踩过）：
1. 故事被劈成两半——同一件事的正文被切到了下一节开头。
2. 上一段的尾巴被切到下一段——上一句的解释跑到了下一节开头。
3. 重复叙述被切成两段——同一件事说了两遍，成了两节各自的开头。

用法：
    python -m modules.ai.memoir.seam_check --plan <plan.json>
"""
import argparse, io, json, re, sys


PROMPT = """下面是一篇口述回忆录里相邻两节文字的接缝：前一节的结尾，和后一节的开头。

你要判断：这个分界是不是正好落在「一件事讲完、另一件事开始」的地方。

如果分界不对，请你指出正确的分界应该落在下面哪一句之前。
判断标准：
- 同一个故事不许切成两段。一个故事讲到一半被切开，就是错。
- 上一段某句话的补语、因果、解释，不许留在下一段开头。
- 同一件事不许多说一遍再换段。

只输出 JSON：
{"ok": true}  或者  {"ok": false, "cut_before": "正确分界那一句的前八个字", "why": "一句话说明"}
不要解释，不要别的字。"""


def seams(plan, prep):
    out = []
    for bi, bk in enumerate(plan):
        S = prep(bi)
        sc = bk["scenes"]
        for i in range(len(sc) - 1):
            a, b = sc[i], sc[i + 1]
            tail = [x for x in S[max(a["from"], a["to"] - 3):a["to"]] if x]
            head = [x for x in S[b["from"]:b["from"] + 3] if x]
            if not tail or not head:
                continue
            out.append({"bi": bi, "si": i, "tail": "".join(tail), "head": "".join(head)})
    return out


async def check(seam, chat):
    r = await chat(seam["tail"], seam["head"])
    return r


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    a = ap.parse_args()
    plan = json.load(io.open(a.plan, encoding="utf-8"))
    print("需要注入 clean_sentence 与 lane.chat 才能跑；本文件先作规则留档。")
    print("共", len(plan), "篇")
