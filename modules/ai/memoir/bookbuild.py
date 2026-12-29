# -*- coding: utf-8 -*-
"""成书流水线的「按目录装配」入口（2026-12-07）

为什么单独一个模块：同一条链以前只存在于 CLI（`scripts/memoir_book_update.py`）
和 APP 的「写整本」任务里，网页工作台拿不到。现在网页要展示并能触发，
所以把「补切分 → 补誊清 → 按 book.json 装配 → 入库 + 刷新网页版」收成一份，
CLI 和后台任务都调它，不各写一遍。

两种模式：
    render   只装配：读现有 plan.json / scenes.json，按 book.json 拼稿入库（秒级，不调模型）
    full     补新：新录音先切场景、再誊清缺的段，然后装配入库（调模型，按段报进度）

结构唯一事实源仍然是 `_book/book.json`：
    chapters: [ [章标题, [ [组标题, [ [节标题, [bi,si] | "正文"], ... ]], ... ]], ... ]
节带字符串正文＝这段不来自录音，改稿直接改 json。
"""
from __future__ import annotations

import contextlib
import contextvars
import io
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[3]          # 项目根目录
REPO = ROOT                                         # 项目根目录
BOOK_DIR = REPO / "data" / "agent_workspace" / "_book"
DB_PATH = str(ROOT / "data" / "yishu.db")

__all__ = ["BOOK_DIR", "DB_PATH", "paths", "read_plan", "read_clean",
           "parse_md", "book_json_from_md", "save_text",
           "plan_sync", "build", "status",
           "owner_pair", "active_pair", "use_pair", "reset_pair", "pair_scope",
           "book_dir", "ensure_pair_dir"]

# ── 按 pair 隔离（2026-12-14 B1）──────────────────────────────────────────
# 主用户（默认 pair 1）使用 data/agent_workspace/_book/；其他用户隔离到
# _book/p<pair_id>/，互不串数据。当前 pair 走 contextvar：worker 执行任务时按
# job.pair_id 设，HTTP 请求由中间件按 token/参数设；脚本默认主用户。
_ACTIVE_PAIR: contextvars.ContextVar = contextvars.ContextVar("memoir_book_pair", default=None)


def owner_pair() -> int:
    try:
        return int(os.getenv("MEMOIR_OWNER_PAIR", "1"))
    except ValueError:
        return 1


def use_pair(pair_id):
    return _ACTIVE_PAIR.set(int(pair_id) if pair_id is not None else owner_pair())


def reset_pair(token) -> None:
    _ACTIVE_PAIR.reset(token)


@contextlib.contextmanager
def pair_scope(pair_id):
    tok = use_pair(pair_id)
    try:
        yield
    finally:
        reset_pair(tok)


def active_pair() -> int:
    v = _ACTIVE_PAIR.get()
    return int(v) if v is not None else owner_pair()


def book_dir(pair_id=None) -> Path:
    pid = int(pair_id) if pair_id is not None else active_pair()
    if pid == owner_pair():
        return BOOK_DIR
    return BOOK_DIR / f"p{pid}"


def ensure_pair_dir(pair_id=None) -> Path:
    """新用户没有 _book 目录时建空书模板（owner 的老目录不碰）。"""
    pid = int(pair_id) if pair_id is not None else active_pair()
    d = book_dir(pid)
    if d != BOOK_DIR:
        d.mkdir(parents=True, exist_ok=True)
        b = d / "book.json"
        if not b.exists():
            b.write_text(json.dumps({
                "title": "我的回忆录", "subtitle": "",
                "out_dir": f"data/agent_workspace/_book/p{pid}",
                "lo": 250, "hi": 850, "clean_lo": 0.62, "clean_hi": 0.78,
                "chapters": [],
                "note": "新用户空书模板（B1，按 pair 隔离后自动生成）",
            }, ensure_ascii=False, indent=1), encoding="utf-8")
    return d


def paths(pair_id=None) -> Dict[str, Path]:
    d = book_dir(pair_id)
    return {
        "dir": d,
        "book": d / "book.json",
        "plan": d / "plan.json",
        "scenes": d / "scenes.json",
    }


