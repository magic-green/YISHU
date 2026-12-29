"""事件「发生时间」语义推断（2026-11-27 用户要求）

背景：历史事件大量没有口述年份（只有「小学三年级」「小时候」「二十岁那年」）。
用户要求识别事件时就分配发生时间：能精确就精确，不能就给区间。

🔴 口径：
  1. 只按**有语义线索**的表述换算（年龄 / 年级 / 学段 / 年代）；完全没时间线索的不猜。
  2. 出生年是锚点，可用环境变量 MEMOIR_BIRTH_YEAR 配置（默认 1980）。
  3. 换算结果**标「约」**，并保留原文 time_label —— 区分「老人说的」和「系统推的」。
  4. 推出来的年份早于出生年或晚于今年 → 判为说别人的事，直接放弃推断。
  5. 本模块是纯函数，抽取时兜底 + 历史回填共用同一套规则，避免两处口径漂移。
"""
import os
import re
from datetime import datetime
from typing import Any, Dict, Optional

DEFAULT_BIRTH_YEAR = int(os.getenv("MEMOIR_BIRTH_YEAR", "1980"))

# 学段 → 各年级对应年龄（按用户口径：小学 6–12 岁，一年级 6 岁起）
_SCHOOL_AGES: Dict[str, Dict[Optional[str], Any]] = {
    "小学": {None: (6, 12), "1": 6, "2": 7, "3": 8, "4": 9, "5": 10, "6": 11},
    "初中": {None: (12, 15), "1": 12, "2": 13, "3": 14},
    "高中": {None: (15, 18), "1": 15, "2": 16, "3": 17},
    "大学": {None: (18, 22), "1": 18, "2": 19, "3": 20, "4": 21},
}
_JUNIOR_SHORT = {"初一": (12, "初中一年级"), "初二": (13, "初中二年级"), "初三": (14, "初中三年级")}
_SENIOR_SHORT = {"高一": (15, "高中一年级"), "高二": (16, "高中二年级"), "高三": (17, "高中三年级")}
_COLLEGE_SHORT = {"大一": 18, "大二": 19, "大三": 20, "大四": 21}

_CN_NUM = str.maketrans({"一": "1", "二": "2", "两": "2", "三": "3", "四": "4", "五": "5",
                         "六": "6", "七": "7", "八": "8", "九": "9", "十": "10"})

_RE_YEAR = re.compile(r"(?<!\d)(19\d{2}|20\d{2})\s*年")
_RE_DECADE = re.compile(r"(十九|二十)?\s*([二三四五六七八九0-9])\s*十年代")
_RE_BIRTH = re.compile(r"(?:我)?出生|生下来|刚生|满月|临产|快生|生我|降生")
# 「6周岁」比「16岁6周岁」这类转写噪音可靠；也别把「军大二院」当成大学二年级
_RE_ZHOUSUI = re.compile(r"(\d{1,2})\s*周岁")
_RE_AGE_SPAN = re.compile(
    r"([一二两三四五六七八九十\d]{1,3})\s*岁\s*(?:到|至|[-~～])\s*([一二两三四五六七八九十\d]{1,3})\s*岁"
)
_RE_AGE_RANGE = re.compile(r"([一二两三四五六七八九])\s*([一二两三四五六七八九])\s*岁")
_RE_GRADE_RANGE = re.compile(r"([一二两三四五六])\s*([一二两三四五六])\s*年级")
_RE_AGE = re.compile(
    r"(?:那年我|当时我|那会儿我|我)\s*([一二两三四五六七八九十\d]{1,4})\s*(?:周)?岁"
    r"|([一二两三四五六七八九十\d]{1,4})\s*(?:周)?岁(?:那年|时|的时候)"
)
_RE_GRADE = re.compile(
    r"(小学|初中|高中|大学|中学)\s*([一二两三四五六七八九十\d]{1,3})\s*年级"
    r"|(初一|初二|初三|高一|高二|高三|大[一二三四](?!院|学|生))"
    r"|([一二两三四五六七八九十\d]{1,3})\s*年级"
)
_RE_STAGE = re.compile(r"小学|初中|高中|大学|中学")
_RE_CHILDHOOD = re.compile(r"小时候|童年|刚上小学|上小学那会儿")
_RE_WORK = re.compile(r"刚(?:参加)?工作|刚上班|参加工作时|进厂时")


def birth_year(now_year: Optional[int] = None) -> int:
    """出生年锚点：环境变量可覆盖，越界回退默认值。"""
    now_year = now_year or datetime.now().year
    try:
        y = int(os.getenv("MEMOIR_BIRTH_YEAR") or DEFAULT_BIRTH_YEAR)
    except Exception:
        y = DEFAULT_BIRTH_YEAR
    if not 1900 <= y <= now_year:
        y = DEFAULT_BIRTH_YEAR
    return y


