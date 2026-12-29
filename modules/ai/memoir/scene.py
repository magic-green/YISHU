# -*- coding: utf-8 -*-
"""场景切分：在原文句界上切，切歪了自动修补。

一条铁律（owner 2026-12-01 亲测推翻过一版）：
**只满足字数约束的切分是错的。** 上一版 35 个接缝里 12 处不合格——
「画一张刘胡兰」被切到了下一节开头，那一节后半截其实在讲练字；
有故事被劈成两半，有半截找不着。字数对了，意思散了。

所以这里分两步：
    1. plan  —— 模型按字数给初稿（粗）
    2. repair —— 纯代码修补，不靠模型重试：
         · 缝隙（模型漏掉的句子）按容量给前段，给不下给后段
         · 超长按句界二分，递归到区间内
         · 碎段按标题相似度并到最像的邻段，并完再查一轮
       修补完还可以再过 seam_check 做语义复核。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

__all__ = ["Source", "Scene", "Segmenter"]

DEFAULT_LO = 250
DEFAULT_HI = 850

PLAN_SYS = """你在给一份口述回忆录的转写稿划分场景。
场景 = 他讲完的一件完整的事。他换了一件事，就是一个新场景。

规则：
1. 每个场景的原文长度在 {lo} 到 {hi} 字之间。
   超过 {hi} 字说明你把好几件事塞在一起了，必须再切开。
   不到 {lo} 字只是上一件事的尾巴，并到关联最强的那一个场景里。
2. 句子全部覆盖，不许漏，不许重叠。
3. 边界要落在「一件事讲完、另一件事开始」的地方。
   同一个故事不许切成两段；上一句话的补语、因果、解释，不许留在下一段开头。
4. 标题要具体，一眼看出讲的什么。写「黄河牌十四寸彩电」不写「童年回忆」。
   4 到 12 个字，不要书名号，不要序号，不要「的回忆」这种尾巴。

