"""章内话题归并：**顺序绝对不动**，只把相邻同话题的节并成一个话题块（2026-12-12）。

owner 两次纠正，口径以第二次为准：

    第一次：「章是阶段性的，不需要编辑，都在章内编辑；「章节识别」只有节没有章，
            换个名字，层级是主题和话题。」
    第二次：「我把 Pipeline 重点了一遍，怎么现在结构大变，最重要的是没有时间顺序。
            和我口述的从前向后的顺序差别很多。很多没有定义时间的都需要按我口述的
            先后顺序来。」

第一版按事件 `topic` 分桶、跨组搬节 —— 错在两个地方：
① 事件 topic 是抽取时 LLM 给的 8 个粗类（玩的事情 / 上学读书 / 吃穿住行 / 家与亲人…），
   跟人手排的话题（出生 / 学龄前 / 住过的地方 / 上学路上 / 小学 / 玩…）是两套体系，
   拿它重排必然把时间线打散；
② 分桶会**跨位搬节**，而节的先后顺序就是口述时间线本身。

所以现在的第一原则是 **节的位置一格都不许动**：只在原位置把「相邻且同话题」的节
并成一块，块名取事件话题；顺序一变 `_assert_order()` 直接抛错，宁可失败也不写盘。
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Tuple


def topics_by_section(bindings: Dict[str, Any],
                      event_topic: Dict[str, str]) -> Dict[str, str]:
    """{节标题: 话题名} —— 取这一节绑定事件里出现最多的话题（平票取先出现的）。"""
    out: Dict[str, str] = {}
    for title, rec in (bindings.get("sections") or {}).items():
        if not isinstance(rec, dict):
            continue
        names: List[str] = []
        for eid in rec.get("bound") or []:
            t = (event_topic.get(str(eid)) or "").strip()
            if t:
                names.append(t)
        if not names:
            continue
        cnt = Counter(names)
        top = max(cnt.values())
        out[title] = next(n for n in names if cnt[n] == top)
    return out


def _flatten(ch: Any) -> Tuple[List[List[Any]], Dict[str, str]]:
    """展开成 [(节标题, 正文), ...]（保持原顺序）+ {节标题: 原话题名}。"""
    flat: List[List[Any]] = []
    orig: Dict[str, str] = {}
    for grp in ch[1] or []:
        if not isinstance(grp, list) or len(grp) < 2:
            continue
        gname = str(grp[0] or "")
        for sec in grp[1] or []:
            if not isinstance(sec, list) or not sec:
                continue
            title = str(sec[0])
            body = sec[1] if len(sec) > 1 and isinstance(sec[1], str) else ""
            flat.append([title, body])
            orig[title] = gname
    return flat, orig


def _assert_order(before: List[str], groups: List[List[Any]]) -> None:
    """硬闸：归并后的节顺序必须与归并前逐位一致，否则不许写盘。"""
    after = [str(s[0]) for _, secs in groups for s in secs]
    if after != before:
        bad = next((i for i, (a, b) in enumerate(zip(before, after)) if a != b), None)
        raise ValueError(
            f"话题归并会把节的顺序改掉（第 {(bad or 0) + 1} 节起不一致），"
            "顺序是口述时间线，不能动；已拒绝写盘。")


def build(chapters: Any, ci: int, topics: Dict[str, str]) -> Dict[str, Any]:
    """返回新的 chapters：只按「相邻同话题」重新画话题边界，节顺序 / 正文一个字不动。"""
    if not isinstance(chapters, list) or not (0 <= ci < len(chapters)):
        raise ValueError(f"没有第 {ci + 1} 章")
    ch = chapters[ci]
    if not isinstance(ch, list) or len(ch) < 2:
        raise ValueError(f"第 {ci + 1} 章格式不对")

    flat, orig = _flatten(ch)
    if not flat:
        raise ValueError(f"第 {ci + 1} 章里没有节")

    # 每节该贴哪个话题名：事件话题优先，没有就沿用原组名（不硬塞、不继承邻居）
    keys = []
    for sec in flat:
        t = (topics.get(sec[0]) or "").strip()
        keys.append(t or orig.get(sec[0]) or "")

    # 只合并「相邻且同名」的块 —— 不做任何跨位搬运，所以顺序天然不变
    blocks: List[List[Any]] = []          # [[key, [sec, ...]], ...]
    for sec, k in zip(flat, keys):
        if blocks and blocks[-1][0] == k:
            blocks[-1][1].append(sec)
        else:
            blocks.append([k, [sec]])

    # 不相邻的同名块加序号，否则界面上两个「小学」分不清
    seen: Dict[str, int] = {}
    groups: List[List[Any]] = []
    for k, secs in blocks:
        n = seen.get(k, 0) + 1
        seen[k] = n
        groups.append([k if n == 1 else f"{k}（{n}）", secs])

    _assert_order([s[0] for s in flat], groups)

    moved = sum(1 for sec, k in zip(flat, keys) if k != (orig.get(sec[0]) or ""))
    merged = len(flat) - len(blocks)      # 因相邻同名被并掉的边界数
    out = list(chapters)
    out[ci] = [ch[0], groups]
    return {
        "chapters": out,
        "chapter": str(ch[0]),
        "groups": len(groups),
        "sections": len(flat),
        "moved": moved,                   # 换了话题名下的节数（位置没动）
        "merged": merged,                 # 被并掉的相邻边界数
        "order_kept": True,
        "report": [{"topic": grp[0], "sections": len(grp[1]),
                    "chars": sum(len(s[1]) for s in grp[1])} for grp in groups],
    }


__all__ = ["topics_by_section", "build"]
