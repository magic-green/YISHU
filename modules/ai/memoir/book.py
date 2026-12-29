# -*- coding: utf-8 -*-
"""成书流水线：录音原文 → 场景 → 誊清 → 分段 → 成书入库。

为什么不用 compose.generate_longform：
那条链喂给模型的是 memoir_events 里 100 字上下的**摘要**。摘要再压一遍，
模型只剩两条路——复述摘要（读起来生硬）或者加话凑字数（开始脑补）。
2026-12-01 实测两者都发生了。这条链喂的是录音**原文**，模型只做编辑不改写，
所以能留住他自己的词（高低组合柜、五斗橱、伸缩旋钮、波杆、波轮、红双喜）。

四段职责分开，每段都能单独跑、单独验：
    场景 scene.py      只负责在原文句界上切，不写字
    誊清 clean.py      只负责把一段话整理干净，不切不排
    排版 layout.py     只负责分段，不动一个字
    编排 book.py       只管顺序、组装、入库（本文件）

设计口径（owner 2026-12-01 定，优先级高于任何压缩比）：
    · 没有压缩字数要求，只删废字 / 自我重复 / 残句，细节一个不删。
    · 场景边界必须落在「一件事讲完、另一件事开始」处，不能只看字数。
    · 章节结构由 book.json 提供，人可直接改；代码不写死某本书的目录。
"""
from __future__ import annotations

import io
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from . import layout, proper, terms, transcript_clean
from .scene import Scene, Source, Segmenter

__all__ = [
    "BookConfig", "BookResult",
    "load_source", "load_sources", "count_words",
    "build_book", "render", "save_to_db",
]

# 成书默认落盘位置（可被 BookConfig.out_dir 覆盖）
DEFAULT_OUT = os.path.join("data", "agent_workspace", "_book")


# ────────────────────────────────────────────────────────────
# 1. 底稿：从录音转写里取原文
# ────────────────────────────────────────────────────────────

_TRANS_MARK = "## 原文转录"


def _split_sentences(body: str) -> List[str]:
    return [s.strip() for s in re.split(r"(?<=[。！？])", body) if s.strip()]


