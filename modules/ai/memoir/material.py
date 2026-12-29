# -*- coding: utf-8 -*-
"""节 ↔ 素材（场景）归因：把「这一节的正文是从哪几段录音誊清拼出来的」建起来（2026-12-09）

为什么要有这一层
----------------
结构编辑页原来让「节 ← 事件（memoir_events）」。实测下来这条路是断的：
  · 事件库 276 条是**粗摘要**，只覆盖主线；
  · 成稿的 53 节正文是**场景誊清**（`_book/scenes.json`，55 段、24001 字）装配出来的；
  · 于是「砖堆/喂猪」「旱冰鞋」「学前班大铁门」这些细节在事件库里根本不存在
    （关键字实测：砖 0 条、旱冰 0 条、学前班 0 条、猪 0 条），
    节自然绑 0 个事件，候选池只能推出「父母上班/住平房」这种泛条目。
结论：**节的素材锚应该是场景，不是事件**。事件只保留它的长处——时间/地点/人物/情绪标签。

这一层只做归因，不动任何真源：
  读 `book.json`（节标题+正文，按书内顺序）与 `scenes.json`（场景正文，按录音时间顺序），
  用「正文相似度 + 标题相似度」做**单调对齐**（动态规划，允许一段场景并进一节、
  允许跳掉个别没进书的场景），输出 `section_materials.json`：
      {节标题: {"scenes": [{"bi","si","title","score","chars"}], "score": 最高分, "how": "align"}}
全书时间顺序一致，所以强制单调对齐比逐节取 top-k 稳得多——逐节取 top-k 会把
「三年级」的节配到「六年级」的场景上，看着像匹配算法不行，其实是缺了顺序约束。
"""
from __future__ import annotations

import io
import json
import shutil
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

BOOK_DIR_PATH = None  # 延迟到 paths() 里解析，避免循环导入


def _paths() -> Dict[str, str]:
    from . import bookbuild
    d = bookbuild.book_dir()
    return {
        "book": str(d / "book.json"),
        "scenes": str(d / "scenes.json"),
        "out": str(d / "section_materials.json"),
    }


def _read_json(path: str, default: Any) -> Any:
    try:
        return json.loads(io.open(path, encoding="utf-8").read())
    except Exception:
        return default


def load_sections() -> List[Dict[str, Any]]:
    """按书内顺序摊平 book.json 的节。"""
    from . import book as book_mod

    cfg = _read_json(_paths()["book"], {})
    out: List[Dict[str, Any]] = []
    for ci, ch in enumerate(cfg.get("chapters") or []):
        try:
            ch_title, groups = ch[0], ch[1]
        except Exception:
            continue
        for gi, grp in enumerate(groups or []):
            try:
                g_title, secs = grp[0], grp[1]
            except Exception:
                continue
            for si, sec in enumerate(secs or []):
                try:
                    title, text = sec[0], sec[1]
                except Exception:
                    continue
                out.append({"sid": f"c{ci}-g{gi}-s{si}", "chapter": ch_title,
                            "group": g_title, "title": title,
                            "text": text if isinstance(text, str) else ""})
    return out


def load_scenes() -> List[Dict[str, Any]]:
    """按录音时间顺序摊平 scenes.json（誊清缓存）。"""
    rows = _read_json(_paths()["scenes"], [])
    out = []
    for x in rows or []:
        try:
            bi, si = int(x["bi"]), int(x["si"])
        except Exception:
            continue
        out.append({"bi": bi, "si": si, "rid": x.get("rid") or "",
                    "title": (x.get("title") or "").strip(),
                    "text": x.get("body") or ""})
    out.sort(key=lambda r: (r["bi"], r["si"]))
    return out


def _sim_matrix(sections: List[Dict[str, Any]], scenes: List[Dict[str, Any]]):
    """正文 char2-4 TF-IDF 余弦 + 标题 char2-3 余弦。"""
    from sklearn.feature_extraction.text import TfidfVectorizer

    def _norm(s: str) -> str:
        return "".join((s or "").split())

    s_body = [_norm(s["text"]) or _norm(s["title"]) for s in sections]
    e_body = [_norm(s["text"]) or _norm(s["title"]) for s in scenes]

    vec = TfidfVectorizer(analyzer="char", ngram_range=(2, 4), min_df=1,
                          max_features=160000, sublinear_tf=True)
    m = vec.fit_transform(s_body + e_body)
    A, B = m[:len(sections)], m[len(sections):]
    body = (A @ B.T).toarray()

    tv = TfidfVectorizer(analyzer="char", ngram_range=(2, 3), min_df=1, sublinear_tf=True)
    tm = tv.fit_transform([_norm(s["title"]) for s in sections] + [e["title"] for e in scenes])
    TA, TB = tm[:len(sections)], tm[len(sections):]
    title = (TA @ TB.T).toarray() if sections and scenes else np.zeros((len(sections), len(scenes)))
    return 0.82 * body + 0.18 * title


