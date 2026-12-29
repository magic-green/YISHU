# -*- coding: utf-8 -*-
"""专名校正（2026-12-14 B6）。

三层：
  1. 家庭专名词典 = terms.json（人/地/单位）+ terms.BUILTIN（通用食物等同音词）；
  2. ASR 后、抽取/誊清前的高置信同音/漏字校正（只改送入模型的文本，原文文件不动）；
  3. 成稿残留扫描：可疑专名输出 suspicious_names.json，供 owner 一次确认；
     已确认故意的词可加入 CONFIRMED_OK 不再报。

「原文永远不改」仍是铁律：转写文件是证据，校正只作用在生成链路输入/输出。
"""
from __future__ import annotations

import io
import json
import re
import shutil
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Optional

from . import terms

__all__ = ["ASR_PHRASES", "CONFIRMED_OK", "asr_correct", "apply", "suspicious",
           "audit_pair", "fix_markdown"]

# 漏字/错字短语（高置信；只在送入模型前修，不写回原文）
ASR_PHRASES: Dict[str, str] = {
    # 示例：把常见的同音误识别替换为正确写法（按需自行增补）
}

# 已核对、保持原样的词（报可疑清单时跳过）
CONFIRMED_OK: Dict[str, str] = {}

# 不靠后缀正则也能认出的疑似 ASR 怪词
SUSPECT_WORDS = ()

_SUFFIX_RE = re.compile(r"[一-龥]{1,3}(?:村|镇|河|街|巷)")
_STOP_HEAD = set("的了在是有我你他她它们这那哪个些很都也就还又和给被把让对向从到于为以而且但若因所等")
_STOP_WORDS = ("村", "小村", "村子", "隔壁", "周围", "旁边", "整个", "很多", "类似",
               "记得", "穿过", "的", "小街", "逛街", "子街", "挤的")

# 已确认的普通/机构词，不算可疑专名
_ALLOW = ("医院", "学校", "小学", "中学", "大学", "公司", "单位", "车站", "公园")


def mapping() -> Dict[str, str]:
    return terms.load()


def apply(text: str) -> str:
    return terms.apply(text or "", mapping())[0]


def asr_correct(text: str) -> str:
    """ASR 后、抽取/誊清前的高置信同音/漏字校正。"""
    if not text:
        return text
    for old, new in ASR_PHRASES.items():
        text = text.replace(old, new)
    return terms.apply(text, mapping())[0]


def _iter_strings(node: Any):
    if isinstance(node, str):
        yield node
    elif isinstance(node, list):
        for x in node:
            yield from _iter_strings(x)
    elif isinstance(node, dict):
        for v in node.values():
            yield from _iter_strings(v)


def suspicious(text: str, mapping_map: Optional[Dict[str, str]] = None) -> List[str]:
    """从一段文本里挑出可疑专名（词本身，去重保序）。"""
    m = mapping_map if mapping_map is not None else mapping()
    canon = set(m.values()) | set(CONFIRMED_OK)
    out: List[str] = []
    for w in SUSPECT_WORDS:
        if w in text and w not in canon and w not in out:
            out.append(w)
    for hit in _SUFFIX_RE.findall(text or ""):
        # 正则可能带上前缀（如「年我在某某小学」），截到常见开头后的 2~4 字太脆；
        # 只在整词不是规范名、且不包含规范名时上报，交给 owner 看样本。
        if hit in canon or any(c and c in hit for c in canon):
            continue
        if any(a in hit for a in _ALLOW):
            continue
        if hit[0] in _STOP_HEAD or any(w in hit for w in _STOP_WORDS):
            continue
        if hit not in out:
            out.append(hit)
    return out


def audit_pair(pair_id: Optional[int] = None, write: bool = True) -> Dict[str, Any]:
    """扫当前 pair 的成稿/誊清残留，写 suspicious_names.json 供 owner 确认。"""
    from . import bookbuild

    pid = int(pair_id) if pair_id is not None else bookbuild.active_pair()
    p = bookbuild.paths(pid)
    m = mapping()
    counts: Counter = Counter()
    samples: Dict[str, List[str]] = {}
    for fn in ("book.json", "scenes.json"):
        fp = p["dir"] / fn
        if not fp.exists():
            continue
        try:
            node = json.load(io.open(fp, encoding="utf-8"))
        except Exception:
            continue
        for s in _iter_strings(node):
            for w in suspicious(s, m):
                counts[w] += 1
                if len(samples.setdefault(w, [])) < 2:
                    i = s.find(w)
                    samples[w].append(s[max(0, i - 20):i + 30])
    rows = [{"word": w, "count": c, "samples": samples.get(w, [])}
            for w, c in counts.most_common()]
    out = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "pair_id": pid,
        "dictionary": len(m),
        "confirmed_ok": CONFIRMED_OK,
        "suspects": rows,
    }
    if write:
        p["dir"].mkdir(parents=True, exist_ok=True)
        (p["dir"] / "suspicious_names.json").write_text(
            json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def sweep_scenes(pair_id: Optional[int] = None, write: bool = True) -> Dict[str, Any]:
    """把术语表刷进 scenes.json（标题+誊清正文；写前备份 .bak-proper）。"""
    from . import bookbuild

    pid = int(pair_id) if pair_id is not None else bookbuild.active_pair()
    fp = bookbuild.paths(pid)["dir"] / "scenes.json"
    if not fp.exists():
        return {"changed": 0, "hits": {}}
    rows = json.load(io.open(fp, encoding="utf-8"))
    m = mapping()
    hits: Counter = Counter()
    changed = 0
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        for f in ("title", "body"):
            if isinstance(r.get(f), str):
                new, h = terms.apply(r[f], m)
                if h:
                    r[f] = new
                    hits.update(h)
                    changed += 1
    if changed and write:
        shutil.copy2(fp, str(fp) + ".bak-proper")
        fp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"changed": changed, "hits": dict(hits),
            "backup": (str(fp) + ".bak-proper") if (changed and write) else ""}


def fix_markdown(md_path: str, *, backup: bool = True) -> Dict[str, Any]:
    """把术语表刷进一份 md 快照（写前备份 .bak-proper），返回各词命中次数。"""
    import os

    if not os.path.exists(md_path):
        raise FileNotFoundError(md_path)
    src = io.open(md_path, encoding="utf-8").read()
    new, hits = terms.apply(src, mapping())
    if hits and backup:
        shutil.copy2(md_path, md_path + ".bak-proper")
    if hits:
        io.open(md_path, "w", encoding="utf-8").write(new)
    return {"path": md_path, "changed": bool(hits), "hits": hits,
            "backup": (md_path + ".bak-proper") if (hits and backup) else ""}
