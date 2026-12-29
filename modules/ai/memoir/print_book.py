"""回忆录成稿 → 印刷版 PDF（网页「印刷版排版」面板的后端）。

为什么要自己拼 Typst 版式，而不是继续调 cbs.build
-------------------------------------------------
cbs 那套是「一次成书」流水线：pandoc + 固定主题 + 交付包，改一个字号都要重跑整套，
而且参数不对外开放。owner 要的是**在网页上边调边看**：页面规格、字体、字号、行距、
首行缩进、装订留白、页眉页脚、目录、封面 —— 每一项改完立刻能预览新 PDF。

所以这里只做两件事：
1. `build_typst()`  把 md 正文 + 版式参数生成一份 Typst 源文件（纯字符串模板，可读可改）
2. `render_pdf()`   交给 typst 引擎编译（优先 `_vendor/typst`，否则用 pip 安装的 typst）

时间口径：所有落盘文件名/目录都用本地时间（datetime.now），不用 utcnow。
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[3]          # 项目根目录
REPO = ROOT
_VENDOR = ROOT / "_vendor"
if _VENDOR.exists() and str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))

CACHE = REPO / "data" / "agent_workspace" / "print_cache"
SETTINGS_DIR = REPO / "data" / "agent_workspace" / "print_settings"
# 具名版式：一个文件存多套，网页上可以「保存当前排版 → 下次读取选择」
PROFILES = SETTINGS_DIR / "profiles.json"
PROFILE_LIMIT = 24

# 版式参数：键 → (默认值, 最小值, 最大值, 显示名)
SPEC: Dict[str, Tuple[Any, Any, Any, str]] = {
    "paper": ("a4", None, None, "开本"),
    "font_family": ("serif", None, None, "正文字体"),
    "font_size": (10.5, 8.0, 15.0, "字号"),
    "leading": (1.65, 1.2, 2.4, "行距"),
    "indent": (2, 0, 2, "首行缩进（字）"),
    "para_space": (0.6, 0.0, 2.0, "段间距"),
    "head_family": ("sans", None, None, "标题字体"),
    "chapter_size": (17, 11, 26, "一级标题号数"),
    "section_size": (12.5, 9, 20, "二级标题号数"),
    "h1_before": (0.8, 0.0, 5.0, "一级标题 · 段前"),
    "h1_after": (1.4, 0.0, 5.0, "一级标题 · 段后"),
    "h2_before": (0.9, 0.0, 5.0, "二级标题 · 段前"),
    "h2_after": (0.5, 0.0, 5.0, "二级标题 · 段后"),
    "chapter_newpage": (True, None, None, "每章另起一页"),
    "margin_inside": (24, 10, 40, "内侧留白（旧版镜像快捷）"),
    "margin_outside": (18, 10, 35, "外侧留白（旧版镜像快捷）"),
    "margin_odd_left": (24, 10, 40, "奇数页 · 左边距"),
    "margin_odd_right": (18, 10, 35, "奇数页 · 右边距"),
    "margin_even_left": (18, 10, 40, "偶数页 · 左边距"),
    "margin_even_right": (24, 10, 35, "偶数页 · 右边距"),
    "margin_top": (22, 12, 40, "上留白"),
    "margin_bottom": (20, 12, 40, "下留白"),
    "two_up": (False, None, None, "横版双页剪裁（旧版：源页直接并排）"),
    "a5_book": (False, None, None, "A4 双页 A5 印刷（双面 · 中线切开 · 左装订）"),
    "impose_order": ("", None, None, "拼版页序（留空自动 1,3,4,2…）"),
    "cut_line": (True, None, None, "中线裁切线"),
    "show_cover": (True, None, None, "封面"),
    "title_size": (26, 16, 36, "封面书名号数"),
    "subtitle": ("口述整理", None, None, "副标题"),
    "author": ("佚名", None, None, "作者"),
    "show_toc": (True, None, None, "目录"),
    "show_header": (True, None, None, "页眉"),
    "header_text": ("", None, None, "页眉文字"),
    "show_footer": (True, None, None, "页脚页码"),
}

# 滑块步长：±0.1 的手感比 ±0.5 细得多（段前段后、行距这类差 0.1 就看得出）
STEP: Dict[str, float] = {
    "font_size": 0.5, "leading": 0.05, "indent": 0.5, "para_space": 0.1,
    "chapter_size": 0.5, "section_size": 0.5, "title_size": 1,
    "h1_before": 0.1, "h1_after": 0.1, "h2_before": 0.1, "h2_after": 0.1,
    "margin_inside": 1, "margin_outside": 1, "margin_top": 1, "margin_bottom": 1,
    "margin_odd_left": 1, "margin_odd_right": 1,
    "margin_even_left": 1, "margin_even_right": 1,
}

PAPERS = {"a4": ("a4", "A4 · 210×297"), "a5": ("a5", "A5 · 148×210"),
          "b5": ("b5", "B5 · 176×250")}

# 字体：key → (Typst 用族名, 中文显示名, CSS 预览族名)
#   CSS 预览族名用来在控件里直接显示「字样」，选之前就知道是什么感觉。
FAMILIES: Dict[str, Tuple[str, str, str]] = {
    "serif":    ("Noto Serif SC",  "思源宋体（印刷推荐）", "Noto Serif SC, SimSun"),
    "simsun":   ("SimSun",         "系统宋体",             "SimSun, Noto Serif SC"),
    "stzhong":  ("STZhongsong",    "华文中宋（厚实）",     "STZhongsong, SimSun"),
    "stsong":   ("STSong",         "华文宋体",             "STSong, SimSun"),
    "sans":     ("Noto Sans SC",   "思源黑体",             "Noto Sans SC, SimHei"),
    "simhei":   ("SimHei",         "系统黑体",             "SimHei, Noto Sans SC"),
    "yahei":    ("Microsoft YaHei", "微软雅黑（现代）",    "Microsoft YaHei, Noto Sans SC"),
    "dengxian": ("DengXian",       "等线（清爽）",         "DengXian, Noto Sans SC"),
    "kai":      ("KaiTi",          "楷体（手写感）",       "KaiTi, STKaiti"),
    "stkai":    ("STKaiti",        "华文楷体",             "STKaiti, KaiTi"),
    "fangsong": ("FangSong",       "仿宋（公文体）",       "FangSong, STFangsong"),
    "stfang":   ("STFangsong",     "华文仿宋",             "STFangsong, FangSong"),
}
HEAD_FOLLOW = "follow"        # 标题字体 = 跟随正文


# 奇偶左右边距：默认四值与 inside/outside 等价（奇左=偶右=inside，奇右=偶左=outside）。
# Typst 0.15 不支持 recto/verso，镜像场景走原生 inside/outside（无损）；
# 非镜像（奇左≠偶右 或 奇右≠偶左）走 fitz 后处理平移内容块。
_ODD_EVEN_KEYS = ("margin_odd_left", "margin_odd_right",
                  "margin_even_left", "margin_even_right")


def _is_mirrored(cfg: Dict[str, Any]) -> bool:
    """奇左==偶右 且 奇右==偶左 → 可用 Typst 原生 inside/outside 表达。"""
    return (abs(float(cfg.get("margin_odd_left", 24)) - float(cfg.get("margin_even_right", 24))) < 0.01
            and abs(float(cfg.get("margin_odd_right", 18)) - float(cfg.get("margin_even_left", 18))) < 0.01)


def _all_same(cfg: Dict[str, Any]) -> bool:
    """奇偶左右完全一致 → 每页同一套 left/right（逐页胶装场景）。"""
    return (abs(float(cfg.get("margin_odd_left", 24)) - float(cfg.get("margin_even_left", 18))) < 0.01
            and abs(float(cfg.get("margin_odd_right", 18)) - float(cfg.get("margin_even_right", 24))) < 0.01)


def _margin_plan(cfg: Dict[str, Any]) -> Tuple[str, bool]:
    """返回 (Typst margin 内容, 是否需要 fitz 奇偶后处理)。

    - 奇偶相同：固定 left/right，Typst 原生，无损（胶装每页左边距大）。
    - 镜像（奇左=偶右、奇右=偶左）：inside/outside，Typst 原生，无损（骑马订/翻页）。
    - 其它非镜像：取两侧最大值保底排版，fitz 再把每页内容贴到目标边距。
    """
    ol = float(cfg.get("margin_odd_left", 24))
    orr = float(cfg.get("margin_odd_right", 18))
    el = float(cfg.get("margin_even_left", 18))
    er = float(cfg.get("margin_even_right", 24))
    tb = (f"top: {cfg['margin_top']}mm, bottom: {cfg['margin_bottom']}mm")
    if _all_same(cfg):
        return f"left: {ol:.2f}mm, right: {orr:.2f}mm, {tb}", False
    if _is_mirrored(cfg):
        return f"inside: {ol:.2f}mm, outside: {orr:.2f}mm, {tb}", False
    return (f"inside: {max(ol, er):.2f}mm, outside: {max(orr, el):.2f}mm, {tb}", True)


# ─────────────── A4 双页 A5 印刷（中线切开 · 左装订） ───────────────
# A4 横向 297×210mm 一分为二 = 两张 A5 148.5×210mm。
# 每两项 = 一个 PDF 页面 = 纸的一面：
#   正面 [1,3]，背面 [4,2] —— 双面「短边翻转（书籍式）」后，
#   裁开的四张按 1,2,3,4 叠放正好是左边装订的一本书。
_A4_LANDSCAPE_MM = (297.0, 210.0)


def book_print_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """A5 印刷模式强制镜像装订边：奇左=偶右=装订边，奇右=偶左=外侧。"""
    out = dict(cfg or {})
    if not out.get("a5_book"):
        return out
    binding = max(float(out.get("margin_odd_left", 24)),
                  float(out.get("margin_even_right", 24)))
    outer = max(float(out.get("margin_odd_right", 18)),
                float(out.get("margin_even_left", 18)))
    out["margin_odd_left"] = out["margin_even_right"] = round(binding, 2)
    out["margin_odd_right"] = out["margin_even_left"] = round(outer, 2)
    return out


def _auto_book_order(n: int) -> List[int]:
    """每 4 页一组：正面 [1,3]，背面 [4,2]；尾组补空白保证正背成对。"""
    order: List[int] = []
    for base in range(0, n, 4):
        block = list(range(base, min(base + 4, n)))
        if len(block) == 4:
            order += [block[0], block[2], block[3], block[1]]
        elif len(block) == 3:
            order += [block[0], -1, block[2], block[1]]
        elif len(block) == 2:
            order += [block[0], -1, -1, block[1]]
        else:
            order += [block[0], -1]
    if len(order) % 2:
        order.append(-1)
    return order


def page_order(cfg: Dict[str, Any], n: int) -> List[int]:
    """返回 0-based 页序，-1 为空白位；每两项 = 一个 PDF 页面（纸的一面）。"""
    text = str((cfg or {}).get("impose_order") or "").strip()
    if not text:
        return _auto_book_order(n)
    result: List[int] = []
    for tok in re.split(r"[\s,，、;；]+", text):
        if not tok:
            continue
        if tok in ("0", "x", "X", "_", "-", "空"):
            result.append(-1)      # 手工留白位
            continue
        if not tok.isdigit():
            raise ValueError(f"页序里不能识别的内容：{tok}")
        page = int(tok)
        if page < 1 or page > n:
            raise ValueError(f"页码 {page} 超出范围（共 {n} 页）")
        result.append(page - 1)
    used = [x for x in result if x >= 0]
    if len(used) != len(set(used)):
        raise ValueError("页序里页码重复了")
    if set(used) != set(range(n)):
        missing = [x + 1 for x in sorted(set(range(n)) - set(used))]
        extra = [x + 1 for x in sorted(set(used) - set(range(n)))]
        raise ValueError(f"页序必须正好覆盖 1–{n} 页（缺 {missing}，多 {extra}）")
    if len(result) % 2:
        result.append(-1)
    return result


def defaults() -> Dict[str, Any]:
    return {k: v[0] for k, v in SPEC.items()}


def normalize(raw: Dict[str, Any] | None) -> Dict[str, Any]:
    """把前端传来的值夹到合法区间；未知键丢弃。"""
    out = defaults()
    for k, (dflt, lo, hi, _) in SPEC.items():
        if not raw or k not in raw:
            continue
        v = raw[k]
        if isinstance(dflt, bool):
            out[k] = bool(v)
        elif isinstance(dflt, (int, float)):
            try:
                v = float(v)
            except (TypeError, ValueError):
                continue
            out[k] = round(min(max(v, lo), hi), 2)
            if isinstance(dflt, int):
                out[k] = int(out[k])
        else:
            v = str(v).strip()
            if k == "paper" and v not in PAPERS:
                continue
            if k == "font_family" and v not in FAMILIES:
                continue
            if k == "head_family" and v != HEAD_FOLLOW and v not in FAMILIES:
                continue
            # 页序可能很长（几十页的手工顺序），不能被 40 字截断
            out[k] = v[:2000] if k == "impose_order" else v[:40]
    if not out["header_text"]:
        out["header_text"] = ""          # 空 = 用书名
    return out


def load_settings(doc_id: str) -> Dict[str, Any]:
    p = SETTINGS_DIR / f"{doc_id}.json"
    if p.exists():
        try:
            return normalize(json.loads(p.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            pass
    return defaults()


def save_settings(doc_id: str, raw: Dict[str, Any]) -> Dict[str, Any]:
    cfg = normalize(raw)
    SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
    (SETTINGS_DIR / f"{doc_id}.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


# ── 具名版式（保存当前排版 / 下次读取选择）──────────────────────────
def _safe_profile_name(name: str) -> str:
    n = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", str(name or "").strip())
    return n[:40].strip() or "未命名版式"


def _read_profiles() -> Dict[str, Any]:
    if not PROFILES.exists():
        return {}
    try:
        data = json.loads(PROFILES.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _write_profiles(data: Dict[str, Any]) -> None:
    SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
    PROFILES.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                        encoding="utf-8")


def list_profiles() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for name, rec in _read_profiles().items():
        if not isinstance(rec, dict):
            continue
        out.append({"name": name,
                    "updated_at": str(rec.get("updated_at") or ""),
                    "settings": normalize(rec.get("settings") or {})})
    out.sort(key=lambda x: x["updated_at"], reverse=True)
    return out


def save_profile(name: str, raw: Dict[str, Any]) -> Dict[str, Any]:
    data = _read_profiles()
    key = _safe_profile_name(name)
    now = datetime.now().isoformat(timespec="seconds")
    data[key] = {"updated_at": now, "settings": normalize(raw)}
    if len(data) > PROFILE_LIMIT:
        oldest = sorted(data, key=lambda k: str(data[k].get("updated_at") or ""))
        for k in oldest[:len(data) - PROFILE_LIMIT]:
            del data[k]
    _write_profiles(data)
    return {"name": key, "updated_at": now, "settings": data[key]["settings"]}


def delete_profile(name: str) -> bool:
    data = _read_profiles()
    if name not in data:
        return False
    del data[name]
    _write_profiles(data)
    return True


# ────────────────────────── Markdown → Typst ──────────────────────────
_ESC = re.compile(r"([\\#$@*_`~<>\[\]])")


def _esc(s: str) -> str:
    """转义 Typst 标记字符（中文正文里主要是 $ @ # * _ 偶尔出现）。"""
    return _ESC.sub(r"\\\1", s)