def align(score: np.ndarray) -> List[List[int]]:
    """一对一最优分派（匈牙利），返回 aligned[i] = [场景下标...]（0 或 1 个）。

    为什么不是「逐节取最像的那段」：53 节抢 55 段场景，逐节取 top-1 会让好几节
    挤到同一段、另一些段没人要（实测「十个十为什么是一百」「音乐美术夏令营」
    都被分到别人家去了）。一对一最优分派保证「每段素材只归一节」，均分从
    0.52 提到 0.67，低于 0.2 的从 15 节降到 4 节。

    也不用「按顺序单调对齐」：这本书的章是按主题重排的（第三章「住过的地方」
    把同一话题的地点、人物从不同录音里抽出来聚在一起），成稿顺序和录音顺序
    本来就不是一条线，硬按顺序对齐反而全盘错位（实测只有 11/53 节落在顺序邻域）。
    """
    n, m = score.shape
    out: List[List[int]] = [[] for _ in range(n)]
    try:
        from scipy.optimize import linear_sum_assignment

        rows, cols = linear_sum_assignment(-score)
        for i, j in zip(rows.tolist(), cols.tolist()):
            out[i] = [int(j)]
    except Exception:  # 没装 scipy：退化成贪心，先到先得
        order = np.dstack(np.unravel_index(np.argsort(-score, axis=None), score.shape))[0]
        taken_r, taken_c = set(), set()
        for i, j in order:
            if i in taken_r or j in taken_c:
                continue
            taken_r.add(int(i))
            taken_c.add(int(j))
            out[int(i)] = [int(j)]
    return out


FLOOR = 0.20      # 低于这个相似度就算「没认出来」，标 need_review，不硬塞
# 多出来的场景，只要够得上 FLOOR 就并进最像的那一节（一节可以吃掉多段）。
# 原值 0.55 是在「正文≈誊清原文」时定的；成稿经过文学改写后相似度会掉到
# 0.21–0.51，实测 8 段内容明明已经写进正文的誊清段长期挂成 orphan，又顺着
# coverage 链路把同一录音的 23 条事实误判成「结构里没录入」挡住生成。
MERGE = 0.20