def read_plan(pair_id=None) -> List[Any]:
    p = paths(pair_id)["plan"]
    if not p.exists():
        return []
    return json.load(io.open(p, encoding="utf-8"))


def read_clean(pair_id=None) -> Dict[Tuple[int, int], str]:
    p = paths(pair_id)["scenes"]
    out: Dict[Tuple[int, int], str] = {}
    if not p.exists():
        return out
    for x in json.load(io.open(p, encoding="utf-8")):
        if x.get("body"):
            out[(int(x["bi"]), int(x["si"]))] = x["body"]
    return out


def _write_clean(scenes, cached: Dict[Tuple[int, int], str], pair_id=None) -> None:
    rows = []
    for (bi, si), body in sorted(cached.items()):
        sc = scenes.get((bi, si))
        rows.append({"bi": bi, "si": si,
                     "rid": getattr(sc, "rid", ""), "title": getattr(sc, "title", ""),
                     "body": body})
    p = paths(pair_id)["scenes"]
    p.parent.mkdir(parents=True, exist_ok=True)
    io.open(p, "w", encoding="utf-8").write(
        json.dumps(rows, ensure_ascii=False, indent=1))


# ────────────────────────────────────────────────────────────
# 0. 从成稿 md 反推结构（工作台「编辑正文」保存时走这条）
# ────────────────────────────────────────────────────────────


def parse_md(md: str) -> Tuple[str, str, List[Any]]:
    """把 markdown 成稿拆成 (书名, 副标题, chapters[章→组→节])。

    只认标题层级：`#` 书名、`###` 组、`####` 节；`##` 是章。
    章下面没有 `###` 时（老稿），节按 `###` 也算，保持兼容。
    目录块（第一条 `---` 到第二条 `---` 之间）整块跳过，不会混进正文。
    """
    lines = md.split("\n")
    title, subtitle = "", ""
    chapters: List[Any] = []
    ch = grp = None

    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("# ") and not title:
            title = ln[2:].strip()
        elif ln.startswith("*") and ln.rstrip().endswith("*") and not subtitle and not chapters:
            subtitle = ln.strip("*").strip()
        elif ln.strip() == "---":
            j = i + 1
            while j < len(lines) and lines[j].strip() != "---":
                j += 1
            i = j + 1
            continue
        elif ln.startswith("## "):
            break
        i += 1

    anon = None   # 无名组：老稿里节被压到 ###，需要一个组把它们兜住

    while i < len(lines):
        ln = lines[i]
        if ln.startswith("## "):
            ch = [ln[3:].strip(), []]
            chapters.append(ch)
            grp = anon = None
        elif ln.strip().startswith("<!--") and ln.strip().endswith("-->"):
            # 无名组的机器标记（book.render 写的），读者看不到，解析时当作一个空名组。
            # 没有它，节就只能降级成 ###，存回来会被误认成组 → 正文全丢。
            if ch is not None:
                anon = ["", []]
                ch[1].append(anon)
                grp = anon
        elif ln.startswith("### "):
            head = ln[4:].strip()
            # 兼容老稿：无名组时 render 把节写成了 ### 标题 + 正文（没有 #### 子节）。
            # 这类 ### 实际是「节」，不是「组」—— 直接当组会把正文整段丢掉。
            j, body_ahead, sub_ahead = i + 1, False, False
            while j < len(lines):
                t2 = lines[j].strip()
                if t2.startswith("## ") or t2.startswith("### "):
                    break
                if t2.startswith("#### "):
                    sub_ahead = True
                    break
                if t2 and not t2.startswith("<!--"):
                    body_ahead = True
                j += 1
            if body_ahead and not sub_ahead and ch is not None:
                if anon is None:
                    anon = ["", []]
                    ch[1].append(anon)
                grp = anon
                sec = [head, ""]
                grp[1].append(sec)
            else:
                grp = [head, []]
                if ch is not None:
                    ch[1].append(grp)
                anon = None
        elif ln.startswith("#### "):
            if ch is None:
                i += 1
                continue
            if grp is None:
                if anon is None:
                    anon = ["", []]
                    ch[1].append(anon)
                grp = anon
            grp[1].append([ln[5:].strip(), ""])
        elif ln.strip():
            holder = None
            if grp is not None and grp[1]:
                holder = grp[1][-1]
            elif ch is not None and ch[1] and isinstance(ch[1][-1][1], str):
                holder = ch[1][-1]
            if holder is not None and isinstance(holder[1], str):
                holder[1] = (holder[1] + "\n\n" + ln.strip()).strip()
        i += 1
    return title, subtitle, chapters