def _inline(s: str) -> str:
    """行内标记：**粗** → *粗*，其余按纯文本转义。"""
    parts = re.split(r"(\*\*[^*]+\*\*)", s)
    out = []
    for p in parts:
        if p.startswith("**") and p.endswith("**") and len(p) > 4:
            out.append("*" + _esc(p[2:-2]) + "*")
        else:
            out.append(_esc(p))
    return "".join(out)


def build_typst(content: str, title: str, cfg: Dict[str, Any]) -> str:
    subtitle = cfg.get("subtitle") or ""
    author = cfg.get("author") or ""
    body_font, _, _ = FAMILIES[cfg["font_family"]]
    head_key = cfg.get("head_family") or HEAD_FOLLOW
    head_font = body_font if head_key == HEAD_FOLLOW else FAMILIES[head_key][0]
    paper = PAPERS[cfg["paper"]][0]
    header = (cfg["header_text"] or title).strip()

    # 回退字体：选的字缺字形时按顺序找，避免方框字
    body_fonts = f'("{body_font}", "Noto Serif SC", "SimSun", "Noto Sans SC")'
    head_fonts = f'("{head_font}", "Noto Sans SC", "SimHei", "Noto Serif SC")'

    # ── 正文转换 ──
    #
    # 🔴 成稿 md 开头有一段手写目录（模型自己排的），印刷版目录由 outline 自动生成，
    #    留着会出现「目录 一 出生·三轮车…」挤成一整页的乱码（2026-12-07 实测）。
    #    统一从第一个 `## ` 开始取正文。
    text = (content or "").replace("\r\n", "\n")
    cut = text.find("\n## ")
    if cut > 0:
        text = text[cut + 1:]
    lines = text.split("\n")
    out: list[str] = []
    buf: list[str] = []
    in_list = False

    def flush() -> None:
        nonlocal buf
        if buf:
            out.append(_inline("".join(buf).strip()))
            buf = []

    for raw in lines:
        line = raw.rstrip()
        if not line.strip():
            flush()
            if in_list:
                out.append("")
                in_list = False
            continue
        if line.startswith("# "):
            flush()                      # 一级标题由封面承担
            continue
        if line.startswith("### ") or line.startswith("#### "):
            flush()
            lvl = 2 if line.startswith("### ") else 3
            out.append(f"{'=' * lvl} {_inline(line.lstrip('# ').strip())}")
            continue
        if line.startswith("## "):
            flush()
            out.append(f"= {_inline(line[3:].strip())}")
            continue
        if line.startswith("> "):
            flush()
            out.append(f"#quote(block: true)[{_inline(line[2:].strip())}]")
            continue
        if line.startswith(("- ", "* ")):
            flush()
            out.append(f"- {_inline(line[2:].strip())}")
            in_list = True
            continue
        buf.append(line.strip())
    flush()

    body = "\n\n".join(x for x in out if x != "")

    cover = ""
    if cfg["show_cover"]:
        cover = f"""\
#page(numbering: none, header: none, footer: none)[
  #v(1fr)
  #align(center)[
    #text(font: "{head_font}", size: {cfg['title_size']}pt, weight: "bold")[{_esc(title)}]
  ]
  #v(10pt)
  #align(center)[#text(size: 12pt, fill: luma(90))[{_esc(subtitle)}]]
  #v(90pt)
  #align(center)[#text(size: 12.5pt)[{_esc(author)}]]
  #v(6pt)
  #align(center)[#text(size: 10.5pt, fill: luma(110))[{datetime.now():%Y 年 %m 月}]]
  #v(1fr)
]
#pagebreak()
"""

    toc = ""
    if cfg["show_toc"]:
        toc = """\
#page(numbering: none, header: none, footer: none)[
  #align(center)[#text(font: "%s", size: 16pt, weight: "bold")[目录]]
  #v(18pt)
  #outline(title: none, depth: 2, indent: auto)
]
#pagebreak()
#counter(page).update(1)
""" % head_font

    header_rule = ""
    if cfg["show_header"]:
        header_rule = f"""\
  header: align(center)[
    #text(size: 8.5pt, fill: luma(120), font: "{head_font}")[{_esc(header)}]
    #v(-2pt)
    #line(length: 100%, stroke: 0.4pt + luma(190))
  ],
"""

    footer = ""
    if cfg["show_footer"]:
        footer = """\
  numbering: "1",
  number-align: center,
"""
    else:
        footer = "  numbering: none,\n"
    chapter_show = f"""\
#show heading.where(level: 1): it => {{
  {'pagebreak(weak: true)' if cfg['chapter_newpage'] else 'none'}
  v({cfg['h1_before']}em)
  block(width: 100%)[
    #text(font: {head_fonts}, size: {cfg['chapter_size']}pt, weight: "bold")[#it.body]
    #v(0.35em)
    #line(length: 100%, stroke: 0.8pt + luma(150))
  ]
  v({cfg['h1_after']}em)
}}
"""

    # 奇偶左右边距：相同/镜像用 Typst 原生（无损），其余取最大值保底由 fitz 后处理。
    margin_body, _ = _margin_plan(cfg)
    page_setup = f"""\
#set page(
  paper: "{paper}",
  margin: (
    {margin_body},
  ),
{header_rule}{footer})\
"""

    return f"""\
#set document(title: "{_esc(title)}", author: "{_esc(author)}")
{page_setup}
#set text(font: {body_fonts},
  size: {cfg['font_size']}pt, lang: "zh", region: "cn")
// Typst 0.15 实测：all:false 不产生缩进，all:true 才真正缩进首行（2026-12-08）
#set par(justify: true, leading: {cfg['leading']}em,
  spacing: {cfg['para_space']}em,
  first-line-indent: (amount: {cfg['indent']}em, all: true))
{chapter_show}\
#show heading.where(level: 2): it => {{
  v({cfg['h2_before']}em)
  block(width: 100%)[#text(font: {head_fonts}, size: {cfg['section_size']}pt,
    weight: "bold", fill: luma(40))[#it.body]]
  v({cfg['h2_after']}em)
}}
#show heading.where(level: 3): it => {{
  v({cfg['h2_before'] * 0.6:.2f}em)
  block(width: 100%)[#text(font: {head_fonts}, size: {cfg['font_size'] * 0.95:.2f}pt,
    weight: "bold", fill: luma(70))[#it.body]]
  v({cfg['h2_after'] * 0.6:.2f}em)
}}
#set list(indent: 0.6em, spacing: 0.4em)

{cover}{toc}{body}
"""


