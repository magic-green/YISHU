# -*- coding: utf-8 -*-
"""编辑量统计与每节素材覆盖报告（2026-12-14 B13）

工作台保存正文时对比改前/改后逐节字符差异，累计写入 `edit_stats.json`；
改动量大的节进复查队列。另提供每节素材（场景誊清）→ 正文覆盖报告。
只读/写统计文件，不改 book.json 与 scenes.json 真源。
"""
from __future__ import annotations

import difflib
import io
import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from . import bookbuild

REVIEW_MIN_CHARS = 80      # 单次改动至少这么多字才可能进复查队列
REVIEW_RATIO = 0.20        # 或改动占原节 20% 以上
REVIEW_CUM_CHARS = 150     # 累计改动超过这么多字也进复查队列


def _stats_path(pair_id: Optional[int] = None):
    return bookbuild.book_dir(pair_id) / "edit_stats.json"


def _read_json(path, default: Any) -> Any:
    try:
        return json.loads(io.open(path, encoding="utf-8").read())
    except Exception:
        return default


def _flatten(chapters: List[Any], scenes_map: Optional[Dict[tuple, str]] = None) -> List[Dict[str, str]]:
    """摊平章/组/节，返回 [{title, chapter, body}]。body 为 [bi,si] 引用时查场景缓存。"""
    out: List[Dict[str, str]] = []
    for ch in chapters or []:
        try:
            ch_title = str(ch[0] or "")
            groups = ch[1] or []
        except Exception:
            continue
        for grp in groups:
            try:
                secs = grp[1] or []
            except Exception:
                continue
            for sec in secs:
                try:
                    title, body = str(sec[0] or ""), sec[1]
                except Exception:
                    continue
                if isinstance(body, list) and len(body) == 2 and scenes_map:
                    body = scenes_map.get((int(body[0]), int(body[1])), "")
                if not isinstance(body, str):
                    body = ""
                out.append({"title": title, "chapter": ch_title, "body": body})
    return out


def _diff_chars(old: str, new: str) -> int:
    if old == new:
        return 0
    sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
    match = sum(b.size for b in sm.get_matching_blocks())
    return max(len(old), len(new)) - match


def record_save(pair_id: int, old_chapters: List[Any], new_chapters: List[Any]) -> Dict[str, Any]:
    """一次保存后的逐节编辑量增量更新（只统计本来就在书里的节）。"""
    from . import material as material_svc

    scenes_map = {(s["bi"], s["si"]): s.get("text") or "" for s in material_svc.load_scenes()}
    old_rows = {r["title"]: r for r in _flatten(old_chapters, scenes_map)}
    new_rows = _flatten(new_chapters, scenes_map)
    p = _stats_path(pair_id)
    data = _read_json(p, {}) or {}
    sections = data.get("sections") if isinstance(data.get("sections"), dict) else {}
    now = datetime.now().isoformat(timespec="seconds")
    touched: List[Dict[str, Any]] = []

    for row in new_rows:
        title, new_body = row["title"], row["body"]
        prev = old_rows.get(title)
        if prev is None:
            continue
        changed = _diff_chars(prev["body"], new_body)
        if changed <= 0:
            continue
        rec = sections.get(title) or {
            "title": title, "chapter": row["chapter"], "edits": 0,
            "changed_chars_total": 0, "last_changed_chars": 0,
        }
        rec["chapter"] = row["chapter"]
        rec["edits"] = int(rec.get("edits") or 0) + 1
        rec["changed_chars_total"] = int(rec.get("changed_chars_total") or 0) + changed
        rec["last_changed_chars"] = changed
        rec["last_ratio"] = round(changed / max(1, len(prev["body"])), 3)
        rec["last_saved_at"] = now
        old_len = len(prev["body"])
        reasons = []
        if changed >= max(REVIEW_MIN_CHARS, int(old_len * REVIEW_RATIO)):
            reasons.append("单次改动大")
        if rec["changed_chars_total"] >= REVIEW_CUM_CHARS:
            reasons.append("累计改动多")
        rec["review"] = bool(reasons)
        rec["review_reason"] = "、".join(reasons)
        sections[title] = rec
        touched.append(rec)

    data = {
        "pair_id": pair_id,
        "updated_at": now,
        "thresholds": {"review_min_chars": REVIEW_MIN_CHARS,
                       "review_ratio": REVIEW_RATIO,
                       "review_cum_chars": REVIEW_CUM_CHARS},
        "sections": sections,
    }
    p.parent.mkdir(parents=True, exist_ok=True)
    io.open(p, "w", encoding="utf-8").write(json.dumps(data, ensure_ascii=False, indent=1))
    return {"changed_sections": len(touched)}


