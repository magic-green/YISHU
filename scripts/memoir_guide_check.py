#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回忆录工作台「结构与功能说明」同步自检。

🔴 什么时候跑：改了 memoir.html 里回忆录设计的按钮 / 分组 / 流程之后，必须跑这个脚本。
   它检查页面上的按钮和 PIPE_GUIDE 说明是否一一对应，防止「功能改了、说明没跟」。

   用法（在 yishu 仓库根目录）：
       python scripts/memoir_guide_check.py

   退出码 0 = 全部同步；1 = 有脱节点，按输出逐条修。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HTML = ROOT / "web" / "templates" / "memoir.html"

START = "/* PIPE_GUIDE_START"
END = "/* PIPE_GUIDE_END"
# 「现状」只是计数/状态行，不是 pipeline 步骤，不需要写进说明数据源
NON_PIPE_GROUPS = {"现状"}


def extract_guide(text: str) -> dict:
    if START not in text or END not in text:
        raise ValueError("找不到 PIPE_GUIDE_START / PIPE_GUIDE_END 标记，说明数据被挪走或删了")
    block = text.split(START, 1)[1].split(END, 1)[0]
    i = block.index("{")
    depth = 0
    for j in range(i, len(block)):
        if block[j] == "{":
            depth += 1
        elif block[j] == "}":
            depth -= 1
            if depth == 0:
                return json.loads(block[i:j + 1])
    raise ValueError("PIPE_GUIDE 的 JSON 括号不闭合")


def main() -> int:
    text = HTML.read_text(encoding="utf-8")
    try:
        guide = extract_guide(text)
    except Exception as e:
        print(f"[FAIL] PIPE_GUIDE 解析失败：{e}")
        return 1

    problems: list[str] = []
    stages = guide.get("stages") or []
    groups = guide.get("groups") or []
    actions = guide.get("actions") or []

    if len(stages) != 3:
        problems.append(f"导览应有 3 段（A/B/C），现在是 {len(stages)} 段")
    for s in stages:
        for k in ("title", "sub", "steps", "writes"):
            if not s.get(k):
                problems.append(f"导览段「{s.get('title', '?')}」缺字段 {k}")

    group_keys = {g.get("key") for g in groups}
    for g in groups:
        for k in ("key", "label", "purpose", "tip"):
            if not g.get(k):
                problems.append(f"分组「{g.get('key', '?')}」缺字段 {k}")

    # 页面上的按钮分组标签 —— 必须和 PIPE_GUIDE.groups 一一对应
    bar_start = text.find('class="st-bar st-groups"')
    if bar_start < 0:
        problems.append("找不到工具栏 class=\"st-bar st-groups\"")
        bar = ""
    else:
        bar = text[bar_start:bar_start + 3500].split("${stOrphansHtml()", 1)[0]
    ui_labels = re.findall(r'class="st-grp-label">([^<]+)<', bar)
    ui_keys = {x.split("·", 1)[0].strip() for x in ui_labels} - NON_PIPE_GROUPS
    expected = {k for k in group_keys if k != "C"}
    if ui_keys != expected:
        problems.append(f"工具栏分组与说明不一致：页面={sorted(ui_keys)}，说明={sorted(expected)}")

    # 工具栏按钮 ↔ 说明里的 action.id
    ui_ids = set(re.findall(r'<(?:button|select)\b[^>]*\bid="([^"]+)"', bar))
    doc_bar = {a.get("id") for a in actions if a.get("where") == "结构编辑"}
    if ui_ids != doc_bar:
        problems.append(
            "工具栏按钮与说明不一致："
            f"页面未写说明={sorted(ui_ids - doc_bar)}，说明里已不存在={sorted(doc_bar - ui_ids)}")

    # 每个 action 字段完整，且 id 确实在页面上
    seen: set[str] = set()
    for a in actions:
        aid = a.get("id")
        if not aid:
            problems.append("有 action 没写 id")
            continue
        if aid in seen:
            problems.append(f"action id 重复：{aid}")
        seen.add(aid)
        for k in ("label", "group", "where", "what", "writes", "when", "confirm"):
            if k not in a or not isinstance(a[k], str):
                problems.append(f"action {aid} 缺字段 {k}")
        if a.get("group") not in group_keys and a.get("group") != "C":
            problems.append(f"action {aid} 的 group「{a.get('group')}」没有对应分组")
        if aid not in text:
            problems.append(f"action {aid} 在页面上找不到（按钮被删 / 改名了）")

    # 每个分组至少有一条按钮说明
    for g in groups:
        k = g.get("key")
        if k and k != "C" and not any(a.get("group") == k for a in actions):
            problems.append(f"分组 {k} 没有任何按钮级说明")

    if problems:
        print(f"[FAIL] 说明与功能不同步，共 {len(problems)} 处：")
        for p in problems:
            print("  -", p)
        print("\n改 memoir.html 顶部 PIPE_GUIDE（唯一数据源），再跑本脚本。")
        return 1

    print(f"[OK] 说明已同步：{len(stages)} 段 / {len(groups)} 分组 / {len(actions)} 条按钮说明 / {len(ui_ids)} 个工具栏按钮。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
