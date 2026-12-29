# -*- coding: utf-8 -*-
"""按当前章节结构逐节重写（2026-12-08）

和「整本重写」的区别：
  * 整本重写 generate_longform() 不读 book.json，提示词禁止标题 → 交出来是一篇平铺长文；
  * 这里以 book.json 为骨架，章/组/节标题原样保留，只重写每一节的正文，
    最后照常走 save_text() 入库成新的 book 版本。

绑定事件只做「事实校对 + 补漏」，不替代正文。改写失败/过短就保留原节，绝不静默丢字。
"""
from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import MemoirEvent

from . import book, bookbuild, compose, quality, section_bind, terms

FALLBACK = """你是回忆录编辑，把一节正文按指定文风重写一遍。
只用给出的正文和对应事件，不新增任何素材里没有的人、事、时间、地点、数字、对话。
保留全部具体细节，第一人称「我」，按原叙述顺序，不写标题/小标题/结语。
段落之间空一行，每段一两百字。去掉口述填充词，保留说话的节奏。
只输出正文，不要说明。"""

PROMPT_NAME = "memoir_rewrite_section.md"


def _section_metric(body: str, material: str) -> tuple:
    st = quality.sentence_stats(body)
    cov = quality.detail_coverage(material, body, terms.load())["coverage"]
    return (len(st["banned"]), cov, st["first_person_ratio"])


def _metrics_worse(old: str, new: str, material: str) -> bool:
    """B12：重写前后指标比对；禁词变多、细节覆盖明显下降、第一人称明显丢失则保留旧文。"""
    ob, oc, of = _section_metric(old, material)
    nb, nc, nf = _section_metric(new, material)
    if nb > ob:
        return True
    if nc + 0.02 < oc:
        return True
    if of >= 0.5 and nf < of - 0.15:
        return True
    return False


def _event_material(rows: List[MemoirEvent]) -> str:
    out = []
    for e in rows:
        bits = [f"时间：{e.time_label or e.time_display or '记不清'}" if hasattr(e, "time_display") else f"时间：{e.time_label or '记不清'}"]
        if e.kind:
            bits.append(f"类型：{e.kind}")
        if e.summary:
            bits.append(f"概括：{e.summary}")
        if e.content:
            bits.append(f"经过：{e.content}")
        if e.original_quote:
            bits.append(f"原话：{e.original_quote}")
        if e.emotion:
            bits.append(f"感受：{e.emotion}")
        out.append("；".join(bits))
    return "\n".join(out)


async def rewrite_by_structure(
    session: AsyncSession,
    pair_id: int,
    *,
    style: str = "personal",
    job_id: Optional[str] = None,
    progress_cb: Optional[Callable[[int], None]] = None,
) -> Dict[str, Any]:
    # bookbuild._read_json 已在重构中移除；这里直接读，不依赖它的私有函数。
    cfg = json.loads(io.open(bookbuild.paths(pair_id)["book"], encoding="utf-8").read())
    chapters = cfg.get("chapters") or []
    if not chapters:
        raise ValueError("book.json 里没有章节")

    ctx = await compose._prepare_style(session, pair_id, style, True)
    prompt = compose._load_prompt(PROMPT_NAME, FALLBACK)
    prompt += "\n\n" + ctx["hint"]

    binds = section_bind.load_bindings().get("sections", {})
    all_ids = set()
    for rec in binds.values():
        all_ids.update(rec.get("bound") or [])
    events: Dict[str, MemoirEvent] = {}
    if all_ids:
        rows = (await session.execute(
            select(MemoirEvent).where(MemoirEvent.id.in_(list(all_ids)))
        )).scalars().all()
        events = {r.id: r for r in rows}

    rewritten: Dict[str, str] = {}
    skipped: List[str] = []
    kept_old: List[str] = []
    total = sum(len(g[1]) for c in chapters for g in (c[1] or []))
    done = 0

    for ci, ch in enumerate(chapters):
        ch_title, groups = ch[0], ch[1] or []
        for gi, grp in enumerate(groups):
            g_title, secs = grp[0], grp[1] or []
            for si, sec in enumerate(secs):
                title, body = sec[0], sec[1]
                done += 1
                if not isinstance(body, str) or len(body.strip()) < 80:
                    skipped.append(title)
                    if progress_cb:
                        await progress_cb(int(done * 100 / max(1, total)))
                    continue
                rec = binds.get(title) or {}
                ids = rec.get("bound") or []
                material = _event_material([events[i] for i in ids if i in events])
                user = (f"【文风要求】\n{ctx['hint']}\n\n"
                        f"【现有正文】\n{body.strip()}\n\n"
                        + (f"【对应事件（仅校对事实）】\n{material}\n\n" if material else "")
                        + "请按上面的文风重写这一节正文。只输出正文。")
                try:
                    reply = await compose.llm_chat(
                        "compose",
                        [{"role": "system", "content": prompt},
                         {"role": "user", "content": user}],
                        pair_id=pair_id, job_id=job_id, session=session,
                        temperature=0.8, max_tokens=6000,
                    )
                    text, _ = compose.clean_fillers((reply.get("text") or "").strip())
                    text = text.strip()
                    # 模型说套话/截断 → 宁可留原文，也不把稿子写坏
                    if len(text) < max(80, len(body.strip()) * 0.6):
                        skipped.append(title)
                    elif _metrics_worse(body, text, material):
                        skipped.append(title)
                        kept_old.append(title)
                    else:
                        rewritten[title] = text
                except Exception:
                    skipped.append(title)
                if progress_cb:
                    await progress_cb(int(done * 100 / max(1, total)))

    # 把重写结果塞回原结构（顺序、标题、分组一律不动）
    new_chapters = []
    for ch in chapters:
        groups = []
        for grp in ch[1] or []:
            secs = []
            for sec in grp[1] or []:
                secs.append([sec[0], rewritten.get(sec[0], sec[1])])
            groups.append([grp[0], secs])
        new_chapters.append([ch[0], groups])

    new_cfg = dict(cfg)
    new_cfg["chapters"] = new_chapters
    # save_text 会按 md 反推 book.json；这里先把带新正文的结构写回，
    # 再让 render 读它，避免走「场景引用」路径取到旧誊清缓存。
    tmp = bookbuild.paths(pair_id)["book"]
    if tmp.exists():
        tmp.with_suffix(".json.bak_rewrite").write_text(
            io.open(tmp, encoding="utf-8").read(), encoding="utf-8")
    tmp.write_text(json.dumps(new_cfg, ensure_ascii=False, indent=1), encoding="utf-8")

    cfg_obj = book.BookConfig.load(str(tmp))
    result = book.render(cfg_obj, {})
    stat = await bookbuild.save_text(session, pair_id, result.markdown, title=cfg_obj.title)
    stat.update({
        "style": ctx["label"], "profile_scope": ctx.get("profile_scope"),
        "rewritten": len(rewritten), "skipped": skipped,
        "metrics_kept_old": kept_old, "sections": total,
    })
    return stat
