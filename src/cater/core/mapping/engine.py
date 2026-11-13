"""映射验证与解析执行（contracts.md §3，阶段 P1.4）。

验证器不盲信提案携带的任何取值：所有操作都在证据束上重新解析，
逐条产出 check（rule_id/version/pass/fail/blocking/expected/observed/
evidence_refs/reason/action），不以置信度阈值代替检查。

阻断语义（任一 blocking 失败即不可进入标准记录适配）：
- 引用伪造：区域/单元格/证据引用不存在，或 digest 与证据束不符；
- 越域：操作触碰 candidate_scope.source_ids 之外的来源；
- 不完整：触碰截断区域，或公式缓存缺失的单元格被当作取值依据；
- 丢行：明细区内有内容但未归属、未声明排除的行（UNEXPLAINED_ROWS）；
- 未审排除：exclusions 声明后仍需独立 review（P2），本轮一律阻断；
- 身份冲突：重复料号未显式声明 row_keyed 行身份策略；
- 关联不符：identity_links 两端规范化身份集合不一致；
- 类型/必填：profile 要求的字段缺失或数值不可解析；
- 多候选冲突：表头文本命中多列（禁止猜测取一）。
- 受控费用行角色（仅声明 fee_row_role 的 profile，如 parts_invoice_kit_v1）：
  费用行是版本化代码实现的业务角色——身份列空 + 恰好一个受控词表
  label + 金额列有限正值 + 无其它内容才归属；词表 label 混杂未知内容、
  金额缺失/非正、多费用候选一律 FEE_ROW_INVALID 阻断；无词表 label 的
  行仍走 ROW_COVERAGE，绝不猜费用、绝不做通用 exclusion。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional

from ..evidence.bundle import EvidenceBundle, load_bundle
from ..numbertext import normalize_identifier, to_decimal
from ..parsing.headers import normalize_header
from .profiles import PROFILE_UNKNOWN, get_profile
from .proposal import (OP_CELL, OP_COLUMN, MappingProposal,
                       ProposalSchemaError, parse_proposal)

VALIDATOR_VERSION = 2
RESULT_SCHEMA_VERSION = 1

_TOTAL_RE = re.compile(r"^\s*total\b", re.IGNORECASE)
# 纯合计标签（身份列/行首单元格里允许充当合计声明的受控文本）：total
# 或 total + 受控聚合量词（含已支持的 words 合计前缀 "total amount
# (in words) ..."）。TOTAL 前缀的商品名/描述（Total Seal Kit、
# TOTAL SYNTHETIC SEAL KIT 等）不在其列——它们是身份/描述文本，不是
# 合计声明（2c3f27e 复核变体 2 与协调者修订反馈）。
_TOTAL_LABEL_RE = re.compile(
    r"^\s*total\s*$|^\s*total\s+(?:amount|amounts|qty|quantity|quantities|"
    r"weight|net\s+weight|value|sum)"
    r"(?:\s*\(?in\s+words\)?)?[\s:].*$|"
    r"^\s*total\s+(?:amount|amounts|qty|quantity|quantities|weight|"
    r"net\s+weight|value|sum)\s*\(?in\s+words\)?\s*$",
    re.IGNORECASE)
_CELL_REF_RE = re.compile(r"^([A-Z]{1,3})([0-9]+)$")

# 数量/金额/重量“有限且合理”的统一边界（contracts/README 约束）：
# 拒绝 NaN/Infinity/-Infinity/极端指数与无意义字符串，统一结构化拒绝，
# 不让 InvalidOperation/Overflow 向上泄漏。
NUMERIC_MAX_ABS = Decimal("1e15")

MAX_OBSERVED = 50  # observed 列表上限，防止验证结果无界膨胀


def parse_finite_decimal(raw: Any) -> Optional[Decimal]:
    """可交付数值的唯一入口：finite、量级合理且输出有界，否则 None。

    拒绝 bool、None、NaN/Infinity/-Infinity、不可解析字符串、
    超出 NUMERIC_MAX_ABS 的量级，以及 adjusted exponent 超出
    [-50, 15] 的值（防 1e-99999 这类在 format(...,'f') 时展开成
    超大定点串的内存/运行时风险）。不抛异常（InvalidOperation 已在
    to_decimal 内捕获，这里再补有限性/量级/指数防线）。
    """
    if raw is None or isinstance(raw, bool):
        return None
    try:
        d = to_decimal(raw)
    except Exception:
        return None
    if d is None or not d.is_finite():
        return None
    if d.copy_abs() > NUMERIC_MAX_ABS:
        return None
    if d != 0:
        adjusted = d.adjusted()
        if adjusted > 15 or adjusted < -50:
            return None
    return d


def _num(row_cells, col: Optional[int]) -> Optional[Decimal]:
    """该行某列的有限数值（列缺失/空/不可解析 → None）。"""
    if col is None:
        return None
    cell = _cell_at_col(row_cells, col)
    if cell is None:
        return None
    return parse_finite_decimal(cell.raw_value)


def _scan_total_rows(rows_map, *, first_row: int, identity_col: Optional[int],
                     qty_col: Optional[int], amount_anchors=None,
                     price_col: Optional[int],
                     net_weight_col: Optional[int] = None) -> dict:
    """Resolver 行截断与验证器覆盖分类**共用**的合计行判据扫描。

    升序扫描，命中首条合计行即返回 ``{row: row_cells}``；合计角色必须由
    结构/语义/数值三重独立依据共同确认，绝不依赖“已截断的已消费身份
    集合”循环自证（E.4 NEG-2：末行品名以 TOTAL 开头且 qty 非数值时，
    解析提前截止使该身份根本不在 consumed 集合内，旧判据据此吞行）。
    也绝不靠数字关系拟合授予聚合权（4179a04 复核：常数 1×单价副本列
    曾把 Unit Price 列“证明”成金额锚，末行单价累计巧合值被当合计，
    非法 qty 行被吞）。

    判据（对每行，升序扫描）：
    - 身份列非空字符串且**不是纯合计标签** → **明细行**（真实料号与
      Total Seal Kit 等 TOTAL 前缀 SKU 同等保护；完整可信范围判断，
      不经已截断的解析结果）。缺字段/非法 qty 的 TOTAL 前缀 SKU 按
      商品保留，由 FIELD_TYPES 等阻断，绝不因“不完整商品”被当
      “已证明合计”吞掉；
    - 合计标签必须在**受控标签位置**（行首首个非空单元格）且本身是
      **纯合计标签**（``_TOTAL_LABEL_RE``：total / total amount / total
      qty / total weight / ...）。行首位置只是结构条件，不单独构成
      语义授权——TOTAL 开头的任意商品描述（即使在首列）不是合计声明；
    - 数量锚点与（不同列的）单价锚点齐全 → **明细形状**（合计行从不
      同时带数量与单价），按明细累计；
    - 数量锚点有数值 → **合计行**——仅在已证明标签角色、且无商品身份
      证据（上两条已排除真实/数值/TOTAL 前缀身份）之后；与明细合计
      是否一致交由 TOTAL_CONSISTENCY 独立核对，分类阶段不做总额巧合
      放行；
    - 数量锚点无数值时，**受控业务聚合锚**（映射定位的 qty/net_weight
      列与映射定位或受控表头别名唯一定位的金额列，见
      ``_total_stop_contexts``）同列累计匹配 → **合计行**（如 words
      合计行金额=Σ明细+费用）；
    - ``TOTAL | 5`` 已证明版式：身份格数值是行内唯一数值，且等于
      **数量锚点**累计 → **合计行**；
    - 其余（无独立结构/语义/数值依据）→ 不是合计行：歧义保留给覆盖
      检查阻断，绝不吞行。

    数值累计同样只限受控业务聚合锚：明细行在各锚点列累计；身份列为
    空的业务行（如费用行）只在**金额型锚点**累计（费用金额属于合计
    总额，费用数量/重量不属于商品数量/重量合计）。身份列、HS、单价、
    sets、Factor/副本等任意数字列绝不参与累计或候选合计证明——没有
    任何“数字关系成立”（如 a×b≈c）可以授予聚合权（禁止任意数字列
    凑和与数学拟合；金额列缺口只由受控表头别名唯一定位补足）。

    身份列不可定位（映射缺失/冲突）时不产出任何合计行——fail closed，
    绝不回退到“任意格含 total 即截断”的弱判据（该弱判据正是本缺陷
    的根源；此时覆盖检查会把未知行全部拦下）。
    """
    if identity_col is None:
        return {}
    anchors = set(amount_anchors or ())
    price_shape_col = price_col if price_col is not None \
        and price_col != qty_col and price_col not in anchors else None
    # 受控业务聚合锚：数量/净重（映射定位）+ 金额（映射定位，或映射缺
    # 失/失败时由 _total_stop_contexts 在已验证同一表头行按受控金额别名
    # 唯一定位，见该函数）。任何列都不会因数字关系（如常数
    # Factor×Price Copy≈Unit Price）获得聚合权——数学拟合不是字段
    # 语义，金额列缺口只由受控别名唯一定位补足，多匹配/无法证明就 hold。
    agg_anchors = {c for c in (qty_col, net_weight_col) if c is not None} \
        | anchors
    if not agg_anchors:
        return {}
    sums: dict[int, Decimal] = {c: Decimal(0) for c in agg_anchors}
    have: dict[int, int] = dict.fromkeys(agg_anchors, 0)
    # 费用等业务行只累计“纯金额型”锚（费用金额属于合计总额；费用数量/
    # 重量不属于商品数量/重量合计）。
    fee_anchors = anchors - {qty_col, net_weight_col}

    def _accumulate(cells, *, amount_only: bool) -> None:
        for c in cells:
            if c.raw_value in (None, ""):
                continue
            n = parse_finite_decimal(c.raw_value)
            if n is None:
                continue
            col = _column_index(c.locator)
            if col not in sums:
                continue
            if amount_only and col not in fee_anchors:
                continue
            sums[col] += n
            have[col] += 1

    for r in sorted(rows_map):
        if r < first_row:
            continue
        row_cells = rows_map[r]
        non_empty = [c for c in row_cells if c.raw_value not in (None, "")]
        if not non_empty:
            continue
        id_cell = _cell_at_col(row_cells, identity_col)
        id_raw = id_cell.raw_value if id_cell is not None else None
        if isinstance(id_raw, str) and id_raw.strip()                 and not _TOTAL_LABEL_RE.match(id_raw):
            # 真实身份值与 TOTAL 前缀 SKU：完整可信范围内的明细行，
            # 绝不可能是合计行。
            _accumulate(row_cells, amount_only=False)
            continue
        # 可信标签位置（行首首个非空单元格）+ 纯合计标签语义。
        first = min(non_empty, key=lambda c: (_column_index(c.locator) or 0))
        if not (isinstance(first.raw_value, str)
                and _TOTAL_LABEL_RE.match(first.raw_value)):
            # 非合计声明行（商品描述、费用行、次表头等）：业务行只在
            # 金额型锚点累计。
            _accumulate(row_cells, amount_only=True)
            continue
        # 合计候选行：结构/语义/数值三重独立依据共同确认。
        if _num(row_cells, price_shape_col) is not None                 and _num(row_cells, qty_col) is not None:
            # 数量+单价齐全的行是完整明细形状，不得当合计终结。
            _accumulate(row_cells, amount_only=False)
            continue
        id_occupied = id_raw not in (None, "")
        if _num(row_cells, qty_col) is not None:
            # 数量锚点有数值即具备合计的数值形态（标签角色已证明、无
            # 商品身份证据）；与明细合计是否一致交由 TOTAL_CONSISTENCY
            # 独立核对（不做总额巧合放行，也不误杀版式差异）。
            return {r: row_cells}
        numerics = []
        for c in non_empty:
            n = parse_finite_decimal(c.raw_value)
            if n is None:
                continue
            col = _column_index(c.locator)
            if col is None:
                continue
            numerics.append((col, n))
        if id_occupied and len(numerics) == 1:
            # TOTAL | 5 已证明版式：身份格数值是行内唯一数值，只允许
            # 与**数量锚点**累计匹配（不跨任意列）。
            col, n = numerics[0]
            if col != qty_col and qty_col is not None                     and have.get(qty_col, 0) >= 1                     and _decimals_close_sum(sums[qty_col], n):
                return {r: row_cells}
        for col, n in numerics:
            if col == identity_col and id_occupied:
                continue  # 身份列数值不作合计证明（防数值 SKU 巧合）
            if col in sums and have.get(col, 0) >= 1                     and _decimals_close_sum(sums[col], n):
                return {r: row_cells}
    return {}


def _mapped_column_index(resolver, region_id: str, op: dict) -> Optional[int]:
    """列映射 op 在该区域解析出的物理列（与 Resolver.resolve_column 的
    定位规则一致；表头命中多列/缺失返回 None——不可猜测取一）。"""
    if op.get("op") != OP_COLUMN:
        return None
    column = op["column"]
    if column["kind"] == "index":
        return int(column["index"])
    grid = resolver._grid.get(region_id, {})
    wanted = normalize_header(column["text"])
    hits = sorted({c for (r, c), cell in grid.items()
                   if r == column["header_row"]
                   and normalize_header(cell.raw_value) == wanted})
    return hits[0] if len(hits) == 1 else None


def _amount_header_aliases(profile) -> set:
    """金额列受控表头别名集（版本化受控词表，normalize_header 键）。

    = profile 注册的 ``header_aliases['amount']`` ∪ 既有 kit 解析器
    ``_KIT_ALIASES['total_price']`` 词表（T'Price/Total Price/总价，
    直接复用、不做本地拷贝分叉）。别名只做规范化后的精确匹配，不做
    模糊匹配；词表外文本不构成金额列证据。
    """
    from ..parsing.kit_confirmed import _KIT_ALIASES
    keys = set(_KIT_ALIASES.get("total_price", ()))
    if profile is not PROFILE_UNKNOWN:
        keys.update(profile.get("header_aliases", {}).get("amount", [])
                    or [])
    return {normalize_header(k) for k in keys if str(k).strip()}


def _locate_amount_alias_column(resolver, region_id, header_rows, aliases
                                ) -> Optional[int]:
    """在**已验证同一表头行**内按受控金额别名唯一定位金额聚合列。

    - 表头行必须唯一（本区域 header 型列映射引用唯一指向的行）且通过
      ``_verify_header_row`` 结构证明（≥2 非空、文本为主；consumed
      维度在 stop-context 阶段尚无消费集合，恒空集）；
    - 别名命中**恰好一列** → 该列；多列命中（多候选冲突）/无一命中/
      表头行不可证明或不唯一 → None（fail closed，不猜）。

    该定位只补“映射未声明/未解析金额列”的缺口；身份/HS/单价/sets/
    Factor/任意副本列的词表外文本永不命中，因此永远不可能借此获得
    聚合权。
    """
    if not aliases or not header_rows or len(header_rows) != 1:
        return None
    row_cells = resolver._rows.get(region_id, {}).get(
        next(iter(header_rows)), [])
    if not row_cells:
        return None
    ok, _why = _verify_header_row(row_cells, set())
    if not ok:
        return None
    hits = sorted({col for col in (_column_index(c.locator) for c in row_cells
                                   if normalize_header(c.raw_value) in aliases)
                   if col is not None})
    return hits[0] if len(hits) == 1 else None


def _total_stop_contexts(proposal, resolver, identity_field: str
                         ) -> dict[str, dict]:
    """每个区域构造合计判据所需的结构锚（Resolver 与验证器共用同一份）。

    身份列 + qty/amount/price 锚点全部来自**提案的映射引用**在完整证据
    网格上的定位；锚点缺失记 None，由判据 fail-closed 分支处理。

    金额聚合锚（``amount_anchors``）只来自受控语义定位，绝不来自数字
    关系拟合：
    - 提案声明的 amount 映射定位到的列；
    - 以及（无论映射成功与否，作为独立受控证据）在已验证同一表头行按
      受控金额别名**唯一**命中的列（profile header_aliases['amount']
      ∪ kit 解析器 total_price 词表；多匹配/不可证明 → 不补，hold）。

    身份/HS/单价/sets/任意副本数字列因此永远不可能获得聚合权。
    """
    contexts: dict[str, dict] = {}
    header_rows: dict[str, set] = {}
    for m in proposal.field_mappings:
        op = m["op"]
        if op.get("op") != OP_COLUMN:
            continue
        region_id = op.get("region")
        column = op.get("column") or {}
        if column.get("kind") == "header":
            header_rows.setdefault(region_id, set()).add(
                column.get("header_row"))
        col = _mapped_column_index(resolver, region_id, op)
        ctx = contexts.setdefault(region_id, {
            "identity_col": None, "qty_col": None,
            "amount_col": None, "price_col": None,
            "net_weight_col": None})
        if m["field"] == identity_field:
            ctx["identity_col"] = col
        elif m["field"] == "qty":
            ctx["qty_col"] = col
        elif m["field"] == "amount":
            ctx["amount_col"] = col
        elif m["field"] == "unit_price":
            ctx["price_col"] = col
        elif m["field"] == "net_weight":
            ctx["net_weight_col"] = col
    aliases = _amount_header_aliases(_primary_profile(proposal))
    for region_id, ctx in contexts.items():
        anchors = set()
        if ctx["amount_col"] is not None:
            anchors.add(ctx["amount_col"])
        alias_col = _locate_amount_alias_column(
            resolver, region_id, header_rows.get(region_id), aliases)
        if alias_col is not None:
            anchors.add(alias_col)
        ctx["amount_anchors"] = frozenset(anchors)
        del ctx["amount_col"]
    return contexts


def _norm_header_alias(text: Any) -> str:
    """表头别名归一：小写 + 空白折叠（空格/制表/换行统一）。"""
    return " ".join(str(text).lower().split())


def _verify_header_row(row_cells, consumed_ids: set) -> tuple[bool, str]:
    """程序验证声明的表头行是否真像表头（独立可信边界）。

    - 至少 2 个非空单元格；
    - 数据型（可解析数值）单元格少于文本单元格（表头以文本为主；
      含数量/单价的行更像明细）；
    - 不含有已消费的明细身份值（模型把数据行当表头来缩小覆盖时
      在此被拦下）。
    """
    non_empty = [c for c in row_cells if c.raw_value not in (None, "")]
    if len(non_empty) < 2:
        return False, "表头行非空单元格少于 2 个"
    numerics = [c for c in non_empty
                if parse_finite_decimal(c.raw_value) is not None]
    if len(numerics) >= len(non_empty) - len(numerics):
        return False, "表头行数据型单元格不少于文本单元格（更像明细行）"
    for c in non_empty:
        if isinstance(c.raw_value, str) and \
                normalize_identifier(c.raw_value) in consumed_ids:
            return False, "表头行含有已消费的明细身份值（伪造表头边界）"
    return True, ""


def _classify_subheader_row(row_cells, consumed_ids: set,
                            alias_union: set) -> bool:
    """次表头行判定（紧跟主表头的字段标题行，如 单件净重/总净重/HS/
    中文品名/申报要素）：结构 + 语义两层确认，全部满足才认定；不满足
    的行仍按内容行处理，由 ROW_COVERAGE 阻断，绝不静默丢行。

    - 至少 1 个非空单元格；
    - 无可解析数值单元格（明细行必带数量/单价/重量数值）；
    - 不含已消费的明细身份值；
    - 至少 1 个非空单元格文本命中 profile 注册别名（语义确认；
      同行的货币注记等不命中别名的文本属于该结构行的一部分）。
    """
    non_empty = [c for c in row_cells if c.raw_value not in (None, "")]
    if not non_empty:
        return False
    if any(parse_finite_decimal(c.raw_value) is not None
           for c in non_empty):
        return False
    for c in non_empty:
        if isinstance(c.raw_value, str) and \
                normalize_identifier(c.raw_value) in consumed_ids:
            return False
    return any(isinstance(c.raw_value, str)
               and _norm_header_alias(c.raw_value) in alias_union
               for c in non_empty)


# ----------------------------------------------------------------------
# 受控费用行角色（parts_invoice_kit_v1，P2 三审架构决定）
# ----------------------------------------------------------------------

def fee_row_plan(profile: dict, resolved: dict, region_id: str) -> Optional[dict]:
    """由 profile 的 fee_row_role + 已解析字段列构造该身份区域的费用行
    判定计划；profile 未声明费用角色返回 None。

    费用行的原始数量/单价/金额列按**结构**定位：以映射引用的金额列为
    锚，qty=amount_col-2、unit_price=amount_col-1（与明细同一组连续
    结构列，见 profile original_value_shape），绝不依赖模板把
    unit_price 映射到哪一列——模板映射最终 O 列时，费用行原价仍在
    amount_col-1、原金额仍在 amount_col，语义不得互相解释。"""
    fee_role = (profile or {}).get("fee_row_role")
    if not fee_role:
        return None

    def _col_of(field: str) -> Optional[int]:
        for item in resolved.get(field) or []:
            if item and item.region_id == region_id \
                    and item.raw not in (None, ""):
                return _column_index(item.locator)
        return None

    amount_field = fee_role.get("amount_field") or "amount"
    amount_col = _col_of(amount_field)
    if amount_col is not None and amount_col >= 3:
        qty_col = amount_col - 2
        price_col = amount_col - 1
    else:
        qty_col = price_col = None
    exactly_one = bool(fee_role.get("exactly_one", False))
    max_rows = 1 if exactly_one else fee_role.get("max_rows", 1)
    try:
        max_rows = int(max_rows)
    except (TypeError, ValueError):
        max_rows = 1
    return {
        "vocab": {_norm_header_alias(t)
                  for t in (fee_role.get("label_vocab") or [])},
        "amount_field": amount_field,
        "amount_col": amount_col,
        "qty_col": qty_col,
        "price_col": price_col,
        # 映射引用的 qty 列必须与结构列一致（qty 没有最终/原值双语义）；
        # unit_price 映射允许指向别处（如最终 O 列），不据此解释费用原价。
        "mapped_qty_col": _col_of("qty"),
        "exactly_one": exactly_one,
        "max_rows": max(1, max_rows),
        "relation": fee_role.get("value_relation"),
    }


def _relation_ok(qty: Decimal, price: Decimal, amount: Decimal) -> bool:
    """费用/明细原始数量×单价 ≈ 金额（申报金额精度；真实差额不掩盖）。"""
    from ..numbertext import MAX_DP_PRICE, decimals_close
    return decimals_close(qty * price, amount, MAX_DP_PRICE)


def verify_fee_structure(resolver, region_id: str, plan: dict,
                         consumed_rows: set) -> list:
    """用已消费的明细行验证连续结构列假设：每行 qty×price≈amount。
    任一明细行不成立即返回问题列表（可信定位失败，不得猜）。"""
    problems: list = []
    if plan["qty_col"] is None or plan["price_col"] is None \
            or plan["amount_col"] is None:
        problems.append({"region": region_id,
                         "reason": "费用角色无法定位金额列，结构关系不可验证"})
        return problems
    if plan["mapped_qty_col"] is not None \
            and plan["mapped_qty_col"] != plan["qty_col"]:
        problems.append({
            "region": region_id,
            "reason": f"映射 qty 列（{plan['mapped_qty_col']}）与 kit 结构"
                      f"数量列（{plan['qty_col']}）不一致：结构形状不成立"})
    rows_map = resolver._rows.get(region_id, {})
    for r in sorted(consumed_rows):
        row_cells = rows_map.get(r) or []
        qty_cell = _cell_at_col(row_cells, plan["qty_col"])
        price_cell = _cell_at_col(row_cells, plan["price_col"])
        amount_cell = _cell_at_col(row_cells, plan["amount_col"])
        qty = parse_finite_decimal(qty_cell.raw_value) \
            if qty_cell is not None else None
        price = parse_finite_decimal(price_cell.raw_value) \
            if price_cell is not None else None
        amount = parse_finite_decimal(amount_cell.raw_value) \
            if amount_cell is not None else None
        if qty is None or price is None or amount is None or \
                not _relation_ok(qty, price, amount):
            problems.append({
                "region": region_id, "row": r,
                "reason": f"第 {r} 行结构关系 qty×unit_price≈amount 不成立"
                          f"（{qty}×{price} ≠ {amount}）：费用行原始列的"
                          "连续结构假设不可信，拒绝猜配"})
    return problems


def classify_fee_row(row_cells, plan: dict, *, region_id: str,
                     row: int) -> tuple[str, Optional[dict]]:
    """单条内容行的费用角色判定（结构 + 语义双重确认，绝不猜测）。

    返回 (verdict, info)：verdict ∈ {"fee", "invalid", "not_fee"}。
    - fee：身份列必空（调用方只把未归属行送入）、恰好一个受控词表
      label、金额列（结构锚）有限且为正、除 label 与原始数量/单价/
      金额结构列外无任何内容；qty/price/amount 齐全时还必须满足
      qty×price≈amount（费用原始数值关系）；
    - invalid：命中词表 label 但结构不成立（多 label、label 外还有
      未知内容、金额缺失/非正、结构列数值不可解析、qty×price≠amount、
      金额列未映射）——显式阻断，绝不降级成普通未归属行绕过费用审计；
    - not_fee：无任何词表 label → 维持普通未归属行（ROW_COVERAGE）。
    """
    non_empty = [c for c in row_cells if c.raw_value not in (None, "")]
    biz_cols = {c for c in (plan["amount_col"], plan["price_col"],
                            plan["qty_col"]) if c is not None}
    extras = [c for c in non_empty
              if _column_index(c.locator) not in biz_cols]
    label_hits = [c for c in extras
                  if isinstance(c.raw_value, str)
                  and _norm_header_alias(c.raw_value) in plan["vocab"]]
    if not label_hits:
        return "not_fee", None

    def _problem(reason: str) -> tuple[str, dict]:
        return "invalid", {"region": region_id, "row": row, "reason": reason,
                           "label": str(label_hits[0].raw_value)[:80]}

    if len(label_hits) > 1:
        return _problem("费用行命中多个受控 label（歧义，不猜哪一个）")
    label_cell = label_hits[0]
    others = [c for c in extras if c is not label_cell]
    if others:
        cols = sorted({str(c.locator.get("cell") or c.locator.get("col"))
                       for c in others})[:5]
        return _problem(f"费用行除受控 label 外还有未知内容（列 {cols}），"
                        "不得隐藏商品/业务字段为费用")
    if plan["amount_col"] is None:
        return _problem(f"费用角色需要映射金额列（{plan['amount_field']}），"
                        "否则费用数值无来源可核对")
    amount_cell = _cell_at_col(row_cells, plan["amount_col"])
    amount = parse_finite_decimal(amount_cell.raw_value) \
        if amount_cell is not None else None
    if amount is None or amount <= 0:
        return _problem("费用行金额缺失、不可解析或非正（费用数值必须有"
                        "可信来源）")
    qty_cell = _cell_at_col(row_cells, plan["qty_col"]) \
        if plan["qty_col"] is not None else None
    price_cell = _cell_at_col(row_cells, plan["price_col"]) \
        if plan["price_col"] is not None else None
    qty = parse_finite_decimal(qty_cell.raw_value) \
        if qty_cell is not None else None
    price = parse_finite_decimal(price_cell.raw_value) \
        if price_cell is not None else None
    for name, value in (("数量", qty), ("单价", price)):
        if value is None and ((name == "数量" and qty_cell is not None)
                              or (name == "单价" and price_cell is not None)):
            return _problem(f"费用行原始{name}列存在但数值不可解析"
                            "（NaN/Infinity/极端量级一律拒绝）")
    if qty is not None and price is not None \
            and not _relation_ok(qty, price, amount):
        return _problem(f"费用行数值关系不成立：{qty}×{price}≠{amount}"
                        "（qty×unit_price 必须≈amount，原价/原额不得被"
                        "O/P 列语义混淆）")
    info = {
        "region": region_id, "row": row,
        "label": str(label_cell.raw_value),
        "qty": None if qty is None else format(qty, "f"),
        "unit_price": None if price is None else format(price, "f"),
        "amount": format(amount, "f"),
        "sources": [
            {**dict(label_cell.locator), "evidence_id": label_cell.evidence_id,
             "region_id": region_id},
            {**dict(amount_cell.locator), "evidence_id": amount_cell.evidence_id,
             "region_id": region_id},
        ],
    }
    return "fee", info


# ----------------------------------------------------------------------
# ValidationResult
# ----------------------------------------------------------------------

@dataclass
class Check:
    rule_id: str
    status: str                       # pass | fail
    blocking: bool
    scope: str = ""
    expected: Any = None
    observed: Any = None
    evidence_refs: list = field(default_factory=list)
    reason: str = ""
    action: str = ""
    rule_version: int = VALIDATOR_VERSION

    def to_dict(self) -> dict:
        return {"rule_id": self.rule_id, "rule_version": self.rule_version,
                "status": self.status, "blocking": self.blocking,
                "scope": self.scope, "expected": self.expected,
                "observed": self.observed,
                "evidence_refs": list(self.evidence_refs),
                "reason": self.reason, "action": self.action}


@dataclass
class ValidationResult:
    bundle_id: str
    proposal_id: str
    checks: list = field(default_factory=list)    # list[Check]
    schema_version: int = RESULT_SCHEMA_VERSION
    # 受控费用行归属（仅声明 fee_row_role 的 profile；由验证器在可信
    # 边界内逐行判定，适配器直接采用——同一次验证的事实，不重判）。
    fee_rows: list = field(default_factory=list)

    @property
    def blocking(self) -> bool:
        return any(c.status == "fail" and c.blocking for c in self.checks)

    @property
    def result_id(self) -> str:
        from ..evidence.bundle import stable_id
        return stable_id("vr", ["validation", VALIDATOR_VERSION,
                                self.bundle_id, self.proposal_id,
                                [c.rule_id + c.status for c in self.checks]])

    def to_dict(self) -> dict:
        return {"schema_version": self.schema_version,
                "result_id": self.result_id,
                "bundle_id": self.bundle_id,
                "proposal_id": self.proposal_id,
                "blocking": self.blocking,
                "checks": [c.to_dict() for c in self.checks]}

    def check(self, rule_id: str) -> Optional[Check]:
        for c in self.checks:
            if c.rule_id == rule_id:
                return c
        return None


def _fail_only(bundle_id: str, proposal_id: str, check: Check) -> ValidationResult:
    return ValidationResult(bundle_id=bundle_id, proposal_id=proposal_id,
                            checks=[check])


# ----------------------------------------------------------------------
# 解析器：在证据束上重新执行声明式操作
# ----------------------------------------------------------------------

@dataclass
class ResolvedValue:
    """一个解析出的取值，携带完整物理行身份（region+row）。

    跨 sheet/region 的同号行必须靠 region_id 区分，绝不允许只按行号
    拼接记录。
    """

    row: int
    locator: dict
    evidence_id: str
    raw: Any
    raw_type: str
    region_id: str = ""
    formula: Optional[str] = None
    cache_present: Optional[bool] = None

    @property
    def key(self) -> tuple:
        """完整物理行身份。"""
        return (self.region_id, self.row)

    def source_dict(self) -> dict:
        d = dict(self.locator)
        d["evidence_id"] = self.evidence_id
        d["region_id"] = self.region_id
        return d


class Resolver:
    """证据束索引与操作解析（每次验证重建，不缓存跨调用状态）。"""

    def __init__(self, bundle: EvidenceBundle):
        self.bundle = bundle
        self.regions = {r.region_id: r for r in bundle.regions}
        self.sources = {s.source_id: s for s in bundle.sources}
        self.cells_by_id = {}
        self._grid = {}        # region_id -> {(row, col): EvidenceCell}
        self._rows = {}        # region_id -> {row: [EvidenceCell]}
        # 合计判据扫描记忆（Resolver 实例每次验证重建；证据束不可变，
        # 同一边界上下文的扫描结果可安全复用，保证逐字段解析共用同一
        # 截断边界——判据本身与验证器覆盖分类共用 _scan_total_rows）。
        self._total_scans: dict = {}
        for region in bundle.regions:
            grid = {}
            rows = {}
            for cell in region.cells:
                self.cells_by_id[cell.evidence_id] = cell
                pos = self._position(region, cell)
                if pos is not None:
                    grid[pos] = cell
                    rows.setdefault(pos[0], []).append(cell)
            self._grid[region.region_id] = grid
            self._rows[region.region_id] = rows

    @staticmethod
    def _position(region, cell) -> Optional[tuple]:
        loc = cell.locator
        if region.kind == "sheet":
            m = _CELL_REF_RE.match(str(loc.get("cell", "")))
            if not m:
                return None
            col = 0
            for ch in m.group(1):
                col = col * 26 + ord(ch) - 64
            return (int(m.group(2)), col)
        if region.kind == "table":
            return (int(loc.get("row", 0)), int(loc.get("col", 0)))
        return (int(loc.get("line", 0)), 1)

    @staticmethod
    def _to_resolved(cell, row: int, region_id: str) -> ResolvedValue:
        return ResolvedValue(row=row, locator=cell.locator,
                             evidence_id=cell.evidence_id,
                             raw=cell.raw_value, raw_type=cell.raw_type,
                             region_id=region_id,
                             formula=cell.formula,
                             cache_present=cell.cache_present)

    # ------------------------------------------------------------------

    def resolve_cell(self, region_id: str, op: dict) -> tuple[Optional[ResolvedValue], list[str]]:
        region = self.regions.get(region_id)
        if region is None:
            return None, [f"区域 {region_id} 不存在"]
        errors = []
        if region.kind == "sheet":
            if "cell" not in op:
                return None, [f"sheet 区域 {region.locator} 的 cell 操作需要 A1 定位"]
            m = _CELL_REF_RE.match(op["cell"])
            col = 0
            for ch in m.group(1):
                col = col * 26 + ord(ch) - 64
            pos = (int(m.group(2)), col)
        else:
            if "row" not in op or "col" not in op:
                return None, [f"{region.kind} 区域的 cell 操作需要 row/col 定位"]
            pos = (int(op["row"]), int(op["col"]))
        cell = self._grid[region_id].get(pos)
        if cell is None:
            return None, [f"区域 {region.locator} 内 {pos} 无证据单元格"
                          "（空单元格不能被引用为取值依据）"]
        return self._to_resolved(cell, pos[0], region_id), errors

    def _total_scan(self, region_id: str, first_row: int,
                    stop_context: Optional[dict]) -> dict:
        """合计判据扫描（记忆化；上下文不可信/身份列缺失返回空→不截断）。"""
        ctx = stop_context or {}
        anchors = tuple(sorted(ctx.get("amount_anchors") or ()))
        key = (region_id, first_row, ctx.get("identity_col"),
               ctx.get("qty_col"), anchors,
               ctx.get("price_col"), ctx.get("net_weight_col"))
        if key not in self._total_scans:
            self._total_scans[key] = _scan_total_rows(
                self._rows.get(region_id, {}), first_row=first_row,
                identity_col=ctx.get("identity_col"),
                qty_col=ctx.get("qty_col"),
                amount_anchors=ctx.get("amount_anchors"),
                price_col=ctx.get("price_col"),
                net_weight_col=ctx.get("net_weight_col"))
        return self._total_scans[key]

    def resolve_column(self, region_id: str, op: dict, *,
                       stop_context: Optional[dict] = None
                       ) -> tuple[list, list[str], Optional[int]]:
        """返回 (values, errors, first_detail_row)。values 含 None 占位行。

        None 占位：行范围内该列为空的行也返回（raw=None），由覆盖检查
        决定是否为未解释行；绝不静默跳过造成丢行。
        """
        region = self.regions.get(region_id)
        if region is None:
            return [], [f"区域 {region_id} 不存在"], None
        if region.kind == "text":
            return [], [f"text 区域 {region.locator} 不支持 column 操作"
                        "（无表格列结构）"], None
        errors = []
        grid = self._grid[region_id]
        rows_map = self._rows[region_id]

        column = op["column"]
        if column["kind"] == "index":
            col = column["index"]
        else:
            header_row = column["header_row"]
            wanted = normalize_header(column["text"])
            hits = [c for (r, c), cell in grid.items()
                    if r == header_row
                    and normalize_header(cell.raw_value) == wanted]
            cols = sorted(set(hits))
            if not cols:
                return [], [f"区域 {region.locator} 第 {header_row} 行未找到"
                            f"表头 {column['text']!r}"], None
            if len(cols) > 1:
                return [], [f"区域 {region.locator} 第 {header_row} 行表头"
                            f" {column['text']!r} 命中多列 {cols}，"
                            "多候选冲突禁止猜测取一"], None
            col = cols[0]

        rows = op["rows"]
        if rows["kind"] == "explicit":
            first, last = rows["first"], rows["last"]
        else:
            first = rows["header_row"] + 1
            candidates = sorted(r for r in rows_map if r >= first)
            # TOTAL 行必须在有内容的候选行范围内：命中空尾部行不算停止
            candidates = [r for r in candidates
                          if any(c.raw_value not in (None, "")
                                 for c in rows_map.get(r, []))]
            last = candidates[-1] if candidates else first - 1
            if rows["stop_at"] == "total":
                # 与验证器覆盖分类共用同一合计判据（_scan_total_rows）：
                # 身份列从完整可信网格判断（不经已截断的解析结果），
                # 合计角色须有结构/语义/数值独立依据；身份列不可定位
                # 时 fail closed 不截断（未知行交由覆盖检查阻断）。
                totals = self._total_scan(region_id, first, stop_context)
                if totals:
                    last = min(totals) - 1
        values = []
        for r in range(first, last + 1):
            cell = grid.get((r, col))
            if cell is None:
                values.append(ResolvedValue(
                    row=r, region_id=region_id,
                    locator={"region": region_id, "row": r, "col": col},
                    evidence_id="", raw=None, raw_type="blank"))
            else:
                values.append(self._to_resolved(cell, r, region_id))
        return values, errors, first

    def rows_with_content(self, region_id: str, first: int, last: int) -> list:
        """[first,last] 内含任意非空证据单元格的行号（覆盖复核用）。"""
        rows_map = self._rows.get(region_id, {})
        return [r for r in sorted(rows_map)
                if first <= r <= last
                and any(c.raw_value not in (None, "") for c in rows_map[r])]


# ----------------------------------------------------------------------
# 验证器
# ----------------------------------------------------------------------

def _norm(v: ValidationResult, check: Check) -> None:
    v.checks.append(check)


def _column_index(locator: dict) -> Optional[int]:
    """从 sheet A1 定位取列号（1 基）；表格定位取 col。"""
    if "cell" in locator:
        m = _CELL_REF_RE.match(str(locator["cell"]))
        if not m:
            return None
        col = 0
        for ch in m.group(1):
            col = col * 26 + ord(ch) - 64
        return col
    if "col" in locator:
        return int(locator["col"])
    return None


def _cell_at_col(row_cells, col: Optional[int]):
    if col is None:
        return None
    for c in row_cells:
        if _column_index(c.locator) == col:
            return c
    return None


def _decimals_close_sum(a: Decimal, b: Decimal) -> bool:
    from ..numbertext import decimals_close, MAX_DP_QTY
    return decimals_close(a, b, MAX_DP_QTY)


def validate_mapping(bundle: Any, proposal_data: Any, *,
                     trusted_scope: Optional[dict] = None) -> ValidationResult:
    """验证提案；返回逐条 check 的 ValidationResult（不抛业务异常）。

    ``trusted_scope`` 是可信调用方（应用层）给出的允许来源集合
    （``{"source_ids": [...]}``）：candidate_scope 由模型声明，模型
    自行扩大 source_ids 不构成授权；提供时越出 trusted_scope 即阻断。
    """
    if isinstance(bundle, dict):
        bundle = load_bundle(bundle)  # 伪造 digest/ID 在此即被拒绝
    bundle_id = bundle.bundle_id
    proposal_id = ""
    if isinstance(proposal_data, dict):
        proposal_id = str(proposal_data.get("proposal_id") or "")

    # 1) schema 严格解析（任意表达式/审批伪造/未知操作在此拒绝）
    try:
        proposal = parse_proposal(proposal_data)
    except ProposalSchemaError as exc:
        return _fail_only(bundle_id, proposal_id, Check(
            rule_id="SCHEMA_VALID", status="fail", blocking=True,
            expected=f"schema_version=1 的受限声明式提案",
            observed=exc.reasons[:MAX_OBSERVED],
            reason="提案结构非法（可能含未知字段/操作、审批伪造或越界参数）",
            action="由提案方按受限 schema 重新生成，不接受人工修补字段"))
    v = ValidationResult(bundle_id=bundle_id, proposal_id=proposal.proposal_id)
    _norm(v, Check(rule_id="SCHEMA_VALID", status="pass", blocking=True,
                   scope=f"schema_version={proposal.schema_version}"))

    resolver = Resolver(bundle)

    # 2) digest 绑定：提案必须引用当前证据束的真实摘要
    ok = proposal.bundle_id == bundle.bundle_id and \
        proposal.bundle_digest == bundle.digest()
    _norm(v, Check(rule_id="BUNDLE_DIGEST", status="pass" if ok else "fail",
                   blocking=True,
                   expected={"bundle_id": bundle.bundle_id,
                             "digest": bundle.digest()},
                   observed=None if ok else {
                       "bundle_id": proposal.bundle_id,
                       "digest": proposal.bundle_digest},
                   reason="" if ok else "提案与证据束摘要不符（疑似伪造/过期引用）",
                   action="" if ok else "重新基于当前证据束生成提案"))

    # 3) 引用存在 + 来源范围
    missing_refs = [e for e in proposal.evidence_refs
                    if e not in resolver.cells_by_id]
    scope_sources = set(proposal.candidate_scope["source_ids"])
    unknown_sources = [s for s in scope_sources if s not in resolver.sources]
    touched_regions = set(proposal.region_refs)
    for m in proposal.field_mappings:
        touched_regions.add(m["op"].get("region"))
    for link in proposal.identity_links:
        for side in ("left", "right"):
            touched_regions.add(link[side]["region"])
    # 排除声明同样必须限定在票域内（跨票排除会制造静默丢行）
    for ex in proposal.exclusions:
        touched_regions.add(ex["region"])
    touched_regions.discard(None)
    missing_regions = sorted(r for r in touched_regions
                             if r not in resolver.regions)
    out_of_scope = sorted(
        r for r in touched_regions
        if r in resolver.regions
        and resolver.regions[r].source_id not in scope_sources)
    refs_ok = not missing_refs and not missing_regions and not unknown_sources
    _norm(v, Check(rule_id="REFS_EXIST", status="pass" if refs_ok else "fail",
                   blocking=True,
                   observed=None if refs_ok else {
                       "evidence_refs": missing_refs[:MAX_OBSERVED],
                       "regions": missing_regions,
                       "sources": unknown_sources},
                   reason="" if refs_ok else "引用不存在的证据/区域/来源",
                   action="" if refs_ok else "仅引用当前证据束内的稳定 ID"))
    _norm(v, Check(rule_id="SCOPE_SOURCES",
                   status="pass" if not out_of_scope else "fail",
                   blocking=True, scope=",".join(sorted(scope_sources)),
                   observed=None if not out_of_scope else out_of_scope,
                   reason="" if not out_of_scope else
                   "操作触碰候选票域之外的来源（跨票/跨来源禁止）",
                   action="" if not out_of_scope else "限定在 candidate_scope 来源内"))

    # 3b) 全局完整性（fail closed）：任何全局 incomplete（如 max_sheets
    # 截断、跨区域的值截断）都阻断，即便被触碰区域自身未标记 truncated。
    globally_complete = bundle.coverage.get("complete") is True
    _norm(v, Check(rule_id="GLOBAL_COVERAGE",
                   status="pass" if globally_complete else "fail",
                   blocking=True,
                   observed=None if globally_complete else
                   bundle.coverage.get("incomplete_reasons"),
                   reason="" if globally_complete else
                   "证据束存在全局截断/不完整状态，fail closed：完整性"
                   "不能由模型或截断上下文宣称",
                   action="" if globally_complete else
                   "按 incomplete_reasons 补齐材料或拆分后重提"))

    # 3c) 可信票域边界（应用接线前为可选；提供即强制）
    # trusted_scope.boundaries 是可信调用方（源自已复核计划）显式
    # 授权的表头行边界：{region_id: {"header_rows": [int, ...]}}。
    # 授权只对本集合内的来源生效（scope-bound），且结构非法即阻断——
    # 它来自调用方参数而非提案，模型无法在提案里复制一份来冒用。
    allowed_scope_sources: set = set()
    authorized_boundaries: dict[str, set] = {}
    scope_problems: list = []
    if trusted_scope is not None:
        allowed_scope_sources = set(trusted_scope.get("source_ids") or [])
        over = sorted(s for s in scope_sources if s not in allowed_scope_sources)
        if over:
            scope_problems.append(
                "candidate_scope 越出可信调用方允许的票域："
                + ", ".join(over))
        raw_b = trusted_scope.get("boundaries")
        if raw_b is not None:
            if not isinstance(raw_b, dict):
                scope_problems.append(
                    "trusted_scope.boundaries 必须是"
                    " {region_id: {header_rows: [int]}} 结构")
            else:
                for rid, spec in raw_b.items():
                    rows_v = spec.get("header_rows") \
                        if isinstance(spec, dict) else None
                    bad = (not isinstance(rid, str)
                           or not isinstance(rows_v, list)
                           or any(isinstance(r, bool)
                                  or not isinstance(r, int)
                                  or r < 1 or r > 1_000_000
                                  for r in rows_v))
                    if bad:
                        scope_problems.append(
                            f"trusted_scope.boundaries[{rid!r}] 结构非法"
                            "（需要 header_rows: 1..1000000 的整数数组）")
                    else:
                        authorized_boundaries.setdefault(rid, set()).update(
                            rows_v)
    _norm(v, Check(rule_id="TRUSTED_SCOPE",
                   status="pass" if not scope_problems else "fail",
                   blocking=True,
                   observed=None if not scope_problems else scope_problems,
                   reason="" if not scope_problems else
                   "candidate_scope 越出可信调用方允许的票域，或"
                   " trusted_scope.boundaries 结构非法（模型自行扩大来源"
                   "不构成授权）",
                   action="" if not scope_problems else
                   "由可信调用方在 trusted_scope 中显式授权"))

    # 4) 完整性：截断区域不得作为映射依据
    truncated = sorted(r for r in touched_regions
                       if r in resolver.regions
                       and resolver.regions[r].truncated)
    _norm(v, Check(rule_id="COVERAGE_COMPLETE",
                   status="pass" if not truncated else "fail",
                   blocking=True,
                   observed=None if not truncated else truncated,
                   reason="" if not truncated else
                   "证据区域被容量上限截断，完整性不能宣称",
                   action="" if not truncated else
                   "补齐材料或拆分后重提，不得以截断证据交付"))

    # 5) profile：必须恰好一个已实现 profile，参数在受控白名单内
    unknown_profiles = [p["name"] for p in proposal.profile_refs
                        if get_profile(p["name"]) is PROFILE_UNKNOWN]
    profile_problems: list = list(unknown_profiles)
    if len(proposal.profile_refs) != 1:
        profile_problems.append(
            f"profile_refs 数量必须是 1，收到 {len(proposal.profile_refs)}")
    for p in proposal.profile_refs:
        prof = get_profile(p["name"])
        if prof is not PROFILE_UNKNOWN:
            allowed_params = set(prof.get("params_allowed", []))
            extra = sorted(set(p.get("params") or {}) - allowed_params)
            if extra:
                profile_problems.append(
                    f"profile {p['name']!r} 含未声明参数 {extra}")
    _norm(v, Check(rule_id="PROFILE_KNOWN",
                   status="pass" if not profile_problems else "fail",
                   blocking=True,
                   observed=None if not profile_problems else profile_problems,
                   reason="" if not profile_problems else
                   "profile 未实现/数量不唯一/参数不受控（模型不能自带"
                   "计算逻辑，也不能任取第一个 profile）",
                   action="" if not profile_problems else
                   "恰好引用一个已注册 profile，参数在受控白名单内"))

    # 6) 逐字段解析（引用存在性/表头冲突/缓存缺失）。合计截断判据
    # （stop_at=total）与下方覆盖分类共用 _scan_total_rows：身份列/锚点
    # 来自提案映射在完整证据网格上的定位，绝不使用已截断的解析结果
    # 自证（E.4 NEG-2 伪 TOTAL 吞行缺陷的根治边界）。
    identity_field = _identity_field(proposal)
    profile = _primary_profile(proposal)
    stop_contexts = _total_stop_contexts(proposal, resolver, identity_field)
    resolved: dict[str, list] = {}
    resolve_errors: dict[str, list] = {}
    cache_missing: list = []
    for m in proposal.field_mappings:
        name = m["field"]
        op = m["op"]
        if resolver.regions.get(op["region"]) is None:
            resolved[name] = []
            continue  # REFS_EXIST/SCOPE_SOURCES 已逐条记录，这里不再重复
        if op["op"] == OP_CELL:
            value, errors = resolver.resolve_cell(op["region"], op)
            values = [value] if value is not None else []
        else:
            values, errors, _first = resolver.resolve_column(
                op["region"], op,
                stop_context=stop_contexts.get(op["region"]))
        if errors:
            resolve_errors[name] = errors
        resolved[name] = values
        for item in values:
            if item is not None and item.formula is not None and \
                    item.cache_present is False:
                cache_missing.append(item.source_dict())
    _norm(v, Check(rule_id="REFS_RESOLVE",
                   status="pass" if not resolve_errors else "fail",
                   blocking=True,
                   observed=None if not resolve_errors else
                   {k: e[:3] for k, e in resolve_errors.items()},
                   reason="" if not resolve_errors else
                   "字段映射无法在证据上解析（含表头缺失/多候选冲突）",
                   action="" if not resolve_errors else
                   "修正映射引用或交人工核对，禁止猜测取一"))
    _norm(v, Check(rule_id="FORMULA_CACHE",
                   status="pass" if not cache_missing else "fail",
                   blocking=True,
                   observed=None if not cache_missing else
                   cache_missing[:MAX_OBSERVED],
                   reason="" if not cache_missing else
                   "映射读取了缓存缺失的公式单元格，不能当作零或空值处理",
                   action="" if not cache_missing else
                   "请在 Excel 中重算保存后重发附件"))

    # 7) 行覆盖：明细边界必须独立可信，不能用模型自选的 rows 范围
    # 证明完整。可信下界 = 身份区域上声明的表头行（header_row）之后；
    # 未声明任何表头行时唯一可信解释是全区域逐行覆盖（首行到已用
    # 末行）。可信上界 = 区域已用行，遇到 TOTAL 行结束明细块。范围
    # 内有内容但未归属、未排除的行一律阻断（不猜测删行）。
    # identity_field/profile/stop_contexts 已在第 6 步前计算。
    # 语义表头别名表（版本化受控词表）：模型声明的 header 文本必须
    # 命中其映射字段在 profile 注册的别名，未知文本不构成可信明细
    # 边界。identity_links 的辅助身份字段（如 part_code_supp）语义上
    # 等同身份字段，共用其别名。
    _alias_table = {} if profile is PROFILE_UNKNOWN else \
        (profile.get("header_aliases") or {})
    _link_aux: set = set()
    for _lk in proposal.identity_links:
        _lf, _rf = _lk["left"]["field"], _lk["right"]["field"]
        if _lf == identity_field and _rf != identity_field:
            _link_aux.add(_rf)
        elif _rf == identity_field and _lf != identity_field:
            _link_aux.add(_lf)

    def _aliases_for(field: str):
        target = identity_field if field in _link_aux else field
        aliases = _alias_table.get(target)
        if aliases is None:
            return None  # 未知语义：无独立确认不得作为可信边界
        return {_norm_header_alias(a) for a in aliases}

    # 全部注册别名的并集：次表头行判定的语义确认依据（只读）。
    _alias_union: set = set()
    for _field in _alias_table:
        _aliases = _aliases_for(_field)
        if _aliases:
            _alias_union |= _aliases

    unexplained: dict[str, list] = {}
    boundary_problems: list = []
    total_mismatches: list = []
    fee_problems: list = []
    fee_attributed: list = []
    if identity_field and identity_field in resolved and \
            not resolve_errors.get(identity_field):
        identity_values = resolved[identity_field]
        by_region: dict[str, list] = {}
        for item in identity_values:
            by_region.setdefault(item.region_id, []).append(item)
        for region_id, items in by_region.items():
            region = resolver.regions.get(region_id)
            if region is None:
                continue
            declared_headers = sorted({
                m["op"]["column"]["header_row"]
                for m in proposal.field_mappings
                if m["op"].get("op") == OP_COLUMN
                and m["op"].get("region") == region_id
                and m["op"].get("column", {}).get("kind") == "header"
                and isinstance(m["op"]["column"].get("header_row"), int)})
            consumed = {item.row for item in items
                        if item.raw not in (None, "")}
            consumed_ids = {normalize_identifier(i.raw) for i in items
                            if i.raw not in (None, "")}
            excluded = set()
            for ex in proposal.exclusions:
                if ex["region"] == region_id:
                    excluded.update(ex["rows"])
            rows_map = resolver._rows.get(region_id, {})
            # 调用方授权的表头行（源自已复核计划，scope-bound：只对
            # 可信来源集合内的区域生效）。
            authorized = authorized_boundaries.get(region_id, set()) \
                if region.source_id in allowed_scope_sources else set()
            # 声明表头必须经过程序验证（独立可信边界）：结构性检查
            # （数据型行/含消费身份值/晚于明细行）+ 语义确认（声明
            # 文本必须是映射字段的已注册别名，或调用方显式授权的行）。
            # 启发式“看起来像表头”不构成边界：文本丰富的数据行
            # 被声明为表头时会在此被拦下，回退全区域覆盖后未归属
            # 内容行由 ROW_COVERAGE 阻断，杜绝静默丢行。
            verified_headers = set()
            for h in declared_headers:
                ok, why = _verify_header_row(rows_map.get(h, []),
                                             consumed_ids)
                if ok and consumed and h < min(consumed):
                    if h in authorized:
                        verified_headers.add(h)
                        continue
                    specs = [
                        (m["field"], m["op"]["column"].get("text"))
                        for m in proposal.field_mappings
                        if m["op"].get("op") == OP_COLUMN
                        and m["op"].get("region") == region_id
                        and m["op"].get("column", {}).get("kind") == "header"
                        and m["op"]["column"].get("header_row") == h]
                    bad = [f for f, text in specs
                           if _aliases_for(f) is None
                           or _norm_header_alias(text) not in _aliases_for(f)]
                    if bad:
                        why = ("声明表头未通过语义确认：字段 "
                               + ", ".join(sorted(bad))
                               + " 的表头文本不在已注册别名内"
                                 "（未知语义，无独立确认不得作为"
                                 "可信边界）")
                    else:
                        verified_headers.add(h)
                        continue
                elif ok:
                    why = "声明表头行晚于或等于明细行（边界冲突）"
                boundary_problems.append({"region": region_id,
                                          "header_row": h,
                                          "reason": why})
            if verified_headers:
                floor = max(verified_headers) + 1
            else:
                # 无经验证的声明表头：模型裁剪的范围不可信，只能按
                # 全区域覆盖复核（floor 取区域首行，任何未归属的有
                # 内容行都会在下面被检出并阻断）。
                floor = (region.used_range or {}).get("first_row", 1)
            used_last = (region.used_range or {}).get(
                "last_row", max(consumed) if consumed else floor)
            content_rows = set()
            total_rows: dict[int, list] = {}
            # 合计行判定与 Resolver 截断共用 _scan_total_rows（同一判据、
            # 同一结构锚）：身份列从完整可信网格判断，合计角色须有
            # 结构/语义/数值独立依据；不再使用“已截断的 consumed_ids”
            # 循环自证（E.4 NEG-2 伪 TOTAL 吞行缺陷）。
            region_totals = _scan_total_rows(
                rows_map, first_row=floor,
                **(stop_contexts.get(region_id) or {}))
            terminated = False
            for r in sorted(rows_map):
                if r < floor or r > used_last:
                    continue
                row_cells = rows_map[r]
                if not any(c.raw_value not in (None, "") for c in row_cells):
                    continue
                if not terminated and r - 1 in verified_headers and \
                        _classify_subheader_row(row_cells, consumed_ids,
                                                _alias_union):
                    # 紧跟可信表头行的次表头行（结构+语义两层确认）：
                    # 属明细边界结构，不是内容行。
                    continue
                if not terminated and r in region_totals:
                    total_rows[r] = row_cells  # TOTAL 行：不是明细
                    terminated = True
                    continue
                if terminated:
                    # TOTAL 之后的内容属于尾注区；但出现“数据型”行
                    # 说明可能存在第二个业务区域——首版不支持，显式
                    # 拒绝而非静默忽略。
                    non_empty = [c for c in row_cells
                                 if c.raw_value not in (None, "")]
                    numerics = [c for c in non_empty
                                if parse_finite_decimal(c.raw_value)
                                is not None]
                    if len(non_empty) >= 2 and numerics:
                        content_rows.add(r)
                    continue
                content_rows.add(r)
            missing = sorted(content_rows - consumed - excluded)
            # 受控费用行角色（仅声明 fee_row_role 的 profile）：在未归属
            # 行中按结构+语义双重确认判费。归属行计入覆盖（有来源证据、
            # 参与合计/fee-once 审计）；形态可疑的“伪费用”显式阻断；无
            # 受控 label 的行维持未归属（绝不猜费用、绝不通用排除）。
            plan = fee_row_plan(profile, resolved, region_id)
            if plan and missing:
                remaining: list[int] = []
                found: list[dict] = []
                saw_invalid = False
                for r in missing:
                    verdict, info = classify_fee_row(
                        rows_map[r], plan, region_id=region_id, row=r)
                    if verdict == "fee":
                        found.append(info)
                    elif verdict == "invalid":
                        saw_invalid = True
                        fee_problems.append(info)
                    else:
                        remaining.append(r)
                # 出现费用候选（含可疑伪费用）时，用已消费明细行验证
                # 连续结构列假设（qty×price≈amount）：结构不可信即阻断。
                if found or saw_invalid:
                    fee_problems.extend(verify_fee_structure(
                        resolver, region_id, plan, consumed))
                if len(found) > plan["max_rows"]:
                    fee_problems.append({
                        "region": region_id,
                        "rows": [f["row"] for f in found],
                        "reason": f"费用候选 {len(found)} 条超过受控上限 "
                                  f"{plan['max_rows']}（本路径要求恰好一个"
                                  "完整费用角色，多费用歧义先阻断，绝不猜配）"})
                else:
                    fee_attributed.extend(found)
                missing = sorted(remaining)
            if missing:
                unexplained[region_id] = missing
            # TOTAL 行独立核对：映射了 qty 时，TOTAL 行同列数值应
            # 等于明细合计（次表差异不能仅凭总额巧合放行）。
            if total_rows:
                qty_values = [i for i in resolved.get("qty") or []
                              if i.raw not in (None, "")
                              and parse_finite_decimal(i.raw) is not None
                              and i.row in consumed]
                if qty_values:
                    qty_col = _column_index(qty_values[0].locator)
                    total_sum = sum(parse_finite_decimal(i.raw)
                                    for i in qty_values)
                    for r, row_cells in total_rows.items():
                        cell = _cell_at_col(row_cells, qty_col)
                        if cell is None:
                            continue
                        total_value = parse_finite_decimal(cell.raw_value)
                        if total_value is not None and \
                                not _decimals_close_sum(total_sum,
                                                        total_value):
                            total_mismatches.append({
                                "region": region_id, "row": r,
                                "expected": format(total_sum, "f"),
                                "observed": format(total_value, "f")})
    _norm(v, Check(rule_id="HEADER_BOUNDARY",
                   status="pass" if not boundary_problems else "fail",
                   blocking=True,
                   observed=None if not boundary_problems
                   else boundary_problems[:MAX_OBSERVED],
                   reason="" if not boundary_problems else
                   "声明的表头/边界未通过程序验证（伪造表头缩小覆盖"
                   "或边界冲突）",
                   action="" if not boundary_problems else
                   "由程序验证的语义表头/可信调用方授权的确切范围建立"
                   "边界，冲突即阻断"))
    _norm(v, Check(rule_id="ROW_COVERAGE",
                   status="pass" if not unexplained else "fail",
                   blocking=True,
                   expected="明细区有内容的行全部归属或声明排除",
                   observed=None if not unexplained else
                   {k: rows[:MAX_OBSERVED] for k, rows in unexplained.items()},
                   reason="" if not unexplained else
                   "明细区存在未归属的有内容行（静默丢行禁止）；覆盖边界"
                   "独立可信，不接受模型裁剪范围自证完整；TOTAL 之后的"
                   "第二个业务区域首版显式拒绝",
                   action="" if not unexplained else
                   "扩展映射覆盖该行，或由审核人按可信边界声明排除（P2 review）"))
    _norm(v, Check(rule_id="FEE_ROW_ROLE",
                   status="pass" if not fee_problems else "fail",
                   blocking=True,
                   observed=None if not fee_problems else
                   fee_problems[:MAX_OBSERVED],
                   reason="" if not fee_problems else
                   "受控费用行角色校验失败：费用行必须由代码白名单语义与"
                   "结构确定（身份列空 + 唯一受控 label + 金额列有限正值"
                   " + 无其它内容），模型/客户端不得携带 approved/ignore"
                   "批准；多费用候选/混入未知内容/金额缺失一律阻断",
                   action="" if not fee_problems else
                   "核对费用行版式与词表；真实版式变化须经 profile 版本"
                   "升级与重新 staging，不得在旧 pin 下静默迁移"))
    v.fee_rows = fee_attributed
    _norm(v, Check(rule_id="TOTAL_CONSISTENCY",
                   status="pass" if not total_mismatches else "fail",
                   blocking=True,
                   observed=None if not total_mismatches
                   else total_mismatches[:MAX_OBSERVED],
                   reason="" if not total_mismatches else
                   "TOTAL 行数量与明细合计不一致（合计行须独立核对）",
                   action="" if not total_mismatches else
                   "核对合计行来源与明细范围"))

    # 8) 排除声明：必须经独立 review，提案自身不能放行
    has_exclusions = bool(proposal.exclusions)
    _norm(v, Check(rule_id="EXCLUSIONS_REVIEW",
                   status="fail" if has_exclusions else "pass",
                   blocking=True,
                   observed=None if not has_exclusions else
                   [{"region": ex["region"], "rows": ex["rows"][:MAX_OBSERVED],
                     "reason": ex["reason"]}
                    for ex in proposal.exclusions],
                   reason="提案声明了排除行；排除必须经独立 review 对象批准，"
                          "本轮无 review 一律阻断" if has_exclusions else "",
                   action="由审核人以 review 对象按范围/理由批准排除（P2）"
                          if has_exclusions else ""))

    # 9) 重复身份：默认阻断；显式 row_keyed 策略下行身份区分、非阻断提示
    duplicates: list = []
    if identity_field and identity_field in resolved:
        seen: dict[str, list] = {}
        for item in resolved[identity_field]:
            if item.raw in (None, ""):
                continue
            key = normalize_identifier(item.raw)
            seen.setdefault(key, []).append(item.row)
        duplicates = sorted(k for k, rows in seen.items() if len(rows) > 1)
    if duplicates and proposal.identity_strategy == "row_keyed":
        _norm(v, Check(rule_id="DUPLICATE_IDENTITY", status="pass",
                       blocking=False,
                       observed=duplicates[:MAX_OBSERVED],
                       reason="重复身份已按稳定行身份区分（row_keyed 策略），"
                              "记录以行号区分，不得 dict 覆盖丢行"))
    else:
        _norm(v, Check(rule_id="DUPLICATE_IDENTITY",
                       status="pass" if not duplicates else "fail",
                       blocking=True,
                       observed=None if not duplicates else
                       duplicates[:MAX_OBSERVED],
                       reason="" if not duplicates else
                       "重复身份值未声明行身份策略，直接按键合并会丢行",
                       action="" if not duplicates else
                       "确认重复为真实多行后声明 identity_strategy=row_keyed，"
                       "或修正来源"))

    # 10) 身份关联：真实 join（按规范化身份的保序多重集配对）。
    # set 相等不足以执行 join：两端相同 ID 顺序相反、重复数量不同
    # 都必须检出；每侧值须限定在声明的区域内，配对按行序稳定进行。
    link_failures = []
    mapping_regions = {m["field"]: m["op"].get("region")
                       for m in proposal.field_mappings}

    def _side_values(side):
        return [i for i in (resolved.get(side["field"]) or [])
                if i.region_id == side["region"]
                and i.raw not in (None, "")]

    for link in proposal.identity_links:
        left, right = link["left"], link["right"]
        region_mismatch = any(
            mapping_regions.get(side["field"]) not in (None, side["region"])
            for side in (left, right))
        if region_mismatch:
            link_failures.append({"left": left, "right": right,
                                  "problem": "region_mismatch"})
            continue
        lvals = _side_values(left)
        rvals = _side_values(right)
        lmap: dict[str, list] = {}
        for i in lvals:
            lmap.setdefault(normalize_identifier(i.raw), []).append(i)
        rmap: dict[str, list] = {}
        for i in rvals:
            rmap.setdefault(normalize_identifier(i.raw), []).append(i)
        if not lmap or not rmap:
            link_failures.append({"left": left, "right": right,
                                  "problem": "empty_side"})
            continue
        # 重复身份不构成确定的一对一语义：相同多重性但顺序相反/
        # 属性不同的重复 ID 不能靠桶内行序推断关联，必须拒绝或提供
        # 经验证的唯一复合键。
        dup_left = sorted(k for k, rows in lmap.items() if len(rows) > 1)
        dup_right = sorted(k for k, rows in rmap.items() if len(rows) > 1)
        if dup_left or dup_right:
            link_failures.append({
                "left": left, "right": right,
                "problem": "ambiguous_duplicate_join",
                "duplicates_left": dup_left[:MAX_OBSERVED],
                "duplicates_right": dup_right[:MAX_OBSERVED]})
            continue
        only_left = sorted(set(lmap) - set(rmap))
        only_right = sorted(set(rmap) - set(lmap))
        count_mismatch = sorted(
            k for k in set(lmap) & set(rmap)
            if len(lmap[k]) != len(rmap[k]))
        if only_left or only_right or count_mismatch:
            link_failures.append({
                "left": left, "right": right,
                "only_left": only_left[:MAX_OBSERVED],
                "only_right": only_right[:MAX_OBSERVED],
                "count_mismatch": count_mismatch[:MAX_OBSERVED]})
    _norm(v, Check(rule_id="IDENTITY_LINK",
                   status="pass" if not link_failures else "fail",
                   blocking=True,
                   observed=None if not link_failures else link_failures,
                   reason="" if not link_failures else
                   "按身份关联无法形成确定的一对一 join（跨来源串值/漏行/"
                   "重复数量不一致）",
                   action="" if not link_failures else
                   "核对两端身份来源；join 必须按身份保序配对，"
                   "不得取交集/并集放行"))

    # 11) 类型与必填：逐行复核（每个身份行的必填字段必须存在且
    # 数值 finite 合理），不只看整列是否至少有一个值。NaN/Infinity/
    # 极端指数/bool/无意义字符串统一结构化拒绝。
    profile = _primary_profile(proposal)
    type_failures = []
    if profile is not PROFILE_UNKNOWN:
        id_keys = {i.key for i in resolved.get(identity_field, [])
                   if i.raw not in (None, "")} if identity_field else set()
        for name in profile["required"]:
            if name not in resolved:
                type_failures.append({"field": name, "problem": "missing"})
                continue
            by_key = {i.key: i for i in resolved[name] if i}
            for region_id, row in sorted(id_keys):
                cell = by_key.get((region_id, row))
                if cell is None or cell.raw in (None, ""):
                    type_failures.append({"field": name, "row": row,
                                          "region": region_id,
                                          "problem": "missing"})
        for name in profile["numeric"]:
            if name not in resolved:
                continue
            for item in resolved[name]:
                if item.key not in id_keys or item.raw in (None, ""):
                    continue
                if parse_finite_decimal(item.raw) is None:
                    type_failures.append({
                        "field": name, "row": item.row,
                        "region": item.region_id,
                        "problem": "not_numeric_or_not_finite",
                        "observed": str(item.raw)[:80]})
    _norm(v, Check(rule_id="FIELD_TYPES",
                   status="pass" if not type_failures else "fail",
                   blocking=True,
                   scope=profile["name"] if profile else "",
                   observed=None if not type_failures else
                   type_failures[:MAX_OBSERVED],
                   reason="" if not type_failures else
                   "必填字段缺失或数值字段不可解析",
                   action="" if not type_failures else
                   "补齐来源数据或修正映射后重提"))
    return v


def _identity_field(proposal: MappingProposal) -> Optional[str]:
    profile = _primary_profile(proposal)
    if profile is not PROFILE_UNKNOWN:
        return profile["identity_field"]
    detail = [m["field"] for m in proposal.field_mappings
              if m.get("role") == "detail"]
    return detail[0] if detail else None


def _primary_profile(proposal: MappingProposal):
    if not proposal.profile_refs:
        return PROFILE_UNKNOWN
    return get_profile(proposal.profile_refs[0]["name"])