def book_json_from_md(md: str, title: str = "", pair_id=None) -> Tuple[Any, Dict[str, Any]]:
    """成稿 md → 写回 book.json（每节正文内嵌）。返回 (chapters, 统计)。

    🔴 为什么要这一步：结构唯一事实源是 book.json，而人改稿是直接改 md。
    不同步回来，下次「按目录装配」就会把改过的东西整段丢掉。
    """
    _pid = int(pair_id) if pair_id is not None else active_pair()
    t, subtitle, chapters = parse_md(md)
    if chapters and subtitle.strip() == chapters[0][0].strip():
        subtitle = ""
    data = {
        "title": title or t or "我的回忆录",
        "subtitle": subtitle,
        "out_dir": ("data/agent_workspace/_book" if _pid == owner_pair()
                    else f"data/agent_workspace/_book/p{_pid}"),
        "lo": 250, "hi": 850, "clean_lo": 0.62, "clean_hi": 0.78,
        "chapters": chapters,
        "note": "由成稿 md 反推（工作台「编辑正文」保存 / memoir_book_from_md.py 都走这份）。"
                "每节正文以字符串内嵌，装配幂等；新录音补进来时新节写成 [标题, [bi, si]] 挂到对应组末尾。",
    }
    p = paths(pair_id)["book"]
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        bak = p.with_suffix(".json.bak")
        try:
            io.open(bak, "w", encoding="utf-8").write(io.open(p, encoding="utf-8").read())
        except Exception:  # noqa: BLE001
            pass
    io.open(p, "w", encoding="utf-8").write(json.dumps(data, ensure_ascii=False, indent=1))
    n_grp = sum(len(c[1]) for c in chapters)
    n_sec = sum(len(g[1]) for c in chapters for g in c[1])
    return chapters, {"chapters": len(chapters), "groups": n_grp, "sections": n_sec}


async def save_text(session, pair_id: int, markdown: str, *,
                    title: str = "") -> Dict[str, Any]:
    """工作台里改完正文点保存：md → book.json → 装配 → 入库 → 刷新网页版。"""
    from . import book as book_svc
    from sqlalchemy import func, select

    from core.models.db_models import MemoirDoc

    ensure_pair_dir(pair_id)
    md = markdown.replace("\r\n", "\n")
    # B13：先取保存前的章节，保存后按节统计人工编辑量
    old_chapters: List[Any] = []
    try:
        _bp = paths(pair_id)["book"]
        if _bp.exists():
            old_chapters = json.loads(io.open(_bp, encoding="utf-8").read()).get("chapters") or []
    except Exception:  # noqa: BLE001
        old_chapters = []
    chapters, stat = book_json_from_md(md, title=title, pair_id=pair_id)
    if not chapters:
        raise ValueError("正文里没有任何 `## 章` 标题 —— 至少留一个二级标题当章")

    cfg = book_svc.BookConfig.load(str(paths(pair_id)["book"]))
    result = book_svc.render(cfg, {})            # 全部内嵌，不需要场景

    prev = (await session.execute(
        select(func.max(MemoirDoc.version)).where(
            MemoirDoc.pair_id == pair_id, MemoirDoc.doc_type == "book")
    )).scalar()
    md_path = book_dir(pair_id) / f"全文_v{int(prev or 0) + 1}.md"
    io.open(md_path, "w", encoding="utf-8").write(result.markdown)
    doc_id = await book_svc.save_to_db(session, pair_id, result, doc_type="book",
                                       md_path=str(md_path))
    stat.update({"doc_id": doc_id, "word_count": result.word_count,
                 "dropped": result.dropped, "md_path": str(md_path),
                 "title": cfg.title})
    try:
        from . import edits as edits_svc
        edits_svc.record_save(pair_id, old_chapters, chapters)
    except Exception:  # noqa: BLE001 —— 统计失败不影响保存
        import logging
        logging.getLogger(__name__).warning("编辑量统计失败", exc_info=True)
    return stat