def build(write: bool = True) -> Dict[str, Any]:
    all_sections = load_sections()
    scenes = load_scenes()
    # 🔴 冻结章不重算：它的正文已经定稿，素材锚再抖一次只会让人以为内容变了。
    # 旧记录原样贴回，别让「↻ 素材归因」把冻结章的原材料卡清空。
    try:
        from . import chapter_lock

        frozen = chapter_lock.frozen_section_titles()
    except Exception:
        frozen = set()
    kept: Dict[str, Any] = {}
    if frozen:
        prev = (_read_json(_paths()["out"], {}).get("ready") or {}).get("sections") or {}
        kept = {t: prev[t] for t in frozen if t in prev}
        sections = [s for s in all_sections if s["title"] not in frozen]
        if not sections:
            raise RuntimeError("所有章都已冻结，没有可归因的节；要重算先解冻一章")
    else:
        sections = all_sections
    if not sections or not scenes:
        raise RuntimeError("book.json 没有节，或 scenes.json 还没誊清缓存")
    score = _sim_matrix(sections, scenes)
    spans = align(score)

    # 分派出来的配对如果相似度仍低于 FLOOR，就当没认出来：宁可留空标 need_review，
    # 也不要把一段泳池素材硬挂到「音乐、美术和夏令营」上（实测 0.007 就被派过去了）。
    used: set = set()
    for i, span in enumerate(spans):
        spans[i] = [j for j in span if score[i, j] >= FLOOR]
        used.update(spans[i])

    # 冻结章已经认领过的场景也算「已用」—— 否则它们会掉进 orphans，或者被下面
    # 的「多出来的段并进最像的那节」塞给别的章（正文就串章了）。
    if kept:
        j_of = {(s["bi"], s["si"]): j for j, s in enumerate(scenes)}
        for rec in kept.values():
            for sc in rec.get("scenes") or []:
                if not isinstance(sc, dict):
                    continue
                j = j_of.get((sc.get("bi"), sc.get("si")))
                if j is not None:
                    used.add(j)

    # 一对一之后剩下的场景（55 段比 53 节多 2 段）：够像就并进那一节，不够像就留白
    for j in range(len(scenes)):
        if j in used:
            continue
        i = int(np.argmax(score[:, j]))
        if score[i, j] >= MERGE:
            spans[i].append(j)
            used.add(j)
            spans[i].sort()

    rows = []
    for i, s in enumerate(sections):
        picks = [{"bi": scenes[j]["bi"], "si": scenes[j]["si"],
                  "title": scenes[j]["title"],
                  "score": round(float(score[i, j]), 4),
                  "chars": len(scenes[j]["text"]),
                  # 给工作台直接看原文开头，省一次接口
                  "preview": " ".join(scenes[j]["text"].split())[:120]} for j in spans[i]]
        top = max([p["score"] for p in picks], default=0.0)
        rows.append({"title": s["title"], "sid": s["sid"], "chapter": s["chapter"],
                     "group": s["group"], "score": round(top, 4),
                     "scenes": picks,
                     "need_review": bool(top < FLOOR)})

    # 没进结构的录音段：这是「结构漏了内容」的硬信号，直接摆在页面上让人补节。
    # 游泳就是这么丢的：13-0 农行路口的简易泳池 / 14-0 厂里游泳池学游泳 两段
    # 谁都没挂上，成稿里就只剩旱冰鞋那一节末尾一句「另一个运动是游泳」。
    orphans = [{"bi": scenes[j]["bi"], "si": scenes[j]["si"], "title": scenes[j]["title"],
                "chars": len(scenes[j]["text"]),
                "preview": " ".join(scenes[j]["text"].split())[:120]}
               for j in range(len(scenes)) if j not in used]

    result = {
        "version": 1,
        "method": "tfidf-char2-4 + 一对一最优分派（节←场景誊清）",
        "scenes_total": len(scenes),
        "sections_total": len(all_sections),
        "sections_skipped_frozen": len(frozen) if frozen else 0,
        "sections_with_scene": sum(1 for r in rows if r["scenes"]),
        "scenes_used": len(used),
        "mean_score": round(float(np.mean([r["score"] for r in rows])), 3),
        "need_review": [r["title"] for r in rows if r["need_review"]],
        "orphans": orphans,
        "ready": {"version": 1, "sections": {**{r["title"]: r for r in rows},
                                             **kept}},
    }
    if write:
        p = _paths()["out"]
        io.open(p, "w", encoding="utf-8").write(
            json.dumps(result, ensure_ascii=False, indent=1))
        result["path"] = p
    return result


__all__ = ["build", "align", "load_sections", "load_scenes", "material_of", "map_all",
           "orphans", "claim_scene", "coverage"]


def map_all() -> Dict[str, Any]:
    """全部节的素材锚（一次读完，页面别一节一次读盘）。"""
    d = _read_json(_paths()["out"], {})
    return (d.get("ready") or {}).get("sections") or {}


def material_of(title: str) -> Dict[str, Any]:
    """某一节的素材锚（给接口/工作台用）。"""
    return map_all().get(title) or {}


def orphans() -> List[Dict[str, Any]]:
    """有素材、但没被任何节认领的录音段 —— 结构漏内容的硬信号。"""
    d = _read_json(_paths()["out"], {})
    return d.get("orphans") or []


def claim_scene(bi: int, si: int, section_title: str) -> Dict[str, Any]:
    """人工认领一段 orphan 誊清：把它记进节的素材锚，并从 orphans 里摘掉。

    与 build() 的自动归因相对：这里是用户明确说「这段就归这节」，所以
    score 给 1.0（算法分绝不会这么整齐），并在节记录上留 manual_added。
    只改 section_materials.json，不碰 book.json 正文（正文由路由层追加）。
    写盘前先 copy2 一份 .bak，和 book.json 的保存口径保持一致。
    """
    p = _paths()["out"]
    data = _read_json(p, {})
    sections = (data.get("ready") or {}).get("sections") or {}
    rec = sections.get(section_title)
    if not isinstance(rec, dict):
        raise ValueError(f"节「{section_title}」不在 ready.sections 里，没法认领场景")

    bi, si = int(bi), int(si)
    sc = next((x for x in load_scenes() if x["bi"] == bi and x["si"] == si), None)
    if sc is None:
        raise ValueError(f"没有场景 {bi}-{si}")

    scene_list = rec.setdefault("scenes", [])
    # 幂等：重复点同一段只认领一次
    if not any(isinstance(x, dict) and x.get("bi") == bi and x.get("si") == si
               for x in scene_list):
        scene_list.append({
            "bi": bi, "si": si,
            "title": sc.get("title") or "",
            "score": 1.0,                    # 人工指定，明显区别于算法分
            "chars": len(sc.get("text") or ""),
            "preview": " ".join((sc.get("text") or "").split())[:120],
        })
    rec["manual_added"] = True               # 这节有人手认过，重算归因时心里有数

    orphans = [x for x in (data.get("orphans") or [])
               if not (x.get("bi") == bi and x.get("si") == si)]
    data["orphans"] = orphans
    shutil.copy2(p, str(p) + ".bak")
    io.open(p, "w", encoding="utf-8").write(
        json.dumps(data, ensure_ascii=False, indent=1))
    return {"orphans_left": len(orphans), "section_title": section_title,
            "bi": bi, "si": si}


