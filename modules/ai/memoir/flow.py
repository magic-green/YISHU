# -*- coding: utf-8 -*-
"""衔接检查：书的顺序不等于录音顺序，那就要一节一节看接不接得上。

为什么必须有这一步（owner 2026-12-02 定的，原话）：
    「回忆录排序，所有和录音顺序不同的部分再检查一下逻辑连贯性，
      这个是结构编排的重点，固定为检查流程。」

编排会动顺序——把「冬天晨跑」从小学章挪到上学路上，把「砖堆」提到前面，
按话题聚堆之后，同一章里的节往往是隔着好几次录音拼起来的。
每拼一次就有一道缝：上一节结尾还在讲 A，下一节开头已经在讲 B，
读者没听过录音，他不知道中间跳过了什么。

所以三类缝都要查（用（录音序号，场景序号）做坐标，字典序就是录音顺序）：

    inversion  下一节取自更早的录音 —— 顺序真的倒回去了，最需要查
    leap       同一次录音里跨过了中间的段 —— 那段被搬到别处，缝可能断
    cross      换了另一次录音 —— 时间跨度大，天然容易断，但经常是正常的

判据是「一个没听过录音的人读到这儿会不会卡住」，不是「两段话是否同主题」。
同主题但接不上（上一节半件事没讲完）也算不合格。

只输出报告，不改正文——改不改、怎么改，交给人决定。
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

__all__ = ["Section", "Seam", "scan", "check_book", "SEAM_SYS",
           "load_sections", "report"]

# 衔接处各取多少字喂给模型。给多了它会被细节带跑，给少了看不出指代。
TAIL_CHARS = 260
HEAD_CHARS = 260

SEAM_SYS = """你在检查一本口述回忆录的段落衔接。
这些段落来自同一个人的口述录音，但书的顺序**不等于**录音顺序——编排时做过调动。
你的活是：判断调动之后，这两节接在一起读，会不会断。

给你上一节的结尾几句，和下一节的开头几句。

【唯一判据】读者读完这两段，有没有哪一处**不明白**。
不明白只有四种情况，一条一条对照，**四条都不成立才判接得上**：

1. 不知道指谁。下一节开头有「这个」「那次」「那件事」「他」「后来」这类词，
   而它指的东西在上一节里根本没出现过。
2. 话没说完就被切了。上一节结尾明显还在往下讲——正在描述一个场面、
   正在举第二个例子、正在数「第一…第二…」、话说到一半要转但没转完——
   下一节却换到别处。
   🔴 光凭「句子语法完整」不能算讲完了。「这是刘胡兰，有头发、有鼻子、有眼睛」
   语法是完整的，但后面明显还要接着说，这种半件事要抓出来。
   「但唱歌我很喜欢。」这种是收住了，不算半件事。
3. 不知道「所以」从哪来。下一节开头是「所以」「于是」「结果」，
   但上一节并没有给出对应的原因或前情。
4. 回指找不到东西。下一节开头是「回到」「接着说」「刚才」「上次」，
   而前文（就是给你的这一小段）里没有这件事。读者手里只有这本书，没有录音。
   🔴 「回到转学这件事」如果上一节讲的是烤肉摊、整段没提过转学，就是断，
   哪怕这句话本身语法完整、听起来很自然。

【四条都不成立时，以下情况判接得上】
· 上一节把一件事讲完收住了，下一节另起一件不相干的事。口述回忆录本来
  就是一件一件讲的，不需要每节之间都有过渡句。
· 上一节交代了去向，下一节就讲那个去向。例如收在「后来没过多久就转学到了
  电厂子弟小学」，下一节开头「电厂小学就在福利区里」——这是顺接。
  注意这条只管「同一个对象」，不能拿它去放过第 1、4 条。

【明确不能作为判「接不上」的理由】
「太突兀」「不够顺滑」「缺少过渡」「最好加一句衔接」——这是文笔意见，这里不要。
不要去挑文笔，不要建议加过渡句、加修辞、加抒情。

判断时只看给你的这几百字，不要猜整本书别处写了什么。