_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9}


def _digit(s: str) -> Optional[int]:
    """阿拉伯数字 + 中文数字（八 / 十 / 二十 / 二十五）统一转整数。"""
    t = (s or "").strip()
    if t.isdigit():
        return int(t)
    if "十" in t:
        a, _, b = t.partition("十")
        return (_CN_DIGITS.get(a, 1) if a else 1) * 10 + (_CN_DIGITS.get(b, 0) if b else 0)
    if len(t) == 1:
        return _CN_DIGITS.get(t)
    return None


# basis 细分 → time_source / confidence（方案 B.4：枚举，不用浮点假精确）
_BASIS_KIND: Dict[str, tuple] = {
    "口述年份": ("stated", "high"),
    "出生前后": ("from_birth", "medium"),
    "出生那天": ("from_birth", "medium"),
    "周岁": ("from_age", "medium"),
    "口述年龄": ("from_age", "medium"),
    "小学": ("from_grade", "medium"), "初中": ("from_grade", "medium"),
    "高中": ("from_grade", "medium"), "大学": ("from_grade", "medium"),
    "中学": ("from_grade", "medium"),
    "小时候": ("from_stage", "low"), "刚工作": ("from_stage", "low"),
    "年代": ("from_decade", "low"),
}


def _classify(basis: str) -> tuple:
    """按 basis 前缀判定 source 与 confidence；未收录的保守给 low。"""
    for key, val in _BASIS_KIND.items():
        if basis.startswith(key):
            return val
    if "岁" in basis:
        return ("from_age", "medium")
    if "年级" in basis:
        return ("from_grade", "medium")
    if "年代" in basis:
        return ("from_decade", "low")
    return ("inferred", "low")


def _result(start: int, end: int, basis: str, birth: int, now: int) -> Optional[Dict[str, Any]]:
    """统一做可信度闸门：年份必须落在 [出生年, 今年] 内。"""
    start, end = int(start), int(end)
    if end < start:
        start, end = end, start
    if start < birth or end > now or end - start > 30:
        return None
    exact = start == end
    source, confidence = _classify(basis)
    return {
        "year_start": start,
        "year_end": end,
        "time_precision": "year" if exact else "range",
        "time_label_suffix": f"约{start}年" if exact else f"约{start}–{end}年",
        "time_basis": basis,
        "basis": source,          # from_age / from_grade / from_stage / from_birth / stated
        "time_source": "stated" if source == "stated" else "inferred",
        "time_confidence": confidence,
    }


_RE_MONTH_DAY = re.compile(
    r"\d{1,2}\s*月\s*\d{1,2}\s*[号日]"
    r"|[一二两三四五六七八九十]{1,3}\s*月\s*[一二两三四五六七八九十]{1,3}\s*[号日]"
)