def load_source(row: Dict[str, Any]) -> Optional[Source]:
    """把一条 memoir_recordings 记录变成可切分的 Source。

    转写文件读不到就返回 None（不抛异常，缺一条不该让整本书失败）。
    读得到的话先过一遍 transcript_clean：owner 常边开车边录音，
    车的智驾提示音会被 ASR 当成他的话，实测 7 篇全中、共 171 字。
    """
    path = row.get("transcript_path")
    if not path or not os.path.exists(path):
        return None
    raw = io.open(path, encoding="utf-8").read()
    body = raw.split(_TRANS_MARK, 1)[-1].strip()
    # clean_text 返回的是字符串，不是 (文本, 删除数)。以前按二元组解包，
    # 结果 load_sources 一跑就抛 "too many values to unpack"，整条 CLI 起不来。
    body = transcript_clean.clean_text(body)
    # 术语归一 + B6 高置信同音/漏字校正：原文里永远是旧名，成稿要用规范名。
    # 原文文件一个字不动——它是证据；这里只影响生成出来的文本。
    body = proper.asr_correct(body)
    sents = _split_sentences(body)
    if not sents:
        return None
    return Source(
        rid=str(row["id"]),
        when=str(row.get("recorded_at") or "")[:16],
        minutes=int((row.get("duration") or 0) // 60),
        body=body,
        sents=sents,
    )


def load_sources(db_path: str, *, min_chars: int = 100,
                 pair_id: Optional[int] = None) -> List[Source]:
    """按录制时间升序取出所有够长的录音（讲话先后＝事情先后，这是排序基准）。

    🔴 2026-12-07：**半截录音 / 重复上传不能进书**。
    边录边传断过几次，同一次讲话会同时有「只传了前半截」的 superseded 和
    「补全的」两条，两条都进书＝同一段往事讲两遍。同理 duplicate 是同文件重传。
    """
    import sqlite3

    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    # 2026-12-14 B1：传入 pair_id 时只看这个用户的录音（不传＝老口径全部，兼容脚本）
    where = ("transcript_chars > ? and coalesce(status, '') not in "
             "('superseded', 'duplicate', 'failed', 'asr_pending', 'rejected', 'ignored')")
    args: List[Any] = [min_chars]
    if pair_id is not None:
        where += " and pair_id = ?"
        args.append(int(pair_id))
    rows = db.execute(
        "select id, transcript_path, recorded_at, duration from memoir_recordings "
        "where " + where + " order by recorded_at",
        args,
    ).fetchall()
    out = []
    for r in rows:
        src = load_source(dict(r))
        if src:
            out.append(src)
    return out


# ────────────────────────────────────────────────────────────
# 2. 书的形状：章节结构（人可改）
# ────────────────────────────────────────────────────────────


@dataclass
class BookConfig:
    """一本书的目录结构。

    chapters 每项是 (章标题, [(节标题, (录音序号, 场景序号)), ...])。
    这里刻意不写死任何一本书的内容——换一本书就换一份 json。
    """

    title: str = "我的回忆录"
    subtitle: str = ""
    chapters: List[Any] = field(default_factory=list)
    out_dir: str = DEFAULT_OUT
    # 场景切分参数：一段原文 250~850 字是一件事的正常长度
    lo: int = 250
    hi: int = 850
    # 誊清目标区间（占原文比例）。只作参考量，不是压缩任务。
    clean_lo: float = 0.62
    clean_hi: float = 0.78

    @classmethod
    def load(cls, path: str) -> "BookConfig":
        d = json.load(io.open(path, encoding="utf-8"))
        return cls(
            title=d.get("title", cls.title),
            subtitle=d.get("subtitle", ""),
            chapters=d.get("chapters", []),
            out_dir=d.get("out_dir", DEFAULT_OUT),
            lo=int(d.get("lo", 250)),
            hi=int(d.get("hi", 850)),
            clean_lo=float(d.get("clean_lo", 0.62)),
            clean_hi=float(d.get("clean_hi", 0.78)),
        )

    def dump(self, path: str) -> None:
        io.open(path, "w", encoding="utf-8").write(json.dumps({
            "title": self.title, "subtitle": self.subtitle,
            "chapters": self.chapters, "out_dir": self.out_dir,
            "lo": self.lo, "hi": self.hi,
            "clean_lo": self.clean_lo, "clean_hi": self.clean_hi,
        }, ensure_ascii=False, indent=1))


@dataclass
class BookResult:
    title: str
    markdown: str
    word_count: int
    section_count: int
    chapter_count: int
    dropped: List[str] = field(default_factory=list)
    stats: Dict[str, Any] = field(default_factory=dict)


# ────────────────────────────────────────────────────────────
# 3. 排版与组装
# ────────────────────────────────────────────────────────────


def count_words(markdown: str) -> int:
    """正文字数，不含标题行和目录。

    以前用 len(content) 报上去，手机上显示的字数会比实际多几百——
    多出来的是标题和目录里的汉字。
    """
    body = markdown.split("---", 2)[-1] if "---" in markdown else markdown
    lines = [l for l in body.split("\n") if not l.lstrip().startswith("#")]
    return len(re.findall(r"[\u4e00-\u9fa5]", "\n".join(lines)))


def _shape(chapters: List[Any]) -> List[Any]:
    """目录解析 —— 兼容两代写法，返回 [[章标题, [(组标题, [节...]), ...]], ...]。

    老（2026-12-02 起）：章下面直接是节
        ["一 出生", [ ["三轮车从二院回来", [0, 0]], ... ]]

    新（2026-12-07 起）：章下面多一层「组」，节可以挂正文而不挂场景
        ["第一章 童年", [ ["一 出生", [ ["三轮车从二院回来", [0, 0]] ]], ... ]]

    为什么加一层：第一章就有八个组（出生／学龄前／住过的地方／上学路上／小学／玩／
    体育／屏幕和声音），全摊平在一章下面读目录一片糊，排版也没法做二级标题段前段后。

    判据看「章的第二项的第一元素」：老写法是 int（bi），新写法是 list 或 str。
    """
    out = []
    for ch_title, secs in chapters:
        groups: List[Any] = []
        first = secs[0] if secs else None
        nested = bool(first) and len(first) > 1 and (
            isinstance(first[1], str)
            or (isinstance(first[1], list) and (
                not first[1] or isinstance(first[1][0], (list, str)))))
        if nested:
            for raw in secs:
                groups.append((raw[0], list(raw[1])))
        else:
            groups.append((None, list(secs)))
        out.append((ch_title, groups))
    return out


def _toc(chapters: List[Any]) -> str:
    lines = ["---", "", "**目录**", ""]
    for ch_title, groups in _shape(chapters):
        lines.append(f"**{ch_title}**")
        for g_title, secs in groups:
            if g_title:
                lines.append(f"**{g_title}**")
            for item in secs:
                lines.append(f"  · {item[0]}")
    lines += ["", "---", ""]
    return "\n".join(lines)


def _expand(cfg: BookConfig, scenes: Dict[tuple, Scene]) -> List[Dict[str, Any]]:
    """把目录展开成一节一条，正文从场景里取。

    同一个场景可以切成两节，写法是在原有两项后面加第三项——切点那句原话：

        ["转学进来，都是厂里的孩子", [1, 2]]
        ["六年读完，就离开了电厂",   [1, 2], "我在这里一直上到毕业"]

    为什么用「原话」而不是段号：重跑分段时 DP 切出来的段号会变，
    按字找则一直有效；而且人看 json 就知道刀落在哪儿。
    找不到那句话就退回整段——宁可重复显示，也不静默丢字。
    """
    items: List[Dict[str, Any]] = []
    for ch_i, (ch_title, groups) in enumerate(_shape(cfg.chapters)):
        flat = 0
        for g_i, (g_title, secs) in enumerate(groups):
            for raw in secs:
                title = raw[0]
                val = raw[1] if len(raw) > 1 else None
                # 节可以自带正文（str）：这类节不来自场景，改稿只在 json 里改。
                inline = isinstance(val, str)
                items.append({
                    "ch": ch_i, "ch_title": ch_title,
                    "g": g_i, "g_title": g_title, "idx": flat,
                    "title": title,
                    "key": None if inline else tuple(val or ()),
                    "part": raw[2] if (not inline and len(raw) > 2) else None,
                    "text": val if inline else "",
                })
                flat += 1

    by_key: Dict[tuple, List[Dict[str, Any]]] = {}
    for it in items:
        if it["key"] is None:
            continue                      # 自带正文的节不用查场景
        by_key.setdefault(it["key"], []).append(it)

    for key, group in by_key.items():
        sc = scenes.get(key)
        full = (getattr(sc, "text", "") or "").strip() if sc else ""
        if not full:
            continue                      # 没正文的节交给调用方报 missing
        # 术语归一的最后一道：scenes.json 是旧缓存，里面永远是当初誊清时的叫法。
        # 放在这里（而不是只放在读原文那一步），改了纠错表也能立刻反映到稿子上。
        full, _ = terms.apply(full)
        if len(group) == 1 and not group[0]["part"]:
            group[0]["text"] = full
            continue

        pitched = []
        for it in group:
            if it["part"]:
                p = full.find(it["part"])
                if p >= 0:
                    pitched.append((p, it))
        pitched.sort(key=lambda x: x[0])
        head_end = pitched[0][0] if pitched else len(full)
        for it in group:
            if not it["part"]:
                it["text"] = full[:head_end]
        for n, (p, it) in enumerate(pitched):
            end = pitched[n + 1][0] if n + 1 < len(pitched) else len(full)
            it["text"] = full[p:end]
        for it in group:
            if not it["text"]:
                it["text"] = full
    return items


def render(cfg: BookConfig, scenes: Dict[tuple, Scene]) -> BookResult:
    """按 cfg 的顺序把场景拼成 Markdown。

    场景按 (录音序号, 场景序号) 双键取，cfg 里写的就是这两个键，
    所以调顺序＝改 json 里的元组顺序，不用重跑模型。
    """
    body: List[str] = []
    sections = 0
    missing: List[str] = []

    items = _expand(cfg, scenes)
    by_slot: Dict[tuple, List[Dict[str, Any]]] = {}
    for it in items:
        by_slot.setdefault((it["ch"], it["g"]), []).append(it)

    out: List[str] = []
    for ch_i, (ch_title, groups) in enumerate(_shape(cfg.chapters)):
        out.append(f"## {ch_title}")
        out.append("")
        for g_i, (g_title, _secs) in enumerate(groups):
            if g_title:
                out.append(f"### {g_title}")
                out.append("")
            else:
                # 🔴 无名组必须留一个机器可读标记：以前省掉组标题、把节降到 ###，
                #   工作台「编辑正文」存回来时 parse_md 又把 ### 当组，节和正文一起丢。
                #   HTML 注释读者看不见，但往返保住层级。
                out.append("<!-- group: unnamed -->")
                out.append("")
            # 层级恒定：章 ## / 组 ### / 节 ####，绝不在无名组时把节压成 ###
            level = "####"
            for it in by_slot.get((ch_i, g_i), []):
                if not it["text"]:
                    missing.append(f"{it['ch_title']} / {it['title']}")
                    continue
                sections += 1
                out.append(f"{level} {it['title']}")
                out.append("")
                # 段与段之间必须空一行：Markdown 和 Typst 都只认空行分段。
                # 以前用单换行拼，看着换了行，实际还是同一个段落（PDF 里首行缩进也只认一次）。
                for para in layout.split_paragraphs(it["text"]):
                    out.append(para)
                    out.append("")

    head = [f"# {cfg.title}"]
    if cfg.subtitle:
        head += ["", f"*{cfg.subtitle}*"]
    md = "\n".join(head) + "\n\n" + _toc(cfg.chapters) + "\n" + "\n".join(out).rstrip() + "\n"
    words = count_words(md)
    return BookResult(
        title=cfg.title, markdown=md, word_count=words,
        section_count=sections, chapter_count=len(cfg.chapters),
        dropped=missing,
    )


def flow_sections(cfg: BookConfig, scenes: Dict[tuple, Scene]) -> List[Any]:
    """给衔接检查用的节列表：顺序、坐标、正文，和成书完全同一份。"""
    from .flow import Section

    return [
        Section(ch=it["ch"], idx=it["idx"], title=it["title"],
                bi=it["key"][0], si=it["key"][1], text=it["text"])
        for it in _expand(cfg, scenes) if it["text"]
    ]



# ────────────────────────────────────────────────────────────
# 4. 入库：这一步不做，手机上就永远看不到
# ────────────────────────────────────────────────────────────


async def save_to_db(
    session, pair_id: int, result: BookResult, *,
    doc_type: str = "book", md_path: Optional[str] = None,
) -> str:
    """把成稿写进 memoir_docs，APP 的 /docs 列表才拿得到。

    2026-12-02 的教训：前几版成稿只落成了 .md 文件，从没入库，
    于是手机上一直显示空列表，人以为是同步问题，其实是根本没写。
    """
    import uuid

    from sqlalchemy import func, select

    from core.models.db_models import MemoirDoc

    prev = (await session.execute(
        select(func.max(MemoirDoc.version)).where(
            MemoirDoc.pair_id == pair_id,
            MemoirDoc.doc_type == doc_type,
            MemoirDoc.title == result.title,
        )
    )).scalar()

    doc = MemoirDoc(
        id=uuid.uuid4().hex,
        pair_id=pair_id,
        doc_type=doc_type,
        title=result.title,
        content=result.markdown,
        content_path=md_path,
        word_count=result.word_count,
        source_event_ids=[],
        version=int(prev or 0) + 1,
        reviewed=0,
    )
    session.add(doc)
    await session.commit()
    # 2026-12-06：成书入库顺手把网页版刷一遍。
    # owner 要的是「手机和电脑都能打开看」——公网地址一旦发出去就固定了，
    # 每次生成新版本如果不同步，那个链接就一直停在旧稿上。
    # 这里只做「失败不影响成书」的尽力而为，绝不因为写不了静态文件让成书失败。
    if doc_type == "book":
        try:
            from . import web as web_svc

            web_svc.publish(doc.content, doc.title, word_count=doc.word_count,
                            version=doc.version)
        except Exception:  # noqa: BLE001 —— 发布失败只记日志，不是成书失败
            import logging

            logging.getLogger(__name__).warning("书稿网页版发布失败", exc_info=True)
    return doc.id


# ────────────────────────────────────────────────────────────
# 5. 一条链走完
# ────────────────────────────────────────────────────────────


async def build_book(
    sources: List[Source], cfg: BookConfig, *,
    reuse_plan: bool = True, reuse_clean: bool = True,
    style_hint: str = "",
    on_log=None,
) -> Dict[str, Any]:
    """跑完整条链，中间产物逐段落盘，断了能续。

    返回 {"sources":..., "scenes": {(bi,si): Scene}, "result": BookResult}
    """
    say = on_log or (lambda *a: None)
    os.makedirs(cfg.out_dir, exist_ok=True)
    plan_path = os.path.join(cfg.out_dir, "plan.json")
    clean_path = os.path.join(cfg.out_dir, "scenes.json")

    seg = Segmenter(lo=cfg.lo, hi=cfg.hi)

    # ── 场景 ──
    plan = None
    if reuse_plan and os.path.exists(plan_path):
        plan = json.load(io.open(plan_path, encoding="utf-8"))
        say(f"复用已存的切分 {plan_path}")
    if not plan:
        plan = await seg.plan_all(sources, on_log=say)
        io.open(plan_path, "w", encoding="utf-8").write(
            json.dumps(plan, ensure_ascii=False, indent=1))
        say(f"切分落盘 {plan_path}")

    scenes: Dict[tuple, Scene] = {}
    for bi, item in enumerate(plan):
        for si, sc in enumerate(item["scenes"]):
            scenes[(bi, si)] = Scene(
                bi=bi, si=si, rid=item["rid"], when=item["when"],
                title=sc["title"], frm=sc["from"], to=sc["to"],
                chars=sc.get("chars", 0),
            )

    # ── 誊清 ──
    cached: Dict[tuple, str] = {}
    if reuse_clean and os.path.exists(clean_path):
        for x in json.load(io.open(clean_path, encoding="utf-8")):
            if x.get("body"):
                cached[(x["bi"], x["si"])] = x["body"]
        say(f"复用已誊清 {len(cached)} 段")

    todo = [k for k, v in scenes.items() if k not in cached]
    if todo:
        from . import clean as cleaner

        done = await cleaner.clean_many(
            plan, scenes, todo,
            lo=cfg.clean_lo, hi=cfg.clean_hi,
            style_hint=style_hint,
            on_progress=lambda k, ok, n: say(f"  誊清 {k} {'✓' if ok else '✗'} ({n}/{len(todo)})"),
        )
        cached.update(done)
        io.open(clean_path, "w", encoding="utf-8").write(json.dumps([
            {"bi": k[0], "si": k[1], "rid": scenes[k].rid,
             "title": scenes[k].title, "body": v}
            for k, v in sorted(cached.items())
        ], ensure_ascii=False, indent=1))

    for k, text in cached.items():
        if k in scenes:
            scenes[k].text = text

    # ── 组装 ──
    result = render(cfg, scenes)
    if result.dropped:
        say(f"⚠ 有 {len(result.dropped)} 节没拿到正文：" + "；".join(result.dropped[:6]))

    md_path = os.path.join(cfg.out_dir, f"{cfg.title}.md")
    io.open(md_path, "w", encoding="utf-8").write(result.markdown)
    say(f"成稿 {result.word_count} 字 / {result.chapter_count} 章 "
        f"{result.section_count} 节 → {md_path}")
    return {"sources": sources, "scenes": scenes, "result": result, "md_path": md_path}


# ────────────────────────────────────────────────────────────
# 6. 命令行：一条命令跑完，别再临时写脚本
# ────────────────────────────────────────────────────────────


def _main() -> None:
    """用法：

        # 只切分，看看切得对不对（不写字、不花钱）
        python -m modules.ai.memoir.book --db data/yishu.db --plan-only

        # 整本跑完，落 md，不入库
        python -m modules.ai.memoir.book --config data/agent_workspace/_book/book.json

        # 跑完顺手写进 memoir_docs，手机上就能看到
        python -m modules.ai.memoir.book --config ... --save --pair 1
    """
    import argparse
    import asyncio
    import sys

    ap = argparse.ArgumentParser("memoir book", description="原文 → 场景 → 誊清 → 分段 → 成书")
    ap.add_argument("--db", default="data/yishu.db", help="SQLite 数据库路径")
    ap.add_argument("--config", help="book.json（章节结构）。不给就用「全文」一章兜底")
    ap.add_argument("--out", help="产物目录，覆盖 book.json 里的 out_dir")
    ap.add_argument("--pair", type=int, default=1, help="入库用的 pair_id")
    ap.add_argument("--plan-only", action="store_true", help="只切分，不誊清")
    ap.add_argument("--save", action="store_true", help="写进 memoir_docs（手机可见）")
    ap.add_argument("--check-flow", action="store_true",
                    help="查「和录音顺序不同」的接缝接不接得上（结构编排必跑）")
    ap.add_argument("--check-flow-all", action="store_true",
                    help="全书每一对相邻节都查，不只查偏离录音顺序的")
    ap.add_argument("--fresh", action="store_true", help="忽略已有中间产物，全部重跑")
    ap.add_argument("--title", help="书名，覆盖 book.json")
    args = ap.parse_args()

    def say(*a: Any) -> None:
        print(*a, flush=True)

    if args.config and os.path.exists(args.config):
        cfg = BookConfig.load(args.config)
    else:
        cfg = BookConfig()
    if args.out:
        cfg.out_dir = args.out
    if args.title:
        cfg.title = args.title
    os.makedirs(cfg.out_dir, exist_ok=True)

    sources = load_sources(args.db)
    if not sources:
        say("没有可用的转写稿：先确认 memoir_recordings 里有 transcript_path 且字数够")
        sys.exit(1)
    say(f"取到 {len(sources)} 篇录音，原文合计 "
        f"{sum(len(s.body) for s in sources)} 字")

    if args.plan_only:
        seg = Segmenter(lo=cfg.lo, hi=cfg.hi)
        plan = asyncio.run(seg.plan_all(sources, on_log=say))
        io.open(os.path.join(cfg.out_dir, "plan.json"), "w", encoding="utf-8").write(
            json.dumps(plan, ensure_ascii=False, indent=1))
        say(f"切分结果已存 {cfg.out_dir}/plan.json（共 "
            f"{sum(len(x['scenes']) for x in plan)} 个场景）")
        return

    # 没给目录就一章兜底：全部场景顺序排下来，节名用切分出来的标题
    if not cfg.chapters:
        import asyncio as _a
        seg = Segmenter(lo=cfg.lo, hi=cfg.hi)
        plan_path = os.path.join(cfg.out_dir, "plan.json")
        if not args.fresh and os.path.exists(plan_path):
            plan = json.load(io.open(plan_path, encoding="utf-8"))
        else:
            plan = _a.run(seg.plan_all(sources, on_log=say))
            io.open(plan_path, "w", encoding="utf-8").write(
                json.dumps(plan, ensure_ascii=False, indent=1))
        secs = []
        for bi, item in enumerate(plan):
            for si, sc in enumerate(item["scenes"]):
                secs.append((sc["title"], (bi, si)))
        cfg.chapters = [("全文", secs)]

    out = asyncio.run(build_book(
        sources, cfg, reuse_plan=not args.fresh, reuse_clean=not args.fresh, on_log=say))
    r = out["result"]
    say(f"\n{cfg.title}：{r.chapter_count} 章 {r.section_count} 节 {r.word_count} 字")

    # ── 衔接检查：结构编排的收尾动作，owner 定为固定流程 ──
    if args.check_flow or args.check_flow_all:
        from . import flow

        secs = flow_sections(cfg, out["scenes"])
        say(f"\n── 衔接检查 ── {len(secs)} 节")
        seams = asyncio.run(flow.check_book(
            secs, only_deviation=not args.check_flow_all, on_log=say))
        rep = flow.report(seams)
        io.open(os.path.join(cfg.out_dir, "flow_report.json"), "w", encoding="utf-8").write(
            json.dumps(rep, ensure_ascii=False, indent=1))
        say(f"=== {rep['total']} 道缝：接得上 {rep['ok']}，"
            f"接不上 {rep['bad']}，没结论 {rep['unknown']} ===")
        for it in rep["items"]:
            if it["ok"] is False:
                say(f"  ✗ [{it['kind_name']}] {it['from']} → {it['to']}\n"
                    f"     断在：{it['why']}\n     怎么排：{it['fix']}")
        say(f"报告 → {os.path.join(cfg.out_dir, 'flow_report.json')}")

    if args.save:
        from core.database import AsyncSessionLocal

        async def _save() -> str:
            async with AsyncSessionLocal() as s:
                return await save_to_db(s, args.pair, r, doc_type="book",
                                        md_path=out["md_path"])

        did = asyncio.run(_save())
        say(f"已入库 memoir_docs id={did}（手机上「回忆」页刷新就能看到）")


if __name__ == "__main__":
    _main()
