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
    "version": 2,
    # 身份字段：明细行按此字段定位；重复值需 row_keyed 策略
    "identity_field": "part_code",
    # 必填字段（缺失即 FIELD_TYPES 阻断；适配器逐行复核）
    "required": ["part_code", "qty", "unit_price"],
    # 数值字段（有限且合理：finite 且 |x| ≤ 1e15；标识符绝不经数值解析）
    "numeric": ["qty", "unit_price", "amount", "net_weight", "unit_weight"],
    # 文本字段（可选）
    "text": ["hs_code", "product_name", "coo", "spec"],
    # 已注册表头别名（版本化受控词表，小写+空白归一后匹配）：
    # 模型声明的语义表头文本必须命中映射字段在此注册的别名，未知
    # 文本不构成可信明细边界（防“把文本型数据行声明成表头”缩小
    # 覆盖、静默丢行）。identity_links 的辅助身份字段（如
    # part_code_supp）语义上等同身份字段，共用其别名。
    "header_aliases": {
        "part_code": ["part code", "part no", "part number", "part num",
                      "item no", "item code", "item number", "料号",
                      "零件号", "件号", "型号", "p/n", "p.no"],
        "qty": ["qty", "quantity", "q'ty", "数量", "数 量", "件数"],
        "unit_price": ["unit price", "u price", "u/price", "unit prc",
                       "price", "单价", "单 价", "unitprice"],
        "amount": ["amount", "total amount", "金额", "总价", "合计金额"],
        "unit_weight": ["u weight", "unit weight", "unit wt",
                        "单件重", "单位重量", "单重"],
        "net_weight": ["net weight", "net wt", "n weight",
                       "总净重", "净重", "净重量"],
        "hs_code": ["hs code", "hs", "hs no", "hs编码", "编码"],
        "product_name": ["product name", "product", "description",
                         "desc", "品名", "货物名称", "名称"],
        "coo": ["coo", "country of origin", "origin", "原产国", "产地",
                "原产地"],
        "spec": ["spec", "specification", "规格", "规格型号"],
    },
    # 受控参数：profile 可声明的允许参数白名单（当前无参数）
    "params_allowed": [],
}

PROFILES = {
    "parts_invoice_v1": PARTS_INVOICE_V1,
}


def get_profile(name: str) -> dict:
    return PROFILES.get(name, PROFILE_UNKNOWN)