def infer_time(text: str, *, birth: Optional[int] = None,
               now_year: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """带不变量守卫的对外入口（方案 B.3/B.4）。

    守卫两条：
      1. 原话已含月/日 → 只接受单一年份锚点，拒绝区间（否则「11月12号」配
         「约1980–1982」精度自相矛盾）；但"出生那天"语义
         可安全降级到出生年单年（临产/出生那天本就是确定的一天）。
      2. 不变量：year_start <= year_end；month_start 非空时 precision 不得为
         range/decade（由调用方校验层负责，这里只保证自身输出自洽）。
    """
    now_year = now_year or datetime.now().year
    birth = birth or birth_year(now_year)
    s = (text or "").strip()
    g = _infer_time_impl(s, birth=birth, now_year=now_year)
    if not g:
        return None
    has_md = bool(_RE_MONTH_DAY.search(s))
    if has_md and g["year_start"] != g["year_end"]:
        # 出生语义 + 区间跨出生年 → 降级为出生年单年（临产那天 = 出生年）
        if "出生" in (g.get("time_basis") or "") and g["year_start"] <= birth <= g["year_end"]:
            single = _result(birth, birth, "出生前后", birth, now_year)
            if single:
                single["time_basis"] = "出生那天"
                return single
        return None  # 其它含月/日却推区间的，一律不猜
    return g


def _infer_time_impl(text: str, *, birth: Optional[int],
                     now_year: Optional[int]) -> Optional[Dict[str, Any]]:
    """原始推断逻辑（无月/日守卫），只由 infer_time 调用。"""
    s = (text or "").strip()
    if not s:
        return None

    # ① 明确年份最可信
    m = _RE_YEAR.search(s)
    if m:
        y = int(m.group(1))
        # 口述年份照单全收（可能讲长辈的事，早于出生年也合法），只挡越界
        if 1900 <= y <= now_year:
            # 走统一出口以带齐 source/confidence；显式指定 stated，不被 _classify 降级
            r = _result(y, y, "口述年份", birth, now_year)
            if r:
                r["time_source"] = "stated"
                r["basis"] = "stated"
                r["time_confidence"] = "high"
                r["time_label_suffix"] = f"{y}年"  # stated 不加「约」
            return r
        return None

    # ② 出生前后（「我出生之后」「生下来那年」）——不能用正文里的其它线索顶替
    if _RE_BIRTH.search(s):
        return _result(birth, birth + 6, "出生前后", birth, now_year)

    # ②b 周岁（转写常把「6周岁」听成「16岁6周岁」，以周岁为准）
    m = _RE_ZHOUSUI.search(s)
    if m:
        age = int(m.group(1))
        if 1 <= age <= 100:
            return _result(birth + age, birth + age, f"{age}周岁", birth, now_year)

    # ③ 年龄区间：「三岁到四岁」「三四岁」→ 给区间而不是只取第一个数
    m = _RE_AGE_SPAN.search(s) or _RE_AGE_RANGE.search(s)
    if m:
        a, b = _digit(m.group(1)), _digit(m.group(2))
        if a is not None and b is not None and 0 < a <= b <= 100:
            return _result(birth + a, birth + b, f"{a}–{b}岁", birth, now_year)

    # ④ 年龄 → 出生年 + 年龄
    m = _RE_AGE.search(s)
    if m:
        age = _digit(m.group(1) or m.group(2))
        if age is not None and 1 <= age <= 100:
            return _result(birth + age, birth + age, f"口述年龄{age}岁", birth, now_year)

    # ⑤ 年级范围：「四五年级之前」→ 给约 10–11 岁的区间
    m = _RE_GRADE_RANGE.search(s)
    if m:
        a, b = _digit(m.group(1)), _digit(m.group(2))
        if a is not None and b is not None and 1 <= a <= b <= 6:
            return _result(birth + 5 + a, birth + 5 + b, f"小学{a}–{b}年级", birth, now_year)

    # ⑥ 年级（小学/初中/高中/大学，含「三年级」「初二」这类省略学段的说法）
    m = _RE_GRADE.search(s)
    if m:
        if m.group(1):                       # 小学三年级
            stage, raw = m.group(1), m.group(2)
            g = _digit(raw)
            ages = _SCHOOL_AGES.get(stage, {})
            age = ages.get(str(g) if g is not None else None)
            if age is None and g is not None:
                age = g + 5                  # 没收录的年级按「一年级 6 岁」顺推
            if age is not None:
                return _result(birth + age, birth + age, f"{stage}{raw}年级", birth, now_year)
        elif m.group(3):                     # 初一 / 高三 / 大一
            short = m.group(3)
            if short in _JUNIOR_SHORT:
                age, _ = _JUNIOR_SHORT[short]
            elif short in _SENIOR_SHORT:
                age, _ = _SENIOR_SHORT[short]
            else:
                age = _COLLEGE_SHORT[short]
            return _result(birth + age, birth + age, short, birth, now_year)
        else:                                # 只说「三年级」，按小学处理
            g = _digit(m.group(4))
            if g is not None and 1 <= g <= 9:
                return _result(birth + 5 + g, birth + 5 + g, f"小学{g}年级", birth, now_year)

    # ④ 只说学段 → 区间
    m = _RE_STAGE.search(s)
    if m:
        lo, hi = _SCHOOL_AGES[m.group(0)][None]
        return _result(birth + lo, birth + hi, m.group(0), birth, now_year)

    # ⑤ 小时候 / 刚工作
    if _RE_CHILDHOOD.search(s):
        return _result(birth + 6, birth + 12, "小时候", birth, now_year)
    if _RE_WORK.search(s):
        return _result(birth + 18, birth + 22, "刚工作", birth, now_year)

    # ⑥ 年代（「七十年代末」这类，不含具体年份时给十年区间）
    m = _RE_DECADE.search(s)
    if m:
        prefix = m.group(1) or ""
        base = 19 if prefix == "十九" else 20
        d = _digit(m.group(2))
        if d is not None and 0 <= d <= 9:
            decade = base * 100 + d * 10
            return _result(decade, decade + 9, f"{decade}年代", birth, now_year)

    return None


def infer_time_from_parts(*parts: Any, birth: Optional[int] = None,
                          now_year: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """按 原文时间说法 → 事件概述 → 经过 的顺序分别推断。

    🔴 不能把几段拼成一个长字符串再找：一条事件里常同时出现「小学时」和正文里的
    「小学一年级」，拼起来会被正文的年级精确化，把「小学时」误判成一年级。
    """
    for p in parts:
        if not p:
            continue
        g = infer_time(str(p)[:400], birth=birth, now_year=now_year)
        if g:
            return g
    return None