def coverage(items: List[Dict[str, Any]], rid_map: Dict[str, str]) -> Dict[str, Any]:
    """正文收录盘点：事件 → 录音 → 场景段 → 有没有被某节认领。

    正文本是文学化改写，字面匹配不可用（321 条只命中 16 条）。可靠链路是
    事件关联的 recording_id → scenes.json 里该 rid 的场景段 →
    section_materials.ready.sections 里这些段有没有被某节认领。
    一段录音常切出多段场景，按 rid 聚合：全部认领才算 full，部分算 partial。
    no_scene（有录音没场景）归桶时并进 no_recording —— 用户只关心「没进正文」。
    """
    data = _read_json(_paths()["out"], {})
    sections = (data.get("ready") or {}).get("sections") or {}

    # (bi,si) → 第一个认领它的节标题（同一段理论上只归一节，取首个兜底）
    claimed: Dict[Tuple[int, int], str] = {}
    for title, rec in sections.items():
        if not isinstance(rec, dict):
            continue
        for sc in rec.get("scenes") or []:
            if not isinstance(sc, dict):
                continue
            try:
                key = (int(sc["bi"]), int(sc["si"]))
            except (KeyError, TypeError, ValueError):
                continue
            claimed.setdefault(key, title)

    # rid → [(bi,si), ...]：同一段录音的多段场景要整组看
    rid_scenes: Dict[str, List[Tuple[int, int]]] = {}
    scene_titles: Dict[Tuple[int, int], str] = {}
    for sc in load_scenes():
        rid = sc.get("rid") or ""
        if not rid:
            continue
        key = (sc["bi"], sc["si"])
        rid_scenes.setdefault(rid, []).append(key)
        scene_titles.setdefault(key, sc.get("title") or "")

    buckets = {"full": 0, "partial": 0, "none": 0, "no_recording": 0}
    by_topic: Dict[str, Dict[str, int]] = {}
    out: List[Dict[str, Any]] = []
    # 一条事件可能关联多段录音（尤其事件合并之后）。旧口径只取 rid_map 里最后一条，
    # 结果是「并进一条已进正文的事件，反而因为带过来一段没写进正文的录音被判成没录入」。
    # 现在逐段算、取最好的一段：只要有一段场景全进了正文，这条就不该再追问。
    severity = {"full": 0, "partial": 1, "none": 2, "no_scene": 3, "no_recording": 4}
    for ev in items or []:
        eid = ev.get("id")
        single = ev.get("rid") or rid_map.get(eid) or ""
        rids = ev.get("rids") or ([single] if single else [])
        if not isinstance(rids, (list, tuple)):
            rids = [rids]
        variants = []
        for rid in rids:
            keys = rid_scenes.get(rid, []) if rid else []
            if not rid:                   # 没有录音关联
                cov = "no_recording"
            elif not keys:                # 有录音但没誊清场景段
                cov = "no_scene"
            else:
                hits = [k for k in keys if k in claimed]
                cov = ("full" if len(hits) == len(keys)
                       else "partial" if hits else "none")
            cby: List[str] = []
            for k in keys:
                t = claimed.get(k)
                if t and t not in cby:
                    cby.append(t)
            miss = [{"bi": k[0], "si": k[1], "title": scene_titles.get(k, "")}
                    for k in keys if k not in claimed]
            variants.append((severity[cov], rid, cov, cby, miss))
        if variants:
            _, rid, cov, claimed_by, missing = min(variants, key=lambda v: v[0])
        else:
            rid, cov, claimed_by, missing = "", "no_recording", [], []
        out.append({**ev, "coverage": cov, "rid": rid,
                    "claimed_by": claimed_by, "missing_scenes": missing})

        bucket = "no_recording" if cov in ("no_recording", "no_scene") else cov
        buckets[bucket] += 1
        topic = str(ev.get("topic") or "")
        row = by_topic.setdefault(topic, {"full": 0, "partial": 0,
                                          "none": 0, "no_recording": 0})
        row[bucket] += 1

    topics = [{"topic": t, **v, "total": sum(v.values())}
              for t, v in by_topic.items()]
    topics.sort(key=lambda r: (-r["total"], r["topic"]))
    return {"total": len(out), "buckets": buckets, "events": out, "by_topic": topics}
