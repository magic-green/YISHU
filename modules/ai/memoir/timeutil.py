"""录音时间统一口径：库里 recorded_at 一律存「本地墙上时间」naive datetime。

来源有两种：
- 安卓老接口 / adb 拉取：送 `yyyy-MM-ddTHH:mm:ss`（本地墙上时间）→ 原样存。
- 鸿蒙新接口：`new Date().toISOString()` 带 Z（UTC）→ 必须转成本地墙上时间再存。

不在写入处统一，后面每个读的地方都要猜「这是 UTC 还是本地」，必然出错
（2026-12-07 就出现过当天录音显示「昨天」、网页 raw 和手机差 8 小时）。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional, Union

TimeLike = Union[str, datetime, None]


def local_dt(value: TimeLike) -> Optional[datetime]:
    """把任意客户端送来的 recorded_at 转成 naive 本地时间。

    - aware datetime / 带 Z 或 ±HH:MM 的字符串 → astimezone() 后去掉 tzinfo
    - naive 字符串 → 原样（安卓本来就是本地墙上时间）
    - 空值 → None（调用方自己决定是否兜底 utcnow）
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        s = str(value).strip()
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
    if dt.tzinfo is not None:
        dt = dt.astimezone()
    return dt.replace(tzinfo=None)
