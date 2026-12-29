# -*- coding: utf-8 -*-
"""事件归属：这条事件（这个故事线）在书里属于哪一节。

为什么要这张表（owner 2026-12-02 定的）：
编排之后，一个故事只能有**一个**主叙事节；别处再提到只能是回指一句。
现在库里没有这个字段，于是同一件事可能在两章各写一遍，而读者不知道
「这是同一件事」还是「另一件事」。人物线断、边界糊，根子都在这里。

口径（机器出候选，人定归属）：
    · 机器按录音坐标算出每条簇「落在哪些节」，这是事实，不含判断；
    · 只落在一节 → 那节就是它的主叙事节，列为候选，**不自动写库**；
    · 落在两节以上 → 列出来交给 owner 拍；
    · 一节都没有 → 说明这条事没进书，单独列，用来决定要不要补写。

🔴 定位必须在**转写原文**（plan.json 的 body/sents）里做，不能在 scenes.json 里做。
    `original_quote` 是抽取时从原文抄下来的，跟原文逐字一致（235 条里 228 条字面命中）；
    scenes.json 是**誊清过**的正文，措辞被模型顺过、还清掉了车载提示音，
    拿它当靶子实测只有一半能对上，剩下全靠窗口兜底猜——2026-12-02 就是这么错的。
    原文 != 成稿，定位靠原文；成稿只用来做反向核对。

坐标链：
    original_quote --find--> 原文里位置 pos --sents长度--> 句子下标 --plan.scenes--> 规划场景号 k
    --内容相似度--> scenes.json 的 si --book.json--> 节名
"""
from __future__ import annotations

import io
import json
import os
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from .book import BookConfig

__all__ = ["locate_all", "scan", "apply_defaults", "report", "candidates"]

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
BOOK_DIR = os.path.join(_ROOT, "data", "agent_workspace", "_book")


# ── 原文一侧：plan.json ─────────────────────────────────────────────────

def _load_plan(plan_path: str) -> List[Dict[str, Any]]:
    """把 plan.json 整理成可定位的样子：原文 + 每句起点 + 场景切点。

    🔴 plan.json 的 body 是**未清理**的原文，里面还留着车载提示音
       （「已退至acc请控制方向升…」）。所以这里**绝不 clean_text**：
       清一次字就少几十个，句子的累计偏移全漂，后面每一步都错位。
    """
    plan = json.load(io.open(plan_path, encoding="utf-8"))
    out = []
    for item in plan:
        sents = item.get("sents") or []
        cum, acc = [], 0
        for s in sents:
            cum.append(acc)
            acc += len(s)
        out.append({
            "rid": item.get("rid"),
            "when": item.get("when"),
            "body": item.get("body") or "".join(sents),
            "sents": sents,
            "cum": cum,
            "scenes": item.get("scenes") or [],
        })
    return out


def _sent_index(cum: List[int], pos: int) -> int:
    """字符位置 → 句子下标（二分，取最后一个起点不超过它的句子）。"""
    lo, hi = 0, len(cum) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if cum[mid] <= pos:
            lo = mid
        else:
            hi = mid - 1
    return lo


