"""已实现的代码 profile 注册表（contracts.md §2，阶段 P1.3/P1.5）。

profile 是版本化、代码实现的解析骨架：模型只能“选择已实现 profile 并
给出字段→证据列的引用”，不能自带计算逻辑。新增 profile 必须在此注册
并配测试；未知 profile 由验证层阻断。
"""
from __future__ import annotations

# 未知 profile 哨兵（验证器据此阻断）
PROFILE_UNKNOWN = {"name": "__unknown__", "version": 0,
                   "identity_field": None, "required": [], "numeric": []}

PARTS_INVOICE_V1 = {
    "name": "parts_invoice_v1",
    "version": 1,
    # 身份字段：明细行按此字段定位；重复值需 row_keyed 策略
    "identity_field": "part_code",
    # 必填字段（缺失即 FIELD_TYPES 阻断；适配器逐行复核）
    "required": ["part_code", "qty", "unit_price"],
    # 数值字段（有限且合理：finite 且 |x| ≤ 1e15；标识符绝不经数值解析）
    "numeric": ["qty", "unit_price", "amount", "net_weight", "unit_weight"],
    # 文本字段（可选）
    "text": ["hs_code", "product_name", "coo", "spec"],
    # 受控参数：profile 可声明的允许参数白名单（当前无参数）
    "params_allowed": [],
}

PROFILES = {
    "parts_invoice_v1": PARTS_INVOICE_V1,
}


def get_profile(name: str) -> dict:
    return PROFILES.get(name, PROFILE_UNKNOWN)
