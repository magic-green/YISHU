"""时期节点：由出生年 + 常规学制派生（方案 E2）

不建表、不回填——时期是"算出来的"，改出生年/口径后重新算即可。
口述素材目前只到小学，所以工作/成家/晚年会是 0 条 → 这就是缺口检测的答案。

口径与 time_infer 一致（小学 6–12 岁、初中 12–15、高中 15–18、大学 18–22）。
"""
from typing import Any, Dict, List, Optional

from .time_infer import birth_year

# (规范名, 起始年龄, 结束年龄) —— 结束年龄为None表示至今
PERIODS = (
    ("婴幼儿", 0, 5),
    ("小学", 6, 12),
    ("初中", 12, 15),
    ("高中", 15, 18),
    ("大学", 18, 22),
    ("工作", 22, 60),
    ("成家", 25, 60),   # 与工作重叠：同一事件可落多个时期，但默认取最具体的一个
    ("晚年", 60, None),
)


def periods_for(birth: Optional[int] = None) -> List[Dict[str, Any]]:
    b = birth or birth_year()
    out = []
    for name, lo, hi in PERIODS:
        out.append({
            "id": f"period:{name}",
            "type": "period",
            "name": name,
            "start_year": b + lo,
            "end_year": (b + hi) if hi is not None else None,
            "source": "derived_from_birth",
        })
    return out


def assign_period(year: Optional[int], birth: Optional[int] = None) -> Optional[str]:
    """一个年份落入哪个时期；重叠时取最具体的（成家 > 工作）。优先学段。"""
    if year is None:
        return None
    b = birth or birth_year()
    age = year - b
    if age < 0:
        return None
    if age <= 5:
        return "婴幼儿"
    if age < 12:
        return "小学"
    if age < 15:
        return "初中"
    if age < 18:
        return "高中"
    if age < 22:
        return "大学"
    if age < 60:
        return "工作"
    return "晚年"


def gap_report(counts: Dict[str, int], birth: Optional[int] = None) -> List[Dict[str, Any]]:
    """缺口检测：哪个人生时期 0 条事件。直接回答"缺卷待补录"。"""
    out = []
    for p in periods_for(birth):
        n = counts.get(p["name"], 0)
        out.append({
            "name": p["name"],
            "start_year": p["start_year"],
            "end_year": p["end_year"],
            "event_count": n,
            "gap": n == 0,
        })
    return out
