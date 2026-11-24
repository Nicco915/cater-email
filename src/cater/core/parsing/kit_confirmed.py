"""已确认配件 Health Care Kit 来源解析（第三阶段 C）。

入口：``parse_confirmed_kit_sources(sources, candidate, mail_rows, aliases=None)``

与旧配件 ``CI-For Dealer`` 解析器的边界
--------------------------------------
- 本模块只在**已确认批次任务快照**的显式来源上工作：``sources`` 必须来自
  调用方对可信快照的逐文件哈希校验，``candidate.source_refs[].regions``
  给出该票已确认的发票页/箱单页/BL 页。这里不会自行挑选文件名、不会按
  sheet 顺序或 ``(2)`` 后缀定稿，也不会回退到整封父邮件。
- 正式明细逐行重新读取工作簿单元格：``candidate.facts`` 只用于事后核对，
  绝不拿 preview 的合计值填充任何行、单价、数量或净重。
- 两页发票（``Invoice`` / ``Invoice (2)``）内容必须逐行一致才可采用；
  不一致时报告 ``INVOICE_SHEET_CONFLICT`` 并不产出记录，绝不替用户选择
  某个差价口径。辅助金额列（如 P 列）与 T'Price 合计不一致时同样阻断，
  且不采用该列。
- BL 页残留旧发票号只用于冲突核对，绝不作为当前发票号来源。

业务结构
--------
发票页（Health Care Kit Invoice）::

    A=Health Care Kit No  B=CHN HS Code  C=COO  D=DESCRIPTION OF GOODS
    F=Qty/SET  G=SET QTY  H=TOTAL Qty  I=U'Price  J=T'Price
    K=单件净重  L=总净重  Q/R/S=HS/中文品名/申报要素（(2) 页为 M/N/O）

- ``D`` 列的值是**料号**；``A`` 列是 kit 号，绝不能被当成所有行的料号。
- ``F``=每套数量，``G``=套数，``H``=总数量（=F×G）。
- ``I``=单价，``J``=行总价；``K``=单件净重，``L``=总净重。
- 无料号的费用行（如 ``APPLY TO CUTOMS CHARGE``）从明细排除，但其金额
  计入发票合计核对。

箱单页（Packing list）首段::

    G=QTY(套数)  H=Packages(件数)  K=Weight(毛重)
    TARE WEIGHT 行仅作“皮重已含在毛重合计内”的核对事实，不再加一次。

箱单页后段是每套零件明细，指向另一个 ``TOTAL``（总数量/净重），只用于
与发票总净重、总数量交叉核对；绝不能把后段 TOTAL 当作整票毛重。

本模块不修改任何既有解析器行为；接口返回既有 ``PartsParseResult``，
额外语义字段放在 ``PartRecord.fields`` 与 ``result.layout`` 中，供后续
集成层按需映射。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Optional

from ..models import FieldValue, Issue, PartRecord, Source
from ..numbertext import (MAX_DP_PRICE, MAX_DP_QTY, MAX_DP_WEIGHT,
                          decimal_to_text, decimals_close, to_decimal)
from .final_formula import locate_final_chain
from .headers import (SCAN_ROW_LIMIT, SUBHEADER_FIELDS, _match_row,
                      column_letter, merged_aliases, normalize_header,
                      resolve_columns, select_total_row)
from .parts import PartsParseResult
from .workbook import (SUPPORTED_SUFFIXES, UnsupportedSourceError,
                       WorkbookDependencyError, cell_value, load_workbook_pair)

# 发票号（与 parts.py 同一业务写法；不导入私有函数，保持模块独立）
INVOICE_NO_RE = re.compile(r"INVOICE\s+NO\.?\s*:?\s*([\w\-/]+)", re.IGNORECASE)
HS_CODE_VALUE_RE = re.compile(r"^\d{8,13}$")

# 预算/扫描上限（与预览一致；xls 虚高维度同样有界）
MAX_HEADER_SCAN_ROWS = 60
MAX_NOTE_SCAN_ROWS = 80

# 数值安全边界：非有限数（NaN/sNaN/Infinity）与极端指数一律结构化拒绝，
# 绝不进入算术/量化/相对容差。18 位十进制量级与 B（machine_confirmed）
# 的受控边界一致，足以覆盖真实金额/数量/重量。
_VALUE_MAX_ADJUSTED = 18

# 只做“安全性校验”、绝不参与配件明细取数的正文数值字段。
_MAIL_NUMERIC_RE = re.compile(
    r"^[+-]?(?:(?:\d[\d,.]*)(?:[eE][+-]?\d+)?"
    r"|(?:s?nan|inf(?:inity)?))$", re.IGNORECASE)

_MAIL_NUMERIC_FIELDS = frozenset({
    "amount", "net_value", "total_sales_price", "dealer_net_net",
    "inland_freight", "ocean_freight", "insurance", "others",
    "qty", "sets", "packages", "unit_price", "total_price",
    "unit_weight", "net_weight", "gross_weight", "tare_weight",
})

# 发票/箱单区域角色（candidate.source_refs[].regions[].role）
ROLE_INVOICE = "kit_invoice"
ROLE_PACKING = "kit_packing"
ROLE_APPLICATION = "kit_application"
ROLE_BL = "bl"

_KIT_ALIASES = {
    # Health Care Kit 发票页
    "kit_no": ("healthcarekitno", "kitno", "kit"),
    "hs_code_titled": ("chnhscode", "hscode", "商品编码"),
    "coo": ("coo", "countryoforigin", "原产国"),
    "part_code": ("descriptionofgoods", "partcode", "partnumber", "料号"),
    "qty_per_set": ("qtyset", "qtyperset", "每套数量"),
    "sets": ("setqty", "sets", "套数"),
    "qty": ("totalqty", "qty", "quantity", "总数量", "申报数量"),
    "unit_price": ("uprice", "unitprice", "单价"),
    "total_price": ("tprice", "totalprice", "总价"),
    "unit_weight": ("单件净重", "unitweight", "uweightkg", "uweight", "单件重"),
    "net_weight": ("总净重", "netweight", "netweightkgs", "tweightkg", "tweight"),
    "hs_code": ("hs", "hscode", "商品编码"),
    "product_name": ("中文品名", "productname", "中文名称"),
    "spec": ("申报要素", "spec", "declaration"),
    "description": ("description", "descriptionofgoods", "goodsdescription"),
    # 箱单首段（H/G/K）与后段零件明细
    "packing_sets": ("qty", "sets", "套数"),
    "packing_packages": ("packages", "package", "件数"),
    "packing_gross_weight": ("weight", "grossweight", "grossweightkgs", "毛重"),
    "packing_kit_no": ("kitno", "kit", "healthcarekitno"),
    "packing_total_qty": ("totalqty", "qty", "总数量"),
    "packing_net_weight": ("netweight", "netweightkgs", "总净重"),
    "order_code": ("ordercode", "订单号"),
    "mso": ("mso", "custpurchordermso", "mso号"),
    "machine_model": ("machinemodel", "model", "机型"),
    "machine_serial_no": ("machineserialno", "serialno", "serial", "序列号"),
    "event_description": ("eventpartdescription", "eventdescription"),
}

# kit_allocated_final_v1 已批准策略版本（P2.4）。M/N/O/P 辅助列无标题，
# 不按别名/固定字母定位：由 final_formula.locate_final_chain 按受限公式
# 链语义定位（M=L_r/L_total×fee、N=J+M、O=ROUND(N/qty,2)、P=qty×O），
# 常数/未知函数/无缓存/坏引用/跨表一律不构成证据。证据不足保留
# AUXILIARY_AMOUNT_CONFLICT/ALLOCATED_FINAL_INSUFFICIENT 阻断并报告，
# 绝不按总额巧合放行。
ALLOCATED_FINAL_POLICY = "kit_allocated_final_v1"
ALLOCATED_FINAL_POLICY_VERSION = 1

# 只读证据块发射的报告级精确阻断集合：仅当全局 blocking 集合非空且只含
# 既有票面金额两码时才透出证据块；箱单/BL/身份等任何其它阻断并存时不发射，
# 避免两页一致票面差额被误读为「唯一待办」（状态/阻断/产物语义一律不变）。
_BASELINE_EVIDENCE_BLOCKING_CODES = frozenset({
    "INVOICE_AMOUNT_TOTAL_MISMATCH",
    "ALLOCATED_FINAL_INSUFFICIENT",
})

# 发票明细语义字段（主表头行 + 次表头行）
_INVOICE_FIELDS = ["kit_no", "hs_code_titled", "coo", "part_code",
                   "qty_per_set", "sets", "qty", "unit_price",
                   "total_price", "unit_weight", "net_weight"]
# CHN HS Code 列是辅助核对列（补充列 HS 才是输出依据），表头缺失不单独特判；
# 其余为正式明细必需字段。
_INVOICE_REQUIRE = ["kit_no", "coo", "part_code", "qty_per_set", "sets",
                    "qty", "unit_price", "total_price", "unit_weight",
                    "net_weight"]
_INVOICE_NUMBER_FIELDS = ["qty_per_set", "sets", "qty", "unit_price",
                          "total_price", "unit_weight", "net_weight"]
_SUPP_FIELDS = ["hs_code", "product_name", "spec"]

# 发票页行级/合计核对规则 ID（与 layout.checks 一起保存，便于审计）
RULE_KIT_QTY_ROW = "KIT_QTY_PER_SET_X_SETS"
RULE_KIT_AMOUNT_ROW = "KIT_PRICE_ROW"
RULE_KIT_WEIGHT_ROW = "KIT_WEIGHT_ROW"
RULE_KIT_INVOICE_AMOUNT_TOTAL = "KIT_INVOICE_TOTAL_AMOUNT"
RULE_KIT_INVOICE_NET_TOTAL = "KIT_INVOICE_TOTAL_NET"
RULE_KIT_INVOICE_SHEETS_AGREE = "KIT_INVOICE_SHEETS_AGREE"
RULE_KIT_INVOICE_AUX = "KIT_INVOICE_AUX_AMOUNT"
RULE_KIT_PACKING_TOTALS = "KIT_PACKING_TOTALS"
RULE_KIT_PACKING_TARE = "KIT_PACKING_TARE_INCLUDED"
RULE_KIT_PACKING_PARTS_TOTAL = "KIT_PACKING_PARTS_TOTAL"
RULE_KIT_NET_CROSSCHECK = "KIT_NET_CROSSCHECK"
RULE_KIT_QTY_CROSSCHECK = "KIT_QTY_CROSSCHECK"
RULE_KIT_IDENTITY = "KIT_IDENTITY"
RULE_KIT_BL_INVOICE = "KIT_BL_INVOICE"
RULE_KIT_FACT = "KIT_CONFIRMED_FACT"
RULE_KIT_ALLOCATED_FINAL = "KIT_ALLOCATED_FINAL"
RULE_KIT_ALLOCATED_FEE_ONCE = "KIT_ALLOCATED_FEE_ONCE"
RULE_KIT_ALLOCATED_FINAL_TOTAL = "KIT_ALLOCATED_FINAL_TOTAL"

# 双发票页来源角色绑定（A2：kit_dual_invoice_allocated_final_v1）：
# 价格页采用 kit_allocated_final_v1 最终申报价口径（O/P 列），申报要素页
# 只提供 spec（申报要素），费用只计一次。绑定由 app SourceReviewService
# 登记进不可变 plan 版本并随确认快照进入执行期；app（confirmed_input）与
# core（api._validate_confirmed_input）两端用下方共享纯函数做完全一致的
# fail-closed 结构/绑定校验（各自按对应异常类型失败），本模块解析期再
# 独立复核一次（含实际资产哈希与跨页逐行最终价护栏）。
INVOICE_SOURCE_ROLES_MODE = "kit_dual_invoice_allocated_final_v1"
INVOICE_SOURCE_ROLES_POLICY = ALLOCATED_FINAL_POLICY
INVOICE_SOURCE_ROLES_DECLARATION_FIELDS = ["spec"]
# Grok v2 残余 #1 闭合：服务层/三端共享校验只接受用户逐票确认模式，
# historical_simulation 在角色绑定层一律非法（历史模拟只允许于 BL 残留
# 审查与目的国确认，绝不能用来登记「哪张是价格页」）。
INVOICE_SOURCE_ROLES_DECISION_MODES = frozenset({"user_confirmed"})
_SOURCE_ROLES_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
RULE_KIT_INVOICE_SOURCE_ROLES = "KIT_INVOICE_SOURCE_ROLES"

# A2 第六批：精确差价行逐票用户确认（默认关闭窄豁免）。
# 仅当该票用户已对具体物理行（价格页 O/P 与申报页 I/J 精确坐标）逐项
# 确认后，登记 confirmed_price_conflict_rows 才允许豁免该行的跨页最终价
# 差异；身份字段/费用/合计/公式链任一仍不一致都绝不豁免（fail-closed）。
INVOICE_PRICE_CONFLICT_ROWS_MODE = "prefer_price_sheet_allocated_final_v1"
RULE_KIT_INVOICE_PRICE_CONFLICT_CONFIRMED = \
    "KIT_INVOICE_PRICE_CONFLICT_CONFIRMED"
_PRICE_CONFLICT_CELL_RE = re.compile(r"^[A-Z]{1,3}[0-9]{1,5}$")


def validate_invoice_source_roles(candidate) -> Optional[dict]:
    """共享纯校验：candidate.invoice_source_roles 结构/绑定核验。

    返回通过全部校验的 binding dict；candidate 未携带绑定（键缺失或为
    None）返回 None；结构/绑定任一不符抛 :class:`ValueError`（调用方
    app 侧包装为 ValidationError、core 侧包装为 ConfirmedInputError）。
    校验口径（三处同一函数，绝不各写一份）：

    - 绑定必须是 dict；``schema_version == 1``（非 bool）；
    - ``candidate["kind"] == "parts"``；
    - ``mode == "kit_dual_invoice_allocated_final_v1"``；
    - ``binding_id``/``actor``/``reason`` 均为非空字符串；
    - ``decision_mode in {"user_confirmed", "historical_simulation"}``；
    - ``candidate_key == candidate["candidate_id"]``；
    - ``source_sha256`` 为合法 64 位小写 hex，且命中本票
      ``candidate["source_refs"]`` 中某条目（``filename`` 在该条目的
      ``filenames`` 内）；
    - ``price_sheet`` 与 ``declaration_sheet`` 均为字符串、``.strip()``
      非空（不 strip 自身，尾随空格逐字符匹配）、互不相等，且同时存在
      于上述同 ``source_sha256`` 条目的 ``regions`` 中，且
      ``region.get("role") == "kit_invoice"``；
    - ``price_policy == "kit_allocated_final_v1"``；
    - ``declaration_fields == ["spec"]``；
    - 当 ``binding["confirmed_price_conflict_rows"]`` 不为 None（A2 第六批
      精确差价行确认）时继续严格校验确认对象（schema/mode/身份绑定/行
      坐标）；缺省或 None 时行为与此前完全一致（默认关闭）。
    """
    if not isinstance(candidate, dict):
        raise ValueError("候选不是对象，无法核验来源角色绑定")
    binding = candidate.get("invoice_source_roles")
    if binding is None:
        return None
    if not isinstance(binding, dict):
        raise ValueError("invoice_source_roles 必须是对象")
    if isinstance(binding.get("schema_version"), bool) \
            or binding.get("schema_version") != 1:
        raise ValueError("invoice_source_roles.schema_version 必须是 1")
    if candidate.get("kind") != "parts":
        raise ValueError(
            f"候选 kind={candidate.get('kind')!r} 不是 parts，不得携带双发票页"
            "来源角色绑定")
    if binding.get("mode") != INVOICE_SOURCE_ROLES_MODE:
        raise ValueError(
            f"invoice_source_roles.mode 必须是 {INVOICE_SOURCE_ROLES_MODE!r}")
    for name in ("binding_id", "actor", "reason"):
        if not isinstance(binding.get(name), str) or not binding[name].strip():
            raise ValueError(f"invoice_source_roles.{name} 必须是非空字符串")
    if binding.get("decision_mode") not in INVOICE_SOURCE_ROLES_DECISION_MODES:
        raise ValueError("invoice_source_roles.decision_mode 非法（仅支持 "
                         "user_confirmed/historical_simulation）")
    if binding.get("candidate_key") != candidate.get("candidate_id"):
        raise ValueError("invoice_source_roles.candidate_key 必须等于本票 "
                         "candidate_id（拒绝跨票绑定）")
    sha = binding.get("source_sha256")
    if not isinstance(sha, str) or not _SOURCE_ROLES_SHA_RE.match(sha):
        raise ValueError("invoice_source_roles.source_sha256 必须是 64 位"
                         "小写十六进制哈希")
    filename = binding.get("filename")
    if not isinstance(filename, str) or not filename.strip():
        raise ValueError("invoice_source_roles.filename 必须是非空字符串")
    matched_ref = None
    for ref in candidate.get("source_refs") or []:
        if not isinstance(ref, dict):
            continue
        if str(ref.get("sha256") or "").strip().lower() != sha:
            continue
        filenames = ref.get("filenames")
        if not isinstance(filenames, list) or not filenames:
            single = ref.get("filename")
            filenames = [single] if isinstance(single, str) else []
        if filename not in [str(name) for name in filenames]:
            raise ValueError(
                f"invoice_source_roles.filename {filename!r} 不在该来源条目的"
                " filenames 内")
        matched_ref = ref
        break
    if matched_ref is None:
        raise ValueError("invoice_source_roles.source_sha256 未命中本票 "
                         "source_refs（拒绝跨票/换资产绑定）")
    price_sheet = binding.get("price_sheet")
    declaration_sheet = binding.get("declaration_sheet")
    for name, value in (("price_sheet", price_sheet),
                        ("declaration_sheet", declaration_sheet)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"invoice_source_roles.{name} 必须是非空字符串"
                             "（保留尾随空格原样）")
    if price_sheet == declaration_sheet:
        raise ValueError("invoice_source_roles.price_sheet 与 declaration_sheet"
                         " 不得相同")
    kit_invoice_sheets = {
        str(region.get("sheet")) for region in matched_ref.get("regions") or []
        if isinstance(region, dict)
        and str(region.get("role") or "").strip() == "kit_invoice"}
    if price_sheet not in kit_invoice_sheets:
        raise ValueError("invoice_source_roles.price_sheet 不在该来源的 "
                         "kit_invoice 区域内")
    if declaration_sheet not in kit_invoice_sheets:
        raise ValueError("invoice_source_roles.declaration_sheet 不在该来源的"
                         " kit_invoice 区域内")
    if binding.get("price_policy") != INVOICE_SOURCE_ROLES_POLICY:
        raise ValueError("invoice_source_roles.price_policy 必须是 "
                         f"{INVOICE_SOURCE_ROLES_POLICY!r}")
    if binding.get("declaration_fields") != \
            INVOICE_SOURCE_ROLES_DECLARATION_FIELDS:
        raise ValueError("invoice_source_roles.declaration_fields 必须是"
                         " [\"spec\"]")
    # A2 第六批：精确差价行确认（默认关闭；非 None 才校验，行为严格
    # fail-closed）。外层 decision_mode 已被上方白名单强制为
    # "user_confirmed"（frozenset 收紧后 historical_simulation 不可能通过）。
    conf = binding.get("confirmed_price_conflict_rows")
    if conf is not None:
        _validate_confirmed_price_conflict_rows(binding, conf)
    return binding


def _validate_confirmed_price_conflict_rows(binding: dict, conf) -> None:
    """confirmed_price_conflict_rows 结构/绑定共享纯校验（fail-closed）。

    校验项：确认对象结构（schema_version/mode/decision_mode）、身份字符串、
    plan 版本、与外层角色绑定的逐字段一致（candidate_key/sha/filename/
    两 sheet），以及 rows 非空、row 唯一正整数、price/declaration 各 2 个
    互异大写坐标且行号后缀精确等于 str(row)。任一不符抛 ValueError。
    """
    if not isinstance(conf, dict):
        raise ValueError("confirmed_price_conflict_rows 必须是对象")
    if isinstance(conf.get("schema_version"), bool) \
            or conf.get("schema_version") != 1:
        raise ValueError("confirmed_price_conflict_rows.schema_version "
                         "必须是 1")
    if conf.get("mode") != INVOICE_PRICE_CONFLICT_ROWS_MODE:
        raise ValueError("confirmed_price_conflict_rows.mode 必须是 "
                         f"{INVOICE_PRICE_CONFLICT_ROWS_MODE!r}")
    if conf.get("decision_mode") != "user_confirmed":
        raise ValueError("confirmed_price_conflict_rows.decision_mode 必须"
                         "是 user_confirmed")
    for name in ("confirmation_id", "actor", "reason", "batch_id",
                 "base_plan_id", "plan_id"):
        if not isinstance(conf.get(name), str) or not conf[name].strip():
            raise ValueError(f"confirmed_price_conflict_rows.{name} 必须是"
                             "非空字符串")
    for name in ("base_plan_version", "plan_version"):
        value = conf.get(name)
        if isinstance(value, bool) or not isinstance(value, int) \
                or value <= 0:
            raise ValueError(f"confirmed_price_conflict_rows.{name} 必须是"
                             "正整数")
    for name in ("candidate_key", "source_sha256", "filename",
                 "price_sheet", "declaration_sheet"):
        if conf.get(name) != binding.get(name):
            raise ValueError(f"confirmed_price_conflict_rows.{name} 必须与"
                             "外层来源角色绑定一致")
    rows = conf.get("rows")
    if not isinstance(rows, list) or not rows \
            or any(not isinstance(item, dict) for item in rows):
        raise ValueError("confirmed_price_conflict_rows.rows 必须是非空"
                         "对象列表")
    seen_rows: set = set()
    for item in rows:
        row = item.get("row")
        if isinstance(row, bool) or not isinstance(row, int) or row <= 0:
            raise ValueError("confirmed_price_conflict_rows.rows[].row 必须"
                             "是正整数（非布尔）")
        if row in seen_rows:
            raise ValueError(f"confirmed_price_conflict_rows 行号 {row} 重复")
        seen_rows.add(row)
        for name in ("price_cells", "declaration_cells"):
            cells = item.get(name)
            if not isinstance(cells, (list, tuple)) or len(cells) != 2:
                raise ValueError(f"confirmed_price_conflict_rows.rows[].{name}"
                                 " 必须恰好 2 个坐标")
            normalized = [str(cell).strip().upper() for cell in cells]
            if any(not _PRICE_CONFLICT_CELL_RE.match(cell)
                   for cell in normalized):
                raise ValueError(f"confirmed_price_conflict_rows.rows[].{name}"
                                 " 含非法坐标")
            if len(set(normalized)) != 2:
                raise ValueError(f"confirmed_price_conflict_rows.rows[].{name}"
                                 " 两个坐标必须互异")
            for cell in normalized:
                suffix = re.match(r"^[A-Z]{1,3}([0-9]{1,5})$", cell).group(1)
                if suffix != str(row):
                    raise ValueError(f"坐标 {cell} 的行号后缀与 row={row} "
                                     "不一致")


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _kit_aliases(overrides: Optional[dict]) -> dict:
    """默认别名 + Health Care Kit 专用别名 + 调用方追加别名（只追加不覆盖）。"""
    aliases = merged_aliases(overrides)
    for name, keys in _KIT_ALIASES.items():
        existing = list(aliases.get(name, ()))
        for key in keys:
            normalized = normalize_header(key)
            if normalized and normalized not in existing:
                existing.append(normalized)
        aliases[name] = tuple(existing)
    return aliases


def _clean_text(value) -> str:
    """表格文本：去 nbsp/首尾空白；整数值浮点不带 ``.0``。"""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).replace("\xa0", " ").strip()


def _identity_values(value) -> list:
    """候选身份取值归一：允许字符串或字符串列表（预览正常为列表）。"""
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple, set)):
        return [str(item) for item in value
                if item is not None and str(item).strip()]
    return []


def _numeric_text(value: Optional[Decimal], max_dp: int) -> Optional[str]:
    return None if value is None else decimal_to_text(value, max_dp)


def _amount_text(value: Optional[Decimal]) -> Optional[str]:
    return _numeric_text(value, MAX_DP_PRICE)


def _weight_text(value: Optional[Decimal]) -> Optional[str]:
    return _numeric_text(value, MAX_DP_WEIGHT)


def _qty_text(value: Optional[Decimal]) -> Optional[str]:
    return _numeric_text(value, MAX_DP_QTY)


def _is_safe_decimal(value) -> bool:
    """有限、量级受控的 Decimal 才允许进入算术/量化/容差。"""
    if not isinstance(value, Decimal):
        return False
    try:
        if not value.is_finite():
            return False
        return value == 0 or abs(value.adjusted()) <= _VALUE_MAX_ADJUSTED
    except (ArithmeticError, ValueError, TypeError):
        return False


def _common_decimal(values, *, max_dp: int = MAX_DP_WEIGHT,
                   amount: bool = False) -> Optional[Decimal]:
    """多页取值全一致时返回共同值；任何一页缺失/不一致都返回 None。"""
    items = [value for value in values if _is_safe_decimal(value)]
    if not items:
        return None
    first = items[0]
    for value in items[1:]:
        if amount:
            if not _price_equal(first, value):
                return None
        elif not decimals_close(first, value, max_dp=max_dp):
            return None
    return first


def _source(filename: str, sheet: Optional[str] = None,
            cell: Optional[str] = None,
            row: Optional[int] = None) -> Source:
    return Source(type="workbook", filename=filename, sheet=sheet,
                  cell=cell, row=row)


def _is_formula(ws_formula, row: int, col: int) -> bool:
    try:
        value = ws_formula.cell(row, col).value
    except Exception:  # pragma: no cover - 只读接口异常不应中断整票
        return False
    return isinstance(value, str) and value.startswith("=")


def _checked_decimal(raw, *, issues: list, field_name: str,
                     record_key=None, filename: Optional[str] = None,
                     sheet: Optional[str] = None, row: Optional[int] = None,
                     col: Optional[int] = None, blank_issue: bool = False,
                     source: Optional[Source] = None) -> Optional[Decimal]:
    """把单元格值转成**有限、量级受控**的 Decimal；非法值登记 Issue 并返回 None。

    - NaN/sNaN/±Infinity：NON_FINITE_NUMBER；
    - 有限但 ``abs(adjusted) > 18`` 的极端指数：NUMBER_OUT_OF_RANGE；
    - 空值在 ``blank_issue=False`` 时视为可空；非空但不可解析：INVALID_NUMBER。
    任何非 None 返回值都可安全进入算术/quantize/decimals_close。
    """
    cell = f"{column_letter(col)}{row}" if col and row else None

    def _report(code: str, reason: str) -> None:
        if source is not None:
            sources = [source]
            if source.detail:
                location = source.detail
            elif source.sheet and source.cell:
                location = f"{source.sheet}!{source.cell}"
            else:
                location = source.cell or source.type
        elif filename is not None:
            sources = [_source(filename, sheet, cell, row)]
            location = f"{sheet}!{cell}" if cell else f"{sheet or filename}"
        else:
            sources = [Source(type="reference",
                              detail=f"candidate.facts.{field_name}")]
            location = f"candidate.facts.{field_name}"
        issues.append(Issue(
            code=code,
            record_key=record_key,
            field=field_name,
            message=f"{location} 的 {field_name} {reason}（{raw!r}），"
                    "未进入算术/量化/容差比较",
            sources=sources,
            required_action="请提供有限的合理量级数值后重发",
        ))

    text = _clean_text(raw)
    value = to_decimal(raw)
    if value is None:
        if not text and not blank_issue:
            return None
        _report("INVALID_NUMBER", "缺失或无法解析为数字")
        return None
    if not value.is_finite():
        _report("NON_FINITE_NUMBER", "不是有限数值（NaN/Infinity）")
        return None
    try:
        if value != 0 and abs(value.adjusted()) > _VALUE_MAX_ADJUSTED:
            _report("NUMBER_OUT_OF_RANGE",
                    f"超出支持范围（|adjusted|>{_VALUE_MAX_ADJUSTED}）")
            return None
    except (ArithmeticError, ValueError, TypeError):
        _report("INVALID_NUMBER", "无法可靠判定数值量级")
        return None
    return value


def _read_number(ws, ws_formula, row: int, col: int, *, filename: str,
                 sheet: str, field_name: str, record_key,
                 issues: list, blank_issue: bool = True) -> Optional[Decimal]:
    """读取数值单元格：公式缓存缺失由 cell_value 登记；非有限/极端值拦截。"""
    if not col:
        return None
    raw = cell_value(ws, ws_formula, row, col, record_key=record_key,
                     field=field_name, filename=filename, issues=issues)
    return _checked_decimal(
        raw, issues=issues, field_name=field_name, record_key=record_key,
        filename=filename, sheet=sheet, row=row, col=col,
        blank_issue=blank_issue and not _is_formula(ws_formula, row, col))


def _match_row_fields(ws, row: int, aliases: dict, names: list) -> tuple:
    """在指定行内匹配字段；返回 (columns, ambiguous)。"""
    if row < 1:
        return {}, []
    matched = _match_row(ws, row, aliases, list(names))
    return matched["columns"], matched["ambiguous"]


def _find_header_with_keys(ws, keys: tuple, *, start_row: int = 1,
                           end_row: Optional[int] = None) -> Optional[tuple]:
    """查找同时包含全部规范化表头键的行；返回 (row, {key: col})。"""
    end = min(ws.max_row, end_row or (start_row + MAX_HEADER_SCAN_ROWS - 1))
    for row in range(start_row, end + 1):
        found: dict[str, int] = {}
        for col in range(1, ws.max_column + 1):
            key = normalize_header(ws.cell(row, col).value)
            if key and key in keys and key not in found:
                found[key] = col
        if all(key in found for key in keys):
            return row, found
    return None


def _first_total_row(ws, start_row: int, *, end_row: Optional[int] = None,
                     anchor_col: int = 1) -> Optional[int]:
    """第一个语义 ``TOTAL`` 行（col1 规范化后恰为 total），有界扫描。

    箱单同一 sheet 有上下两个 TOTAL 表块，不能用 ``select_total_row``
    一次性扫描整页（它会把两张合计行判为 multiple）；这里按区域边界找。
    """
    limit = min(ws.max_row, start_row + SCAN_ROW_LIMIT - 1)
    if end_row is not None:
        limit = min(limit, end_row)
    for row in range(start_row, limit + 1):
        if normalize_header(ws.cell(row, anchor_col).value) == "total":
            return row
    return None


def _sheet_has_kit_structure(wb_values, aliases: dict) -> bool:
    """结构辅助：该工作簿是否像 Health Care Kit（用于未确认区域的告警）。"""
    invoice_keys = ("healthcarekitno",)
    packing_keys = ("kit", "packages")
    for name in wb_values.sheetnames:
        ws = wb_values[name]
        if _find_header_with_keys(ws, invoice_keys):
            return True
        if _find_header_with_keys(ws, packing_keys):
            return True
        if (_find_header_with_keys(ws, ("kitno", "netweight", "totalqty"))):
            return True
    return False


def _json_source(source: Optional[Source]) -> Optional[dict]:
    return source.to_dict() if source is not None else None


def _source_from_dict(value) -> Optional[Source]:
    if not isinstance(value, dict):
        return None
    return Source(
        type=str(value.get("type") or "workbook"),
        message_id=value.get("message_id"),
        filename=value.get("filename"),
        sheet=value.get("sheet"),
        cell=value.get("cell"),
        table_index=value.get("table_index"),
        row=value.get("row"),
        detail=value.get("detail"),
    )


# ---------------------------------------------------------------------------
# 解析结果（模块内部）
# ---------------------------------------------------------------------------


@dataclass
class _InvoiceParse:
    filename: str
    sheet: str
    region: dict
    header_row: int = 0
    subheader_row: Optional[int] = None
    total_row: Optional[int] = None
    columns: dict = field(default_factory=dict)
    supplementary: dict = field(default_factory=dict)
    final_columns: dict = field(default_factory=dict)
    final_chain_reasons: list = field(default_factory=list)
    invoice_no: Optional[str] = None
    invoice_source: Optional[Source] = None
    records: list = field(default_factory=list)
    fee_rows: list = field(default_factory=list)
    total_amount: Optional[Decimal] = None
    total_net: Optional[Decimal] = None
    total_qty: Optional[Decimal] = None
    amount_consistent: Optional[bool] = None
    net_consistent: Optional[bool] = None
    aux_conflicts: list = field(default_factory=list)
    allocated: Optional[dict] = None
    # 只读存证暂挂（summary 不导出）：逐行 M/N/O/P 已算得、其余核算全过、
    # 唯一剩余阻断为票面合计与计算基准不一致时，由拒发路径暂存已算出的
    # 中间值，供 layout 层在两页一致的严格条件下汇成只读证据块。绝不进入
    # allocated、绝不被采用、绝不改变阻断/确认/发布语义。
    allocated_evidence_pending: Optional[dict] = None
    checks: list = field(default_factory=list)
    valid: bool = False
    structure_ok: bool = True
    identity_ok: bool = True
    region_ok: bool = True

    def summary(self) -> dict:
        return {
            "filename": self.filename,
            "sheet": self.sheet,
            "header_row": self.header_row or None,
            "subheader_row": self.subheader_row,
            "total_row": self.total_row,
            "columns": {name: column_letter(col)
                        for name, col in sorted(self.columns.items())},
            "supplementary": {name: column_letter(col)
                              for name, col in sorted(self.supplementary.items())},
            "final_columns": {name: column_letter(col)
                              for name, col in sorted(self.final_columns.items())},
            "final_chain_reasons": self.final_chain_reasons,
            "allocated_final": self.allocated,
            "invoice_no": self.invoice_no,
            "record_count": len(self.records),
            "fee_rows": self.fee_rows,
            "total_amount": _amount_text(self.total_amount),
            "total_net": _weight_text(self.total_net),
            "total_qty": _qty_text(self.total_qty),
            "amount_consistent": self.amount_consistent,
            "net_consistent": self.net_consistent,
            "aux_conflicts": self.aux_conflicts,
            "valid": self.valid,
            "structure_ok": self.structure_ok,
            "identity_ok": self.identity_ok,
            "region_ok": self.region_ok,
            "region": self.region,
        }

    def business_records(self) -> list:
        """用于两页发票逐行比较的规范业务行（不含辅助列/内部计算列）。

        kit_allocated_final_v1 启用后包含原 I/J 与最终 O/P/分摊费用：
        两页发票必须在这些字段上也逐行一致，总额巧合不构成等价证据。
        行投影口径唯一：一律经模块级共享 helper
        :func:`_record_business_dict`（绝不另写一份提取逻辑）。
        """
        return [_record_business_dict(r) for r in self.records]


@dataclass
class _PackingParse:
    filename: str
    sheet: str
    region: dict
    header_row: int = 0
    total_row: Optional[int] = None
    columns: dict = field(default_factory=dict)
    gaps: dict = field(default_factory=dict)
    sets: Optional[Decimal] = None
    packages: Optional[Decimal] = None
    gross_weight: Optional[Decimal] = None
    sets_sum: Optional[Decimal] = None
    packages_sum: Optional[Decimal] = None
    gross_sum: Optional[Decimal] = None
    gross_sum_without_tare: Optional[Decimal] = None
    tare_weight: Optional[Decimal] = None
    tare_row: Optional[int] = None
    tare_included: Optional[bool] = None
    parts_header_row: Optional[int] = None
    parts_total_row: Optional[int] = None
    parts_columns: dict = field(default_factory=dict)
    parts_total_qty: Optional[Decimal] = None
    parts_net_weight: Optional[Decimal] = None
    parts_qty_sum: Optional[Decimal] = None
    parts_net_sum: Optional[Decimal] = None
    parts_rows: int = 0
    checks: list = field(default_factory=list)
    valid: bool = False
    structure_ok: bool = True
    region_ok: bool = True

    def summary(self) -> dict:
        return {
            "filename": self.filename,
            "sheet": self.sheet,
            "header_row": self.header_row or None,
            "total_row": self.total_row,
            "columns": {name: column_letter(col)
                        for name, col in sorted(self.columns.items())},
            "sets": _qty_text(self.sets),
            "packages": _qty_text(self.packages),
            "gross_weight": _weight_text(self.gross_weight),
            "tare_weight": _weight_text(self.tare_weight),
            "tare_row": self.tare_row,
            "tare_included": self.tare_included,
            "parts_header_row": self.parts_header_row,
            "parts_total_row": self.parts_total_row,
            "parts_columns": {name: column_letter(col)
                              for name, col in sorted(self.parts_columns.items())
                              if col},
            "parts_total_qty": _qty_text(self.parts_total_qty),
            "parts_net_weight": _weight_text(self.parts_net_weight),
            "parts_rows": self.parts_rows,
            "parts_qty_sum": _qty_text(self.parts_qty_sum),
            "parts_net_sum": _weight_text(self.parts_net_sum),
            "valid": self.valid,
            "structure_ok": self.structure_ok,
            "region_ok": self.region_ok,
            "region": self.region,
        }


def _value_text(field_value: Optional[FieldValue]) -> str:
    if field_value is None or field_value.value is None:
        return ""
    return _clean_text(field_value.value)


def _value_dec(field_value: Optional[FieldValue]) -> Optional[Decimal]:
    if field_value is None or field_value.value is None:
        return None
    value = to_decimal(field_value.value)
    return value if _is_safe_decimal(value) else None


def _record_business_dict(record: PartRecord) -> dict:
    """单条物理记录 -> 规范业务字段字典（跨页比对唯一投影口径）。

    由 ``_InvoiceParse.business_records()`` 与
    ``_compare_role_bound_invoices()`` 共同调用，避免两套独立的业务
    字段字典提取逻辑漂移；入参必须是解析出的原始 ``PartRecord``。
    """
    item = {
        "part_code": record.part_code,
        "kit_no": _value_text(record.fields.get("kit_no")),
        "qty_per_set": _value_dec(record.fields.get("qty_per_set")),
        "sets": _value_dec(record.fields.get("sets")),
        "qty": _value_dec(record.fields.get("qty")),
        "unit_price": _value_dec(record.fields.get("unit_price")),
        "total_price": _value_dec(record.fields.get("total_price")),
        "unit_weight": _value_dec(record.fields.get("unit_weight")),
        "net_weight": _value_dec(record.fields.get("net_weight")),
        "coo": _value_text(record.fields.get("coo")),
        "hs_code": _value_text(record.fields.get("hs_code")),
        "product_name": _value_text(record.fields.get("product_name")),
        "spec": _value_text(record.fields.get("spec")),
        "description": _value_text(record.fields.get("description")),
    }
    for name in ("original_unit_price", "original_line_total",
                 "final_unit_price", "final_line_total",
                 "fee_allocated", "amended_line_total"):
        item[name] = _value_dec(record.fields.get(name))
    return item


# ---------------------------------------------------------------------------
# 来源/区域校验
# ---------------------------------------------------------------------------


def _normalise_refs(candidate: dict, issues: list) -> list:
    refs = candidate.get("source_refs") if isinstance(candidate, dict) else None
    if not isinstance(refs, list) or not refs:
        issues.append(Issue(
            code="CONFIRMED_SOURCE_REFS_MISSING",
            message="已确认候选缺少 source_refs，无法确定本票资产的已确认区域",
            required_action="请重新确认本票并生成可信快照",
        ))
        return []
    result = []
    for index, ref in enumerate(refs):
        if not isinstance(ref, dict):
            issues.append(Issue(
                code="CONFIRMED_SOURCE_REF_INVALID",
                message=f"source_refs[{index}] 不是对象",
                required_action="请重新确认本票并生成可信快照",
            ))
            continue
        sha = str(ref.get("sha256") or "").strip().lower()
        filenames = ref.get("filenames")
        if not isinstance(filenames, list):
            single = ref.get("filename")
            filenames = [single] if single else []
        filenames = [str(name) for name in filenames if str(name).strip()]
        regions = ref.get("regions")
        if regions is not None and not isinstance(regions, list):
            issues.append(Issue(
                code="CONFIRMED_REGION_INVALID",
                message=f"source_refs[{index}] 的 regions 不是列表",
                required_action="请重新确认本票并生成可信快照",
            ))
            regions = []
        if not sha:
            issues.append(Issue(
                code="CONFIRMED_SOURCE_REF_INVALID",
                message=f"source_refs[{index}] 缺少 sha256，无法与可信快照对齐",
                required_action="请重新确认本票并生成可信快照",
            ))
        result.append({"sha256": sha, "filenames": filenames,
                       "regions": list(regions or []), "index": index})
    return result


def _normalise_sources(sources, refs: list, issues: list) -> list:
    """把调用方 sources 对齐到 candidate.source_refs，并做哈希/重复校验。"""
    if not isinstance(sources, list) or not sources:
        issues.append(Issue(
            code="MISSING_CONFIRMED_SOURCE",
            message="已确认本票未提供任何资产来源",
            required_action="请重新确认本票并生成可信快照",
        ))
        return []
    by_sha = {ref["sha256"]: ref for ref in refs if ref.get("sha256")}
    matched: list = []
    seen_sha: set = set()
    for index, source in enumerate(sources):
        if not isinstance(source, dict):
            issues.append(Issue(
                code="UNAUTHORIZED_SOURCE",
                message=f"sources[{index}] 不是对象，已拒绝",
                required_action="请重新确认本票并生成可信快照",
            ))
            continue
        raw_path = str(source.get("path") or "").strip()
        filename = str(source.get("filename")
                       or (Path(raw_path).name if raw_path else "")).strip()
        sha = str(source.get("sha256") or "").strip().lower()
        ref = by_sha.get(sha) if sha else None
        if ref is None and not sha:
            candidates = [r for r in refs if filename and filename in r["filenames"]]
            if len(candidates) == 1:
                ref = candidates[0]
        if ref is None:
            issues.append(Issue(
                code="UNAUTHORIZED_SOURCE",
                message=f"来源 {filename or raw_path or index} 不在已确认本票资产清单内"
                        "或哈希不符，已拒绝",
                sources=[_source(filename or raw_path or None)],
                required_action="请重新确认本票并生成可信快照",
            ))
            continue
        if sha and sha in seen_sha:
            issues.append(Issue(
                code="DUPLICATE_SOURCE",
                message=f"来源 {filename} 与已处理资产重复（sha256={sha[:12]}），"
                        "只解析一次",
                sources=[_source(filename)],
                blocking=False,
            ))
            continue
        if not raw_path or not Path(raw_path).is_file():
            issues.append(Issue(
                code="MISSING_CONFIRMED_SOURCE",
                message=f"已确认资产 {filename} 的文件不存在或不可读：{raw_path!r}",
                sources=[_source(filename)],
                required_action="请重新确认本票并生成可信快照",
            ))
            continue
        try:
            actual_sha = hashlib.sha256(Path(raw_path).read_bytes()).hexdigest()
        except OSError as exc:
            issues.append(Issue(
                code="MISSING_CONFIRMED_SOURCE",
                message=f"已确认资产 {filename} 无法读取：{type(exc).__name__}",
                sources=[_source(filename)],
                required_action="请重新确认本票并生成可信快照",
            ))
            continue
        if ref.get("sha256") and actual_sha != ref["sha256"]:
            issues.append(Issue(
                code="SOURCE_HASH_MISMATCH",
                message=f"资产 {filename} 实际哈希 {actual_sha[:12]} 与已确认快照 "
                        f"{ref['sha256'][:12]} 不符，已拒绝解析",
                sources=[_source(filename)],
                required_action="请重新确认本票并生成可信快照",
            ))
            continue
        seen_sha.add(actual_sha)
        matched.append({"source": source, "ref": ref,
                        "path": raw_path, "filename": filename,
                        "sha256": actual_sha})
    matched_refs = {id(item["ref"]) for item in matched}
    for ref in refs:
        if id(ref) not in matched_refs:
            name = ", ".join(ref["filenames"]) or (ref["sha256"][:12] or "?")
            issues.append(Issue(
                code="MISSING_CONFIRMED_SOURCE",
                message=f"已确认资产 {name} 未出现在 sources 中，不能跳过",
                sources=[_source(name)],
                required_action="请重新确认本票并生成可信快照",
            ))
    return matched


def _check_region_contract(region: dict, *, filename: str, sheet: str,
                           header_row: int, total_row: Optional[int],
                           columns: dict, issues: list) -> bool:
    """已确认区域坐标复核：sheet/表头行/合计行/列偏移任何不符都必须可见。"""
    problems = []
    expected_header = region.get("header_row")
    if isinstance(expected_header, int) and expected_header > 0 \
            and expected_header != header_row:
        problems.append(f"表头行 已确认{expected_header} 实际{header_row}")
    expected_total = region.get("total_row")
    if isinstance(expected_total, int) and expected_total > 0 \
            and total_row is not None and expected_total != total_row:
        problems.append(f"合计行 已确认{expected_total} 实际{total_row}")
    expected_columns = region.get("columns")
    if isinstance(expected_columns, dict):
        for name, expected_letter in expected_columns.items():
            if not expected_letter:
                continue
            actual_col = columns.get(name)
            if not actual_col:
                problems.append(
                    f"{name} 列 已确认{str(expected_letter).strip().upper()} "
                    "实际缺失")
                continue
            actual_letter = column_letter(actual_col)
            if str(expected_letter).strip().upper() != actual_letter:
                problems.append(
                    f"{name} 列 已确认{str(expected_letter).strip().upper()} "
                    f"实际{actual_letter}")
    if problems:
        issues.append(Issue(
            code="CONFIRMED_REGION_MISMATCH",
            message=f"已确认区域 {sheet} 与当前工作簿结构不一致："
                    + "；".join(problems) + "；未按偏移猜测继续定稿",
            sources=[_source(filename, sheet)],
            required_action="请重新确认本票区域后重试",
        ))
        return False
    return True


# ---------------------------------------------------------------------------
# kit_allocated_final_v1：最终申报价列定位与确定性公式证据评估
#
# M/N/O/P 辅助列无标题：不按别名/固定字母定位，由
# final_formula.locate_final_chain 按受限公式链语义定位（绝不 eval 任意
# 公式）；定位只发生在发票页结构可信（表头/补充列/合计行齐备）之后。
# ---------------------------------------------------------------------------


def _round2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _evaluate_allocated_final(*, info, ws, fee_amount_sum: Decimal,
                              per_row: dict, filename: str, sheet: str,
                              issues: list) -> Optional[dict]:
    """kit_allocated_final_v1 策略评估（值 + 受限公式链证据）。

    列定位已由 final_formula.locate_final_chain 完成（M/N/O/P 四角色列
    公式链完整、逐行匹配、无多匹配、无跨表/未知函数/无缓存）；本评估
    独立复核数值口径（绝不以公式字符串或总额巧合为唯一证明）：

    - 每行 N == J + M、O == ROUND(N/qty, 2)、P == qty × O；
    - 每行 M == fee × L_r / L_total（行净重比例逐行核对，不只核对合计）；
    - ΣM == 费用合计（费用恰好分摊一次）；合计行 ΣM/ΣP 单元格（若有值）
      也逐一核对；ΣJ + fee == TOTAL 行金额（amount_consistent）已在
      上游独立核对；
    - 数量一律取语义总数量列（绝不使用每套数量）。

    全部通过返回 allocated 证据包；任一不过返回 None 并由调用方登记阻断。
    """
    final_cols = info.final_columns
    fu_col = final_cols["final_unit_price"]
    fl_col = final_cols["final_line_total"]
    reasons: list[str] = []
    original_total = Decimal("0")
    final_total = Decimal("0")
    fee_col_sum = Decimal("0")
    rows_out: dict = {}

    if info.total_net is None or info.total_net <= 0:
        reasons.append("TOTAL 行总净重缺失，无法核对分摊比例")
    if fee_amount_sum <= 0:
        reasons.append("无费用行（费用合计必须为正才属于费用分摊策略）")

    for record in info.records:
        row = record.row_index
        part_code = record.part_code
        values = per_row.get(row) or {}
        qty = values.get("qty")
        original_price = values.get("unit_price")
        original_total_price = values.get("total_price")
        net_weight = values.get("net_weight")
        fee = values.get("fee_allocated")
        amended = values.get("amended_line_total")
        fu = values.get("final_unit_price")
        fl = values.get("final_line_total")
        if qty is None or original_price is None or original_total_price is None:
            reasons.append(f"{part_code}: 原值缺失")
            continue
        if fee is None or amended is None or fu is None or fl is None:
            reasons.append(f"{part_code}: 最终申报价链数值缺失（公式缓存"
                           "缺失或空单元格）")
            continue
        original_total += original_total_price
        final_total += fl
        fee_col_sum += fee
        row_ok = True
        # N = J + M（逐行独立核对）
        if not _price_equal(original_total_price + fee, amended):
            reasons.append(
                f"{part_code}: amended 行总价 {amended} ≠ 行总价"
                f"{original_total_price}+分摊{fee}")
            row_ok = False
        # M = fee × L_r / L_total（行净重比例逐行核对，不只核对合计）
        if info.total_net is not None and info.total_net > 0:
            expected_fee = fee_amount_sum * net_weight / info.total_net \
                if net_weight is not None else None
            if expected_fee is None or not decimals_close(
                    fee, expected_fee, max_dp=MAX_DP_PRICE):
                reasons.append(
                    f"{part_code}: 分摊 {fee} ≠ 费用{fee_amount_sum}×行净重"
                    f"{net_weight}/总净重{info.total_net}")
                row_ok = False
        # O = ROUND(N/qty, 2)（独立重算，不以公式字符串为唯一证明）
        if not _price_equal(_round2(amended / qty), fu):
            reasons.append(
                f"{part_code}: 最终单价 {fu} ≠ ROUND(({amended})/{qty}, 2)")
            row_ok = False
        # P = qty × O（逐行独立核对）
        if not _price_equal(qty * fu, fl):
            reasons.append(
                f"{part_code}: 最终行金额 {fl} ≠ 总数量{qty}×最终单价{fu}")
            row_ok = False
        if row_ok:
            rows_out[row] = {
                "final_unit_price": fu, "final_line_total": fl,
                "fee_allocated": fee, "amended_line_total": amended,
            }

    if not reasons:
        if not decimals_close(fee_col_sum, fee_amount_sum,
                              max_dp=MAX_DP_PRICE):
            reasons.append(f"分摊列合计 {fee_col_sum} ≠ 费用合计 "
                           f"{fee_amount_sum}（费用重复或漏加）")
        # 合计行链列单元格（若写有数值）：ΣM 须等于费用合计、ΣP 须等于
        # 明细 ΣP；写错即阻断（绝不放过自平衡假账）。
        if info.total_row:
            for role, expected, label in (
                    ("fee_allocated", fee_amount_sum, "ΣM"),
                    ("final_line_total", final_total, "ΣP")):
                value = to_decimal(
                    ws.cell(info.total_row, final_cols[role]).value)
                if value is None:
                    continue
                if not decimals_close(value, expected, max_dp=MAX_DP_PRICE):
                    reasons.append(
                        f"合计行 {label} 单元格 {value} ≠ {expected}")
        if not info.amount_consistent:
            reasons.append("原明细+费用合计与 TOTAL 行不一致（费用不能"
                           "确认恰好一次）")
    if reasons or not rows_out:
        for reason in reasons or ["无有效明细行"]:
            issues.append(Issue(
                code="ALLOCATED_FINAL_INSUFFICIENT",
                message=f"发票页 {sheet} 的最终申报价（"
                        f"{column_letter(fu_col)}/"
                        f"{column_letter(fl_col)} 列）公式/数值证据不足："
                        f"{reason}；未采用最终价口径，保持阻断",
                sources=[_source(filename, sheet)],
                required_action="请人工确认最终申报价口径与费用分摊公式；"
                                "系统不按总额巧合放行",
            ))
        _check(issues, info, RULE_KIT_ALLOCATED_FINAL, None, False,
               f"证据不足 {len(reasons)} 项")
        # 只读存证暂挂（不改变阻断、绝不采用）：仅当逐行 M/N/O/P 全部按既有
        # 算法算得（rows_out 覆盖全部明细行）、ΣM/合计行链等其余核算全过
        # （reasons 仅此一项）、且唯一剩余阻断为票面合计与计算基准不一致
        # （amount_consistent=False 护栏）时，暂存已算出的中间值，供 layout
        # 层在两页一致的严格条件下汇成只读证据块。拒发语义与返回 None 不变。
        # 判定只用结构化条件（amount_consistent 且 reasons 计数），不依赖
        # 人类可读 message 文本前缀（文本演进不会静默改变暂挂行为）。
        if (rows_out and len(rows_out) == len(info.records)
                and info.amount_consistent is False
                and len(reasons) == 1):
            info.allocated_evidence_pending = {
                "policy": ALLOCATED_FINAL_POLICY,
                "policy_version": ALLOCATED_FINAL_POLICY_VERSION,
                "original_total": _amount_text(original_total),
                "fee_total": _amount_text(fee_amount_sum),
                "original_invoice_total": _amount_text(info.total_amount),
                "computed_basis": _amount_text(
                    original_total + fee_amount_sum),
                "final_total": _amount_text(final_total),
                "rounding_difference": _amount_text(
                    final_total - (original_total + fee_amount_sum)),
                "rounding_mode": "ROUND_HALF_UP(2)",
                "qty_semantics": "total_qty",
                "columns": {name: column_letter(col)
                            for name, col in sorted(final_cols.items())},
                "rows": {str(row): {
                    "final_unit_price": _amount_text(
                        values["final_unit_price"]),
                    "final_line_total": _amount_text(
                        values["final_line_total"]),
                    "fee_allocated": _amount_text(values["fee_allocated"]),
                    "amended_line_total": _amount_text(
                        values["amended_line_total"]),
                } for row, values in sorted(rows_out.items())},
                "sheet": sheet,
                "filename": filename,
            }
        return None

    rounding_difference = final_total - (original_total + fee_amount_sum)
    allocated = {
        "policy": ALLOCATED_FINAL_POLICY,
        "policy_version": ALLOCATED_FINAL_POLICY_VERSION,
        "columns": {name: column_letter(col)
                    for name, col in sorted(final_cols.items())},
        "original_total": _amount_text(original_total),
        "fee_total": _amount_text(fee_amount_sum),
        "original_invoice_total": _amount_text(info.total_amount),
        "final_total": _amount_text(final_total),
        "rounding_difference": _amount_text(rounding_difference),
        "rounding_mode": "ROUND_HALF_UP(2)",
        "qty_semantics": "total_qty",
        "rows": rows_out,
    }
    _check(issues, info, RULE_KIT_ALLOCATED_FINAL, None, True,
           f"原总额{original_total}+费用{fee_amount_sum} -> 最终{final_total}"
           f"（舍入差 {rounding_difference}）")
    _check(issues, info, RULE_KIT_ALLOCATED_FEE_ONCE, None, True,
           f"费用合计 {fee_amount_sum} 恰好分摊一次")
    _check(issues, info, RULE_KIT_ALLOCATED_FINAL_TOTAL, None, True,
           f"ΣP={final_total}；ΣP-(ΣJ+费用)={rounding_difference}")
    return allocated


# ---------------------------------------------------------------------------
# 发票页
# ---------------------------------------------------------------------------


def _parse_invoice_no(ws, filename: str, issues: list) -> tuple:
    seen: dict[str, Source] = {}
    for row in range(1, min(ws.max_row, 16) + 1):
        for col in range(1, min(ws.max_column, 12) + 1):
            value = ws.cell(row, col).value
            if not isinstance(value, str) or "INVOICE" not in value.upper():
                continue
            match = INVOICE_NO_RE.search(value.replace("\n", " "))
            if not match:
                continue
            number = match.group(1).strip()
            seen.setdefault(number, _source(
                filename, ws.title, ws.cell(row, col).coordinate, row))
    if len(seen) > 1:
        issues.append(Issue(
            code="INVOICE_NO_CONFLICT",
            message=f"发票页 {ws.title} 出现多个不同发票号：{sorted(seen)}",
            sources=list(seen.values()),
            required_action="请确认唯一当前发票号后重发",
        ))
        return None, None
    if not seen:
        return None, None
    number, source = next(iter(seen.items()))
    return number, source


def _supplementary_columns(ws, aliases: dict, header_row: int,
                           subheader_row: Optional[int],
                           filename: str, issues: list) -> dict:
    """定位 HS/中文品名/申报要素（发票页表头区右侧有标题列）。"""
    candidates = []
    if subheader_row:
        candidates.append(subheader_row)
    candidates.append(header_row)
    for row in candidates:
        columns, ambiguous = _match_row_fields(ws, row, aliases, _SUPP_FIELDS)
        if ambiguous:
            issues.append(Issue(
                code="SUPPLEMENTARY_COLUMNS_INVALID",
                message=f"发票页 {ws.title} 第 {row} 行补充列存在多候选：{ambiguous}，"
                        "不能猜测采用哪一列",
                sources=[_source(filename, ws.title)],
                required_action="请确认 HS/中文品名/申报要素 唯一列后重发",
            ))
            return {}
        if len(columns) == len(_SUPP_FIELDS):
            return columns
    missing = [name for name in _SUPP_FIELDS]
    issues.append(Issue(
        code="SUPPLEMENTARY_COLUMNS_MISSING",
        message=f"发票页 {ws.title} 未定位到完整补充列（HS/中文品名/申报要素），"
                f"缺失 {missing}；缺中文品名/HS 不能输出",
        sources=[_source(filename, ws.title)],
        required_action="请补齐 HS/中文品名/申报要素 列后重发",
    ))
    return {}


def _parse_invoice_sheet(wb_values, wb_formula, filename: str, sheet: str,
                         region: dict, aliases: dict, issues: list,
                         expected_invoice_nos: set) -> _InvoiceParse:
    info = _InvoiceParse(filename=filename, sheet=sheet, region=region)
    ws = wb_values[sheet]
    ws_f = wb_formula[sheet]

    resolution = resolve_columns(ws, _INVOICE_FIELDS, aliases,
                                 require=_INVOICE_REQUIRE)
    if resolution.multiple_regions:
        issues.append(Issue(
            code="KIT_INVOICE_INVALID",
            message=f"发票页 {sheet} 存在多个候选表头区 "
                    f"{resolution.multiple_regions}，无法唯一确定明细区域",
            sources=[_source(filename, sheet)],
            required_action="请确认唯一发票明细表后重发",
        ))
        info.valid = info.structure_ok = False
        return info
    if resolution.missing or resolution.ambiguous or not resolution.header_row:
        issues.append(Issue(
            code="KIT_INVOICE_INVALID",
            message=f"发票页 {sheet} 表头结构不完整：缺失={resolution.missing} "
                    f"多候选={resolution.ambiguous}",
            sources=[_source(filename, sheet)],
            required_action="请确认 Health Care Kit 发票表头 "
                            "（Kit No/COO/料号/Qty per set/Set qty/Total qty/"
                            "U'Price/T'Price/单件净重/总净重）完整后重发",
        ))
        info.valid = info.structure_ok = False
        return info

    info.header_row = resolution.header_row
    info.subheader_row = resolution.subheader_row
    info.columns = dict(resolution.columns)
    info.supplementary = _supplementary_columns(
        ws, aliases, resolution.header_row, resolution.subheader_row,
        filename, issues)
    structure_ok = bool(info.supplementary)
    if not info.supplementary:
        info.structure_ok = False

    # 合计行：TOTAL AMOUNT (IN WORDS) 是前缀锚点，J/L 有值才采用
    total_row, total_error = select_total_row(
        ws, resolution.subheader_row or resolution.header_row,
        [info.columns["total_price"], info.columns["net_weight"]])
    if total_error == "multiple":
        issues.append(Issue(
            code="MULTIPLE_TOTAL_ROWS",
            message=f"发票页 {sheet} 表头下方存在多张同表块合计行，不能确定 TOTAL 锚点",
            sources=[_source(filename, sheet)],
            required_action="请确认本票唯一发票合计行后重发",
        ))
        info.structure_ok = False
    if total_row is None:
        issues.append(Issue(
            code="INVOICE_TOTAL_NOT_FOUND",
            message=f"发票页 {sheet} 未找到 TOTAL AMOUNT 合计行，不能核对整票金额/净重",
            sources=[_source(filename, sheet)],
            required_action="请确认发票页包含 TOTAL AMOUNT 合计行",
        ))
        info.structure_ok = False
    info.total_row = total_row

    region_ok = _check_region_contract(
        region, filename=filename, sheet=sheet,
        header_row=info.header_row, total_row=total_row,
        columns=info.columns, issues=issues)
    info.region_ok = region_ok

    info.invoice_no, info.invoice_source = _parse_invoice_no(
        ws, filename, issues)
    if not info.invoice_no:
        issues.append(Issue(
            code="INVOICE_NO_NOT_FOUND",
            message=f"发票页 {sheet} 未读取到 INVOICE NO.，不能用预览事实代替",
            sources=[_source(filename, sheet)],
            required_action="请确认发票页包含 INVOICE NO. 后重发",
        ))
        info.identity_ok = False
    elif expected_invoice_nos and info.invoice_no not in expected_invoice_nos:
        issues.append(Issue(
            code="SOURCE_IDENTITY_MISMATCH",
            message=f"发票页 {sheet} 的发票号 {info.invoice_no} 与已确认身份 "
                    f"{sorted(expected_invoice_nos)} 不一致，疑似错票来源，未采用",
            sources=[info.invoice_source] if info.invoice_source else
                    [_source(filename, sheet)],
            required_action="请确认附件属于本票后重新确认",
        ))
        info.identity_ok = False

    if not total_row or not info.supplementary:
        info.valid = False
        return info

    columns = info.columns
    supp = info.supplementary
    first_row = (resolution.subheader_row or resolution.header_row) + 1
    last_row = min(total_row - 1, first_row + SCAN_ROW_LIMIT - 1)

    # kit_allocated_final_v1：M/N/O/P 无标题辅助列按受限公式链语义定位
    # （绝不固定字母、绝不 eval 任意公式；常数/未知函数/无缓存/坏引用/
    # 跨表一律不构成证据）。四角色列全部唯一命中才进入策略评估；多匹配
    # 即结构阻断；链不完整时明细行的未知数值列由下方
    # ALLOCATED_FINAL_INSUFFICIENT 显式阻断（不猜测口径）。
    detail_rows = [
        row for row in range(first_row, last_row + 1)
        if _clean_text(ws.cell(row, columns["part_code"]).value) != ""]
    fee_cells = [
        (row, columns["total_price"])
        for row in range(first_row, last_row + 1)
        if _clean_text(ws.cell(row, columns["part_code"]).value) == ""
        and to_decimal(ws.cell(row, columns["total_price"]).value) is not None]
    chain = locate_final_chain(
        ws_v=ws, ws_f=ws_f, detail_rows=detail_rows,
        qty_col=columns["qty"], total_price_col=columns["total_price"],
        net_weight_col=columns["net_weight"], total_row=total_row,
        fee_cells=fee_cells,
        excluded_cols=set(columns.values()) | set(supp.values()))
    allocated_candidate = chain["columns"] is not None
    if allocated_candidate:
        info.final_columns = chain["columns"]
    else:
        info.final_chain_reasons = chain["reasons"]
    if chain["ambiguous"]:
        issues.append(Issue(
            code="FINAL_PRICE_COLUMNS_AMBIGUOUS",
            message=f"发票页 {sheet} 的最终申报价公式链存在多候选列："
                    f"{chain['ambiguous']}，不能猜测采用哪一列",
            sources=[_source(filename, sheet)],
            required_action="请确认最终申报价/金额/分摊费用列唯一后重发",
        ))
        info.structure_ok = False

    def cell_src(col: int, row: int) -> Source:
        return _source(filename, sheet, f"{column_letter(col)}{row}", row)

    amount_cell_sum = Decimal("0")
    net_cell_sum = Decimal("0")
    qty_cell_sum = Decimal("0")
    fee_amount_sum = Decimal("0")
    kit_nos: set = set()
    detail_last = first_row - 1
    per_row_final: dict = {}

    for row in range(first_row, last_row + 1):
        part_raw = ws.cell(row, columns["part_code"]).value
        if _clean_text(part_raw) == "":
            # 无料号：费用行/说明行不属于明细；费用金额仍须进入合计核对
            amount = _read_number(
                ws, ws_f, row, columns["total_price"], filename=filename,
                sheet=sheet, field_name="total_price", record_key=None,
                issues=issues, blank_issue=False)
            net = _read_number(
                ws, ws_f, row, columns["net_weight"], filename=filename,
                sheet=sheet, field_name="net_weight", record_key=None,
                issues=issues, blank_issue=False)
            if amount is not None or net is not None:
                # 真实源 label（行内首个文本单元格，原样留痕）与原始
                # 数量/单价（结构列，随费用行留痕）：映射侧受控费用行
                # 角色执行期按 label/金额/原始数量/单价逐行绑定核对
                # （P2 三审：原 I/J 与最终 O/P 语义分别证明，不得混淆）。
                fee_label = ""
                for cell_col in sorted(columns.values()):
                    raw = ws.cell(row, cell_col).value
                    if isinstance(raw, str) and raw.strip():
                        fee_label = raw.strip()
                        break
                fee_qty = _read_number(
                    ws, ws_f, row, columns["qty"], filename=filename,
                    sheet=sheet, field_name="qty", record_key=None,
                    issues=issues, blank_issue=False)
                fee_price = _read_number(
                    ws, ws_f, row, columns["unit_price"], filename=filename,
                    sheet=sheet, field_name="unit_price", record_key=None,
                    issues=issues, blank_issue=False)
                fee = {
                    "row": row,
                    "label": fee_label,
                    "qty": _qty_text(fee_qty),
                    "unit_price": _amount_text(fee_price),
                    "amount": _amount_text(amount),
                    "net_weight": _weight_text(net),
                    "source": _json_source(cell_src(columns["total_price"], row)),
                }
                info.fee_rows.append(fee)
                if amount is not None:
                    amount_cell_sum += amount
                    fee_amount_sum += amount
                if net is not None:
                    net_cell_sum += net
            continue

        detail_last = row
        part_code = _clean_text(part_raw)
        kit_raw = ws.cell(row, columns["kit_no"]).value
        kit_no = _clean_text(kit_raw)
        if kit_no:
            kit_nos.add(kit_no)

        raw_values = {}
        numbers = {}
        incomplete = []
        for name in _INVOICE_NUMBER_FIELDS:
            raw = cell_value(ws, ws_f, row, columns[name],
                             record_key=part_code, field=name,
                             filename=filename, issues=issues)
            raw_values[name] = raw
            value = _checked_decimal(
                raw, issues=issues, field_name=name, record_key=part_code,
                filename=filename, sheet=sheet, row=row,
                col=columns[name],
                blank_issue=not _is_formula(ws_f, row, columns[name]))
            numbers[name] = value
            if value is None:
                incomplete.append(name)
        if incomplete:
            issues.append(Issue(
                code="INVALID_DETAIL_ROW",
                record_key=part_code,
                field=",".join(incomplete),
                message=f"发票页 {sheet} 第 {row} 行料号 {part_code!r} 的 "
                        f"{incomplete} 缺失或不可解析，该行未纳入明细",
                sources=[cell_src(columns[name], row) for name in incomplete],
                required_action="请补齐该行数量/单价/金额/重量后重发",
            ))

        # 单元格级合计（即使该行因缺字段未建记录，也要用于合计核对）
        if numbers["total_price"] is not None:
            amount_cell_sum += numbers["total_price"]
        if numbers["net_weight"] is not None:
            net_cell_sum += numbers["net_weight"]
        if numbers["qty"] is not None:
            qty_cell_sum += numbers["qty"]

        if incomplete:
            continue

        qty = numbers["qty"]
        price = numbers["unit_price"]
        total_price = numbers["total_price"]
        unit_weight = numbers["unit_weight"]
        net_weight = numbers["net_weight"]
        qty_per_set = numbers["qty_per_set"]
        sets = numbers["sets"]

        row_values = {"qty": qty, "unit_price": price,
                      "total_price": total_price, "net_weight": net_weight}
        if allocated_candidate:
            # 最终申报价链逐行取值（语义总数量列 qty 绝不退化为每套数量）。
            for name in ("final_unit_price", "final_line_total",
                         "fee_allocated", "amended_line_total"):
                col = info.final_columns.get(name)
                if not col:
                    row_values[name] = None
                    continue
                row_values[name] = _read_number(
                    ws, ws_f, row, col, filename=filename, sheet=sheet,
                    field_name=name, record_key=part_code, issues=issues,
                    blank_issue=False)
        per_row_final[row] = row_values

        if qty_per_set is not None and sets is not None:
            ok = decimals_close(qty, qty_per_set * sets, max_dp=MAX_DP_QTY)
            _check(issues, info, RULE_KIT_QTY_ROW, part_code, ok,
                   f"每套数量{qty_per_set}×套数{sets}={qty_per_set * sets} vs 总数量{qty}")
            if not ok:
                _row_issue(issues, "QTY_MISMATCH", part_code, "qty",
                           f"料号 {part_code} 总数量 {qty} 与 每套数量×套数 "
                           f"{qty_per_set * sets} 不一致", filename, sheet,
                           columns, row)
        if price is not None and total_price is not None:
            ok = _price_equal(price * qty, total_price)
            _check(issues, info, RULE_KIT_AMOUNT_ROW, part_code, ok,
                   f"单价{price}×总数量{qty}={price * qty} vs 行总价{total_price}")
            if not ok:
                _row_issue(issues, "AMOUNT_MISMATCH", part_code, "total_price",
                           f"料号 {part_code} 行总价 {total_price} 与 单价×总数量 "
                           f"{price * qty} 不一致", filename, sheet, columns, row,
                           extra_fields=("unit_price", "qty"))
        if unit_weight is not None and net_weight is not None:
            ok = decimals_close(unit_weight * qty, net_weight,
                                max_dp=MAX_DP_WEIGHT)
            _check(issues, info, RULE_KIT_WEIGHT_ROW, part_code, ok,
                   f"单件净重{unit_weight}×总数量{qty}={unit_weight * qty} "
                   f"vs 总净重{net_weight}")
            if not ok:
                _row_issue(issues, "WEIGHT_MISMATCH", part_code, "net_weight",
                           f"料号 {part_code} 总净重 {net_weight} 与 单件净重×总数量 "
                           f"{unit_weight * qty} 不一致", filename, sheet, columns,
                           row, extra_fields=("unit_weight", "qty"))

        coo_raw = ws.cell(row, columns["coo"]).value
        coo = _clean_text(coo_raw)
        hs_raw = ws.cell(row, supp["hs_code"]).value
        hs = _clean_text(hs_raw)
        name_raw = ws.cell(row, supp["product_name"]).value
        name = _clean_text(name_raw)
        spec_raw = ws.cell(row, supp["spec"]).value
        spec = _clean_text(spec_raw)
        desc_raw = None
        desc_col = columns.get("description")
        if desc_col:
            desc_raw = ws.cell(row, desc_col).value
        desc = _clean_text(desc_raw)

        if not coo:
            _missing_issue(issues, part_code, "coo",
                           f"料号 {part_code} 缺少原产国（COO）",
                           [cell_src(columns["coo"], row)])
        if not hs:
            _missing_issue(issues, part_code, "hs_code",
                           f"料号 {part_code} 缺少 HS 编码（补充列），不能输出",
                           [cell_src(supp["hs_code"], row)])
        elif not HS_CODE_VALUE_RE.match(hs):
            issues.append(Issue(
                code="HS_FORMAT_INVALID",
                record_key=part_code,
                field="hs_code",
                message=f"料号 {part_code} 的 HS 编码 {hs!r} 格式无效（应为 8-13 位数字）",
                sources=[cell_src(supp["hs_code"], row)],
                required_action="请核对 HS 编码后重发",
            ))
        if not name:
            _missing_issue(issues, part_code, "product_name",
                           f"料号 {part_code} 缺少中文品名，不能输出",
                           [cell_src(supp["product_name"], row)])
        if not spec:
            _missing_issue(issues, part_code, "spec",
                           f"料号 {part_code} 缺少申报要素，不能输出",
                           [cell_src(supp["spec"], row)])

        hs_titled_col = columns.get("hs_code_titled")
        hs_titled_raw = (ws.cell(row, hs_titled_col).value
                         if hs_titled_col else None)
        hs_titled = _clean_text(hs_titled_raw)
        if hs and hs_titled and hs != hs_titled:
            issues.append(Issue(
                code="HS_CODE_DVERSUS_M",
                record_key=part_code,
                field="hs_code",
                message=f"料号 {part_code} 的 CHN HS Code {hs_titled} 与补充列 HS "
                        f"{hs} 不一致，按既有规则以补充列为准",
                sources=[(cell_src(hs_titled_col, row)
                          if hs_titled_col else _source(filename, sheet, row=row)),
                         cell_src(supp["hs_code"], row)],
                required_action="无需操作；如需以 CHN HS Code 列为准请明确回复",
                blocking=False,
            ))
            _check(issues, info, "KIT_HS_TITLED_VS_SUPP", part_code, False,
                   f"CHN HS Code={hs_titled} 补充列HS={hs}")
        elif hs and hs_titled:
            _check(issues, info, "KIT_HS_TITLED_VS_SUPP", part_code, True,
                   f"CHN HS Code={hs_titled} 补充列HS={hs}")

        rec = PartRecord(part_code=part_code, row_index=row)
        rec.fields = {
            "part_code": FieldValue(part_raw, part_code,
                                    cell_src(columns["part_code"], row)),
            "kit_no": FieldValue(kit_raw, kit_no or None,
                                 cell_src(columns["kit_no"], row)),
            "qty_per_set": FieldValue(raw_values["qty_per_set"], qty_per_set,
                                      cell_src(columns["qty_per_set"], row)),
            "sets": FieldValue(raw_values["sets"], sets,
                               cell_src(columns["sets"], row)),
            "qty": FieldValue(raw_values["qty"], qty,
                              cell_src(columns["qty"], row)),
            "unit_price": FieldValue(raw_values["unit_price"], price,
                                     cell_src(columns["unit_price"], row)),
            "total_price": FieldValue(raw_values["total_price"], total_price,
                                      cell_src(columns["total_price"], row)),
            "unit_weight": FieldValue(raw_values["unit_weight"], unit_weight,
                                      cell_src(columns["unit_weight"], row)),
            "net_weight": FieldValue(raw_values["net_weight"], net_weight,
                                     cell_src(columns["net_weight"], row)),
            "coo": FieldValue(coo_raw, coo or None,
                              cell_src(columns["coo"], row)),
            "hs_code": FieldValue(hs_raw, hs or None,
                                  cell_src(supp["hs_code"], row)),
            "hs_code_titled": FieldValue(
                hs_titled_raw, hs_titled or None,
                cell_src(hs_titled_col, row) if hs_titled_col
                else _source(filename, sheet, row=row)),
            "product_name": FieldValue(name_raw, name or None,
                                       cell_src(supp["product_name"], row)),
            "spec": FieldValue(spec_raw, spec or None,
                               cell_src(supp["spec"], row)),
        }
        if desc_col:
            rec.fields["description"] = FieldValue(
                desc_raw, desc or None, cell_src(desc_col, row))
        info.records.append(rec)

    if len(kit_nos) > 1:
        issues.append(Issue(
            code="KIT_NO_CONFLICT",
            message=f"发票页 {sheet} 明细出现多个 kit 号：{sorted(kit_nos)}，"
                    "不能把任一 kit 号当作所有行料号",
            sources=[_source(filename, sheet)],
            required_action="请确认本票唯一的 Health Care Kit No 后重发",
        ))
        info.structure_ok = False

    info.total_amount = _read_number(
        ws, ws_f, total_row, columns["total_price"],
        filename=filename, sheet=sheet, field_name="total_amount",
        record_key=None, issues=issues)
    info.total_net = _read_number(
        ws, ws_f, total_row, columns["net_weight"],
        filename=filename, sheet=sheet, field_name="total_net_weight",
        record_key=None, issues=issues)
    info.total_qty = qty_cell_sum

    if info.total_amount is not None:
        ok = _price_equal(amount_cell_sum, info.total_amount)
        _check(issues, info, RULE_KIT_INVOICE_AMOUNT_TOTAL, None, ok,
               f"明细/费用金额合计{amount_cell_sum} vs TOTAL行{info.total_amount}"
               f"（含费用 {fee_amount_sum}）")
        info.amount_consistent = ok
        if not ok:
            issues.append(Issue(
                code="INVOICE_AMOUNT_TOTAL_MISMATCH",
                message=f"发票页 {sheet} 明细+费用金额合计 {amount_cell_sum} 与 "
                        f"TOTAL 行 {info.total_amount} 不一致",
                sources=[_source(filename, sheet,
                                 f"{column_letter(columns['total_price'])}{total_row}",
                                 total_row)],
                required_action="请核对行总价、费用行与 TOTAL 金额",
            ))
    if info.total_net is not None:
        ok = decimals_close(net_cell_sum, info.total_net,
                            max_dp=MAX_DP_WEIGHT)
        _check(issues, info, RULE_KIT_INVOICE_NET_TOTAL, None, ok,
               f"明细净重合计{net_cell_sum} vs TOTAL行{info.total_net}")
        info.net_consistent = ok
        if not ok:
            issues.append(Issue(
                code="INVOICE_NET_TOTAL_MISMATCH",
                message=f"发票页 {sheet} 明细净重合计 {net_cell_sum} 与 TOTAL 行 "
                        f"{info.total_net} 不一致",
                sources=[_source(filename, sheet,
                                 f"{column_letter(columns['net_weight'])}{total_row}",
                                 total_row)],
                required_action="请核对单件净重、总数量与总净重",
            ))

    # 辅助金额列：合计行上已知语义列以外的数值列；与金额/净重/数量都不符
    # 才视为未判定口径的辅助金额，绝不采用，必须阻断。已定位的最终申报价
    # 列（allocated 候选）属于已知语义列，由策略评估单独核对。
    known_cols = set(columns.values()) | set(supp.values())
    if allocated_candidate:
        known_cols |= set(info.final_columns.values())
    for col in range(1, ws.max_column + 1):
        if col in known_cols:
            continue
        value = _checked_decimal(
            ws.cell(total_row, col).value, issues=issues,
            field_name="auxiliary_amount", record_key=None,
            filename=filename, sheet=sheet, row=total_row, col=col,
            blank_issue=False)
        if value is None or value == 0:
            continue
        matches_amount = info.total_amount is not None \
            and _price_equal(value, info.total_amount)
        matches_net = info.total_net is not None \
            and decimals_close(value, info.total_net, max_dp=MAX_DP_WEIGHT)
        matches_qty = info.total_qty is not None \
            and decimals_close(value, info.total_qty, max_dp=MAX_DP_QTY)
        if matches_amount or matches_net or matches_qty:
            continue
        coordinate = f"{column_letter(col)}{total_row}"
        conflict = {
            "cell": coordinate,
            "value": _amount_text(value),
            "amount": _amount_text(info.total_amount),
        }
        info.aux_conflicts.append(conflict)
        issues.append(Issue(
            code="AUXILIARY_AMOUNT_CONFLICT",
            message=f"发票页 {sheet} 合计行存在与 T'Price 合计 "
                    f"{_amount_text(info.total_amount) or '（缺）'} 不一致的辅助金额列："
                    f"{coordinate}={_amount_text(value)}，未判定该列业务含义，未采用",
            sources=[_source(filename, sheet, coordinate, total_row)],
            required_action="请人工核对辅助金额列含义与行级单价、精度、公式；"
                            "系统不会自动选择某个金额口径",
        ))
        _check(issues, info, RULE_KIT_INVOICE_AUX, None, False,
               f"{coordinate}={value} vs T'Price合计={info.total_amount}")

    if not allocated_candidate and detail_rows:
        # 公式链不完整但明细行存在未知数值列或未知公式列：辅助金额口径
        # 未判定，显式阻断（绝不静默忽略，也绝不猜测哪列是最终申报价；
        # 无缓存公式同样构成未判定证据，绝不放行）。
        unknown_cols: set = set()
        for row in detail_rows:
            for col in range(1, ws.max_column + 1):
                if col in known_cols:
                    continue
                if to_decimal(ws.cell(row, col).value) is not None \
                        or _is_formula(ws_f, row, col):
                    unknown_cols.add(col)
        if unknown_cols:
            coordinates = ", ".join(
                f"{column_letter(col)}{detail_rows[0]}"
                for col in sorted(unknown_cols))
            issues.append(Issue(
                code="ALLOCATED_FINAL_INSUFFICIENT",
                message=f"发票页 {sheet} 明细行存在未判定口径的辅助数值列"
                        f"（{coordinates} 等），且最终申报价公式链不完整："
                        f"{info.final_chain_reasons}；未采用最终价口径，"
                        "保持阻断",
                sources=[_source(filename, sheet)],
                required_action="请人工确认辅助列含义，或补齐公式链 "
                                "M=L/L总×费用、N=J+M、O=ROUND(N/数量,2)、"
                                "P=数量×O 后重发",
            ))

    # kit_allocated_final_v1 策略评估：受限公式链 + 数值口径全部通过
    # 才启用；证据不足登记 ALLOCATED_FINAL_INSUFFICIENT 阻断（原/最终
    # 总额与差异只在启用后记录，绝不按总额巧合放行）。
    if allocated_candidate and total_row and info.records:
        info.allocated = _evaluate_allocated_final(
            info=info, ws=ws, fee_amount_sum=fee_amount_sum,
            per_row=per_row_final, filename=filename, sheet=sheet,
            issues=issues)
        if info.allocated:
            # 记录字段切换：unit_price 采用最终申报单价 O（ledger H 写最终
            # 单价，总价列保持空）；原 I/J 与 M/N/O/P 全部留痕。
            fu_col = info.final_columns["final_unit_price"]
            fl_col = info.final_columns["final_line_total"]
            fee_col = info.final_columns["fee_allocated"]
            n_col = info.final_columns["amended_line_total"]
            for record in info.records:
                values = info.allocated["rows"].get(record.row_index)
                if not values:
                    continue
                fu = values["final_unit_price"]
                fl = values["final_line_total"]
                fee = values["fee_allocated"]
                amended = values["amended_line_total"]
                original_price = record.fields["unit_price"]
                original_total = record.fields["total_price"]
                qty_fv = record.fields.get("qty")
                net_fv = record.fields.get("net_weight")
                fee_inputs = []
                for index, fee_row in enumerate(info.fee_rows or [], 1):
                    fee_inputs.append({
                        "name": f"fee_line_{index}",
                        "value": fee_row.get("amount"),
                        "unit": "CURRENCY",
                        "source": fee_row.get("source"),
                    })
                total_net_source = None
                if info.total_row and "net_weight" in info.columns:
                    total_net_source = _source(
                        filename, sheet,
                        f"{column_letter(info.columns['net_weight'])}"
                        f"{info.total_row}", info.total_row).to_dict()
                allocation_inputs = [
                    {"name": "original_unit_price",
                     "value": str(original_price.value),
                     "unit": "CURRENCY",
                     "source": original_price.source.to_dict()},
                    {"name": "original_line_total",
                     "value": str(original_total.value),
                     "unit": "CURRENCY",
                     "source": original_total.source.to_dict()},
                    {"name": "qty", "value": str(qty_fv.value)
                     if qty_fv is not None else None,
                     "unit": "UNITS",
                     "source": qty_fv.source.to_dict()
                     if qty_fv is not None else None},
                    {"name": "net_weight", "value": str(net_fv.value)
                     if net_fv is not None else None,
                     "unit": "KG",
                     "source": net_fv.source.to_dict()
                     if net_fv is not None else None},
                    {"name": "total_net",
                     "value": _weight_text(info.total_net),
                     "unit": "KG",
                     "source": total_net_source},
                    {"name": "fee_allocated", "value": str(fee),
                     "unit": "CURRENCY",
                     "source": cell_src(fee_col,
                                        record.row_index).to_dict()},
                    {"name": "amended_line_total", "value": str(amended),
                     "unit": "CURRENCY",
                     "source": cell_src(n_col,
                                        record.row_index).to_dict()},
                    *fee_inputs,
                ]
                allocation_operation = {
                    "rule": ALLOCATED_FINAL_POLICY,
                    "version": ALLOCATED_FINAL_POLICY_VERSION,
                    "expression": ("fee_allocated = fee_total * net_weight / "
                                   "total_net; amended = original_line_total "
                                   "+ fee_allocated; final_unit_price = "
                                   "ROUND(amended / qty, 2); final_line_total "
                                   "= qty * final_unit_price"),
                    "rounding": "ROUND_HALF_UP(2)",
                    "qty_semantics": "total_qty",
                    "fee_once": True,
                }
                record.fields["original_unit_price"] = original_price
                record.fields["original_line_total"] = original_total
                final_price_fv = FieldValue(
                    fu, fu, cell_src(fu_col, record.row_index),
                    inputs=allocation_inputs,
                    operation=allocation_operation)
                record.fields["unit_price"] = final_price_fv
                record.fields["final_unit_price"] = final_price_fv
                record.fields["final_line_total"] = FieldValue(
                    fl, fl, cell_src(fl_col, record.row_index),
                    inputs=allocation_inputs,
                    operation={
                        **allocation_operation,
                        "expression": "final_line_total = qty * "
                                      "final_unit_price",
                    })
                record.fields["fee_allocated"] = FieldValue(
                    fee, fee, cell_src(fee_col, record.row_index),
                    inputs=allocation_inputs,
                    operation={
                        **allocation_operation,
                        "expression": "fee_allocated = fee_total * "
                                      "net_weight / total_net",
                    })
                record.fields["amended_line_total"] = FieldValue(
                    amended, amended, cell_src(n_col, record.row_index),
                    inputs=allocation_inputs,
                    operation={
                        **allocation_operation,
                        "expression": "amended = original_line_total + "
                                      "fee_allocated",
                    })

    info.valid = bool(
        info.structure_ok and info.identity_ok and info.region_ok
        and info.total_row and info.records)
    info.last_row = detail_last
    return info


def _check(issues: list, info, rule: str, record_key, ok: bool,
           detail: str) -> None:
    info.checks.append({
        "rule": rule,
        "record_key": record_key,
        "result": "pass" if ok else "fail",
        "detail": detail,
    })


def _row_issue(issues: list, code: str, part_code: str, field_name: str,
               message: str, filename: str, sheet: str, columns: dict,
               row: int, *, extra_fields: tuple = ()) -> None:
    sources = []
    if field_name in columns:
        sources.append(_source(filename, sheet,
                               f"{column_letter(columns[field_name])}{row}", row))
    for name in extra_fields:
        if name in columns:
            sources.append(_source(filename, sheet,
                                   f"{column_letter(columns[name])}{row}", row))
    issues.append(Issue(
        code=code,
        record_key=part_code,
        field=field_name,
        message=message,
        sources=sources,
        required_action="请核对行级单价/数量/金额/重量后重发",
    ))


def _missing_issue(issues: list, part_code: str, field_name: str,
                   message: str, sources: list) -> None:
    issues.append(Issue(
        code="MISSING_REQUIRED_FIELD",
        record_key=part_code,
        field=field_name,
        message=message,
        sources=sources,
        required_action="请补齐该字段后重发",
    ))


def _price_equal(a: Decimal, b: Decimal) -> bool:
    """金额相等：完全相同，或相对差 < 1e-9（Excel 二进制尾差）。"""
    if not _is_safe_decimal(a) or not _is_safe_decimal(b):
        return False
    if a == b:
        return True
    if a == 0 or b == 0:
        return False
    return abs(a - b) <= max(abs(a), abs(b)) * Decimal("1e-9")


# ---------------------------------------------------------------------------
# 箱单页
# ---------------------------------------------------------------------------


def _parse_packing_sheet(wb_values, wb_formula, filename: str, sheet: str,
                         region: dict, aliases: dict,
                         issues: list) -> _PackingParse:
    info = _PackingParse(filename=filename, sheet=sheet, region=region)
    ws = wb_values[sheet]
    ws_f = wb_formula[sheet]

    fields = ["packing_sets", "packing_packages", "packing_gross_weight"]
    resolution = resolve_columns(ws, fields, aliases, require=fields)
    if resolution.multiple_regions or resolution.missing \
            or resolution.ambiguous or not resolution.header_row:
        issues.append(Issue(
            code="KIT_PACKING_INVALID",
            message=f"箱单 {sheet} 首段表头无法唯一定位："
                    f"缺失={resolution.missing} 多候选={resolution.ambiguous} "
                    f"多表区={resolution.multiple_regions}",
            sources=[_source(filename, sheet)],
            required_action="请确认箱单首段包含唯一的 QTY/Packages/Weight 列",
        ))
        info.valid = info.structure_ok = False
        return info

    info.header_row = resolution.header_row
    info.columns = dict(resolution.columns)
    sets_col = info.columns["packing_sets"]
    pkgs_col = info.columns["packing_packages"]
    gross_col = info.columns["packing_gross_weight"]

    # 先定位后段零件明细表头，用它作为首段 TOTAL 的搜索上界，避免把
    # 后段 TOTAL（净重合计）误当整票毛重合计。
    parts_header, parts_cols_map = _find_header_with_keys(
        ws, ("kitno", "totalqty", "netweight"),
        start_row=resolution.header_row + 1,
        end_row=min(ws.max_row,
                    resolution.header_row + SCAN_ROW_LIMIT - 1))
    parts_header_row = parts_header if parts_header else None
    info.parts_header_row = parts_header_row
    info.parts_columns = {
        "kit_no": parts_cols_map.get("kitno"),
        "total_qty": parts_cols_map.get("totalqty"),
        "net_weight": parts_cols_map.get("netweight"),
        "part_code": parts_cols_map.get("descriptionofgoods"),
        "qty_per_set": parts_cols_map.get("qtyset"),
        "sets": parts_cols_map.get("setqty"),
        "hs_code": parts_cols_map.get("chnhscode"),
        "coo": parts_cols_map.get("coo"),
    } if parts_cols_map else {}

    total_row = _first_total_row(
        ws, resolution.header_row + 1,
        end_row=(parts_header_row - 1) if parts_header_row else None)
    if total_row is None:
        issues.append(Issue(
            code="PACKING_TOTAL_NOT_FOUND",
            message=f"箱单 {sheet} 首段未找到套件合计 TOTAL 行",
            sources=[_source(filename, sheet)],
            required_action="请确认箱单首段存在唯一 TOTAL 行",
        ))
        info.structure_ok = False
    info.total_row = total_row

    region_ok = _check_region_contract(
        region, filename=filename, sheet=sheet,
        header_row=info.header_row, total_row=total_row,
        columns={"sets": sets_col, "packages": pkgs_col,
                 "gross_weight": gross_col}, issues=issues)
    info.region_ok = region_ok

    if total_row is None:
        info.valid = False
        return info

    def src(col: int, row: int) -> Source:
        return _source(filename, sheet, f"{column_letter(col)}{row}", row)

    sets_sum = Decimal("0")
    pkgs_sum = Decimal("0")
    gross_sum = Decimal("0")
    gross_without_tare = Decimal("0")
    tare = None
    tare_row = None

    for row in range(resolution.header_row + 1, total_row):
        sets_value = _read_number(
            ws, ws_f, row, sets_col, filename=filename, sheet=sheet,
            field_name="packing_sets", record_key=None, issues=issues,
            blank_issue=False)
        pkgs_value = _read_number(
            ws, ws_f, row, pkgs_col, filename=filename, sheet=sheet,
            field_name="packing_packages", record_key=None, issues=issues,
            blank_issue=False)
        gross_value = _read_number(
            ws, ws_f, row, gross_col, filename=filename, sheet=sheet,
            field_name="packing_gross_weight", record_key=None, issues=issues,
            blank_issue=False)
        if sets_value is not None:
            sets_sum += sets_value
        if pkgs_value is not None:
            pkgs_sum += pkgs_value
        if gross_value is not None:
            gross_sum += gross_value
            if normalize_header(ws.cell(row, 1).value) != "tareweight":
                gross_without_tare += gross_value
        if normalize_header(ws.cell(row, 1).value) == "tareweight":
            tare = gross_value
            tare_row = row

    info.sets_sum = sets_sum
    info.packages_sum = pkgs_sum
    info.gross_sum = gross_sum
    info.gross_sum_without_tare = gross_without_tare
    info.tare_weight = tare
    info.tare_row = tare_row

    info.sets = _read_number(
        ws, ws_f, total_row, sets_col, filename=filename, sheet=sheet,
        field_name="packing_sets", record_key=None, issues=issues)
    info.packages = _read_number(
        ws, ws_f, total_row, pkgs_col, filename=filename, sheet=sheet,
        field_name="packing_packages", record_key=None, issues=issues)
    info.gross_weight = _read_number(
        ws, ws_f, total_row, gross_col, filename=filename, sheet=sheet,
        field_name="packing_gross_weight", record_key=None, issues=issues)

    checks = []
    if info.sets is not None:
        ok = decimals_close(sets_sum, info.sets, max_dp=MAX_DP_QTY)
        checks.append(("套数", sets_sum, info.sets, ok, sets_col))
    if info.packages is not None:
        ok = decimals_close(pkgs_sum, info.packages, max_dp=MAX_DP_QTY)
        checks.append(("件数", pkgs_sum, info.packages, ok, pkgs_col))
    if info.gross_weight is not None:
        ok = decimals_close(gross_sum, info.gross_weight, max_dp=MAX_DP_WEIGHT)
        checks.append(("毛重", gross_sum, info.gross_weight, ok, gross_col))
        if not ok and tare is not None and info.gross_weight is not None \
                and decimals_close(gross_without_tare, info.gross_weight,
                                   max_dp=MAX_DP_WEIGHT):
            info.tare_included = False
            issues.append(Issue(
                code="TARE_NOT_INCLUDED",
                message=f"箱单 {sheet} 的 TOTAL 毛重 {info.gross_weight} 不包含 "
                        f"TARE WEIGHT {tare}，毛重合计被低估；系统不会自行相加",
                sources=[src(gross_col, total_row)] if tare_row is None else
                        [src(gross_col, total_row), src(gross_col, tare_row)],
                required_action="请核对箱单毛重合计是否包含皮重",
            ))
    for label, summed, total, ok, col in checks:
        _check(issues, info, RULE_KIT_PACKING_TOTALS, None, ok,
               f"首段{label}明细合计{summed} vs TOTAL行{total}")
        if not ok:
            issues.append(Issue(
                code="PACKING_TOTAL_MISMATCH",
                message=f"箱单 {sheet} 首段{label}明细合计 {summed} 与 TOTAL 行 "
                        f"{total} 不一致",
                sources=[src(col, total_row)],
                required_action=f"请核对箱单{label}明细与合计",
            ))

    if tare is not None:
        included = (info.gross_weight is not None
                    and decimals_close(gross_sum, info.gross_weight,
                                       max_dp=MAX_DP_WEIGHT))
        info.tare_included = included
        _check(issues, info, RULE_KIT_PACKING_TARE, None, included,
               f"皮重 {tare} kg 已包含在毛重合计内，不得再加")
    elif info.gross_weight is not None:
        info.tare_included = None

    # 后段零件明细：独立 TOTAL（总数量/净重），只做交叉核对
    if parts_header_row:
        parts_total = _first_total_row(ws, parts_header_row + 1)
        info.parts_total_row = parts_total
        total_qty_col = info.parts_columns.get("total_qty")
        net_col = info.parts_columns.get("net_weight")
        if parts_total is None or not total_qty_col or not net_col:
            issues.append(Issue(
                code="PACKING_PARTS_SECTION_INVALID",
                message=f"箱单 {sheet} 后段零件明细缺少唯一 TOTAL 行或 "
                        "TOTAL QTY/NET WEIGHT 列",
                sources=[_source(filename, sheet)],
                required_action="请确认零件明细表头与合计行完整",
            ))
        else:
            qty_sum = Decimal("0")
            net_sum = Decimal("0")
            parts_rows = 0
            for row in range(parts_header_row + 1, parts_total):
                qty_value = _read_number(
                    ws, ws_f, row, total_qty_col, filename=filename,
                    sheet=sheet, field_name="parts_total_qty",
                    record_key=None, issues=issues, blank_issue=False)
                net_value = _read_number(
                    ws, ws_f, row, net_col, filename=filename,
                    sheet=sheet, field_name="parts_net_weight",
                    record_key=None, issues=issues, blank_issue=False)
                if qty_value is not None:
                    qty_sum += qty_value
                if net_value is not None:
                    net_sum += net_value
                if qty_value is not None or net_value is not None:
                    parts_rows += 1
            info.parts_rows = parts_rows
            info.parts_qty_sum = qty_sum
            info.parts_net_sum = net_sum
            info.parts_total_qty = _read_number(
                ws, ws_f, parts_total, total_qty_col, filename=filename,
                sheet=sheet, field_name="parts_total_qty",
                record_key=None, issues=issues)
            info.parts_net_weight = _read_number(
                ws, ws_f, parts_total, net_col, filename=filename, sheet=sheet,
                field_name="parts_net_weight", record_key=None, issues=issues)
            for label, summed, total, col in (
                    ("零件总数量", qty_sum, info.parts_total_qty, total_qty_col),
                    ("零件净重", net_sum, info.parts_net_weight, net_col)):
                if total is None:
                    continue
                ok = decimals_close(summed, total, max_dp=(
                    MAX_DP_QTY if "数量" in label else MAX_DP_WEIGHT))
                _check(issues, info, RULE_KIT_PACKING_PARTS_TOTAL, None, ok,
                       f"{label}明细合计{summed} vs 后段TOTAL行{total}")
                if not ok:
                    issues.append(Issue(
                        code="PACKING_PARTS_TOTAL_MISMATCH",
                        message=f"箱单 {sheet} 后段 {label} 明细合计 {summed} 与 "
                                f"TOTAL 行 {total} 不一致",
                        sources=[src(col, parts_total)],
                        required_action="请核对零件明细与后段 TOTAL",
                    ))
    else:
        issues.append(Issue(
            code="PACKING_PARTS_SECTION_MISSING",
            message=f"箱单 {sheet} 未定位到后段零件净重区（Kit No/TOTAL QTY/"
                    "NET WEIGHT），无法与发票净重交叉核对",
            sources=[_source(filename, sheet)],
            required_action="请确认箱单包含每套零件明细及 TOTAL 行",
        ))

    info.valid = bool(info.structure_ok and info.region_ok
                      and total_row is not None and info.sets is not None
                      and info.packages is not None
                      and info.gross_weight is not None)
    return info


# ---------------------------------------------------------------------------
# 身份应用表 / BL
# ---------------------------------------------------------------------------


def _parse_application_identity(wb_values, filename: str, sheet: str,
                                region: dict, aliases: dict,
                                issues: list) -> dict:
    """读取 KIT/PO/Order Code/MSO/序列号 应用表，返回身份集合。

    与预览一致：有效行至少需两项身份字段；数据段开始后遇到仅单项字段的
    行视为模板残留并终止扫描，绝不把残留 Order Code 当成本票身份。
    """
    ws = wb_values[sheet]
    keys = ("ordercode", "mso", "machineserialno")
    found = _find_header_with_keys(ws, keys, start_row=1)
    result = {"order_code": set(), "mso": set(), "serial": set(),
              "sheet": sheet, "filename": filename, "header_row": None}
    if found is None:
        return result
    header_row, cols = found
    result["header_row"] = header_row
    order_col = cols.get("ordercode")
    mso_col = cols.get("mso")
    serial_col = cols.get("machineserialno")
    started = False
    limit = min(ws.max_row, header_row + MAX_HEADER_SCAN_ROWS * 2)
    for row in range(header_row + 1, limit + 1):
        values = [ws.cell(row, col).value if col else None
                  for col in (order_col, mso_col, serial_col)]
        filled = [value for value in values if _clean_text(value)]
        if not filled:
            if started:
                break
            continue
        if len(filled) < 2:
            if started:
                # 模板身份尾行残留（P2.5）：数据段之后出现仅单项身份字段的
                # 行，带精确 sheet/cell 定位登记阻断；可由操作者对本行
                # occurrence 做窄范围审查后放行，绝不静默当本票身份。
                residue_col = next(
                    col for col, value in
                    zip((order_col, mso_col, serial_col), values)
                    if _clean_text(value))
                issues.append(Issue(
                    code="TEMPLATE_RESIDUE_ROWS",
                    message=f"应用表 {sheet} 第 {row} 行在身份数据段之后出现"
                            "仅单项身份字段的模板残留行（"
                            f"{ws.cell(row, residue_col).coordinate}="
                            f"{_clean_text(ws.cell(row, residue_col).value)!r}），"
                            "未作为本票身份；请人工确认其为模板尾行残留",
                    sources=[_source(filename, sheet,
                                     ws.cell(row, residue_col).coordinate,
                                     row)],
                    required_action="请确认该行为模板残留（系统不改写任何"
                                    "身份字段），或补齐全套身份字段",
                ))
                break
            continue
        started = True
        if order_col and _clean_text(values[0]):
            result["order_code"].add(_clean_text(values[0]))
        if mso_col and _clean_text(values[1]):
            result["mso"].add(_clean_text(values[1]))
        if serial_col and _clean_text(values[2]):
            result["serial"].add(_clean_text(values[2]))
    return result


def _scan_bl_sheet(wb_values, filename: str, sheet: str,
                   current_invoice_no: Optional[str],
                   issues: list) -> dict:
    """BL 页只核对残留 INVOICE NO.，绝不作为当前发票号来源。"""
    ws = wb_values[sheet]
    checks: list = []
    seen: dict[str, Source] = {}
    for row in range(1, min(ws.max_row, MAX_NOTE_SCAN_ROWS) + 1):
        for col in range(1, min(ws.max_column, 16) + 1):
            value = ws.cell(row, col).value
            if not isinstance(value, str) or "INVOICE" not in value.upper():
                continue
            match = INVOICE_NO_RE.search(value.replace("\n", " "))
            if match:
                number = match.group(1).strip()
                seen.setdefault(number, _source(
                    filename, sheet, ws.cell(row, col).coordinate, row))
    stale = []
    if current_invoice_no:
        for number, source in seen.items():
            if number == current_invoice_no:
                _check_bl(checks, True,
                          f"BL 发票号 {number} 与当前发票一致")
                continue
            stale.append(number)
            issues.append(Issue(
                code="STALE_BL_INVOICE",
                message=f"BL 页 {sheet} 出现与本次发票 {current_invoice_no} 不同的票号 "
                        f"{number}（疑似旧模板残留），未作为当前发票号来源",
                sources=[source],
                required_action="请人工确认 BL 页票号为旧模板残留；系统不据此改票号",
            ))
            _check_bl(checks, False,
                      f"BL 发票号 {number} 与当前发票 {current_invoice_no} 不一致")
    return {"filename": filename, "sheet": sheet,
            "invoice_nos": sorted(seen), "stale": sorted(stale),
            "checks": checks}


def _check_bl(checks: list, ok: bool, detail: str) -> None:
    checks.append({"rule": RULE_KIT_BL_INVOICE,
                   "record_key": None,
                   "result": "pass" if ok else "fail",
                   "detail": detail})


def _discover_bl_sheets(wb_values, aliases: dict) -> list:
    names = []
    for name in wb_values.sheetnames:
        ws = wb_values[name]
        normalized = normalize_header(name)
        if normalized in ("bl", "billoflading"):
            names.append(name)
            continue
        for row in range(1, min(ws.max_row, 12) + 1):
            hit = False
            for col in range(1, min(ws.max_column, 8) + 1):
                value = ws.cell(row, col).value
                if isinstance(value, str) and "BILL" in value.upper() \
                        and "LADING" in value.upper():
                    names.append(name)
                    hit = True
                    break
            if hit:
                break
    return names


# ---------------------------------------------------------------------------
# 两页发票逐行比较
# ---------------------------------------------------------------------------


def _record_sort_key(record: dict) -> tuple:
    return (
        record.get("part_code") or "",
        _amount_text(record.get("total_price")) or "",
        _weight_text(record.get("net_weight")) or "",
        _qty_text(record.get("qty")) or "",
        record.get("coo") or "",
        record.get("hs_code") or "",
        record.get("spec") or "",
    )


def _values_agree(record_a: dict, record_b: dict, field_name: str) -> bool:
    a = record_a.get(field_name)
    b = record_b.get(field_name)
    if isinstance(a, Decimal) and isinstance(b, Decimal):
        if field_name in ("unit_price", "total_price",
                          "original_unit_price", "original_line_total",
                          "final_unit_price", "final_line_total",
                          "fee_allocated"):
            return _price_equal(a, b)
        if field_name in ("qty", "qty_per_set", "sets"):
            return decimals_close(a, b, max_dp=MAX_DP_QTY)
        return decimals_close(a, b, max_dp=MAX_DP_WEIGHT)
    return _clean_text(a) == _clean_text(b)


def _compare_invoice_parses(left: _InvoiceParse,
                            right: _InvoiceParse) -> tuple:
    """返回 (agree, details)。逐行逐业务字段比较，不做任何口径选择。

    单价/金额按**原值口径**比较：allocated 页的 unit_price/total_price 已
    切换为最终申报价 O/P，跨页一致性必须对齐原 I/J（original_* 缺失时
    即原值）。最终申报价列只在**双方都有**时才比较——单列存在不构成跨页
    冲突，由该页自身的 kit_allocated_final_v1 策略评估独立核对。
    """
    def _orig(record: dict, name: str):
        original = record.get(f"original_{name}")
        return original if original is not None else record.get(name)

    details = []
    if _clean_text(left.invoice_no) != _clean_text(right.invoice_no):
        details.append({"field": "invoice_no",
                        "values": {left.sheet: left.invoice_no,
                                   right.sheet: right.invoice_no}})
    for name, a, b in (
            ("total_amount", left.total_amount, right.total_amount),
            ("total_net", left.total_net, right.total_net)):
        if a is None or b is None or not (
                _price_equal(a, b) if name == "total_amount"
                else decimals_close(a, b, max_dp=MAX_DP_WEIGHT)):
            details.append({"field": name,
                            "values": {left.sheet: _amount_text(a),
                                       right.sheet: _amount_text(b)}})
    left_records = sorted(left.business_records(), key=_record_sort_key)
    right_records = sorted(right.business_records(), key=_record_sort_key)
    if len(left_records) != len(right_records):
        details.append({"field": "record_count",
                        "values": {left.sheet: len(left_records),
                                   right.sheet: len(right_records)}})
    compare_fields = ("part_code", "kit_no", "qty_per_set", "sets", "qty",
                      "unit_price", "total_price", "unit_weight",
                      "net_weight", "coo", "hs_code", "product_name",
                      "spec", "description")
    final_fields = ("final_unit_price", "final_line_total", "fee_allocated")
    for index, (record_a, record_b) in enumerate(
            zip(left_records, right_records)):
        if record_a.get("part_code") != record_b.get("part_code"):
            details.append({
                "field": "part_code",
                "values": {left.sheet: record_a.get("part_code"),
                           right.sheet: record_b.get("part_code")},
            })
            continue
        for field_name in compare_fields:
            if field_name in ("unit_price", "total_price"):
                a_value, b_value = _orig(record_a, field_name), \
                    _orig(record_b, field_name)
                if a_value is None and b_value is None:
                    continue
                if a_value is None or b_value is None or not _price_equal(
                        a_value, b_value):
                    details.append({
                        "field": field_name,
                        "part_code": record_a.get("part_code"),
                        "values": {
                            left.sheet: _display_business_value(a_value),
                            right.sheet: _display_business_value(b_value),
                        },
                    })
                continue
            if not _values_agree(record_a, record_b, field_name):
                details.append({
                    "field": field_name,
                    "part_code": record_a.get("part_code"),
                    "values": {
                        left.sheet: _display_business_value(
                            record_a.get(field_name)),
                        right.sheet: _display_business_value(
                            record_b.get(field_name)),
                    },
                })
        for field_name in final_fields:
            a_value = record_a.get(field_name)
            b_value = record_b.get(field_name)
            if a_value is None or b_value is None:
                continue  # 单列存在由该页策略评估独立核对
            if not _price_equal(a_value, b_value):
                details.append({
                    "field": field_name,
                    "part_code": record_a.get("part_code"),
                    "values": {
                        left.sheet: _display_business_value(a_value),
                        right.sheet: _display_business_value(b_value),
                    },
                })
    left_fees = sorted((fee.get("amount") or "") for fee in left.fee_rows)
    right_fees = sorted((fee.get("amount") or "") for fee in right.fee_rows)
    if left_fees != right_fees:
        details.append({"field": "fee_rows",
                        "values": {left.sheet: left_fees,
                                   right.sheet: right_fees}})
    return (not details), details[:20]


def _compare_role_bound_invoices(
        price_info: _InvoiceParse, decl_info: _InvoiceParse,
        confirmed_price_conflict_rows=None) -> tuple:
    """双发票页来源角色绑定（kit_dual_invoice_allocated_final_v1）的严格
    跨页核对：返回 (agree, details, conflict_sources, resolved_rows)。

    - ``price_info``：价格页（O/P 最终申报价链全部通过，allocated 非 None）；
    - ``decl_info``：申报要素页（只提供 spec；不得再含费用行，费用只计一次）。
    - **F-1 同一物理记录序列**：直接对 ``price_info.records`` 与
      ``decl_info.records`` 做长度检查（不等即记录 ``record_count`` 差异）
      后 ``zip`` 原始 ``PartRecord`` 序列，在循环体内才对每对记录调共享
      helper ``_record_business_dict`` 投影比对——跨页比对与后续
      ``spec`` 替换严格作用在同一物理 ``records`` 序列上（绝不按料号重排，
      不受费用行等非商品行错位影响）。
    - **绝不豁免**：invoice_no / total_net / 记录数不等 / 申报页费用行 /
      ``decl_info.amount_consistent is not True`` / 价格页 allocated 缺失
      （主入口在调用本函数前已 fail-closed），以及**任意行（含已确认行）
      上的全部 11 个 identity_fields**（part_code/kit_no/qty_per_set/sets/
      qty/unit_weight/net_weight/coo/hs_code/product_name/description）。
    - **默认关闭窄豁免（A2 第六批）**：仅当
      ``confirmed_price_conflict_rows`` 提供该票用户逐行确认，且该行存在
      最终价差异（申报页 I/J ≠ 价格页 O/P）且同时满足全部 4 条时才豁免
      该行的最终价差异并记入 ``resolved_rows``：
      1. ``decl_rec.row_index == price_rec.row_index``；
      2. 该行 4 个值（price.final_unit_price/final_line_total、
         decl.unit_price/total_price）全部为非 None 有效数字
         （``_is_safe_decimal``，绝不豁免缺失/非法数值）；
      3. 实际价格页单价/行总价坐标（大写）精确等于 ``entry["price_cells"]``；
      4. 实际申报页单价/行总价坐标（大写）精确等于
         ``entry["declaration_cells"]``。
      4 条任一不满足（或未命中确认）：照旧全部记入 ``details`` 与精确
      ``conflict_sources``（fail-closed）。无最终价差异的行绝不写入
      ``resolved_rows``。
    - **陈旧/未命中确认行阻断**：循环结束后若 ``confirmed_by_row`` 非空且
      与实际 ``resolved_rows`` 行集合不一致（例如确认了实际两页已相等的
      行或不存在的行号），追加
      ``confirmed_price_conflict_rows_unmatched`` 差异并补充两页 sheet 级
      source，强制 fail-closed。
    - ``conflict_sources``：行级差异对应的精确单元格 ``Source``（去重、
      有界保留前 40 个；供脱敏诊断摘要抽取行号/格坐标，不泄漏任何值）；
      无细胞级差异（仅整页级 ``invoice_no``/``total_net``/``fee_rows``/
      ``record_count`` 差异）时回退两页 sheet 级 ``Source``。
    """
    details: list = []
    conflict_sources: list = []
    resolved_rows: dict = {}
    # ``confirmed_price_conflict_rows`` 既可能是确认对象（含 ``rows`` 列表），
    # 也可能是裸的条目列表；两者都按行号建立索引，非法形态直接视为无豁免。
    if isinstance(confirmed_price_conflict_rows, dict):
        row_entries = confirmed_price_conflict_rows.get("rows")
        row_entries = row_entries if isinstance(row_entries, list) else []
    elif isinstance(confirmed_price_conflict_rows, (list, tuple)):
        row_entries = list(confirmed_price_conflict_rows)
    else:
        row_entries = []
    confirmed_by_row: dict = {}
    for entry in row_entries:
        if isinstance(entry, dict):
            row = entry.get("row")
            if isinstance(row, int) and not isinstance(row, bool) and row > 0:
                confirmed_by_row[row] = entry

    def _add_source(source: Optional[Source]) -> None:
        if source is not None and source not in conflict_sources \
                and len(conflict_sources) < 40:
            conflict_sources.append(source)

    def _field_source(record: PartRecord, field_name: str,
                      info: _InvoiceParse) -> Source:
        field_value = record.fields.get(field_name)
        source = field_value.source if field_value is not None else None
        if source is None:
            source = _source(info.filename, info.sheet)
        return source

    if _clean_text(price_info.invoice_no) != _clean_text(decl_info.invoice_no):
        details.append({"field": "invoice_no",
                        "values": {price_info.sheet: price_info.invoice_no,
                                   decl_info.sheet: decl_info.invoice_no}})
    if price_info.total_net is None or decl_info.total_net is None or not (
            decimals_close(price_info.total_net, decl_info.total_net,
                           max_dp=MAX_DP_WEIGHT)):
        details.append({"field": "total_net",
                        "values": {
                            price_info.sheet: _weight_text(price_info.total_net),
                            decl_info.sheet: _weight_text(decl_info.total_net)}})
    # F-1：长度检查直接作用在物理 records 序列上（不等即记差异，仍 zip
    # 截断比对可见行，绝不猜测对齐）。
    if len(price_info.records) != len(decl_info.records):
        details.append({"field": "record_count",
                        "values": {price_info.sheet: len(price_info.records),
                                   decl_info.sheet: len(decl_info.records)}})
    if decl_info.fee_rows:
        # 申报页不得再含费用行：费用已由价格页 kit_allocated_final_v1 平摊
        # 进最终单价（O/P），申报页再计费用即双算。
        details.append({
            "field": "fee_rows",
            "values": {
                price_info.sheet: [fee.get("amount")
                                   for fee in price_info.fee_rows],
                decl_info.sheet: [fee.get("amount")
                                  for fee in decl_info.fee_rows]}})
    if decl_info.amount_consistent is not True:
        details.append({"field": "amount_consistent",
                        "values": {
                            price_info.sheet: price_info.amount_consistent,
                            decl_info.sheet: decl_info.amount_consistent}})
    identity_fields = ("part_code", "kit_no", "qty_per_set", "sets", "qty",
                       "unit_weight", "net_weight", "coo", "hs_code",
                       "product_name", "description")
    final_price_fields = (("final_unit_price", "unit_price"),
                          ("final_line_total", "total_price"))
    for price_rec, decl_rec in zip(price_info.records, decl_info.records):
        # F-1：循环体内才对每对原始 PartRecord 做共享投影，保证与后续
        # spec 替换严格同一物理 records 序列。
        price_business = _record_business_dict(price_rec)
        decl_business = _record_business_dict(decl_rec)
        part_code = price_business.get("part_code")
        row = price_rec.row_index
        for field_name in identity_fields:
            # 绝不豁免：已确认差价行上的身份字段漂移照旧阻断。
            if not _values_agree(price_business, decl_business, field_name):
                details.append({
                    "field": field_name,
                    "part_code": part_code,
                    "row": row,
                    "values": {
                        price_info.sheet: _display_business_value(
                            price_business.get(field_name)),
                        decl_info.sheet: _display_business_value(
                            decl_business.get(field_name))},
                })
                _add_source(_field_source(price_rec, field_name, price_info))
                _add_source(_field_source(decl_rec, field_name, decl_info))
        # spec 明确由申报页提供：两页 spec 不同不构成冲突（上方 identity
        # 字段不含 spec）。最终价护栏逐行核对 decl I/J == price O/P。
        row_price_diffs = []
        for field_name, decl_field in final_price_fields:
            price_value = price_business.get(field_name)
            decl_value = decl_business.get(decl_field)
            if price_value is None or decl_value is None \
                    or not _price_equal(price_value, decl_value):
                row_price_diffs.append(
                    (field_name, decl_field, price_value, decl_value))
        if not row_price_diffs:
            # 无最终价差异：绝不写入 resolved_rows（确认了实际相等行的
            # 陈旧确认由循环后的 unmatched 阻断处理）。
            continue
        entry = confirmed_by_row.get(row)
        resolved = False
        if entry is not None and decl_rec.row_index == price_rec.row_index:
            price_fv_u = price_rec.fields.get("final_unit_price")
            price_fv_t = price_rec.fields.get("final_line_total")
            decl_fv_u = decl_rec.fields.get("unit_price")
            decl_fv_t = decl_rec.fields.get("total_price")
            price_cells = {
                str((fv.source.cell if fv is not None and fv.source else "")
                    or "").strip().upper()
                for fv in (price_fv_u, price_fv_t)}
            decl_cells = {
                str((fv.source.cell if fv is not None and fv.source else "")
                    or "").strip().upper()
                for fv in (decl_fv_u, decl_fv_t)}
            four_values = (price_business.get("final_unit_price"),
                           price_business.get("final_line_total"),
                           decl_business.get("unit_price"),
                           decl_business.get("total_price"))
            if (all(value is not None and _is_safe_decimal(value)
                    for value in four_values)
                    and price_cells == set(entry.get("price_cells") or ())
                    and decl_cells == set(entry.get("declaration_cells") or ())
                    and all(price_cells) and all(decl_cells)):
                resolved = True
                resolved_rows[row] = {
                    "row": row,
                    "price_cells": sorted(price_cells),
                    "declaration_cells": sorted(decl_cells),
                }
        if resolved:
            # 窄豁免：该行最终价差异不记入 details/conflict_sources。
            continue
        for field_name, decl_field, price_value, decl_value in row_price_diffs:
            details.append({
                "field": field_name,
                "part_code": part_code,
                "row": row,
                "values": {
                    price_info.sheet: _display_business_value(price_value),
                    decl_info.sheet: _display_business_value(decl_value)},
            })
            _add_source(_field_source(price_rec, field_name, price_info))
            _add_source(_field_source(decl_rec, decl_field, decl_info))
    if confirmed_by_row \
            and set(resolved_rows.keys()) != set(confirmed_by_row.keys()):
        # 陈旧/未命中确认（确认了实际两页已相等的行或不存在的行号）：
        # 强制 fail-closed，绝不让确认静默落空。
        details.append({
            "field": "confirmed_price_conflict_rows_unmatched",
            "rows": sorted(set(confirmed_by_row) - set(resolved_rows))})
        _add_source(_source(price_info.filename, price_info.sheet))
        _add_source(_source(decl_info.filename, decl_info.sheet))
    if not conflict_sources:
        # 仅整页级差异（invoice_no/total_net/fee_rows/record_count 等）：
        # 无细胞级差异可抽取，回退两页 sheet 级 Source。
        conflict_sources = [_source(info.filename, info.sheet)
                            for info in (price_info, decl_info)]
    return (not details), details[:20], conflict_sources[:40], resolved_rows


def _display_business_value(value):
    if isinstance(value, Decimal):
        return _amount_text(value)
    return value


# ---------------------------------------------------------------------------
# 候选事实核对（只核对，不填充）
# ---------------------------------------------------------------------------


def _fact_agrees(name: str, candidate_value: Decimal,
                 parsed_value: Decimal) -> bool:
    if not _is_safe_decimal(candidate_value) \
            or not _is_safe_decimal(parsed_value):
        return False
    if name == "amount":
        return _price_equal(candidate_value, parsed_value)
    if name in ("qty", "packages", "sets"):
        return decimals_close(candidate_value, parsed_value, max_dp=MAX_DP_QTY)
    return decimals_close(candidate_value, parsed_value, max_dp=MAX_DP_WEIGHT)


def _check_candidate_facts(candidate: dict, parsed: dict,
                           layout: dict, issues: list) -> None:
    facts = candidate.get("facts") if isinstance(candidate, dict) else None
    if not isinstance(facts, dict):
        return
    checks = layout.setdefault("checks", [])
    for name in ("amount", "qty", "net_weight", "gross_weight",
                 "packages", "sets", "tare_weight"):
        fact = facts.get(name)
        if not isinstance(fact, dict):
            continue
        if fact.get("conflict"):
            variants = fact.get("variants")
            first_variant = (variants[0] if isinstance(variants, list)
                             and variants and isinstance(variants[0], dict)
                             else {})
            issues.append(Issue(
                code="CANDIDATE_FACT_CONFLICT",
                message=f"已确认候选自身的 {name} 事实存在多个不一致取值，"
                        "不能作为本票核对基准",
                sources=[source for source in
                         (_source_from_dict(item)
                          for item in first_variant.get("sources", []))
                         if source is not None],
                required_action="请重新确认本票事实版本",
            ))
            continue
        fact_sources = [source for source in
                        (_source_from_dict(item)
                         for item in fact.get("sources") or [])
                        if source is not None]
        candidate_value = _checked_decimal(
            fact.get("value"), issues=issues, field_name=name,
            record_key=None,
            source=fact_sources[0] if fact_sources else None,
            blank_issue=False)
        parsed_value = parsed.get(name)
        if candidate_value is None or parsed_value is None:
            continue
        ok = _fact_agrees(name, candidate_value, parsed_value)
        checks.append({
            "rule": RULE_KIT_FACT,
            "record_key": None,
            "result": "pass" if ok else "fail",
            "detail": f"候选确认 {name}={candidate_value} vs 正式读取 {parsed_value}",
        })
        if not ok:
            issues.append(Issue(
                code="CONFIRMED_FACT_DRIFT",
                message=f"已确认候选 {name}={candidate_value} 与正式读取工作簿的 "
                        f"{parsed_value} 不一致；未用预览值覆盖明细",
                sources=fact_sources,
                required_action="请重新确认本票（附件或内容已变化）",
            ))


def _validate_mail_row_numbers(mail_rows: list, issues: list) -> None:
    """正文行数值安全校验（只校验，不取数）。

    Health Care Kit 明细只从工作簿读取；但 confirmed_input.mail_rows 也是
    本票受确认的输入，若夹带 NaN/Infinity/极端指数，必须在进入任何后续
    比较前如实阻断，而不是等下游量化/容差处理时才抛技术异常。
    """
    for index, row in enumerate(mail_rows):
        if not isinstance(row, dict):
            continue
        fields = row.get("fields")
        if not isinstance(fields, dict):
            continue
        for name, value in fields.items():
            if name not in _MAIL_NUMERIC_FIELDS:
                continue
            if value is None or (isinstance(value, str) and not value.strip()):
                continue
            if isinstance(value, str) and not _MAIL_NUMERIC_RE.fullmatch(
                    value.strip()):
                # 非数值文本（如 "1 SET"/"N/A"）不属于受控数值字段，忽略；
                # 本模块从不把它当作配件明细。
                continue
            source = Source(
                type="mail_html",
                message_id=row.get("message_id"),
                table_index=row.get("table_index"),
                row=row.get("row"),
                detail=f"正文行 fields.{name}（第 {index + 1} 行）",
            )
            _checked_decimal(value, issues=issues, field_name=name,
                             record_key=None, source=source,
                             blank_issue=False)


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------


def _readonly_computed_baseline_evidence(invoice_infos, chosen_invoice,
                                         invoice_conflict,
                                         common_amount) -> Optional[dict]:
    """两页一致票面合计路径的只读结构化存证（绝不采用、绝不放行）。

    仅当全部下列条件成立才产出证据块（否则返回 None，报告与现行完全一致）：
    - 多张发票页逐业务字段一致（无 invoice_conflict，已选定代表页），且
      每页票面合计非空、相互一致（common_amount）；
    - 代表页已按既有算法算得行级 M/N/O/P、其余核算全过，唯一剩余阻断为
      该页票面合计与计算基准不一致（allocated_evidence_pending 暂挂）；
      其余页可以是未定位公式链的纯数值副本（其逐行业务内容与费用行已与
      代表页核对一致，不单独构成计算基准）；
    - 所有暂挂页的计算基准完全一致，且多页一致票面合计确实不同于基准。

    产出的块只读：status 仍 waiting_input、零产物、INVOICE_AMOUNT_TOTAL_
    MISMATCH / ALLOCATED_FINAL_INSUFFICIENT 语义不变、allocated_final 仍
    为 None、无 accept_exception、绝不回写票面承载格。单页票面矛盾、
    公式/缓存/身份矛盾一律不产出（无可采信例外）。
    """
    if invoice_conflict or chosen_invoice is None:
        return None
    if len(invoice_infos) < 2 or common_amount is None:
        return None
    if any(info.total_amount is None
           or not _price_equal(info.total_amount, common_amount)
           for info in invoice_infos):
        return None
    first = chosen_invoice.allocated_evidence_pending
    if first is None:
        return None
    stashed = [info.allocated_evidence_pending
               for info in invoice_infos
               if info.allocated_evidence_pending is not None]
    identity_keys = ("original_total", "fee_total", "final_total",
                     "rounding_difference", "computed_basis")
    if any(item[key] != first[key] for key in identity_keys
           for item in stashed):
        return None
    basis = Decimal(first["computed_basis"])
    if _price_equal(common_amount, basis):
        return None
    face = common_amount
    final = Decimal(first["final_total"])
    return {
        "kind": "readonly_computed_baseline",
        "basis_rule": f"{first['policy']}_v{first['policy_version']}",
        "face_total": _amount_text(face),
        "computed_basis": _amount_text(basis),
        "original_total": first["original_total"],
        "fee_total": first["fee_total"],
        "final_total": first["final_total"],
        "rounding_difference": first["rounding_difference"],
        "rounding_mode": first["rounding_mode"],
        "qty_semantics": first["qty_semantics"],
        "named_differences": {
            "face_vs_computed_basis": _amount_text(face - basis),
            "computed_basis_vs_final": _amount_text(basis - final),
            "face_vs_final": _amount_text(face - final),
        },
        "rows": first["rows"],
        "pages": [{"filename": info.filename, "sheet": info.sheet,
                   "face_total": _amount_text(info.total_amount),
                   "computed_basis": (
                       info.allocated_evidence_pending["computed_basis"]
                       if info.allocated_evidence_pending is not None
                       else None),
                   "final_chain": (
                       "located" if info.allocated_evidence_pending is not None
                       else "not_located_value_only_page")}
                  for info in invoice_infos],
        "readonly": True,
        "accept_exception": None,
        "effect": "无：status 仍 waiting_input、零产物；阻断码与 "
                  "allocated_final=None 不变；只读存证，不构成采用或放行",
    }


def parse_confirmed_kit_sources(sources: list[dict], candidate: dict,
                                mail_rows: list[dict],
                                aliases=None) -> PartsParseResult:
    """按可信快照的已确认来源解析一票 Health Care Kit 配件。

    参数
    ----
    sources:
        本票资产列表，元素至少含 ``path``/``filename``，建议含 ``sha256``。
        只接受与 ``candidate.source_refs`` 对齐的资产；额外资产拒绝。
    candidate:
        已确认候选（candidate_id/identity/source_refs/regions/facts）。
        ``source_refs[].regions`` 是唯一区域依据；不使用 preview 的总数当明细。
    mail_rows:
        本票正文行（快照深拷贝）。配件明细只从工作簿读取，本函数不据此
        填充任何行；仅校验类型并记录数量。
    aliases:
        调用方追加的表头别名（与现有 merged_aliases 语义一致，只追加）。
    """
    result = PartsParseResult()
    issues: list = result.issues
    layout = result.layout
    layout.setdefault("checks", [])
    layout["schema_version"] = 1
    layout["mail_rows_count"] = len(mail_rows) if isinstance(mail_rows, list) else 0
    if not isinstance(candidate, dict):
        issues.append(Issue(
            code="CANDIDATE_INVALID",
            message="已确认候选不是对象，不能解析",
            required_action="请重新确认本票并生成可信快照",
        ))
        return result
    if not isinstance(mail_rows, list):
        issues.append(Issue(
            code="MAIL_ROWS_INVALID",
            message="mail_rows 不是列表，已拒绝；配件明细仍只从工作簿读取",
            required_action="请重新确认本票并生成可信快照",
        ))
    else:
        _validate_mail_row_numbers(mail_rows, issues)

    alias_map = _kit_aliases(aliases)
    result.aliases = alias_map

    # 双发票页来源角色绑定：与 app/core 门禁同一共享纯校验再核验一次
    # （绝不信任请求自报状态）；无效绑定在发票选择阶段 fail-closed。
    role_binding_error = None
    role_binding = None
    if candidate.get("invoice_source_roles") is not None:
        try:
            role_binding = validate_invoice_source_roles(candidate)
        except ValueError as exc:
            role_binding_error = str(exc)

    identity = candidate.get("identity") if isinstance(
        candidate.get("identity"), dict) else {}
    expected_invoice_nos = {
        _clean_text(value) for value in _identity_values(
            identity.get("invoice_no")) if _clean_text(value)}
    if len(expected_invoice_nos) > 1:
        issues.append(Issue(
            code="CANDIDATE_IDENTITY_CONFLICT",
            message=f"已确认候选自身存在多个发票号 {sorted(expected_invoice_nos)}，"
                    "不能自动选择",
            required_action="请重新确认本票唯一发票号",
        ))

    refs = _normalise_refs(candidate, issues)
    if not refs:
        return result
    matched = _normalise_sources(sources, refs, issues)
    if not matched:
        return result

    loaded = []
    for item in matched:
        path = Path(item["path"])
        if path.suffix.lower() not in SUPPORTED_SUFFIXES:
            issues.append(Issue(
                code="UNSUPPORTED_FILE",
                message=f"附件 {item['filename']} 不是 xlsx/xls，无法解析",
                sources=[_source(item["filename"])],
                required_action="请提供未加密的 xlsx 或 xls 附件",
            ))
            continue
        try:
            wb_values, wb_formula = load_workbook_pair(str(path))
        except WorkbookDependencyError as exc:
            issues.append(Issue(
                code="WORKBOOK_DEPENDENCY",
                message=f"附件 {item['filename']} 已收到，但运行环境缺少解析组件：{exc}",
                sources=[_source(item["filename"])],
                required_action="附件无需重发；请联系维护人员安装缺失组件",
            ))
            continue
        except UnsupportedSourceError as exc:
            issues.append(Issue(
                code="UNSUPPORTED_FILE",
                message=str(exc),
                sources=[_source(item["filename"])],
                required_action="请提供未加密、未损坏的 xlsx 或 xls 附件",
            ))
            continue
        except Exception as exc:  # 未知读取错误：保留有限信息，不伪装成功
            issues.append(Issue(
                code="UNSUPPORTED_FILE",
                message=f"附件 {item['filename']} 读取失败：{type(exc).__name__}",
                sources=[_source(item["filename"])],
                required_action="请提供未加密、未损坏的 xlsx 或 xls 附件",
            ))
            continue
        regions = item["ref"].get("regions") or []
        source_regions = item["source"].get("regions")
        if not regions and isinstance(source_regions, list):
            # 快照资产也保存了 regions；仅当 candidate 未给出时兜底使用
            regions = source_regions
        item["regions"] = []
        for index, region in enumerate(regions or []):
            if not isinstance(region, dict):
                issues.append(Issue(
                    code="CONFIRMED_REGION_INVALID",
                    message=f"资产 {item['filename']} 的 regions[{index}] 不是对象",
                    sources=[_source(item["filename"])],
                    required_action="请重新确认本票并生成可信快照",
                ))
                continue
            role = str(region.get("role") or "").strip()
            # sheet 名允许有尾随空格（真实模板 "Invoice " 即如此），不能 strip
            sheet = str(region.get("sheet") or "")
            if not role or not sheet:
                issues.append(Issue(
                    code="CONFIRMED_REGION_INVALID",
                    message=f"资产 {item['filename']} 的 regions[{index}] 缺少 "
                            "role/sheet",
                    sources=[_source(item["filename"])],
                    required_action="请重新确认本票并生成可信快照",
                ))
                continue
            item["regions"].append({"role": role, "sheet": sheet, "raw": region})
        if not item["regions"]:
            if _sheet_has_kit_structure(wb_values, alias_map):
                issues.append(Issue(
                    code="CONFIRMED_REGION_MISSING",
                    message=f"资产 {item['filename']} 含 Health Care Kit 结构，但已确认"
                            "候选未给出任何区域；不能自行选择 sheet",
                    sources=[_source(item["filename"])],
                    required_action="请重新确认本票区域后重试",
                ))
        loaded.append({**item, "wb_values": wb_values,
                       "wb_formula": wb_formula})

    invoice_infos: list = []
    packing_infos: list = []
    application_regions: list = []
    bl_sheets: list = []
    processed_roles: set = set()

    for item in loaded:
        wb_values = item["wb_values"]
        wb_formula = item["wb_formula"]
        for entry in item["regions"]:
            role = entry["role"]
            sheet = entry["sheet"]
            if role not in (ROLE_INVOICE, ROLE_PACKING, ROLE_APPLICATION,
                            ROLE_BL):
                continue
            if sheet not in wb_values.sheetnames:
                issues.append(Issue(
                    code="CONFIRMED_REGION_MISSING",
                    message=f"已确认区域 {sheet} 在资产 {item['filename']} 中不存在，"
                            "不能按其他 sheet 替代",
                    sources=[_source(item["filename"])],
                    required_action="请重新确认本票区域后重试",
                ))
                continue
            key = (item["filename"], sheet, role)
            if key in processed_roles:
                continue
            processed_roles.add(key)
            if role == ROLE_INVOICE:
                invoice_infos.append(_parse_invoice_sheet(
                    wb_values, wb_formula, item["filename"], sheet,
                    entry["raw"], alias_map, issues, expected_invoice_nos))
            elif role == ROLE_PACKING:
                packing_infos.append(_parse_packing_sheet(
                    wb_values, wb_formula, item["filename"], sheet,
                    entry["raw"], alias_map, issues))
            elif role == ROLE_APPLICATION:
                application_regions.append(
                    (wb_values, item["filename"], sheet, entry["raw"]))
            elif role == ROLE_BL:
                bl_sheets.append((wb_values, item["filename"], sheet))

    # 已确认 BL 区域之外，仍做结构识别：BL 可能被人工区域漏掉，旧票号
    # 必须可见，但绝不把 BL 当发票号来源。
    confirmed_bl_keys = {(filename, sheet)
                         for _wb, filename, sheet in bl_sheets}
    for item in loaded:
        for sheet in _discover_bl_sheets(item["wb_values"], alias_map):
            key = (item["filename"], sheet)
            if key in confirmed_bl_keys:
                continue
            bl_sheets.append((item["wb_values"], item["filename"], sheet))
            confirmed_bl_keys.add(key)

    # ---- 发票页：唯一/一致才采用；不一致报告冲突，不选口径 ----
    common_invoice_no = None
    chosen_invoice: Optional[_InvoiceParse] = None
    decl_invoice: Optional[_InvoiceParse] = None
    applied_role_binding: Optional[dict] = None
    invoice_conflict = False
    if not invoice_infos:
        issues.append(Issue(
            code="CONFIRMED_REGION_MISSING",
            message="已确认本票区域中没有可用的 Health Care Kit 发票页",
            required_action="请重新确认本票发票区域后重试",
        ))
    elif role_binding is not None or role_binding_error is not None:
        # A2 双发票页来源角色绑定（kit_dual_invoice_allocated_final_v1）：
        # 价格页提供 kit_allocated_final_v1 最终申报价（O/P），申报要素页
        # 只提供 spec 且不得再含费用行；跨页核对零差异才采用（价格页记录
        # + 申报页 spec）。任何不符一律 fail-closed（零记录，绝不静默选页）。
        def _block_role_bound(message: str) -> None:
            nonlocal invoice_conflict
            invoice_conflict = True
            issues.append(Issue(
                code="INVOICE_SHEET_CONFLICT",
                message=message + "；fail-closed，未采用任何发票页",
                sources=[_source(info.filename, info.sheet)
                         for info in invoice_infos],
                required_action="请人工核对双发票页内容，或重新登记有效的"
                                "来源角色绑定",
            ))
            _check(issues, invoice_infos[0], RULE_KIT_INVOICE_SHEETS_AGREE,
                   None, False, message)

        if role_binding_error is not None:
            _block_role_bound(f"发票来源角色绑定无效：{role_binding_error}")
        else:
            asset_sha = next(
                (item["sha256"] for item in matched
                 if item["filename"] == role_binding["filename"]), None)
            if asset_sha != role_binding["source_sha256"]:
                _block_role_bound(
                    "发票来源角色绑定的 source_sha256 与已加载实际资产哈希"
                    "不符（拒绝换资产/伪造绑定）")
            else:
                price_info = next(
                    (info for info in invoice_infos
                     if info.filename == role_binding["filename"]
                     and info.sheet == role_binding["price_sheet"]), None)
                decl_info = next(
                    (info for info in invoice_infos
                     if info.filename == role_binding["filename"]
                     and info.sheet == role_binding["declaration_sheet"]),
                    None)
                if len(invoice_infos) != 2 \
                        or not all(info.valid for info in invoice_infos) \
                        or price_info is None or decl_info is None:
                    _block_role_bound(
                        f"角色绑定要求恰好两张有效发票页且分别命中 "
                        f"{role_binding['filename']!r}/"
                        f"{role_binding['price_sheet']!r} 与 "
                        f"{role_binding['declaration_sheet']!r}，实际 "
                        f"{[(info.filename, info.sheet, info.valid) for info in invoice_infos]}")
                elif price_info.allocated is None:
                    # 价格页最终申报价公式链定位/有理式恒等证明/缓存求值/
                    # 费用只分摊一次/amount_consistent 任一未过：绝不采用
                    # 任一页（底层 ALLOCATED_FINAL_INSUFFICIENT /
                    # INVOICE_AMOUNT_TOTAL_MISMATCH 阻断已在该页登记）。
                    _block_role_bound(
                        f"价格页 {price_info.sheet} 的最终申报价证据不足"
                        "（kit_allocated_final_v1 未通过）")
                else:
                    agree, details, conflict_sources, resolved_rows = \
                        _compare_role_bound_invoices(
                            price_info, decl_info,
                            confirmed_price_conflict_rows=role_binding.get(
                                "confirmed_price_conflict_rows"))
                    if not agree:
                        invoice_conflict = True
                        layout["kit_invoice_sheet_diff"] = details
                        issues.append(Issue(
                            code="INVOICE_SHEET_CONFLICT",
                            message="角色绑定的双发票页跨页核对不一致"
                                    f"（价格页 {price_info.sheet} vs 申报页 "
                                    f"{decl_info.sheet}）：差异 {len(details)} 项（"
                                    + "、".join(sorted({
                                        str(d.get("field")) for d in details}))
                                    + "），未采用任何发票页",
                            sources=conflict_sources,
                            required_action="请人工核对两页单价/金额/申报要素",
                        ))
                        _check(issues, price_info,
                               RULE_KIT_INVOICE_SHEETS_AGREE, None, False,
                               f"跨页差异 {len(details)} 项")
                    else:
                        chosen_invoice = price_info
                        decl_invoice = decl_info
                        applied_role_binding = role_binding
                        # 以价格页记录为基础（unit_price=O、original_*、
                        # final_*、fee_allocated、amended_*、inputs/operation、
                        # fee_once=True 全部保留），只把每条记录的 spec 替换为
                        # 申报页对应物理行的 spec（完整保留其 申报页 Source
                        # 溯源，绝不回写价格页坐标）。
                        # F-1：spec 替换与上方跨页比对严格作用在同一物理
                        # records 序列上；长度不等绝不截断 zip（该路径此前
                        # 已因 record_count 差异走冲突分支，此处显式断言兜底）。
                        assert len(price_info.records) == len(decl_info.records), \
                            "跨页比对与 spec 替换必须作用在同一物理 records 序列"
                        for price_rec, decl_rec in zip(price_info.records,
                                                       decl_info.records):
                            price_rec.fields["spec"] = \
                                decl_rec.fields["spec"]
                        _check(issues, price_info,
                               RULE_KIT_INVOICE_SOURCE_ROLES, None, True,
                               f"来源角色绑定生效：价格页 {price_info.sheet}，"
                               f"申报页 {decl_info.sheet}（spec 采用申报页，"
                               "跨页最终价护栏逐行一致）")
                        _check(issues, price_info,
                               RULE_KIT_INVOICE_SHEETS_AGREE, None, True,
                               "角色绑定双发票页跨页核对零差异")
                        if resolved_rows:
                            # A2 第六批：精确差价行用户确认窄豁免生效
                            # （仅豁免已确认行的最终价差异；身份/费用/合计/
                            # 公式链任一不符仍 fail-closed，绝不产生金额例外）。
                            _check(issues, price_info,
                                   RULE_KIT_INVOICE_PRICE_CONFLICT_CONFIRMED,
                                   None, True,
                                   f"已确认差价行豁免 {len(resolved_rows)} 行："
                                   + ",".join(
                                       f"row {r}" for r in sorted(resolved_rows)))
        # 发票号只要各页一致且身份校验通过即可作为身份；即使行级冲突也
        # 不选口径（与无绑定路径同一语义）。
        role_invoice_nos = {info.invoice_no for info in invoice_infos
                            if info.invoice_no}
        if len(role_invoice_nos) == 1:
            common_invoice_no = next(iter(role_invoice_nos))
    else:
        invoice_nos = {info.invoice_no for info in invoice_infos
                       if info.invoice_no}
        if len(invoice_nos) == 1:
            common_invoice_no = next(iter(invoice_nos))
        valid_infos = [info for info in invoice_infos if info.valid]
        if len(valid_infos) != len(invoice_infos):
            invoice_conflict = True
            # 单页结构问题已由该页问题覆盖；多页时明确不因某页不可用而
            # 采用另一页（无“可用者胜出”规则）。
            if len(invoice_infos) > 1:
                issues.append(Issue(
                    code="INVOICE_SHEET_CONFLICT",
                    message="已确认的多张发票页中存在结构/身份校验未通过的页面，"
                            "不能选择另一页自动定稿",
                    sources=[_source(info.filename, info.sheet)
                             for info in invoice_infos],
                    required_action="请人工确认应采用的发票页与价格口径",
                ))
        elif len(invoice_infos) > 1:
            base = invoice_infos[0]
            details = []
            agree = True
            for other in invoice_infos[1:]:
                ok, diff = _compare_invoice_parses(base, other)
                if not ok:
                    agree = False
                    details.extend(diff)
            layout["kit_invoice_sheet_diff"] = details
            if agree:
                chosen_invoice = sorted(
                    invoice_infos, key=lambda info: (info.filename, info.sheet))[0]
                _check(issues, chosen_invoice, RULE_KIT_INVOICE_SHEETS_AGREE,
                       None, True,
                       f"{len(invoice_infos)} 张已确认发票页逐行业务内容一致")
            else:
                invoice_conflict = True
                issues.append(Issue(
                    code="INVOICE_SHEET_CONFLICT",
                    message="已确认的多张发票页业务内容不一致："
                            + "；".join(
                                f"{left} vs {right}"
                                for left, right in _sheet_pairs(invoice_infos))
                            + f"；差异 {len(details)} 项（"
                            + "、".join(sorted({str(d.get('field')) for d in details}))
                            + "），未自动选择任何价格口径",
                    sources=[_source(info.filename, info.sheet)
                             for info in invoice_infos],
                    required_action="请人工确认应采用的发票页、行总价与单价口径",
                ))
                _check(issues, base, RULE_KIT_INVOICE_SHEETS_AGREE,
                       None, False, f"差异 {len(details)} 项")
        else:
            chosen_invoice = valid_infos[0] if valid_infos else None

    # 两页一致/单页/角色绑定采用记录；冲突时不产出任何记录
    if chosen_invoice is not None and not invoice_conflict:
        result.sheet_name = chosen_invoice.sheet
        result.records = list(chosen_invoice.records)
        result.invoice_source = chosen_invoice.invoice_source
        layout["parts_invoice"] = {
            "sheet": chosen_invoice.sheet,
            "header_row": chosen_invoice.header_row,
            "subheader_row": chosen_invoice.subheader_row,
            "columns": {name: column_letter(col) for name, col in
                        sorted(chosen_invoice.columns.items())},
            "supplementary": {name: column_letter(col) for name, col in
                              sorted(chosen_invoice.supplementary.items())},
            "data_first_row": (chosen_invoice.subheader_row
                               or chosen_invoice.header_row) + 1,
            "data_last_row": chosen_invoice.total_row - 1
            if chosen_invoice.total_row else None,
        }
        if decl_invoice is not None:
            # 双发票页角色绑定：申报要素页留痕（canonical_structure 指纹
            # 契约所需的只读定位键保持原样，只追加声明侧信息）。
            layout["parts_invoice"]["declaration_sheet"] = decl_invoice.sheet
            layout["parts_invoice"]["declaration_supplementary"] = {
                name: column_letter(col)
                for name, col in sorted(decl_invoice.supplementary.items())}
    # 发票号只要各页一致且身份校验通过即可作为身份；即使行级价格
    # 冲突也不选口径。身份不符（错票）时不回填任何发票号。
    if common_invoice_no and all(info.identity_ok
                                 for info in invoice_infos):
        result.invoice_no = common_invoice_no

    common_amount = _common_decimal(
        [info.total_amount for info in invoice_infos],
        max_dp=MAX_DP_PRICE, amount=True)
    common_net = _common_decimal(
        [info.total_net for info in invoice_infos], max_dp=MAX_DP_WEIGHT)
    common_qty = _common_decimal(
        [info.total_qty for info in invoice_infos], max_dp=MAX_DP_QTY)
    layout["kit_invoice"] = {
        "sheets": [info.summary() for info in invoice_infos],
        "selected_sheet": chosen_invoice.sheet if chosen_invoice else None,
        "selected_filename": chosen_invoice.filename if chosen_invoice else None,
        "conflict": invoice_conflict,
        "invoice_no": common_invoice_no,
        # 多页冲突时仍展示各页一致的合计，仅用于审计；记录为空，绝不选口径
        "total_amount": _amount_text(common_amount),
        "total_net": _weight_text(common_net),
        "total_qty": _qty_text(common_qty),
        # kit_allocated_final_v1：原/最终总额、费用与舍入差异溯源（仅审计；
        # 业务记录采用口径在各自 info.allocated 与 records 字段中）。
        "allocated_final": chosen_invoice.allocated
        if chosen_invoice else None,
        # A2 双发票页来源角色绑定摘要（kit_dual_invoice_allocated_final_v1；
        # 未绑定的既有路径为 None，审计语义不变）。
        "source_roles": ({
            "binding_id": applied_role_binding["binding_id"],
            "mode": applied_role_binding["mode"],
            "filename": applied_role_binding["filename"],
            "price_sheet": applied_role_binding["price_sheet"],
            "declaration_sheet": applied_role_binding["declaration_sheet"],
            "price_policy": applied_role_binding["price_policy"],
            "declaration_fields": list(
                applied_role_binding["declaration_fields"]),
            "decision_mode": applied_role_binding["decision_mode"],
            "plan_id": applied_role_binding.get("plan_id"),
            "plan_version": applied_role_binding.get("plan_version"),
            # A2 第六批：精确差价行确认的脱敏摘要（仅确认元数据与坐标，
            # 不含任何金额；默认关闭为 None）。
            "resolved_price_conflict_rows": ({
                "confirmation_id": applied_role_binding[
                    "confirmed_price_conflict_rows"]["confirmation_id"],
                "mode": applied_role_binding[
                    "confirmed_price_conflict_rows"]["mode"],
                "decision_mode": applied_role_binding[
                    "confirmed_price_conflict_rows"]["decision_mode"],
                "plan_id": applied_role_binding[
                    "confirmed_price_conflict_rows"]["plan_id"],
                "plan_version": applied_role_binding[
                    "confirmed_price_conflict_rows"]["plan_version"],
                "rows": applied_role_binding[
                    "confirmed_price_conflict_rows"]["rows"],
            } if resolved_rows else None),
        } if applied_role_binding is not None else None),
    }
    # 只读存证：仅两页一致票面合计与计算基准不同的纯路径产出证据块；
    # 其余一切路径（正常票、单页矛盾、公式/缓存/身份矛盾）报告不变。
    # 发射本身延后到本函数末尾（全部阻断就绪后）按报告级精确阻断集合门控。
    baseline_evidence = _readonly_computed_baseline_evidence(
        invoice_infos, chosen_invoice, invoice_conflict, common_amount)
    layout.setdefault("parts_invoice", {})

    # 发票记录核对：单页/一致多页时逐行 pass/fail 已写入各自 info.checks
    for info in invoice_infos:
        layout["checks"].extend(info.checks)

    # ---- 箱单页：唯一/一致才采用；整票毛重/件数/套数 ----
    chosen_packing: Optional[_PackingParse] = None
    packing_conflict = False
    if not packing_infos:
        issues.append(Issue(
            code="CONFIRMED_REGION_MISSING",
            message="已确认本票区域中没有可用的 Health Knot 箱单页（Packing list）",
            required_action="请重新确认本票箱单区域后重试",
        ))
    else:
        valid_packings = [info for info in packing_infos if info.valid]
        if len(valid_packings) != len(packing_infos):
            packing_conflict = True
            if len(packing_infos) > 1:
                issues.append(Issue(
                    code="PACKING_SHEET_CONFLICT",
                    message="已确认的多张箱单页中存在结构校验未通过的页面，"
                            "不能选择另一页自动定稿",
                    sources=[_source(info.filename, info.sheet)
                             for info in packing_infos],
                    required_action="请人工确认应采用的箱单页",
                ))
        elif len(packing_infos) > 1:
            base = packing_infos[0]
            agree = True
            for other in packing_infos[1:]:
                if not _packing_totals_agree(base, other):
                    agree = False
            if agree:
                chosen_packing = sorted(
                    packing_infos,
                    key=lambda info: (info.filename, info.sheet))[0]
            else:
                packing_conflict = True
                issues.append(Issue(
                    code="PACKING_SHEET_CONFLICT",
                    message="已确认的多张箱单页合计（套数/件数/毛重/零件净重）"
                            "不一致，未自动选择",
                    sources=[_source(info.filename, info.sheet)
                             for info in packing_infos],
                    required_action="请人工确认应采用的箱单页",
                ))
        else:
            chosen_packing = valid_packings[0] if valid_packings else None

        if chosen_packing is not None and not packing_conflict:
            result.gross_weight = chosen_packing.gross_weight
            result.packages = chosen_packing.packages
            result.gross_source = _source(
                chosen_packing.filename, chosen_packing.sheet,
                f"{column_letter(chosen_packing.columns['packing_gross_weight'])}"
                f"{chosen_packing.total_row}", chosen_packing.total_row)
            result.packages_source = _source(
                chosen_packing.filename, chosen_packing.sheet,
                f"{column_letter(chosen_packing.columns['packing_packages'])}"
                f"{chosen_packing.total_row}", chosen_packing.total_row)
            layout["packing_total"] = {
                "sheet": chosen_packing.sheet,
                "header_row": chosen_packing.header_row,
                "total_row": chosen_packing.total_row,
                "columns": {
                    "sets": column_letter(
                        chosen_packing.columns["packing_sets"]),
                    "packages": column_letter(
                        chosen_packing.columns["packing_packages"]),
                    "gross_weight": column_letter(
                        chosen_packing.columns["packing_gross_weight"]),
                },
            }
    layout.setdefault("packing_total", {})
    layout["kit_packing"] = {
        "sheets": [info.summary() for info in packing_infos],
        "selected_sheet": chosen_packing.sheet if chosen_packing else None,
        "conflict": packing_conflict,
        "sets": _qty_text(chosen_packing.sets) if chosen_packing else None,
        "packages": _qty_text(chosen_packing.packages) if chosen_packing else None,
        "gross_weight": _weight_text(chosen_packing.gross_weight)
        if chosen_packing else None,
        "tare_weight": _weight_text(chosen_packing.tare_weight)
        if chosen_packing else None,
        "tare_included": chosen_packing.tare_included
        if chosen_packing else None,
        "parts_total_row": chosen_packing.parts_total_row
        if chosen_packing else None,
        "parts_total_qty": _qty_text(chosen_packing.parts_total_qty)
        if chosen_packing else None,
        "parts_net_weight": _weight_text(chosen_packing.parts_net_weight)
        if chosen_packing else None,
        "parts_rows": chosen_packing.parts_rows if chosen_packing else None,
        "parts_qty_sum": _qty_text(chosen_packing.parts_qty_sum)
        if chosen_packing else None,
        "parts_net_sum": _weight_text(chosen_packing.parts_net_sum)
        if chosen_packing else None,
    }
    for info in packing_infos:
        layout["checks"].extend(info.checks)

    # ---- 发票与箱单后段交叉核对：净重/总数量 ----
    invoice_net_values = []
    invoice_qty_values = []
    for info in invoice_infos:
        if info.total_net is not None:
            invoice_net_values.append(info.total_net)
        if info.total_qty is not None:
            invoice_qty_values.append(info.total_qty)
    if chosen_packing and chosen_packing.parts_net_weight is not None \
            and invoice_net_values:
        # 多页冲突时只有全部页面净重一致才可交叉核对；否则冲突已覆盖
        if all(decimals_close(value, invoice_net_values[0],
                              max_dp=MAX_DP_WEIGHT)
               for value in invoice_net_values):
            ok = decimals_close(chosen_packing.parts_net_weight,
                                invoice_net_values[0], max_dp=MAX_DP_WEIGHT)
            layout["checks"].append({
                "rule": RULE_KIT_NET_CROSSCHECK,
                "record_key": None,
                "result": "pass" if ok else "fail",
                "detail": f"箱单后段零件净重合计{chosen_packing.parts_net_weight} "
                          f"vs 发票总净重{invoice_net_values[0]}",
            })
            if not ok:
                issues.append(Issue(
                    code="KIT_NET_CROSSCHECK_MISMATCH",
                    message=f"箱单后段零件净重合计 {chosen_packing.parts_net_weight} "
                            f"与发票总净重 {invoice_net_values[0]} 不一致",
                    sources=[_source(chosen_packing.filename,
                                     chosen_packing.sheet,
                                     f"{column_letter(chosen_packing.parts_columns['net_weight'])}"
                                     f"{chosen_packing.parts_total_row}",
                                     chosen_packing.parts_total_row)],
                    required_action="请核对发票净重与箱单零件明细",
                ))
    if chosen_packing and chosen_packing.parts_total_qty is not None \
            and invoice_qty_values:
        if all(decimals_close(value, invoice_qty_values[0], max_dp=MAX_DP_QTY)
               for value in invoice_qty_values):
            ok = decimals_close(chosen_packing.parts_total_qty,
                                invoice_qty_values[0], max_dp=MAX_DP_QTY)
            layout["checks"].append({
                "rule": RULE_KIT_QTY_CROSSCHECK,
                "record_key": None,
                "result": "pass" if ok else "fail",
                "detail": f"箱单后段零件总数量{chosen_packing.parts_total_qty} "
                          f"vs 发票明细总数量{invoice_qty_values[0]}",
            })
            if not ok:
                issues.append(Issue(
                    code="KIT_QTY_CROSSCHECK_MISMATCH",
                    message=f"箱单后段零件总数量 {chosen_packing.parts_total_qty} "
                            f"与发票明细总数量 {invoice_qty_values[0]} 不一致",
                    sources=[_source(chosen_packing.filename,
                                     chosen_packing.sheet,
                                     f"{column_letter(chosen_packing.parts_columns['total_qty'])}"
                                     f"{chosen_packing.parts_total_row}",
                                     chosen_packing.parts_total_row)],
                    required_action="请核对发票总数量与箱单零件明细",
                ))

    # ---- 应用表身份：Order Code/MSO/序列号 与已确认身份逐项核对 ----
    app_union = {"order_code": set(), "mso": set(), "serial": set()}
    app_sheets = []
    for wb_values, filename, sheet, region in application_regions:
        parsed_app = _parse_application_identity(
            wb_values, filename, sheet, region, alias_map, issues)
        app_sheets.append(parsed_app)
        for name in ("order_code", "mso", "serial"):
            app_union[name].update(parsed_app.get(name) or set())
    identity_expected = {
        "order_code": {_clean_text(v) for v in _identity_values(
            identity.get("order_code")) if _clean_text(v)},
        "mso": {_clean_text(v) for v in _identity_values(
            identity.get("mso")) if _clean_text(v)},
        "serial": {_clean_text(v) for v in _identity_values(
            identity.get("serial")) if _clean_text(v)},
    }
    for name in ("order_code", "mso", "serial"):
        expected = identity_expected[name]
        parsed_set = app_union[name]
        if not expected or not parsed_set:
            continue
        ok = parsed_set == expected
        layout["checks"].append({
            "rule": RULE_KIT_IDENTITY,
            "record_key": None,
            "result": "pass" if ok else "fail",
            "detail": f"{name} 已确认{sorted(expected)} vs 应用表{sorted(parsed_set)}",
        })
        if not ok:
            issues.append(Issue(
                code="SOURCE_IDENTITY_MISMATCH",
                message=f"应用表 {name} 集合 {sorted(parsed_set)} 与已确认身份 "
                        f"{sorted(expected)} 不一致，疑似错票/混票，未采用",
                sources=[_source(item.get("filename"), item.get("sheet"))
                         for item in app_sheets if item.get("header_row")],
                required_action="请确认附件属于本票后重新确认",
            ))
    layout["kit_application"] = [{
        **item,
        "order_code": sorted(item.get("order_code") or []),
        "mso": sorted(item.get("mso") or []),
        "serial": sorted(item.get("serial") or []),
    } for item in app_sheets]

    # ---- BL 页旧发票号核对 ----
    bl_results = []
    for wb_values, filename, sheet in bl_sheets:
        bl_results.append(_scan_bl_sheet(
            wb_values, filename, sheet, common_invoice_no, issues))
    layout["kit_bl"] = {"sheets": bl_results,
                        "stale_invoice_nos": sorted({
                            number for item in bl_results
                            for number in item["stale"]})}
    for item in bl_results:
        layout["checks"].extend(item.pop("checks", []))

    # ---- 候选事实只核对，不填充 ----
    parsed_facts = {
        "amount": chosen_invoice.total_amount if chosen_invoice
        else common_amount,
        "qty": chosen_invoice.total_qty if chosen_invoice else None,
        "net_weight": chosen_invoice.total_net if chosen_invoice
        else common_net,
        "gross_weight": chosen_packing.gross_weight if chosen_packing else None,
        "packages": chosen_packing.packages if chosen_packing else None,
        "sets": chosen_packing.sets if chosen_packing else None,
        "tare_weight": chosen_packing.tare_weight if chosen_packing else None,
    }
    _check_candidate_facts(candidate, parsed_facts, layout, issues)

    # ---- 最终一致性 ----
    if not result.records:
        conflict_codes = {issue.code for issue in issues}
        if not conflict_codes & {
                "INVOICE_SHEET_CONFLICT", "CONFIRMED_REGION_MISSING",
                "KIT_INVOICE_INVALID", "INVOICE_TOTAL_NOT_FOUND",
                "MULTIPLE_TOTAL_ROWS", "SOURCE_IDENTITY_MISMATCH",
                "INVOICE_NO_NOT_FOUND", "INVOICE_NO_CONFLICT"}:
            issues.append(Issue(
                code="NO_RECORDS",
                message="已确认来源中未解析到任何有效发票明细行",
                sources=[_source(info.filename, info.sheet)
                         for info in invoice_infos],
                required_action="请确认发票明细包含料号/数量/单价/净重",
            ))

    layout["kit_invoice"]["selected_record_count"] = len(result.records)
    layout["kit_invoice"]["conflicts"] = [
        issue.to_dict() for issue in issues
        if issue.code in ("INVOICE_SHEET_CONFLICT",
                          "AUXILIARY_AMOUNT_CONFLICT",
                          "ALLOCATED_FINAL_INSUFFICIENT",
                          "FINAL_PRICE_COLUMNS_AMBIGUOUS",
                          "STALE_BL_INVOICE",
                          "SOURCE_IDENTITY_MISMATCH")]
    # 只读证据块发射（全局校验后）：仅当报告级精确阻断集合只含既有票面
    # 金额两码时透出；箱单/BL/身份等任何其它阻断并存时保持不发射，避免
    # 金额差额被误读为「唯一待办」。状态/阻断码/零产物语义一律不变。
    blocking_codes = {issue.code for issue in issues if issue.blocking}
    if (baseline_evidence is not None and blocking_codes
            and not (blocking_codes
                     - _BASELINE_EVIDENCE_BLOCKING_CODES)):
        layout["kit_invoice"]["computed_baseline_evidence"] = \
            baseline_evidence
    _close_loaded(loaded)
    return result


def _close_loaded(loaded: list) -> None:
    for item in loaded:
        for workbook in (item.get("wb_values"), item.get("wb_formula")):
            close = getattr(workbook, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass


def _sheet_pairs(infos: list) -> list:
    pairs = []
    for index, left in enumerate(infos):
        for right in infos[index + 1:]:
            pairs.append((left.sheet, right.sheet))
    return pairs


def _packing_totals_agree(left: _PackingParse, right: _PackingParse) -> bool:
    pairs = [
        (left.sets, right.sets, MAX_DP_QTY),
        (left.packages, right.packages, MAX_DP_QTY),
        (left.gross_weight, right.gross_weight, MAX_DP_WEIGHT),
        (left.parts_total_qty, right.parts_total_qty, MAX_DP_QTY),
        (left.parts_net_weight, right.parts_net_weight, MAX_DP_WEIGHT),
    ]
    for a, b, dp in pairs:
        if a is None or b is None or not decimals_close(a, b, max_dp=dp):
            return False
    return True