# ────────────────────────── 编译 ──────────────────────────
def _font_paths() -> list[str]:
    return [r"C:\Windows\Fonts", str(Path.home() / "AppData/Local/Microsoft/Windows/Fonts")]


MM_PER_PT = 25.4 / 72.0


def _apply_even_odd_margins(pdf: Path, cfg: Dict[str, Any], key: str) -> Path:
    """非镜像奇偶边距：Typst 用两侧最大值保底排版，这里逐页把内容块裁贴到目标左右边距。

    Typst 0.15 无 recto/verso，无法原生按奇偶设左右。做法是：
      1) 先以 max(奇左,偶右) / max(奇右,偶左) 作 inside/outside 排版，保证内容不出血；
      2) 每页用 clip 只取「保底内容块」，再等比贴到该页的目标内容框。
    等比缩放保持字形不变形；目标框 ≤ 保底框，故右侧留白精确、内容不被裁切。
    """
    import fitz  # noqa: PLC0415

    pt = 72.0 / 25.4
    ol = float(cfg["margin_odd_left"]) * pt
    orr = float(cfg["margin_odd_right"]) * pt
    el = float(cfg["margin_even_left"]) * pt
    er = float(cfg["margin_even_right"]) * pt
    # 保底（Typst 实际排版值）：奇数页左=inside，偶数页右=inside
    base_l = max(ol, er)
    base_r = max(orr, el)

    out = CACHE / f"{key}_eo.pdf"
    with fitz.open(str(pdf)) as doc:
        dst = fitz.open()
        for i, page in enumerate(doc):
            odd = (i % 2 == 0)               # 第 1 页为奇数页
            src_left = base_l if odd else base_r
            src_right = base_r if odd else base_l
            tgt_left = ol if odd else el
            tgt_right = orr if odd else er
            w, h = page.rect.width, page.rect.height
            clip = fitz.Rect(src_left, 0, w - src_right, h)
            target_w = w - tgt_left - tgt_right
            scale = target_w / clip.width if clip.width > 0 else 1.0
            target_h = h * scale
            new = dst.new_page(width=w, height=h)
            # clip 源内容块 → 等比贴到目标框（垂直居中），左右边距精确
            new.show_pdf_page(
                fitz.Rect(tgt_left, (h - target_h) / 2,
                          w - tgt_right, (h + target_h) / 2),
                doc, i, clip=clip)
        dst.save(str(out), garbage=3, deflate=True)
        dst.close()
    return out


