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


# kit 发票受控费用行角色（P2 三审架构决定）：费用行是**版本化、代码实现
# 的业务角色**，不是通用 exclusion/skip。仅本 profile 启用费用行核算；
# parts_invoice_v1 行为保持不变（新 profile 新 pin，旧 pin 不受影响）。
#
# 判费是结构 + 语义双重确认，绝不“无料号即费用”或“label 含 charge
# 即费用”：身份列必须为空（有料号一律是商品行）；恰好一个受控词表
# label；金额列（与明细同列）存在、有限且为正；除 label 与
# {qty, unit_price, amount} 业务列外不得有任何其它内容（商品字段/
# 未知内容/额外文本一律 FEE_ROW_INVALID 阻断）。多费用候选先阻断不猜。
PARTS_INVOICE_KIT_V1 = {
    "name": "parts_invoice_kit_v1",
    "version": 1,
    # 身份字段：商品明细行按此定位；重复值需 row_keyed 策略
    "identity_field": "part_code",
    "required": ["part_code", "qty", "unit_price"],
    "numeric": ["qty", "unit_price", "amount", "net_weight", "unit_weight"],
    "text": ["hs_code", "product_name", "coo", "spec"],
    "header_aliases": dict(PARTS_INVOICE_V1["header_aliases"]),
    "params_allowed": [],
    # 显式 pin 已批准价格策略（含版本）：本 profile 的执行语义以
    # kit_allocated_final_v1 v1 为前提，执行期必须验证本票策略事实与
    # pin 一致（版本漂移/未启用一律拒绝，绝不降级按原价交付）。
    "price_policy": {"name": "kit_allocated_final_v1", "version": 1},
    # 受控费用行角色定义（整体纳入 profile_definition_digest；任何语义
    # 变化都会改变冻结 pin，旧 stage 不得静默迁移）。
    "fee_row_role": {
        "version": 1,
        # 受控 label 词表（版本化；归一后全词匹配，词表外 label 不构成
        # 费用证据——该行走既有 ROW_COVERAGE 阻断而非猜费用）。
        "label_vocab": [
            "apply to customs charge",
            "apply to cutoms charge",  # 历史版式常见拼写，词表受控保留
            "customs charge",
            "bank charge",
            "handling charge",
            "service charge",
        ],
        # 费用金额所在语义列（与明细金额同列，由映射引用确定具体列）。
        "amount_field": "amount",
        # 本 allocated 路径要求恰好一个完整、唯一、可核算的费用角色
        # （不是只要求数量 ≤1；执行期对未启用/多费用/缺失一律拒绝）。
        "exactly_one": True,
        # 费用行的原始数量/单价/金额列与明细是同一组连续结构列：
        # 以金额列为锚，qty=amount_col-2、unit_price=amount_col-1。
        # 该结构用明细行 qty×unit_price≈amount 逐行验证（可信定位），
        # 绝不依赖模板把 unit_price 映射到哪一列——模板即使把最终 O
        # 列映射为记录单价，费用行的原价仍在 I、原金额仍在 J，语义分别
        # 由结构关系证明，不得互相解释。
        "original_value_shape": ["qty", "unit_price", "amount"],
        "value_relation": "qty_times_unit_price_eq_amount",
    },
}

PROFILES["parts_invoice_kit_v1"] = PARTS_INVOICE_KIT_V1


def get_profile(name: str) -> dict:
    return PROFILES.get(name, PROFILE_UNKNOWN)


# ----------------------------------------------------------------------
# 受控 profile 实例化（P3 初审§5：规则优先路由不得把"候选没有 profile"
# 当未知格式跳过 profile 钉死的已启用规则；也不猜 profile、不放宽约束）
# ----------------------------------------------------------------------

_CELL_REF_RE = __import__("re").compile(r"^([A-Z]+)([0-9]+)$")


def _sheet_rows_by_text(bundle) -> list:
    """每个 sheet region → {行号: 该行归一化文本集合}（仅字符串单元格）。"""
    from ..parsing.headers import normalize_header

    sheets: list = []
    for region in bundle.regions:
        if region.kind != "sheet":
            continue
        rows: dict = {}
        for cell in region.cells:
            if cell.raw_type != "string" or cell.raw_value in (None, ""):
                continue
            match = _CELL_REF_RE.match(
                str((cell.locator or {}).get("cell") or ""))
            if not match:
                continue
            rows.setdefault(int(match.group(2)), set()).add(
                normalize_header(str(cell.raw_value)))
        sheets.append(rows)
    return sheets


def _profile_structural_match(profile: dict, sheets: list) -> bool:
    """profile 结构前件：某 sheet 某行的归一化表头覆盖 required 全部字段。

    这是代码内受控判定（注册别名表 + required 清单），不是模型猜测；
    行内每个 required 字段都至少要有一个单元格命中其注册别名
    （两侧都走同一归一化，空格/标点变体不影响命中）。
    """
    from ..parsing.headers import normalize_header

    required = list(profile.get("required") or [])
    aliases = profile.get("header_aliases") or {}
    if not required:
        return False
    normalized_aliases = {
        field: {normalize_header(str(alias))
                for alias in (aliases.get(field) or ())}
        for field in required
    }
    for rows in sheets:
        for texts in rows.values():
            if all(normalized_aliases[field] & texts for field in required):
                return True
    return False


def detect_profiles(bundle) -> set:
    """从**可信证据束**确定可实例化的已实现 profile 集合（不猜）。

    - 通用前件：required 字段的注册别名在某 sheet 行内全部命中；
    - ``parts_invoice_kit_v1`` 另有结构前件：存在命中其受控费用 label
      词表的单元格（allocated kit 的判费结构，普通配件票不具备）。
    返回集合如实反映 0/1/多实例化；调用方对多实例化保持显式歧义，
    绝不任取一个放行。
    """
    from ..parsing.headers import normalize_header

    sheets = _sheet_rows_by_text(bundle)
    found: set = set()
    for name, profile in sorted(PROFILES.items()):
        if not _profile_structural_match(profile, sheets):
            continue
        if name == "parts_invoice_kit_v1":
            vocab = {normalize_header(str(label)) for label in
                     (profile.get("fee_row_role") or {}).get("label_vocab")
                     or []}
            present = any(text in vocab
                          for rows in sheets for texts in rows.values()
                          for text in texts)
            if not present:
                continue
        found.add(name)
    return found


def profile_catalog_digest() -> str:
    """全部已实现 profile 的语义目录摘要（幂等上下文绑定）。

    任何 profile 定义变化（即使版本号未改）都会改变本摘要，使旧幂等
    键自然失配（显式 Conflict/新作业），绝不静默返回语义不同的旧作业。
    """
    import hashlib

    from .frozen import profile_definition_digest
    digests = [profile_definition_digest(get_profile(name))
               for name in sorted(PROFILES)]
    return hashlib.sha256("|".join(digests).encode("utf-8")).hexdigest()
