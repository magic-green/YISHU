# -*- coding: utf-8 -*-
"""把 book.json 的节与 confirmed 事件自动匹配，生成 section_events.json 初稿。

用法：
  python scripts/memoir_section_match.py --report      # 只打印抽样报告
  python scripts/memoir_section_match.py --write       # 写入初稿

函数 `match(sections, events)` 也被网页「自动匹配」接口直接调用，
脚本只是同一套算法的一个命令行入口，避免两套口径。
"""
import argparse
import os
import json
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer

ROOT = Path(__file__).resolve().parents[2]
BOOK = ROOT / "data" / "agent_workspace" / "_book" / "book.json"
OUT = ROOT / "data" / "agent_workspace" / "_book" / "section_events.json"
EVENT_CACHE = ROOT / "data" / "agent_workspace" / "_book" / "_events_tmp.json"
API = "http://127.0.0.1:8001/api/ai/memoir/timeline?pair_id={pair}&status=confirmed&limit=500"

PAIR_ID = int(os.getenv("MEMOIR_PAIR_ID", "1"))
TOP_N = 8
AUTO_N = 4


def log(*a):
    print(*a, file=sys.stderr)


def norm(s):
    return re.sub(r"\s+", " ", (s or "").strip())


def load_book():
    d = json.loads(BOOK.read_text(encoding="utf-8"))
    sections = []
    for ci, ch in enumerate(d.get("chapters", [])):
        try:
            ch_title, groups = ch[0], ch[1]
        except Exception:
            continue
        for gi, grp in enumerate(groups or []):
            try:
                grp_title, secs = grp[0], grp[1]
            except Exception:
                continue
            for si, sec in enumerate(secs or []):
                try:
                    title, body = sec[0], sec[1]
                except Exception:
                    continue
                if not isinstance(body, str):
                    body = str(body)
                sections.append({
                    "sid": f"c{ci}-g{gi}-s{si}",
                    "chapter": ch_title,
                    "group": grp_title,
                    "title": title,
                    "text": body,
                })
    return d, sections


def load_events():
    try:
        req = urllib.request.Request(API.format(pair=PAIR_ID))
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=20) as r:
            data = json.loads(r.read().decode("utf-8"))
        items = data.get("items", [])
        EVENT_CACHE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return items
    except Exception as e:
        log(f"接口读取失败({e})，改用缓存 {EVENT_CACHE.name}")
        data = json.loads(EVENT_CACHE.read_text(encoding="utf-8"))
        return data.get("items", [])


def event_doc(e):
    parts = []
    for k in ("summary", "story_title", "place", "topic", "chapter", "time_display"):
        v = e.get(k)
        if v and isinstance(v, str):
            parts.append(v)
    for p in e.get("people") or []:
        if isinstance(p, dict) and p.get("name"):
            parts.append(p["name"])
    return "。".join(parts)


def section_doc(s, max_chars=1200):
    return norm(f"{s['title']}。{s.get('text', '')[:max_chars]}")


def build_matrix(docs, analyzer, ngram_range, min_df=1, vec=None):
    if vec is None:
        vec = TfidfVectorizer(analyzer=analyzer, ngram_range=ngram_range,
                              min_df=min_df, max_features=120000, sublinear_tf=True,
                              token_pattern=r"(?u)\b\w+\b" if analyzer == "word" else None)
        return vec, vec.fit_transform(docs)
    return vec, vec.transform(docs)


def match(sections, events, top_n=TOP_N, auto_n=AUTO_N):
    """返回 section_events.json 的内容（键为唯一节标题）。"""
    try:
        import jieba
        jieba.setLogLevel(60)
        cut = lambda s: " ".join(jieba.cut(norm(s)))
    except Exception:
        cut = lambda s: " ".join(norm(s))

    s_char = [section_doc(s) for s in sections]
    e_char = [event_doc(e) for e in events]
    s_word = [cut(x) for x in s_char]
    e_word = [cut(x) for x in e_char]

    vec_char, sm = build_matrix(s_char, "char", (2, 4), min_df=1)
    em = build_matrix(e_char, "char", (2, 4), vec=vec_char)[1]
    sim_char = (sm @ em.T).toarray()

    vec_word, sm = build_matrix(s_word, "word", (1, 2), min_df=1)
    em = build_matrix(e_word, "word", (1, 2), vec=vec_word)[1]
    sim_word = (sm @ em.T).toarray()

    st_docs = [norm(s["title"]) for s in sections]
    et_docs = [norm(e.get("story_title") or "") for e in events]
    vec_title, sv = build_matrix(st_docs + et_docs, "char", (2, 3), min_df=1)
    ev = vec_title.transform(et_docs)
    sim_title = (sv @ ev.T).toarray()[:len(sections)] if any(et_docs) else np.zeros_like(sim_char)

    direct = np.zeros_like(sim_char)
    for si, s in enumerate(sections):
        title = norm(s["title"])
        for ei, e in enumerate(events):
            d = norm(e.get("story_title") or "") + norm(e.get("summary") or "")
            if title and title in d:
                direct[si, ei] = 0.35

    score = 0.55 * sim_char + 0.25 * sim_word + 0.15 * sim_title + direct

    out = {
        "version": 2,
        "pair_id": PAIR_ID,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "method": "tfidf-char2-4 + tfidf-word1-2 + story-title boost",
        "sections": {},
    }
    for si, s in enumerate(sections):
        order = np.argsort(-score[si])[:top_n]
        top1 = float(score[si, order[0]]) if len(order) else 0.0
        # 候选池只在「真有点像」的时候才给东西：绝对分低、又远低于本节第一名的，
        # 一律不端出来。以前「砖堆和小黄果子」第一名只有 0.03，却照样列了 8 条
        # 「父母上班/住平房」，看着像匹配算法坏了 —— 其实是这几条本来就无关。
        cand_floor = max(0.10, 0.32 * top1)
        cands = []
        for ei in order:
            sc = float(score[si, ei])
            if sc < cand_floor:
                continue
            e = events[ei]
            cands.append({
                "event_id": e.get("id"),
                "score": round(sc, 4),
                "summary": e.get("summary"),
                "story_title": e.get("story_title") or "",
                "time_display": e.get("time_display") or "",
                "topic": e.get("topic") or "",
            })
        bind_floor = max(0.12, 0.50 * top1)
        bound = [c["event_id"] for c in cands[:auto_n] if c["score"] >= bind_floor]
        # 键用节标题：标题在全书唯一，且重排章节后绑定不会错位
        out["sections"][s["title"]] = {
            "sid": s.get("sid"),
            "chapter": s["chapter"],
            "group": s["group"],
            "candidates": cands,
            "bound": bound,
            "confirmed": False,
        }
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--limit", type=int, default=6)
    args = ap.parse_args()

    _, sections = load_book()
    events = load_events()
    log(f"节 {len(sections)}，事件 {len(events)}")
    out = match(sections, events)

    if args.write:
        OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        log(f"已写入 {OUT}")

    if args.report:
        for s in sections[: args.limit]:
            rec = out["sections"][s["title"]]
            log(f"\n[{s['sid']}] {s['group']} / {s['title']}")
            for c in rec["candidates"][:5]:
                log(f"   {c['score']:.3f}  {c['summary'][:70]}")

    bound_all = {b for v in out["sections"].values() for b in v["bound"]}
    log(f"自动绑定 {len(bound_all)}/{len(events)} 事件，节均 "
        f"{sum(len(v['bound']) for v in out['sections'].values())/max(1,len(sections)):.1f}")


if __name__ == "__main__":
    main()