# ────────────────────────────────────────────────────────────
# 1. 补切分（只有 full 模式会调模型）
# ────────────────────────────────────────────────────────────


async def plan_sync(on_progress=None, pair_id=None) -> Tuple[List[Any], List[str]]:
    """把还没切过场景的录音补进 plan.json。返回 (plan, 新切了哪些 rid)。"""
    from . import book as book_svc
    from .scene import Segmenter

    pid = int(pair_id) if pair_id is not None else active_pair()
    ensure_pair_dir(pid)
    srcs = book_svc.load_sources(DB_PATH, pair_id=pid)
    plan = read_plan(pid)
    have = {it["rid"] for it in plan}
    missing = [s for s in srcs if s.rid not in have]
    if not missing:
        return plan, []

    seg = Segmenter(lo=50, hi=850)
    by_rid = {it["rid"]: it for it in plan}
    for n, s in enumerate(missing):
        raw = await seg.plan_one(s)
        scenes = seg.repair(s, raw)
        for sc in scenes:
            sc["chars"] = s.nchars(sc["from"], sc["to"])
        by_rid[s.rid] = {"rid": s.rid, "when": s.when, "min": s.minutes,
                         "sents": s.sents, "body": s.body, "scenes": scenes}
        if on_progress:
            await on_progress(int(60 * (n + 1) / len(missing)),
                              f"切分 {s.rid[:8]} → {len(scenes)} 段")

    # plan 的顺序必须＝load_sources 的顺序（bi 就是下标）
    ordered = [by_rid[s.rid] for s in srcs if s.rid in by_rid]
    io.open(paths(pid)["plan"], "w", encoding="utf-8").write(
        json.dumps(ordered, ensure_ascii=False, indent=1))
    return ordered, [s.rid for s in missing]


# ────────────────────────────────────────────────────────────
# 2. 装配 + 入库（两种模式共用）
# ────────────────────────────────────────────────────────────


def _scenes_of(plan) -> Dict[Tuple[int, int], Any]:
    from .scene import Scene

    out = {}
    for bi, item in enumerate(plan):
        for si, sc in enumerate(item.get("scenes") or []):
            out[(bi, si)] = Scene(bi=bi, si=si, rid=item["rid"], when=item["when"],
                                  title=sc["title"], frm=sc["from"], to=sc["to"],
                                  chars=sc.get("chars", 0))
    return out


