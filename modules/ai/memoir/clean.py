# -*- coding: utf-8 -*-
"""誊清：把他讲的话整理干净，不是写文章。

这一段的全部价值在提示词那九条上，代码只是把它跑稳。
owner 2026-12-01 退回过一版：六个「漂亮句子」全被判 AI 味浓 + 脑补。
病根是模型被当成「写作」用——一旦允许写作，它就要比喻、要排比、
要「三个人被这点光收在一处」「那几年家里真正的主调不是穷，是聚」。
现在只允许编辑，不允许写作。

跑稳的三个条件（都踩过坑）：
    1. 模型必须钉 "deepseek-chat"。flash 是推理模型，思考吃光 max_tokens，
       正文还没开始就被截断，表现为空回复 finish_reason=length。
    2. 不能并发。钉死模型时不降级，asyncio.gather 一崩整批崩。
       串行 + 每次间隔 1.5s 实测最稳。
    3. 压缩比回不来时要把「上一稿多少字、还差多少」告诉它，
       光说「太长了」它每次只肯砍一点点。
"""
from __future__ import annotations

import asyncio
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

__all__ = ["SYSTEM", "clean_scene", "clean_many"]

CLEAN_SYS = """你在给一个人的口述回忆录做誊清。你面前是他自己讲的一段话的语音转写稿。
你的活是把他讲的话整理干净，不是写文章，也不是改写。

九条硬规矩，违反任何一条这段就作废：

一、只写他说过的事。他说了什么就写什么。不许替他补心情、补评价、补意义。
   原文里没有的感受，一个字都不许有。宁可少一句话，不许替他感慨。

二、不许用任何修辞。不许比喻，不许排比，不许「被……收在一处」「从……到……」
   「像……一样」「不是……而是……」「那一刻我明白」这类句式。句子平着往前走。

三、删三种东西：
   1. 废字：嗯、呃、啊、那个、就是说、这个。
   2. 自我修正和空话：说到一半改口的、说「刚才我说的」「有……是基础」「这不是
      什么困难的活」这类垫话、同一件事重复说两遍的。
   3. 明确的跑题和预告（比如「这个以后再说」「上次讲到」）。
   删完要还是他的话，不是你的话。

四、改错字只改两种：明显的同音错、明显的数字或量词错。
   拿不准的就照原文留着，不许猜。

五、可以合并短句、调整两句之间的接法，让话读得顺。
   但事情的顺序不动，具体细节一个不删——牌号、尺寸、价钱、位置、动作，全部保留。

六、原文里他自己的词原样留着，不要换成书面语：高低组合柜、五斗橱、闭路电视、
   伸缩旋钮、波杆、波轮、顶冰块、红双喜。

七、他明确说出来的感受和判断，一个都不许删。删除只针对废话和重复，不针对他的态度。
   比如「现在想来还挺受感动的」「我的印象很深」「还让我着实得意了一阵子」。

八、他说话时的不确定，原样保留，不许替他改成确定：
   「好像」「应该」「大概」「记不清是哪个」「似乎」。

九、字数按要求的来，写到上限就停，不许把原文整段搬过来。整段照搬等于没做。

输出格式，两行：
第一行：标题，4 到 12 个字，具体，一眼看出讲什么，不要书名号
第二行起：正文，一个自然段，不要小标题，不要说明你在做什么"""

SYSTEM = CLEAN_SYS  # 兼容旧脚本的引用名

# 只用来 lint，不用来审查。命中不等于有问题——「不禁会笑出声来」是他原话，
# 「记忆犹新」也是他原话，扫描只是提示回原文核一遍。
BANNED = [
    "那一刻", "被这点", "收在一处", "主调不是", "像……一样", "不是……而是",
    "从……到……", "仿佛", "宛如", "不禁", "油然而生", "涌上心头",
    "岁月的", "时光的", "无声地", "默默地诉说",
]


def lint(text: str) -> List[str]:
    """禁词扫描。返回命中项，交给人回原文核对，不自动改。"""
    return [w for w in BANNED if w in text]


def _parse(raw: str, fallback_title: str) -> Tuple[str, str]:
    """模型只给正文不给标题行也要收——标题本来就有表，不靠它。"""
    lines = [x.strip() for x in raw.split("\n") if x.strip()]
    if not lines:
        return fallback_title, ""
    first = lines[0]
    if len(lines) >= 2 and len(first) <= 20 and "。" not in first:
        return first.strip("《》# ").strip(), "".join(lines[1:])
    return fallback_title, "".join(lines)