def _impose_two_up(pdf: Path, key: str) -> Path:
    """横版双页剪裁拼版：页序 1,3,4,2,5,7,8,6…（每 4 页一组），两两并排贴到横版。

    奇数页数时末页右侧留空位（保持 1,3,4,2 分组不串位）。
    """
    import fitz  # noqa: PLC0415

    out = CACHE / f"{key}_2up.pdf"
    with fitz.open(str(pdf)) as doc:
        n = doc.page_count
        if not n:
            shutil.copyfile(pdf, out)
            return out
        order: List[int] = []
        base = 0
        while base < n:
            block = list(range(base, min(base + 4, n)))   # 0-based 四页一组
            if len(block) == 4:
                order.extend([block[0], block[2], block[3], block[1]])  # 1,3,4,2
            else:
                order.extend(block)                        # 尾组保序
            base += 4
        w, h = doc[0].rect.width, doc[0].rect.height
        dst = fitz.open()
        for i in range(0, len(order), 2):
            sheet = dst.new_page(width=w * 2, height=h)
            sheet.show_pdf_page(fitz.Rect(0, 0, w, h), doc, order[i])
            if i + 1 < len(order):
                sheet.show_pdf_page(fitz.Rect(w, 0, w * 2, h), doc, order[i + 1])
        dst.save(str(out), garbage=3, deflate=True)
        dst.close()
    return out