async def build(session, pair_id: int, *, mode: str = "full",
                title: Optional[str] = None, on_progress=None) -> Dict[str, Any]:
    """按 book.json 装配成书并入库。返回统计（给任务结果 / 网页显示）。"""
    from . import book as book_svc
    from . import clean as cleaner
    from . import proper as proper_svc

    async def _p(pct: int, msg: str = "") -> None:
        if on_progress:
            await on_progress(pct, msg)

    ensure_pair_dir(pair_id)
    p = paths(pair_id)
    if not p["book"].exists():
        raise FileNotFoundError(f"没有目录文件：{p['book']}")
    cfg = book_svc.BookConfig.load(str(p["book"]))
    if title:
        cfg.title = title

    await _p(5, "读录音清单")
    new_rids: List[str] = []
    if mode == "full":
        plan, new_rids = await plan_sync(on_progress=on_progress, pair_id=pair_id)
    else:
        plan = read_plan(pair_id)
    if not plan:
        raise RuntimeError("plan.json 还是空的：先跑一次「增量更新」把录音切成场景")

    scenes = _scenes_of(plan)
    cached = read_clean(pair_id)
    todo = [] if mode != "full" else [k for k in scenes if k not in cached]
    newly_clean: set = set()
    if todo:
        async def _cl(pct, msg=""):
            await _p(60 + int(30 * pct / 100), msg)

        # B11：默认取本人画像（口述+书面融合，没有就退回任意口径）传给誊清提示词；无画像则空串=通用口述
        style_hint = ""
        try:
            from . import style as style_svc
            style_hint, _scope = await style_svc.style_block(
                session, pair_id, scope="both")
        except Exception:  # noqa: BLE001
            style_hint = ""
        # B12：关键节（每章第一节 + 最长节）低温双候选择优
        dual_keys = set()
        def _keys(node: Any, out: list) -> None:
            if isinstance(node, list):
                if (len(node) >= 2 and isinstance(node[0], str)
                        and isinstance(node[1], list) and len(node[1]) == 2
                        and all(isinstance(x, int) for x in node[1])):
                    out.append(tuple(node[1]))
                    return
                for x in node:
                    _keys(x, out)
        for ch in cfg.chapters or []:
            ks: list = []
            _keys(ch, ks)
            if ks and ks[0] in todo:
                dual_keys.add(ks[0])
        if todo:
            longest = max(todo, key=lambda k: len("".join(
                plan[k[0]]["sents"][plan[k[0]]["scenes"][k[1]]["from"]:
                                   plan[k[0]]["scenes"][k[1]]["to"]])))
            dual_keys.add(longest)
        done = await cleaner.clean_many(
            plan, scenes, todo, lo=cfg.clean_lo, hi=cfg.clean_hi,
            style_hint=style_hint, dual_keys=dual_keys,
            on_progress=lambda k, ok, n: None)
        cached.update(done)
        newly_clean = set(done.keys())
        _write_clean(scenes, cached, pair_id)

    for k, text in cached.items():
        if k in scenes:
            scenes[k].text = text

    # B3/B10（2026-12-14）：空书先挂成章；已有书把新誊清的段挂进「当前未冻结章」
    def _snapshot_book(tag: str) -> None:
        if not p["book"].exists():
            return
        try:
            io.open(p["book"].with_suffix(f".json.bak-{tag}"), "w",
                    encoding="utf-8").write(io.open(p["book"], encoding="utf-8").read())
        except Exception:  # noqa: BLE001
            pass

    if not cfg.chapters:
        auto_secs = []
        for bi, item in enumerate(plan):
            for si, sc in enumerate(item.get("scenes") or []):
                if (bi, si) in cached:
                    auto_secs.append([sc.get("title") or f"片段{si + 1}", [bi, si]])
        if auto_secs:
            cfg.chapters = [["第一章 我的故事", [["口述回忆", auto_secs]]]]
            _snapshot_book("b3")
            cfg.dump(str(p["book"]))
    else:
        def _ref_keys(node: Any, out: set) -> None:
            if isinstance(node, list):
                if (len(node) >= 2 and isinstance(node[0], str)
                        and isinstance(node[1], list) and len(node[1]) == 2
                        and all(isinstance(x, int) for x in node[1])):
                    out.add((node[1][0], node[1][1]))
                for x in node:
                    _ref_keys(x, out)

        refd: set = set()
        _ref_keys(cfg.chapters, refd)
        # 只挂本轮新誊清的段（旧书正文可能是内嵌字符串，不能靠 ref 扫描判断）
        new_keys = sorted(k for k in newly_clean
                          if k in scenes and k in cached and k not in refd)
        if new_keys:
            from . import chapter_lock

            with pair_scope(pair_id):
                act = chapter_lock.active_chapter(cfg.chapters)
            if act is None:
                idx = len(cfg.chapters) + 1
                cfg.chapters.append([f"第{idx}章", [["新增回忆", []]]])
                ci = len(cfg.chapters) - 1
            else:
                ci = act["ci"]
            ch = cfg.chapters[ci]
            if len(ch) < 2 or not isinstance(ch[1], list):
                ch.append([])
            groups = ch[1]
            grp = next((g for g in groups if isinstance(g, list) and len(g) > 1
                        and g[0] == "新增回忆"), None)
            if grp is None:
                grp = ["新增回忆", []]
                groups.append(grp)
            for bi, si in new_keys:
                sc = scenes[(bi, si)]
                grp[1].append([proper_svc.apply(sc.title) or f"片段{si + 1}", [bi, si]])
            _snapshot_book("b10")
            cfg.dump(str(p["book"]))

    await _p(92, "装配")
    result = book_svc.render(cfg, scenes)

    # 文件名跟着库里的版本走，人一眼能对上是第几版
    from sqlalchemy import func, select

    from core.models.db_models import MemoirDoc

    prev = (await session.execute(
        select(func.max(MemoirDoc.version)).where(
            MemoirDoc.pair_id == pair_id, MemoirDoc.doc_type == "book")
    )).scalar()
    md_path = p["dir"] / f"全文_v{int(prev or 0) + 1}.md"
    io.open(md_path, "w", encoding="utf-8").write(result.markdown)

    doc_id = await book_svc.save_to_db(session, pair_id, result, doc_type="book",
                                       md_path=str(md_path))
    await _p(100, "入库完成")
    return {
        "doc_id": doc_id, "word_count": result.word_count,
        "chapters": result.chapter_count, "sections": result.section_count,
        "dropped": result.dropped, "new_recordings": len(new_rids),
        "md_path": str(md_path),
    }