def stats(pair_id: int) -> Dict[str, Any]:
    """编辑量汇总 + 复查队列（改得多的节排前面）。"""
    data = _read_json(_stats_path(pair_id), {}) or {}
    sections = list((data.get("sections") or {}).values())
    sections.sort(key=lambda r: (not r.get("review"), -int(r.get("changed_chars_total") or 0)))
    queue = [r for r in sections if r.get("review")]
    return {
        "pair_id": pair_id,
        "updated_at": data.get("updated_at"),
        "thresholds": data.get("thresholds") or {},
        "totals": {
            "sections_edited": len(sections),
            "changed_chars_total": sum(int(r.get("changed_chars_total") or 0) for r in sections),
            "review_queue": len(queue),
        },
        "review_queue": queue,
        "sections": sections,
    }


def coverage_report(pair_id: int) -> Dict[str, Any]:
    """每节素材覆盖报告：节正文对素材（scene 誊清）的数字/专名覆盖与归因分。"""
    from . import material as material_svc, quality, terms

    cfg = _read_json(bookbuild.paths(pair_id)["book"], {}) or {}
    chapters = cfg.get("chapters") or []
    scenes = material_svc.load_scenes()
    scene_map = {(s["bi"], s["si"]): s for s in scenes}
    scene_text_map = {k: (v.get("text") or "") for k, v in scene_map.items()}
    mats = material_svc.map_all()
    mapping = terms.load()
    rows: List[Dict[str, Any]] = []
    for sec in _flatten(chapters, scene_text_map):
        title, body = sec["title"], sec["body"]
        rec = mats.get(title) or {}
        picks = rec.get("scenes") or []
        src = "".join((scene_map.get((int(x["bi"]), int(x["si"])), {}).get("text") or "")
                      for x in picks if isinstance(x, dict))
        cov = quality.detail_coverage(src, body, mapping) if src else None
        score = float(rec.get("score") or 0)
        reasons = []
        if not picks:
            reasons.append("无素材锚")
        elif score < material_svc.FLOOR:
            reasons.append("素材归因分低")
        if cov and cov["details_total"] >= 3 and cov["coverage"] < 0.5:
            reasons.append("数字/专名覆盖低")
        rows.append({
            "title": title,
            "chapter": sec["chapter"],
            "chars": len(body),
            "score": round(score, 3),
            "scenes": [{"bi": x.get("bi"), "si": x.get("si"),
                        "title": x.get("title") or ""} for x in picks if isinstance(x, dict)],
            "source_chars": len(src),
            "details_total": cov["details_total"] if cov else 0,
            "details_hit": cov["details_hit"] if cov else 0,
            "coverage": cov["coverage"] if cov else None,
            "details_missing": cov["details_missing"] if cov else [],
            "need_review": bool(reasons),
            "review_reason": "、".join(reasons),
        })
    need = [r["title"] for r in rows if r["need_review"]]
    covs = [r["coverage"] for r in rows if r["coverage"] is not None]
    return {
        "pair_id": pair_id,
        "sections_total": len(rows),
        "sections_with_material": sum(1 for r in rows if r["scenes"]),
        "coverage_avg": round(sum(covs) / len(covs), 3) if covs else None,
        "need_review": need,
        "sections": rows,
    }