def _find_quote(body: str, quote: str) -> Tuple[int, bool]:
    """在原文里找回原话。返回（位置，是否字面命中）。

    🔴 找不到返回 -1，**不许退回 quote_offset 硬猜**：
       offset 是抽取那天在另一份文本上量的，原文一改就作废。
       宁可标存疑，也不给错的归属——错的归属比没有归属更坏，
       它会让 owner 拿着一份看起来完整的表去拍板。
    """
    q = (quote or "").strip()
    if not q:
        return -1, False
    p = body.find(q)
    if p >= 0:
        return p, True
    # 抽取时偶尔会掐掉尾巴或漏一个字，从开头往下缩着碰
    for cut in (24, 18, 12, 8):
        if len(q) > cut:
            p = body.find(q[:cut])
            if p >= 0:
                return p, False
    # 多窗口：十来个字一段，总有一段是对的
    n = len(q)
    if n >= 16:
        step = max(1, (n - 10) // 6)
        for i in range(0, n - 10, step):
            p = body.find(q[i:i + 10])
            if p >= 0:
                return max(0, p - i), False
    return -1, False


# ── 成稿一侧：scenes.json（只用于映射与反向核对）─────────────────────────

def _grams(text: str) -> set:
    t = "".join(ch for ch in (text or "") if not ch.isspace())
    return {t[i:i + 2] for i in range(len(t) - 1)}


def _scene_map(plan: List[Dict[str, Any]],
               rows_sc: List[Dict[str, Any]]) -> Dict[Tuple[int, int], int]:
    """规划场景号 k → scenes.json 的场景号 si（只用来做粗对齐和体检）。

    两边不是一一对应（实测 bi=6 规划 7 个、成稿 8 个，一个是誊清时又切开的），
    所以不能靠 `si == k` 蒙，得按内容相似度配，再强制单调递增。
    """
    out: Dict[Tuple[int, int], int] = {}
    by_bi: Dict[int, List[Dict[str, Any]]] = {}
    for x in rows_sc:
        by_bi.setdefault(int(x["bi"]), []).append(x)

    for bi, item in enumerate(plan):
        mine = sorted(by_bi.get(bi, []), key=lambda r: r["si"])
        if not mine:
            continue
        grams_sc = {x["si"]: _grams(x.get("body")) for x in mine}
        last = -1
        for k, sc in enumerate(item["scenes"]):
            gp = _grams("".join(item["sents"][sc["from"]:sc["to"]]))
            best, best_j = None, -1.0
            for x in mine:
                if x["si"] <= last:
                    continue
                g = grams_sc.get(x["si"]) or set()
                if not gp or not g:
                    continue
                j = len(gp & g) / len(gp | g)
                if j > best_j:
                    best, best_j = x["si"], j
            if best is None:
                continue
            out[(bi, k)] = best
            last = best
    return out


def _dup_scenes(rows_sc: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """找出「同一段文字被塞进两节」的成稿缺陷。

    实测 bi=6 的 si7「买菜路上的账」整段（71 字）就是 si6 尾巴的复制——
    当时想把那一节切出来，切是切了，但 si6 没跟着截短。成稿 md 里已经手工去掉
    重复，scenes.json 还留着。这里查出来是为了：① 报告给 owner；② 定位时把
    这几句归到真正会印出来的那一节（短的那节），不然会挂到隔壁章去。
    """
    out: List[Dict[str, Any]] = []
    by_bi: Dict[int, List[Dict[str, Any]]] = {}
    for x in rows_sc:
        by_bi.setdefault(int(x["bi"]), []).append(x)
    for bi, mine in by_bi.items():
        mine = sorted(mine, key=lambda r: len(r.get("body") or ""))
        for i, small in enumerate(mine):
            gs = _grams(small.get("body"))
            if not gs:
                continue
            for big in mine[i + 1:]:
                gb = _grams(big.get("body"))
                if not gb:
                    continue
                if len(gs & gb) / len(gs) >= 0.9:
                    out.append({"bi": bi, "small": small["si"], "big": big["si"],
                                "small_title": small["title"], "big_title": big["title"],
                                "chars": small.get("chars")})
                    break
    return out


def _sent_scene(plan: List[Dict[str, Any]], rows_sc: List[Dict[str, Any]],
                lam: float = 2.0, w: float = 10.0) -> List[List[int]]:
    """每篇录音：句子下标 → 成稿场景号 si（逐句，不是按场景整块搬）。

    为什么要逐句：规划（plan.json）和成稿（scenes.json）的切点本来就差一两句，
    实测 bi=6 的 si4 实际从第 56 句起、规划写的是第 60 句。整块搬会把跨在
    切缝上的事件挂到隔壁节。用 2 字片段覆盖率句子、再做单调动态规划
    （只能往后走，每往前一节罚 lam），得到的切点和两边都吻合到 ±1 句。

    🔴 单调约束是必须的：他按时间顺序讲，场景也是按时间排的。
       没有这条约束，覆盖率抖动会把远处的场景抢过来。
    """
    by_bi: Dict[int, List[Dict[str, Any]]] = {}
    for x in rows_sc:
        by_bi.setdefault(int(x["bi"]), []).append(x)

    out: List[List[int]] = []
    for bi, item in enumerate(plan):
        mine = sorted(by_bi.get(bi, []), key=lambda r: r["si"])
        sents = item["sents"]
        n, m = len(sents), len(mine)
        if not m or not n:
            out.append([0] * n)
            continue
        gs = [_grams(x.get("body")) for x in mine]
        NEG = -1e9
        dp = [[NEG] * m for _ in range(n)]
        bk = [[0] * m for _ in range(n)]
        for i in range(n):
            gi = _grams(sents[i])
            for s in range(m):
                hit = len(gi & gs[s]) / max(1, len(gi))
                if i == 0:
                    dp[0][s] = hit * w - lam * s
                    continue
                best, adv = dp[i - 1][s], False
                if s > 0 and dp[i - 1][s - 1] - lam > best:
                    best, adv = dp[i - 1][s - 1] - lam, True
                if best <= NEG / 2:
                    continue
                dp[i][s] = best + hit * w
                bk[i][s] = 1 if adv else 0
        s = max(range(m), key=lambda x: dp[n - 1][x])
        path = [0] * n
        path[n - 1] = mine[s]["si"]
        for i in range(n - 1, 0, -1):
            if bk[i][s] == 1:
                s -= 1
            path[i - 1] = mine[s]["si"]
        out.append(path)

    # 复制场景修正：这句明明整句都落在更短的那节里，就归那节
    for d in _dup_scenes(rows_sc):
        small = next((x for x in rows_sc
                      if int(x["bi"]) == d["bi"] and x["si"] == d["small"]), None)
        gs = _grams(small.get("body")) if small else set()
        if not gs:
            continue
        for i, sent in enumerate(plan[d["bi"]]["sents"]):
            gi = _grams(sent)
            if gi and len(gi & gs) / len(gi) >= 0.95:
                out[d["bi"]][i] = d["small"]
    return out


# ── 主流程 ──────────────────────────────────────────────────────────────

def locate_all(db_path: str, cfg_path: str,
               plan_path: Optional[str] = None,
               include_archived: bool = False) -> List[Dict[str, Any]]:
    """每条事件 → 它落在哪一节。返回 [{event_id, cluster, bi, si, section, ...}]。

    🔴 默认**不统计 `status='archived'`**（2026-12-02 修）。
       每次重新抽取，`persist_extraction` 会把上一版事件打上 archived、写入新版，
       两版并存。把它们一起算，结果是 235 条里 80 条是旧版，
       于是「同一件事有两条」满屏都是——其实他根本没重复说，
       重复的是抽取的历史版本。owner 的原话就是「我口述没那么多重复」。
    """
    cfg = BookConfig.load(cfg_path)
    base = os.path.dirname(cfg_path)
    plan_path = plan_path or os.path.join(base, "plan.json")
    rows_sc = json.load(io.open(os.path.join(base, "scenes.json"), encoding="utf-8"))
    plan = _load_plan(plan_path)

    # 节名按 (bi, si) 查；同一场景切两节时用切点原话再分一次
    sec_at: Dict[Tuple[int, int], List[Tuple[str, Optional[str]]]] = {}
    for _ch, secs in cfg.chapters:
        for raw in secs:
            key = (int(raw[1][0]), int(raw[1][1]))
            part = raw[2] if len(raw) > 2 else None
            sec_at.setdefault(key, []).append((raw[0], part))

    smap = _scene_map(plan, rows_sc)
    sent_si = _sent_scene(plan, rows_sc)
    scene_body = {(int(x["bi"]), int(x["si"])): x.get("body") or "" for x in rows_sc}

    rid_of_bi = {item["rid"]: bi for bi, item in enumerate(plan)}
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    rows = db.execute("""
        select e.id, e.story_id, e.story_title, e.summary, e.original_quote,
               e.primary_section, e.echo, e.status, er.recording_id
        from memoir_events e
        left join memoir_event_recordings er on er.event_id = e.id
        where ? or e.status is null or e.status <> 'archived'
    """, (1 if include_archived else 0,)).fetchall()

    out: List[Dict[str, Any]] = []
    for r in rows:
        bi = rid_of_bi.get(r["recording_id"])
        si = k = None
        section, pos, exact, cover = "", -1, False, 0.0
        note = ""

        if bi is None:
            note = "没挂录音（连不上原文）"
        else:
            item = plan[bi]
            pos, exact = _find_quote(item["body"], r["original_quote"] or "")
            if pos < 0:
                note = "原文里找不到这句"
            else:
                s_i = _sent_index(item["cum"], pos)
                si = sent_si[bi][s_i] if s_i < len(sent_si[bi]) else None
                for idx, sc in enumerate(item["scenes"]):
                    if sc["from"] <= s_i < sc["to"]:
                        k = idx
                        break
                if si is None:
                    note = "成稿里没有对应场景"
                else:
                    cands = sec_at.get((bi, si)) or []
                    if not cands:
                        note = "成稿这场景没进书"
                    else:
                        section = cands[0][0]
                        if len(cands) > 1:
                            # 同一场景切成两节：切点原话在**原文**里找偏移
                            for title, part in cands:
                                if not part:
                                    continue
                                cut = item["body"].find(part)
                                if cut >= 0 and pos >= cut:
                                    section = title
                                    break
                        # 反向核对：这条原话的内容，成稿这节里还剩多少
                        gq = _grams(r["original_quote"] or "")
                        gb = _grams(scene_body.get((bi, si), ""))
                        cover = len(gq & gb) / len(gq) if gq else 0.0
                        if not gq:
                            note = "原话为空"

        out.append({
            "event_id": r["id"],
            "cluster": r["story_id"] or f"ev:{r['id']}",
            "story": r["story_title"] or "",
            "summary": (r["summary"] or "")[:36],
            "bi": bi, "k": k, "si": si,
            "section": section, "exact": exact, "cover": round(cover, 2),
            "note": note,
            "primary_section": r["primary_section"] or "",
            "echo": r["echo"] or "",
        })
    return out


def scan(db_path: str, cfg_path: str, plan_path: Optional[str] = None) -> Dict[str, Any]:
    """按簇汇总：落在 0 节 / 1 节 / 多节。不做任何写入。"""
    locs = locate_all(db_path, cfg_path, plan_path)
    rows_sc = json.load(io.open(os.path.join(os.path.dirname(cfg_path), "scenes.json"),
                               encoding="utf-8"))

    cfg = BookConfig.load(cfg_path)
    ch_of: Dict[str, str] = {}
    sec_order: Dict[str, int] = {}
    k = 0
    for ch_title, secs in cfg.chapters:
        for raw in secs:
            ch_of[raw[0]] = ch_title
            sec_order[raw[0]] = k
            k += 1

    clusters: Dict[str, Dict[str, Any]] = {}
    for x in locs:
        c = clusters.setdefault(x["cluster"], {
            "cluster": x["cluster"], "story": x["story"], "events": 0,
            "sections": [], "summaries": [], "weak": 0, "notes": [],
            "covers": [], "first": None, "first_section": "", "has_echo": False,
        })
        c["events"] += 1
        if x.get("echo"):
            c["has_echo"] = True
        if not x["exact"]:
            c["weak"] += 1
        if x["section"]:
            c["covers"].append(x["cover"])
        if x["note"] and x["note"] not in c["notes"]:
            c["notes"].append(x["note"])
        if x["summary"]:
            c["summaries"].append(x["summary"])
        if x["section"] and x["section"] not in c["sections"]:
            c["sections"].append(x["section"])
        if x["section"]:
            key = (x["bi"] if x["bi"] is not None else 99,
                   x["si"] if x["si"] is not None else 99)
            if c["first"] is None or key < c["first"]:
                c["first"] = key
                c["first_section"] = x["section"]

    single, multi, none, thin = [], [], [], []
    for c in clusters.values():
        c["chapters"] = sorted({ch_of.get(s, "?") for s in c["sections"]})
        c["cross_chapter"] = len(c["chapters"]) > 1
        c["adjacent"] = (not c["cross_chapter"]) and all(
            abs(sec_order.get(a, 0) - sec_order.get(b, 0)) == 1
            for i, a in enumerate(c["sections"]) for b in c["sections"][i + 1:])
        c["cover"] = round(sum(c["covers"]) / len(c["covers"]), 2) if c["covers"] else 0.0
        # 归属已经人拍过板的簇，报告里就别再喊「需人定」了
        _ps = {x["primary_section"] for x in locs if x["cluster"] == c["cluster"]}
        c["decided"] = len(_ps) == 1 and "" not in _ps
        c["fixed_to"] = next(iter(_ps)) if c["decided"] else ""
        if len(c["sections"]) == 1:
            single.append(c)
        elif len(c["sections"]) > 1:
            multi.append(c)
        else:
            none.append(c)
        # 说了但成稿里几乎没留下：誊清时被压掉/改写没了，是补写的候选。
        # 已经标成回指（echo 有值）的要排除——那是他隔天开头把别的节复述一遍，
        # 内容好好地在原处，不是丢。
        if c["covers"] and c["cover"] < 0.25 and not c.get("has_echo"):
            thin.append(c)

    # 疑似重复簇：同一个故事被抽成了几条。用并查集分组，
    # 否则「和爸妈一起看电视剧」会和五个近义标题各配一次，清单没法看。
    import difflib
    pool = sorted(clusters.values(), key=lambda x: -x["events"])
    label = [c["story"] or (c["summaries"][0] if c["summaries"] else "") for c in pool]
    parent = list(range(len(pool)))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    pairs = []
    for i in range(len(pool)):
        for j in range(i + 1, len(pool)):
            a, b = label[i], label[j]
            if not a or not b:
                continue
            r = difflib.SequenceMatcher(None, a, b).ratio()
            if r >= 0.7:
                pairs.append((i, j, round(r, 2)))
                ra, rb = find(i), find(j)
                if ra != rb:
                    parent[rb] = ra

    groups: Dict[int, List[int]] = {}
    for i in range(len(pool)):
        groups.setdefault(find(i), []).append(i)
    dups = []
    for idx in groups.values():
        if len(idx) < 2:
            continue
        members = [pool[i] for i in idx]
        # 组内最高相似度，用来说明这条判得准不准
        best = max([r for i, j, r in pairs if i in idx and j in idx] or [0])
        dups.append({
            "stories": [m["story"] or m["cluster"][:8] for m in members],
            "clusters": [m["cluster"] for m in members],
            "events": sum(m["events"] for m in members),
            "ratio": best,
            "example": (members[0]["summaries"] or [""])[0],
        })
    dups.sort(key=lambda d: (-len(d["stories"]), -d["events"]))

    return {
        "total_events": len(locs),
        "total_clusters": len(clusters),
        "single": sorted(single, key=lambda x: -x["events"]),
        "multi": sorted(multi, key=lambda x: (not x["cross_chapter"], -x["events"])),
        # 归属已经点过名的簇，不算「书里没提」
        "missing": sorted([c for c in none if not c.get("decided")],
                          key=lambda x: -x["events"]),
        "thin": sorted(thin, key=lambda x: -x["events"]),
        "dups": dups,
        "dup_scenes": _dup_scenes(rows_sc),
        "exact_events": sum(1 for x in locs if x["exact"]),
        "weak_events": sum(1 for x in locs if not x["exact"] and x["section"]),
        "located": sum(1 for x in locs if x["section"]),
        "unlocated": sum(1 for x in locs if not x["section"]),
        "notes": sorted({x["note"] for x in locs if x["note"]}),
    }


def apply_defaults(db_path: str, cfg_path: str, plan_path: Optional[str] = None,
                   dry_run: bool = True) -> int:
    """把「唯一节 + 全部字面命中」的簇写成候选。

    🔴 默认 dry_run：owner 定的是「机器只出候选，回填要人确认」。
       要真写库得显式 dry_run=False，而且只写两类都干净的簇，
       有存疑事件的一律不碰——一条错的会把整条故事钉错地方。
    """
    rep = scan(db_path, cfg_path, plan_path)
    picks = [c for c in rep["single"] if c["weak"] == 0]
    if dry_run:
        return len(picks)
    db = sqlite3.connect(db_path)
    n = 0
    for c in picks:
        db.execute(
            "update memoir_events set primary_section=? "
            "where (case when story_id is null or story_id='' then 'ev:'||id else story_id end)=?",
            (c["sections"][0], c["cluster"]),
        )
        n += 1
    db.commit()
    return n


def candidates(db_path: str, cfg_path: str,
               plan_path: Optional[str] = None) -> Dict[str, Any]:
    """给 owner 过目用的候选表：每条簇一行，标明能不能直接认。"""
    rep = scan(db_path, cfg_path, plan_path)
    rows = []
    for kind, bucket in (("唯一节", rep["single"]), ("多节", rep["multi"]),
                         ("没进书", rep["missing"])):
        for c in bucket:
            rows.append({
                "cluster": c["cluster"], "kind": kind,
                "story": c["story"] or (c["summaries"][0] if c["summaries"] else ""),
                "events": c["events"], "weak": c["weak"],
                "sections": c["sections"], "chapters": c["chapters"],
                "cross_chapter": c["cross_chapter"],
                "suggest": c["sections"][0] if kind == "唯一节" else "",
                "reason": "；".join(c["notes"][:2]),
                "examples": c["summaries"][:3],
            })
    rows.sort(key=lambda r: ({"多节": 0, "没进书": 1, "唯一节": 2}[r["kind"]], -r["events"]))
    return {"summary": {k: rep[k] for k in ("total_events", "total_clusters", "located",
                                            "unlocated", "exact_events", "weak_events")},
            "dups": rep["dups"], "rows": rows}


def report(rep: Dict[str, Any], cfg_path: Optional[str] = None) -> str:
    chmap: Dict[str, str] = {}
    if cfg_path and os.path.exists(cfg_path):
        cfg = BookConfig.load(cfg_path)
        for ch, secs in cfg.chapters:
            for raw in secs:
                chmap[raw[0]] = ch

    def where(sec: str) -> str:
        return chmap.get(sec, "?")

    lines = []
    lines.append(f"事件 {rep['total_events']} 条 / 簇 {rep['total_clusters']} 个"
                 f"（定位到节 {rep['located']} 条，没定位 {rep['unlocated']} 条）")
    lines.append(f"  原话字面命中 {rep['exact_events']} 条"
                 f"（{rep['exact_events'] / max(1, rep['total_events']):.0%}），"
                 f"靠窗口兜底 {rep['weak_events']} 条")
    lines.append(f"  唯一节 {len(rep['single'])} 簇 → 可作候选")
    _done = sum(1 for c in rep["multi"] if c.get("decided"))
    lines.append(f"  多节   {len(rep['multi'])} 簇 → 已定 {_done}，待定 {len(rep['multi']) - _done}"
                 f"（同一故事写了两处，须有且只有一个主叙事节）")
    lines.append(f"  没进书 {len(rep['missing'])} 簇 → 书里根本没提")
    if rep.get("notes"):
        lines.append("  定位不到的缘由：" + "；".join(rep["notes"]))

    if rep["multi"]:
        cross = [c for c in rep["multi"] if c.get("cross_chapter")]
        inner = [c for c in rep["multi"] if not c.get("cross_chapter")]
        if cross:
            lines.append("\n【跨章·真·一事多处，必须定主叙事节】")
            for c in cross:
                lines.append(f"  {'✓' if c.get('decided') else '⚠'} "
                             f"{c['story'] or c['cluster'][:8]}（{c['events']} 条事件）"
                             + (f"　已定：{c.get('fixed_to', '')}" if c.get("decided") else ""))
                for s in c["sections"]:
                    lines.append(f"      - {s}　［{where(s)}］")
                if c["summaries"]:
                    lines.append(f"      例：{c['summaries'][0]}")
        if inner:
            lines.append("\n【同章相邻两节·多半是节界把一件事切开了】")
            for c in inner:
                lines.append(f"  {'✓' if c.get('decided') else '·'} "
                             f"{c['story'] or c['cluster'][:8]}（{c['events']} 条事件）"
                             f" → {' / '.join(c['sections'])}"
                             + (f"　已定：{c.get('fixed_to', '')}" if c.get("decided") else ""))

    if rep["dups"]:
        lines.append("\n【疑似重复簇·同一件事抽成了几条】")
        for d in rep["dups"]:
            lines.append(f"  · {' ≈ '.join(d['stories'])}"
                         f"（{len(d['stories'])} 簇 / {d['events']} 条事件，"
                         f"最高相似度 {d['ratio']}）")
            if d["example"]:
                lines.append(f"      例：{d['example']}")

    if rep.get("dup_scenes"):
        lines.append("\n【成稿场景重复·同一段字进了两节，得删一节】")
        for d in rep["dup_scenes"]:
            lines.append(f"  ⚠ bi{d['bi']} si{d['small']}「{d['small_title']}」"
                         f"（{d['chars']} 字）整段是 si{d['big']}「{d['big_title']}」的尾巴")

    if rep.get("thin"):
        lines.append("\n【说了但成稿里基本没留下·补写候选】")
        for c in rep["thin"][:15]:
            lines.append(f"  · {c['story'] or c['cluster'][:8]}（{c['events']} 条，"
                         f"覆盖率 {c['cover']:.0%}）"
                         + (f"  例：{c['summaries'][0]}" if c["summaries"] else ""))
        if len(rep["thin"]) > 15:
            lines.append(f"  …还有 {len(rep['thin']) - 15} 个")

    if rep["missing"]:
        lines.append("\n【没进书·要不要补写】")
        for c in rep["missing"][:20]:
            lines.append(f"  · {c['story'] or c['cluster'][:8]}（{c['events']} 条）"
                         + (f"  例：{c['summaries'][0]}" if c["summaries"] else ""))
        if len(rep["missing"]) > 20:
            lines.append(f"  …还有 {len(rep['missing']) - 20} 个")
    return "\n".join(lines)


def sheet(rep: Dict[str, Any], cfg_path: str) -> str:
    """给 owner 过目的一页纸：只放要他拍板的东西，不铺全量。

    机器能定的（唯一节的 131 个簇）不占他的注意力，全在候选表 JSON 里。
    """
    cfg = BookConfig.load(cfg_path)
    ch_of: Dict[str, str] = {}
    for ch, secs in cfg.chapters:
        for raw in secs:
            ch_of[raw[0]] = ch

    L: List[str] = []

    def name(c: Dict[str, Any]) -> str:
        return c["story"] or (c["summaries"][0] if c["summaries"] else c["cluster"])

    L.append("# 事件归属 · 待老板拍板的一页纸")
    L.append("")
    L.append(f"- 事件 {rep['total_events']} 条，簇 {rep['total_clusters']} 个")
    L.append(f"- 原话在转写原文里字面命中 **{rep['exact_events']}** 条"
             f"（{rep['exact_events'] / max(1, rep['total_events']):.0%}）"
             f"，靠窗口兜底 {rep['weak_events']} 条")
    L.append(f"- 落到节的 {rep['located']} 条；落不到的 {rep['unlocated']} 条"
             "（这些是库里没挂录音、连不上原文的）")
    L.append(f"- **要你拍板的只有 {len(rep['multi']) + len(rep['missing'])} 条故事线**，"
             f"其余 {len(rep['single'])} 个只落在一节，候选已经算好在附件里，"
             f"你点一下头就落库。")
    L.append("")

    if rep["multi"]:
        L.append(f"## 一、同一故事写在了两节（{len(rep['multi'])} 个）")
        L.append("")
        L.append("这几条得定**一个主叙事节**——别处再提到只能是回指一句，否则读者不知道是同一件事。")
        L.append("")
        for i, c in enumerate(rep["multi"], 1):
            L.append(f"### {i}. {name(c)}")
            L.append(f"- 事件 {c['events']} 条" +
                     ("｜**跨章**" if c["cross_chapter"] else "｜同章相邻两节"))
            for s in c["sections"]:
                L.append(f"- 出现在：{s}　〔{ch_of.get(s, '?')}〕")
            for e in c["summaries"][:2]:
                L.append(f"- 例：{e}")
            if c.get("first_section"):
                L.append(f"- **机器建议：{c['first_section']}**"
                         f"（这故事最早是在这一节开口的，其余节只留一句回指）")
            L.append("- 定在哪？不同意就划掉改一个 →")
            L.append("")
        L.append("")

    if rep["missing"]:
        L.append(f"## 二、记下来了但书里根本没提（{len(rep['missing'])} 个）")
        L.append("")
        for c in rep["missing"]:
            L.append(f"- **{name(c)}**（{c['events']} 条）"
                     + (f"　例：{c['summaries'][0]}" if c["summaries"] else ""))
            L.append("  - 要不要补写？→")
        L.append("")

    if rep.get("thin"):
        L.append(f"## 三、说了但成稿里基本被压没了（{len(rep['thin'])} 个）")
        L.append("")
        L.append("原话在转写里，成稿那节里对不上两成——誊清时压掉或改写走了。")
        L.append("")
        for c in rep["thin"]:
            L.append(f"- **{name(c)}**（覆盖率 {c['cover']:.0%}）"
                     + (f"　原话：{c['summaries'][0]}" if c["summaries"] else ""))
        L.append("")

    if rep.get("dup_scenes"):
        L.append("## 四、成稿本身有个重复（数据缺陷）")
        L.append("")
        for d in rep["dup_scenes"]:
            L.append(f"- `bi{d['bi']} si{d['small']}`「{d['small_title']}」（{d['chars']} 字）"
                     f"整段是 `si{d['big']}`「{d['big_title']}」的尾巴，"
                     f"两节都在 book.json 里。成稿 md 已手工去重，scenes.json 没跟着截短。")
        L.append("")

    if rep["dups"]:
        L.append(f"## 五、疑似同一件事抽成了几条（{len(rep['dups'])} 组）")
        L.append("")
        L.append("标题高度相似，是抽取时 `story_id` 没归并。合了人物线才连得起来——"
                 "同一个人在同一件事上被算了两次。")
        L.append("")
        for d in rep["dups"]:
            L.append(f"- **{' ≈ '.join(d['stories'])}**"
                     f"（{len(d['stories'])} 簇 / {d['events']} 条事件）")
        L.append("")
    return "\n".join(L)


def _main() -> None:
    import argparse

    ap = argparse.ArgumentParser("memoir assign", description="事件归属：哪条事该在哪一节")
    ap.add_argument("--db", default=os.path.join(_ROOT, "JS-companion", "data", "companion.db"))
    from . import bookbuild as _bb
    _bd = str(_bb.book_dir())
    ap.add_argument("--config", default=os.path.join(_bd, "book.json"))
    ap.add_argument("--out", default=os.path.join(_bd, "assignment_candidates.json"))
    ap.add_argument("--sheet", default=os.path.join(_bd, "assignment_review.md"),
                    help="给 owner 过目的一页纸（markdown）")
    ap.add_argument("--apply", action="store_true",
                    help="把「唯一节且全部字面命中」的簇写进 primary_section（改前先看候选表）")
    args = ap.parse_args()

    rep = scan(args.db, args.config)
    print(report(rep, args.config))

    cand = candidates(args.db, args.config)
    io.open(args.out, "w", encoding="utf-8").write(
        json.dumps(cand, ensure_ascii=False, indent=1))
    print(f"\n候选表 → {args.out}")

    if args.sheet:
        io.open(args.sheet, "w", encoding="utf-8").write(sheet(rep, args.config))
        print(f"待拍板清单 → {args.sheet}")

    n = apply_defaults(args.db, args.config, dry_run=not args.apply)
    if args.apply:
        print(f"已把 {n} 个簇写进 primary_section（多节、有存疑的一个没动）")
    else:
        print(f"可写候选 {n} 个簇（加 --apply 才真写库）")


if __name__ == "__main__":
    _main()