只输出 JSON：{{"scenes":[{{"title":"...","from":0,"to":12}}]}}"""


@dataclass
class Source:
    """一篇录音的原文，按句切好。句下标是一切切分的唯一坐标。"""

    rid: str
    when: str
    minutes: int
    body: str
    sents: List[str]

    def nchars(self, a: int, b: int) -> int:
        return len("".join(self.sents[a:b]))

    def slice(self, a: int, b: int) -> str:
        return "".join(self.sents[a:b])


@dataclass
class Scene:
    """一个场景。frm/to 是句下标，text 是誊清后的正文。"""

    bi: int
    si: int
    rid: str
    when: str
    title: str
    frm: int
    to: int
    chars: int = 0
    text: str = ""

    @property
    def key(self) -> tuple:
        return (self.bi, self.si)


@dataclass
class Segmenter:
    lo: int = DEFAULT_LO
    hi: int = DEFAULT_HI
    # 碎段判定：低于 lo 的这个比例就算碎
    tiny: float = 0.72

    # ── 切超长 ──────────────────────────────────────────────
    def split_long(self, src: Source, sc: Dict[str, Any]) -> List[Dict[str, Any]]:
        """按句界二分，递归到区间内。绝不从句子中间下刀。"""
        if src.nchars(sc["from"], sc["to"]) <= self.hi or sc["to"] - sc["from"] < 4:
            return [sc]
        floor = self.lo * 0.6
        best, bestd = None, 10 ** 9
        for k in range(sc["from"] + 2, sc["to"] - 1):
            a, b = src.nchars(sc["from"], k), src.nchars(k, sc["to"])
            if a < floor or b < floor:
                continue
            d = abs(a - b)
            if d < bestd:
                best, bestd = k, d
        if best is None:
            return [sc]
        return (
            self.split_long(src, {**sc, "to": best, "title": sc["title"] + "·前"})
            + self.split_long(src, {**sc, "from": best, "title": sc["title"] + "·后"})
        )

    # ── 碎段合并 ────────────────────────────────────────────
    @staticmethod
    def _sim(a: str, b: str) -> float:
        sa, sb = set(a), set(b)
        return len(sa & sb) / max(len(sa | sb), 1)

    def repair(self, src: Source, scenes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        n = len(src.sents)
        # ① 排序 + 裁到合法范围（模型偶尔给负数或超界）
        scenes = sorted(
            [{**s, "from": max(0, min(n, int(s["from"]))),
              "to": max(0, min(n, int(s["to"])))} for s in scenes],
            key=lambda s: s["from"])
        scenes = [s for s in scenes if s["to"] > s["from"]]
        if not scenes:
            return [{"title": "全文", "from": 0, "to": n}]

        # ② 填缝：裂缝里的句子不能丢，前段放得下就并进前段
        fixed: List[Dict[str, Any]] = []
        for i, s in enumerate(scenes):
            if i == 0 and s["from"] > 0:
                s = {**s, "from": 0}
            if fixed:
                gap = s["from"] - fixed[-1]["to"]
                if gap > 0:
                    if src.nchars(fixed[-1]["from"], s["to"]) <= self.hi:
                        fixed[-1] = {**fixed[-1], "to": s["to"]}
                        continue
                    s = {**s, "from": fixed[-1]["to"]}
            fixed.append(s)
        if fixed[-1]["to"] < n:
            fixed[-1] = {**fixed[-1], "to": n}

        # ③ 切超长
        out: List[Dict[str, Any]] = []
        for s in fixed:
            out.extend(self.split_long(src, s))

        # ④ 并碎段，并完再查，直到稳定
        changed = True
        while changed and len(out) > 1:
            changed = False
            out = [{**s, "chars": src.nchars(s["from"], s["to"])} for s in out]
            for i, s in enumerate(out):
                if s["chars"] >= self.lo * self.tiny:
                    continue
                cands = []
                if i > 0:
                    p = out[i - 1]
                    cands.append((i - 1, self._sim(s["title"], p["title"]),
                                  src.nchars(p["from"], s["to"]) <= self.hi))
                if i < len(out) - 1:
                    q = out[i + 1]
                    cands.append((i + 1, self._sim(s["title"], q["title"]),
                                  src.nchars(s["from"], q["to"]) <= self.hi))
                if not cands:
                    continue
                ok = [c for c in cands if c[2]] or cands
                j = max(ok, key=lambda c: c[1])[0]
                a, b = sorted((i, j))
                merged = {
                    "from": out[a]["from"], "to": out[b]["to"],
                    "title": (out[a]["title"] if len(out[a]["title"]) >= len(out[b]["title"])
                              else out[b]["title"]),
                }
                out = out[:a] + [merged] + out[b + 1:]
                changed = True
                break
        return out

    # ── 模型初稿 ────────────────────────────────────────────
    async def plan_one(self, src: Source, *, on_log=None) -> List[Dict[str, Any]]:
        from . import lane

        sys = PLAN_SYS.format(lo=self.lo, hi=self.hi)
        user = (
            f"全文 {len(src.sents)} 句共 {len(src.body)} 字，按 {self.lo}~{self.hi} 字切场景。\n\n"
            + "\n".join(f"[{i}] {s}" for i, s in enumerate(src.sents))
        )
        r = await lane.chat(
            "extract",
            [{"role": "system", "content": sys}, {"role": "user", "content": user}],
            temperature=0.2, max_tokens=3000, model="deepseek-chat",
        )
        txt = (r.get("text") or "").strip()
        m = re.search(r"\{[\s\S]*\}", txt)
        if not m:
            raise RuntimeError("切分无 JSON: " + txt[:200])
        return json.loads(m.group(0)).get("scenes") or []

    async def plan_all(self, sources: List[Source], *, on_log=None) -> List[Dict[str, Any]]:
        say = on_log or (lambda *a: None)
        out = []
        for bi, src in enumerate(sources):
            raw = await self.plan_one(src, on_log=say)
            scenes = self.repair(src, raw)
            for s in scenes:
                s["chars"] = src.nchars(s["from"], s["to"])
            bad = [s for s in scenes if not (self.lo * 0.72 <= s["chars"] <= self.hi * 1.1)]
            out.append({"rid": src.rid, "when": src.when, "min": src.minutes,
                        "sents": src.sents, "body": src.body, "scenes": scenes})
            flag = f"  ⚠ {len(bad)} 段越界" if bad else ""
            say(f"[{bi}] {src.rid[:8]} {src.when} 原 {len(src.body)} 字 → "
                f"{len(scenes)} 场景{flag}")
            for s in scenes:
                say(f"    {s['from']:3d}-{s['to']:3d} {s['chars']:4d}字  {s['title']}")
        return out