# ────────────────────────────────────────────────────────────
# 3. 现场状态（网页 #docs 页要一眼看清「现在到哪一步」）
# ────────────────────────────────────────────────────────────


def status(pair_id=None) -> Dict[str, Any]:
    """不给 frontend 猜：录音几条、切了几条、誊清几条、目录里挂了几节。"""
    from . import book as book_svc

    pid = int(pair_id) if pair_id is not None else active_pair()
    srcs = book_svc.load_sources(DB_PATH, pair_id=pid)
    plan = read_plan(pid)
    cached = read_clean(pid)
    planned = {it["rid"] for it in plan}
    scene_keys = {(bi, si) for bi, it in enumerate(plan)
                  for si in range(len(it.get("scenes") or []))}
    scene_total = len(scene_keys)

    cfg = None
    chapters = []
    p = paths(pid)
    if p["book"].exists():
        cfg = book_svc.BookConfig.load(str(p["book"]))
        for ch_title, groups in book_svc._shape(cfg.chapters):
            gs = []
            for g_title, secs in groups:
                gs.append({"title": g_title, "sections": [
                    {"title": sec[0],
                     "source": "inline" if isinstance(sec[1], str) else list(sec[1])}
                    for sec in secs]})
            chapters.append({"title": ch_title, "groups": gs})

    sec_total = 0
    need = set()
    for ch in chapters:
        for g in ch["groups"]:
            g["sections"] = [dict(
                s, ok=(s["source"] == "inline" or tuple(s["source"]) in cached))
                for s in g["sections"]]
            for s in g["sections"]:
                if s["source"] != "inline":
                    need.add(tuple(s["source"]))
            sec_total += len(g["sections"])
    # 🔴 只报「目录真要用的段」缺不缺。场景里还有一批没誊清的段是还没挂进目录的
    # （新录音切好了但没排位置），把它们算进 warning 会让一本已经完整成稿的书
    # 一直挂着橙色告警，人就分不清是「缺内容」还是「有素材没排」。
    missing_need = len([k for k in need if k not in cached])
    loose = [k for k in scene_keys if k not in need and k not in cached]
    return {
        "recordings": [{"rid": s.rid[:8], "when": s.when, "chars": len(s.body),
                        "planned": s.rid in planned} for s in srcs],
        "counts": {
            "recordings": len(srcs), "planned": len(planned),
            "scenes": scene_total, "cleaned": len(cached),
            "sections": sec_total,
            "missing_clean": missing_need,          # 目录里缺正文的节所需段数
            "loose_scenes": len(loose),             # 没挂进目录、也没誊清的段
        },
        "book": ({"title": cfg.title, "subtitle": cfg.subtitle,
                  "chapters": chapters} if cfg else None),
        "paths": {k: str(v) for k, v in p.items()},
    }