只输出 JSON：
接得上 {"ok": true}
接不上 {"ok": false, "why": "一句话说清断在哪（落在上面 1~4 的哪一条）", "fix": "一句话说清怎么排能接上"}
"""


@dataclass
class Section:
    """书里的一节。bi/si 是它在录音原文里的坐标。"""

    ch: int
    idx: int
    title: str
    bi: int
    si: int
    text: str = ""

    @property
    def key(self) -> Tuple[int, int]:
        return (self.bi, self.si)


@dataclass
class Seam:
    """相邻两节之间的一道缝。"""

    kind: str           # inversion / leap / cross
    a: Section
    b: Section
    note: str = ""
    ok: Optional[bool] = None
    why: str = ""
    fix: str = ""

    @property
    def label(self) -> str:
        return f"{self.a.title} → {self.b.title}"


_KIND_NAME = {
    "inversion": "顺序倒回",
    "leap": "跨过中间段",
    "cross": "换了一次录音",
}


def scan(sections: List[Section]) -> List[Seam]:
    """找出所有「和录音顺序不同」的接缝。

    字典序 (bi, si) 就是录音顺序：先按讲的先后，同一次录音内按讲的段序。
    """
    seams: List[Seam] = []
    for i in range(len(sections) - 1):
        a, b = sections[i], sections[i + 1]
        ka, kb = a.key, b.key
        # 有一头没有录音坐标（人工切出来的节），判不了顺序，不当成偏离
        if ka[0] < 0 or kb[0] < 0:
            continue
        if kb < ka:
            d = (ka[0] - kb[0]) * 100 + (ka[1] - kb[1])
            seams.append(Seam("inversion", a, b,
                              note=f"下一节取自早 {d} 个位置的录音内容"))
        elif kb[0] != ka[0]:
            seams.append(Seam("cross", a, b,
                              note=f"从第 {ka[0] + 1} 次录音跳到第 {kb[0] + 1} 次"))
        elif kb[1] - ka[1] > 1:
            seams.append(Seam("leap", a, b,
                              note=f"同一次录音里跳过了 {kb[1] - ka[1] - 1} 段"))
    return seams


def _tail(t: str, n: int = TAIL_CHARS) -> str:
    t = t.strip()
    return t if len(t) <= n else "…" + t[-n:]


def _head(t: str, n: int = HEAD_CHARS) -> str:
    t = t.strip()
    return t if len(t) <= n else t[:n] + "…"


async def _check_one(seam: Seam, *, on_log=None) -> None:
    """问一次模型：这道缝接不接得上。失败就当没查过，不阻断流程。"""
    from . import lane

    say = on_log or (lambda *a: None)
    user = (
        f"上一节《{seam.a.title}》结尾：\n{_tail(seam.a.text)}\n\n"
        f"下一节《{seam.b.title}》开头：\n{_head(seam.b.text)}"
    )
    try:
        r = await lane.chat(
            "extract",
            [{"role": "system", "content": SEAM_SYS}, {"role": "user", "content": user}],
            temperature=0.2, max_tokens=400, model="deepseek-chat",
        )
        txt = (r.get("text") or "").strip()
        m = re.search(r"\{[\s\S]*\}", txt)
        if not m:
            seam.ok = None
            seam.why = "模型没给出结论：" + txt[:80]
            return
        d = json.loads(m.group(0))
        seam.ok = bool(d.get("ok"))
        seam.why = str(d.get("why") or "")
        seam.fix = str(d.get("fix") or "")
    except Exception as e:
        seam.ok = None
        seam.why = f"检查失败 {str(e)[:80]}"
        say(f"  ! 衔接检查出错 {seam.label}：{seam.why}")


async def check_book(
    sections: List[Section], *,
    only_deviation: bool = True, on_log=None,
) -> List[Seam]:
    """跑完整检查，返回带结论的缝列表。

    only_deviation=True 只查「和录音顺序不同」的接缝（owner 要的就是这个）；
    False 则每一对相邻节都查，用来做全书体检。
    """
    say = on_log or (lambda *a: None)
    seams = scan(sections)
    if not only_deviation:
        seen = {(s.a.ch, s.a.idx) for s in seams}
        for i in range(len(sections) - 1):
            a, b = sections[i], sections[i + 1]
            if (a.ch, a.idx) not in seen:
                seams.append(Seam("cross", a, b, note="顺序一致，例行体检"))
    if not seams:
        say("没有和录音顺序不同的接缝，全书顺序即录音顺序")
        return []

    say(f"查到 {len(seams)} 道缝需要看："
        + "；".join(f"{_KIND_NAME.get(k, k)}×{sum(1 for s in seams if s.kind == k)}"
                    for k in ("inversion", "leap", "cross")
                    if any(s.kind == k for s in seams)))
    for n, s in enumerate(seams, 1):
        await _check_one(s, on_log=say)
        mark = "✓" if s.ok else ("✗" if s.ok is False else "?")
        say(f"  {n}/{len(seams)} {mark} [{_KIND_NAME[s.kind]}] {s.label}"
            + (f" — {s.why}" if s.why else ""))
    return seams


def report(seams: List[Seam]) -> Dict[str, Any]:
    """汇总成一份可以贴进交付说明的东西。"""
    bad = [s for s in seams if s.ok is False]
    unknown = [s for s in seams if s.ok is None]
    return {
        "total": len(seams),
        "ok": len([s for s in seams if s.ok is True]),
        "bad": len(bad),
        "unknown": len(unknown),
        "items": [
            {"kind": s.kind, "kind_name": _KIND_NAME[s.kind],
             "from": s.a.title, "to": s.b.title,
             "note": s.note, "ok": s.ok, "why": s.why, "fix": s.fix}
            for s in seams
        ],
    }


# ────────────────────────────────────────────────────────────
# 从成稿读：检查要跑在**真正交付的那份稿**上
# ────────────────────────────────────────────────────────────

# 2026-12-02 的教训：拿结构 json 重排一遍去检查，查的不是手上这份稿。
# 成稿上有人工改过的措辞（收录机那节差 32 字、宋涛那节差 9 字），
# 重排会把这些改动抹掉，检查结论也就不作数。所以直接读 md，
# 只从 book.json 取每节的录音坐标。


def load_sections(md_path: str, cfg_path: str) -> List[Section]:
    """按 md 的章/节顺序读，坐标按节名从 book.json 取。

    节名必须在 book.json 里查得到；查不到就记 (-1, -1)，
    scan() 会跳过它，宁可少查一道缝，也不编一个坐标。
    """
    import io

    coord: Dict[str, Tuple[int, int]] = {}
    ch_order: List[str] = []
    if cfg_path and os.path.exists(cfg_path):
        cfg = json.load(io.open(cfg_path, encoding="utf-8"))
        for ch_title, secs in cfg.get("chapters", []):
            ch_order.append(ch_title)
            for raw in secs:
                coord[str(raw[0])] = (int(raw[1][0]), int(raw[1][1]))

    sections: List[Section] = []
    ch_i, sec_i = -1, -1
    cur: Optional[Section] = None
    for line in io.open(md_path, encoding="utf-8").read().split("\n"):
        s = line.strip()
        if s.startswith("### "):
            sec_i += 1
            title = s[4:].strip()
            b, i = coord.get(title, (-1, -1))
            cur = Section(ch=ch_i, idx=sec_i, title=title, bi=b, si=i, text="")
            sections.append(cur)
        elif s.startswith("## "):
            ch_i += 1
            sec_i = -1
            cur = None
        elif s.startswith("# ") or s.startswith("*") or s.startswith("---") or s.startswith("**"):
            continue
        elif cur is not None and s:
            cur.text = (cur.text + "\n" + s if cur.text else s)
    return sections


def _main() -> None:
    """用法：

        # 查成稿里所有「和录音顺序不同」的接缝（默认）
        python -m modules.ai.memoir.flow \\
            --md data/agent_workspace/book.md \\
            --config data/agent_workspace/_book/book.json

        # 全书每一对相邻节都查（体检用，慢）
        python -m modules.ai.memoir.flow --md ... --config ... --all
    """
    import argparse
    import asyncio
    import io

    ap = argparse.ArgumentParser("memoir flow", description="成稿衔接检查")
    ap.add_argument("--md", required=True, help="成稿 md")
    ap.add_argument("--config", help="book.json（提供每节的录音坐标）")
    ap.add_argument("--out", help="报告落盘位置，默认和 md 同目录的 flow_report.json")
    ap.add_argument("--all", action="store_true", help="全书每对相邻节都查")
    args = ap.parse_args()

    def say(*a: Any) -> None:
        print(*a, flush=True)

    secs = load_sections(args.md, args.config)
    named = [s for s in secs if s.bi >= 0]
    say(f"读到 {len(secs)} 节，其中 {len(named)} 节有录音坐标")
    if len(named) < len(secs):
        say("  没有坐标的：" + "；".join(s.title for s in secs if s.bi < 0))

    seams = asyncio.run(check_book(secs, only_deviation=not args.all, on_log=say))
    rep = report(seams)
    # 报告跟着结构文件走（book.json 所在目录），不跟着 md 走——
    # 免得同一份书在两个地方各有一份报告，看的时候不知道哪份是新的。
    base = os.path.dirname(args.config) if args.config else os.path.dirname(args.md)
    out = args.out or os.path.join(base or ".", "flow_report.json")
    io.open(out, "w", encoding="utf-8").write(json.dumps(rep, ensure_ascii=False, indent=1))
    say(f"=== {rep['total']} 道缝：接得上 {rep['ok']}，"
        f"接不上 {rep['bad']}，没结论 {rep['unknown']} ===")
    for it in rep["items"]:
        if it["ok"] is False:
            say(f"  ✗ [{it['kind_name']}] {it['from']} → {it['to']}\n"
                f"     断在：{it['why']}\n     怎么排：{it['fix']}")
    say(f"报告 → {out}")


if __name__ == "__main__":
    _main()