def _impose_a5_book(pdf: Path, cfg: Dict[str, Any], key: str) -> Path:
    """A4 横向 2×A5 拼版；页序可自动或手工指定，每两项=纸的一面。"""
    import fitz  # noqa: PLC0415

    out = CACHE / f"{key}_a5book.pdf"
    pt = 72.0 / 25.4
    sheet_w = _A4_LANDSCAPE_MM[0] * pt
    sheet_h = _A4_LANDSCAPE_MM[1] * pt
    half = sheet_w / 2.0

    with fitz.open(str(pdf)) as doc:
        order = page_order(cfg, doc.page_count)
        dst = fitz.open()
        for i in range(0, len(order), 2):
            side = dst.new_page(width=sheet_w, height=sheet_h)
            for slot, idx in enumerate(order[i:i + 2]):
                target = fitz.Rect(slot * half, 0, (slot + 1) * half, sheet_h)
                if idx >= 0:
                    side.show_pdf_page(target, doc, idx, keep_proportion=True)
            if cfg.get("cut_line", True):
                # 虚线裁切线落在中缝，正好在两页的留白之间
                side.draw_line(fitz.Point(half, 0), fitz.Point(half, sheet_h),
                               color=(0.55, 0.55, 0.55), width=0.6,
                               dashes="[3 3] 0", overlay=True)
        dst.save(str(out), garbage=3, deflate=True)
        dst.close()
    return out