async def clean_scene(
    seg: str,
    title: str,
    *,
    lo_ratio: float = 0.62,
    hi_ratio: float = 0.78,
    tries: int = 4,
    temperature: float = 0.3,
    style_hint: str = "",
    on_log: Optional[Callable[..., None]] = None,
) -> Tuple[str, str, str]:
    """把一段原文誊清成正文。返回 (标题, 正文, 错误说明)。

    正文为空时 error 非空，交给上层决定是重试还是留空——
    空回必须是显式错误，不能当成功存进去（2026-12-01 就是这么静默丢了一整天）。
    """
    from . import lane, proper, quality, terms

    say = on_log or (lambda *a: None)
    lo, hi = int(len(seg) * lo_ratio), int(len(seg) * hi_ratio)
    best_body, best_len, note, feedback = "", 0, "", ""
    seg_nums = quality.extract_numbers(seg)
    seg_terms = sorted({v for v in terms.load().values() if v and v in seg})
    # B11：voice 画像只用来把握用词/称呼；与九条硬规矩冲突时以硬规矩为准
    sys_prompt = CLEAN_SYS
    if style_hint:
        sys_prompt += ("\n\n" + style_hint +
                       "\n注意：上面九条硬规矩优先。画像里的口头语/语气词仍按规矩三删掉；"
                       "画像不得引入原话没有的事实、人物、细节。")

    for attempt in range(tries):
        base = (f"原话 {len(seg)} 字，誊清成 {lo} 到 {hi} 字。\n\n"
                if not best_body else
                f"原话 {len(seg)} 字，誊清成 {lo} 到 {hi} 字。"
                f"上一稿 {best_len} 字，还要再删掉 "
                f"{max(best_len - hi, 30)} 字。\n\n")
        try:
            r = await lane.chat(
                "extract",
                [{"role": "system", "content": sys_prompt},
                 {"role": "user", "content": base + feedback + "原话：\n" + seg}],
                temperature=temperature, max_tokens=2500, model="deepseek-chat",
            )
        except Exception as e:  # 网络抖动/超时：退让重试，不降级
            note = f"第{attempt + 1}次异常 {str(e)[:80]}"
            say(f"  ! {title} {note}")
            await asyncio.sleep(8 * (attempt + 1))
            continue

        t, body = _parse((r.get("text") or "").strip(), title)
        # B6：誊清后确定性替换（人名/地名/食物同音词）
        t, body = proper.apply(t or title), proper.apply(body)
        if len(body) < lo * 0.75:
            note = f"第{attempt + 1}次过短 {len(body)}字"
            feedback = "上一稿问题：正文少于下限，把漏掉的细节补回来但别抄原文。\n\n"
            await asyncio.sleep(2)
            continue
        if len(body) > best_len:
            best_body, best_len = body, len(body)

        # B8：禁词 / 数字丢失 / 专名丢失 / 压缩比越界 → 把 lint 结果喂回模型重试
        hits = lint(body)
        body_nums = quality.extract_numbers(body)
        lost_nums = sorted(set(seg_nums) - set(body_nums), key=lambda x: (len(x), x))[:8]
        lost_terms = [w for w in seg_terms if w not in body][:8]
        in_range = lo <= len(body) <= hi * 1.12
        if in_range and not hits and not lost_nums and not lost_terms:
            return t or title, body, ""
        probs = []
        if not in_range:
            probs.append(f"字数 {len(body)} 不在 {lo}~{hi} 区间（太长就删）"
                         if len(body) > hi else
                         f"字数 {len(body)} 少于下限 {lo}（补回被删的细节）")
        if hits:
            probs.append(f"用了禁词 {hits}，删掉这些词，别改成别的修辞")
        if lost_nums:
            probs.append(f"漏了原话里的数字 {lost_nums}，按原话补回")
        if lost_terms:
            probs.append(f"漏了原话里的专名 {lost_terms}，保留原词")
        note = f"第{attempt + 1}次问题：" + "；".join(probs)
        feedback = note + "。\n请按原话重写一版，只改上面这些问题。\n\n"
        say(f"  · {title} 第{attempt + 1}次：{'；'.join(probs)[:100]}")

    return title, best_body, note or "始终未达区间"


async def clean_many(
    plan: List[Dict[str, Any]],
    scenes: Dict[tuple, Any],
    todo: List[tuple],
    *,
    lo: float = 0.62,
    hi: float = 0.78,
    gap: float = 1.5,
    style_hint: str = "",
    dual_keys: Optional[set] = None,
    on_progress: Optional[Callable[[tuple, bool, int], None]] = None,
) -> Dict[tuple, str]:
    """串行誊清。并发会 ConnectTimeout 且整批崩，所以这里刻意 for 循环。

    B12：dual_keys（章首节/最长节）跑低温双候选择优。
    """
    from . import quality, terms

    def _score(seg: str, body: str, err: str) -> tuple:
        if not body:
            return (-1,)
        lo_n, hi_n = int(len(seg) * lo), int(len(seg) * hi)
        cov = quality.detail_coverage(seg, body, terms.load())["coverage"]
        bad = len(lint(body))
        in_range = 1 if lo_n <= len(body) <= hi_n * 1.12 else 0
        return (1 if bad == 0 else 0, in_range, cov, -bad, 1 if not err else 0)

    out: Dict[tuple, str] = {}
    for n, key in enumerate(todo, 1):
        bi, si = key
        item = plan[bi]
        sc = item["scenes"][si]
        seg = "".join(item["sents"][sc["from"]:sc["to"]])
        _t, body, err = await clean_scene(
            seg, sc["title"], lo_ratio=lo, hi_ratio=hi, style_hint=style_hint)
        if dual_keys and key in dual_keys and body:
            await asyncio.sleep(gap)
            _t2, body2, err2 = await clean_scene(
                seg, sc["title"], lo_ratio=lo, hi_ratio=hi, temperature=0.1,
                style_hint=style_hint)
            if _score(seg, body2, err2) > _score(seg, body, err):
                body, err = body2, err2
        if body:
            out[key] = body
        if on_progress:
            on_progress(key, bool(body), n)
        await asyncio.sleep(gap)
    return out
