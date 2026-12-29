# -*- coding: utf-8 -*-
"""自动编排建议（2026-12-14 B5）：场景 → 话题分组 + 节标题（口语句 8~12 字）+ 章归属建议。

口径（沿用 owner 2026-12-12 纠正，见 topic_regroup.py）：
  · 节的时间顺序一格不动，只按「相邻同话题」画话题组边界；
  · 先出建议（arrange_suggestions.json），apply 才写 book.json，写前留 .bak-arrange；
  · 建议写出的书结构就是 book.json，工作台「结构设计」照常可改。

纯规则、不调模型（可离线复跑）；标题取场景原标题，超长按标点/字数截到 8~12 字。
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from . import proper
from .topics import TOPICS

__all__ = ["suggest", "apply_suggestions", "TOPIC_KEYWORDS"]

TOPIC_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "上学读书": ("上学", "小学", "中学", "大学", "老师", "同学", "班主任", "作业", "考试",
              "幼儿园", "学前班", "借读", "转学", "课本", "教室", "奥数", "作文", "奖状"),
    "玩的事情": ("玩", "游戏", "玩具", "积木", "跳房子", "沙包", "乒乓球", "篮球", "足球",
              "踢球", "游泳", "旱冰", "航模", "四驱车", "春游", "秋游", "野炊", "鞭炮"),
    "吃穿住行": ("吃", "饭", "菜", "馒头", "面", "糖", "冰棍", "衣服", "鞋", "搬家", "住",
              "房子", "院", "楼", "床", "自行车", "走路", "坐车", "买"),
    "家与亲人": ("爸爸", "妈妈", "父亲", "母亲", "哥哥", "姐姐", "妹妹", "弟弟", "爷爷",
              "奶奶", "姥姥", "姥爷", "舅舅", "阿姨", "家里", "亲戚", "过年"),
    "工作谋生": ("工作", "上班", "厂里", "车间", "师傅", "班组", "调动", "出差", "工资",
              "退休", "单位", "挣钱"),
    "身体病痛": ("病", "医院", "打针", "住院", "受伤", "发烧", "咳嗽", "药", "大夫"),
    "时代变化": ("政策", "改革开放", "那年", "变化", "拆迁", "下岗", "分房", "粮票", "单位改制"),
}

def _guess_topic(text: str) -> str:
    best, best_hits = "其他", 0
    for topic, words in TOPIC_KEYWORDS.items():
        hits = sum(1 for w in words if w in text)
        if hits > best_hits:
            best, best_hits = topic, hits
    return best if best in TOPICS else "其他"


def _guess_chapter(text: str) -> str:
    if any(w in text for w in ("退休", "单位改制", "成家", "结婚", "女儿", "儿子")):
        return "工作以后"
    if any(w in text for w in ("进厂", "上班", "车间", "师傅", "班组", "工资", "岗位", "调动", "下岗")):
        return "工作以后"
    if any(w in text for w in ("大学", "高考", "中专", "技校")):
        return "大学"
    if any(w in text for w in ("初中", "中学", "高中")):
        return "中学"
    if any(w in text for w in ("小学", "班主任", "考试", "奥数", "奖状", "借读", "转学")):
        return "小学"
    if any(w in text for w in ("幼儿园", "学前班")):
        return "出生与学龄前"
    return "出生与学龄前"


def _spoken_title(title: str, body: str) -> str:
    """口语句标题：4~12 字，具体，不要书名号/序号/「的回忆」尾巴。"""
    t = proper.apply((title or "").strip().strip("《》# ")).strip()
    t = t.split(" ", 1)[-1] if t.startswith(("第", "一", "二", "三", "四", "五", "六", "七", "八", "九", "十")) and " " in t else t
    if t.endswith("的回忆"):
        t = t[:-3]
    if not t:
        first = "".join((body or "").strip().split("。")[:1])[:12]
        t = first or "片段"
    if len(t) > 12:
        t = t[:11] + "…"
    return t


def _adjacent_groups(scenes: List[Dict[str, Any]]) -> List[List[Any]]:
    """相邻同话题并成组，顺序不动（与 topic_regroup._assert_order 同口径）。"""
    blocks: List[Tuple[str, List[Any]]] = []
    for sc in scenes:
        sec = [sc["title"], [sc["bi"], sc["si"]]]
        if blocks and blocks[-1][0] == sc["topic"]:
            blocks[-1][1].append(sec)
        else:
            blocks.append((sc["topic"], [sec]))
    seen: Dict[str, int] = {}
    groups = []
    for topic, secs in blocks:
        seen[topic] = seen.get(topic, 0) + 1
        name = topic if seen[topic] == 1 else f"{topic}（{seen[topic]}）"
        groups.append([name, secs])
    return groups


def suggest(pair_id: Optional[int] = None) -> Dict[str, Any]:
    from . import book as book_svc
    from . import bookbuild

    pid = int(pair_id) if pair_id is not None else bookbuild.active_pair()
    p = bookbuild.paths(pid)
    plan = bookbuild.read_plan(pid)
    cached = bookbuild.read_clean(pid)
    scenes: List[Dict[str, Any]] = []
    for bi, item in enumerate(plan):
        for si, sc in enumerate(item.get("scenes") or []):
            raw = "".join((item.get("sents") or [])[sc["from"]:sc["to"]])
            text = cached.get((bi, si)) or raw
            title = _spoken_title(sc.get("title") or "", text)
            text2 = (title + text)[:400]
            scenes.append({
                "bi": bi, "si": si, "title": title,
                "topic": _guess_topic(text2), "chapter": _guess_chapter(text2),
                "chars": len(text), "cleaned": (bi, si) in cached,
                "when": item.get("when") or "",
            })
    # 只把已誊清的段写进草稿；没誊清的在 loose 里提示
    ready = [s for s in scenes if s["cleaned"]]
    loose = [s for s in scenes if not s["cleaned"]]
    chapters_draft = []
    if ready:
        # 口述时间顺序一格不动：只按相邻同话题合并成组（章节归属用 scenes[].chapter 逐条给建议）
        chapters_draft.append(["第一章 我的故事", _adjacent_groups(ready)])
    existing = []
    if p["book"].exists():
        try:
            cfg = book_svc.BookConfig.load(str(p["book"]))
            existing = [c[0] for c in cfg.chapters if isinstance(c, list) and c]
        except Exception:
            existing = []
    out = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "pair_id": pid,
        "existing_chapters": existing,
        "scenes": scenes,
        "draft_chapters": chapters_draft,
        "loose_uncleaned": len(loose),
        "note": "先看建议；apply 才写 book.json（写前备份 .bak-arrange），工作台可继续改。",
    }
    p["dir"].mkdir(parents=True, exist_ok=True)
    (p["dir"] / "arrange_suggestions.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def apply_suggestions(pair_id: Optional[int] = None, *, force: bool = False) -> Dict[str, Any]:
    from . import book as book_svc
    from . import bookbuild

    pid = int(pair_id) if pair_id is not None else bookbuild.active_pair()
    p = bookbuild.paths(pid)
    if not p["book"].exists():
        bookbuild.ensure_pair_dir(pid)
    cfg = book_svc.BookConfig.load(str(p["book"]))
    has_ch = any(isinstance(c, list) and c and c[1] for c in (cfg.chapters or []))
    if has_ch and not force:
        raise ValueError("现有书已有目录结构；确认要覆盖请传 force=True（会先备份 .bak-arrange）")
    sug = suggest(pid)
    if not sug["draft_chapters"]:
        raise ValueError("还没有已誊清的场景，先跑 book_sync full 或清洗后再编排")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    bak = p["book"].with_name(f"book.json.bak-arrange-{stamp}")
    shutil.copy2(p["book"], bak)
    cfg.chapters = sug["draft_chapters"]
    cfg.dump(str(p["book"]))
    return {"written": True, "backup": bak.name, "chapters": len(cfg.chapters),
            "sections": sum(len(g[1]) for ch in cfg.chapters for g in ch[1])}
