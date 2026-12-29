"""人物称谓归一：群体提及展开 + 唯一亲属自动归并（方案 A）

为什么独立成模块：
    词典和判定是纯逻辑，可离线单测；写入层（ingest）和回填脚本共用同一份，
    避免"新抽取用新规则、历史回填用旧规则"造成两套口径。

三条铁律（对应 Claude 方案 A 的校正）：
    1. 群体提及（爸妈/父母/爷奶…）→ 展开成多个人，不是合并成一个人。
    2. 唯一亲属（父母/祖父母/外祖父母）在同一 pair 内天然唯一 → 按规范关系复用一人；
       兄弟姐妹、同学、老师、朋友**不进唯一集**（可能多个，同名也不同人）。
    3. 只做"明确称呼"的归一；拿不准的一律保留原字，交 merge.py 人工确认。

aliases 在这里承担两个职责：
    - 命中来源：写入/回填命中同一人时把口述原字追加进去，以后再出现直接命中；
    - 口述留痕：保留老人原话里的称呼（妈 / 妈妈 / 我妈），不丢证据。
"""
from typing import Dict, List, Optional, Tuple

# ── 唯一亲属：规范名 → 该身份的所有常见称呼 ─────────────────────────────
# 🔴 只放"一个人"的身份。兄弟姐妹、同学、老师、朋友绝不放进来。
UNIQUE_KIN: Dict[str, Tuple[str, ...]] = {
    "父亲": ("爸", "爸爸", "老爸", "我爸", "父亲", "爹", "老爹", "家父"),
    "母亲": ("妈", "妈妈", "老妈", "我妈", "母亲", "娘", "家母"),
    "爷爷": ("爷爷", "祖父", "我爷爷", "爷爷爷"),
    "奶奶": ("奶奶", "祖母", "我奶奶", "奶奶奶"),
    "外公": ("外公", "姥爷", "外祖父", "我外公"),
    "外婆": ("外婆", "姥姥", "外祖母", "我外婆"),
}

# 反向索引：任一称呼 → 规范身份（"我妈" → "母亲"）
_KIN_LOOKUP: Dict[str, str] = {}
for _canon, _names in UNIQUE_KIN.items():
    _KIN_LOOKUP[_canon] = _canon
    for _n in _names:
        _KIN_LOOKUP[_n] = _canon

# ── 群体提及：一个词指代多个人 → 展开成规范身份列表 ──────────────────────
GROUP_MENTIONS: Dict[str, Tuple[str, ...]] = {
    "爸妈": ("父亲", "母亲"),
    "父母": ("父亲", "母亲"),
    "爹妈": ("父亲", "母亲"),
    "爸和妈": ("父亲", "母亲"),
    "双亲": ("父亲", "母亲"),
    "爷爷奶奶": ("爷爷", "奶奶"),
    "祖父母": ("爷爷", "奶奶"),
    "爷奶": ("爷爷", "奶奶"),
    "外公外婆": ("外公", "外婆"),
    "姥姥姥爷": ("外公", "外婆"),
    "外祖父母": ("外公", "外婆"),
}

# 关系字段归一：LLM 抽出的 relation 也走同一张表（"父亲"→"父亲"，"爸爸"→"父亲"）
_RELATION_EXTRA: Dict[str, str] = {
    "爸爸": "父亲", "妈妈": "母亲", "祖父": "爷爷", "祖母": "奶奶",
    "外祖父": "外公", "外祖母": "外婆", "姥爷": "外公", "姥姥": "外婆",
    "老爸": "父亲", "老妈": "母亲", "爹": "父亲", "娘": "母亲",
}


def canonical_kin(name: Optional[str], relation: Optional[str] = None) -> Optional[str]:
    """把 name / relation 归一成唯一亲属的规范名；不是唯一亲属返回 None。

    优先级：name 先命中（"我妈" 直接定母亲），再看 relation（"父亲"）。
    这样即使 LLM 把 relation 写错，只要 name 是明确称呼仍能救回来。
    """
    for raw in (name, relation):
        if not raw:
            continue
        s = str(raw).strip()
        canon = _KIN_LOOKUP.get(s) or _RELATION_EXTRA.get(s)
        if canon:
            return canon
    return None


def expand_group(name: Optional[str]) -> Optional[Tuple[str, ...]]:
    """群体提及 → 规范身份列表；非群体返回 None。"""
    if not name:
        return None
    return GROUP_MENTIONS.get(str(name).strip())


def unique_kin_canonicals() -> Tuple[str, ...]:
    """供回填/校验使用：全部唯一亲属规范名。"""
    return tuple(UNIQUE_KIN.keys())