def render_pdf(content: str, title: str, cfg: Dict[str, Any]) -> Tuple[Path, int, str]:
    """返回 (pdf 路径, 页数, 缓存键)。相同内容 + 相同参数直接复用。"""
    cfg = book_print_config(cfg)          # A5 印刷强制镜像装订边
    src = build_typst(content, title, cfg)
    key = hashlib.sha1(json.dumps(
        {"t": title, "c": cfg,
         "body": hashlib.md5(content.encode()).hexdigest()},
        ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]

    CACHE.mkdir(parents=True, exist_ok=True)
    pdf = CACHE / f"{key}.pdf"
    needs_eo = _margin_plan(cfg)[1]
    if cfg.get("a5_book"):
        final = CACHE / f"{key}_a5book.pdf"
    elif cfg.get("two_up"):
        final = CACHE / f"{key}_2up.pdf"
    elif needs_eo:
        final = CACHE / f"{key}_eo.pdf"
    else:
        final = pdf
    if final.exists():
        return final, _pages(final), key

    _prune(CACHE)

    import typst  # noqa: PLC0415

    typ_path = CACHE / f"{key}.typ"
    typ_path.write_text(src, encoding="utf-8")
    typst.compile(str(typ_path), output=str(pdf),
                  root=str(CACHE), font_paths=_font_paths())

    # 后处理：先贴正奇偶边距，再按目标模式拼版
    page_pdf = pdf
    if _margin_plan(cfg)[1]:
        page_pdf = _apply_even_odd_margins(pdf, cfg, key)
    if cfg.get("a5_book"):
        final = _impose_a5_book(page_pdf, cfg, key)
    elif cfg.get("two_up"):
        final = _impose_two_up(page_pdf, key)
    return final, _pages(final), key


def _pages(pdf: Path) -> int:
    try:
        import fitz  # noqa: PLC0415
        with fitz.open(str(pdf)) as d:
            return d.page_count
    except Exception:  # noqa: BLE001 - 没有 PyMuPDF 就数 /Type /Page
        data = pdf.read_bytes()
        return data.count(b"/Type /Page") - data.count(b"/Type /Pages")


def _prune(cache: Path, keep: int = 40) -> None:
    """每次拖滑块都产生一版 PDF + 几十张 PNG，只留最近 40 版免得越积越大。"""
    pdfs = sorted(cache.glob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True)
    if len(pdfs) <= keep:
        return
    for old in pdfs[keep:]:
        key = old.stem
        for sib in cache.glob(f"{key}*"):
            try:
                sib.unlink()
            except OSError:
                pass


def page_images(pdf: Path, key: str, zoom: float = 1.5) -> list[str]:
    """把每页渲染成 PNG 给网页预览。

    为什么不用 <iframe src=pdf>：手机浏览器、部分内嵌 WebView 不显示 PDF 流，
    而排版预览必须「一定看得见」。PNG 是唯一到处都能显示的形式；
    导出的仍然是同一版 PDF，所见即所得。
    """
    import fitz  # noqa: PLC0415

    names: list[str] = []
    with fitz.open(str(pdf)) as d:
        for i, page in enumerate(d, 1):
            name = f"{key}_p{i}.png"
            out = CACHE / name
            if not out.exists():
                page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False).save(str(out))
            names.append(name)
    return names
