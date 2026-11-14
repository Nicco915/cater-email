"""E.4 NEG-2 最终边界：金额/表头合计锚的独立语义授权。

复核要求（p2-total-audit-fix.md msg_5a86ede3a304 / 协调者终次说明）：

- 提案“声明 amount”本身不是可信语义；amount index 指向已知 Unit Price/
  HS/身份/sets 列、与其它字段同列时必须**明确拒绝**，绝不因此取得聚合权；
- 金额锚只能来自通过完整 HEADER_BOUNDARY（结构+注册别名语义+来源/范围）
  复核的表头行内、受控金额别名**唯一**命中的列；trusted_scope 的调用方
  边界授权只建立覆盖边界，不能为金额角色背书；
- 数值身份/非法 qty 必须在 qty 锚直接判合计之前得到保护；仅
  ``TOTAL | N`` 严格版式（身份格为行内唯一数值且等于 qty 累计）允许
  身份格数值跨到数量聚合；
- 缺 qty/price、非法业务值、未知商品字段一律保留为明细/歧义并阻断，
  不得改名成合计来消除错误。

全部数据为临时目录合成；逐条复现协调者反例。
"""
from __future__ import annotations

import openpyxl
import pytest

from cater.core.evidence import extract_workbook
from cater.core.mapping import (MappingRejectedError,
                                build_standard_records, validate_mapping)


def _write_table(path, headers, rows, *, header_row=1, title=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Invoice"
    if title:
        ws["A1"] = title
    for col, value in enumerate(headers, 1):
        if value is not None:
            ws.cell(header_row, col, value)
    for offset, values in enumerate(rows, 1):
        for col, value in enumerate(values, 1):
            if value is not None:
                ws.cell(header_row + offset, col, value)
    wb.save(path)
    return path


def _bundle(path):
    return extract_workbook(str(path))


def _mapping(field, column, region, *, header_row=1):
    return {
        "field": field,
        "role": "detail",
        "op": {
            "op": "column",
            "region": region.region_id,
            "column": column,
            "rows": {"kind": "after_header", "header_row": header_row,
                     "stop_at": "total"},
        },
    }


def _header(text, header_row=1):
    return {"kind": "header", "text": text, "header_row": header_row}


def _index(index):
    return {"kind": "index", "index": index}


def _proposal(bundle, region, mappings, *, header_row=1,
              profile="parts_invoice_v1"):
    return {
        "schema_version": 1,
        "proposal_id": "mp_total_anchor",
        "bundle_id": bundle.bundle_id,
        "bundle_digest": bundle.digest(),
        "candidate_scope": {"kind": "parts",
                            "source_ids": [bundle.sources[0].source_id]},
        "region_refs": [region.region_id],
        "profile_refs": [{"name": profile, "params": {}}],
        "field_mappings": [
            _mapping(field, column, region, header_row=header_row)
            for field, column in mappings],
    }


def _boundary(v):
    return v.check("HEADER_BOUNDARY")


def test_amount_index_pointing_to_unit_price_column_blocked(tmp_path):
    """六列表格精确反例（msg_5a86ede3a304）：amount index 指向 Unit Price
    同列。声明字段不能借同一列取得金额聚合权；映射与语义证据冲突必须
    显式拒绝，3 行身份（含 TOTAL 字面身份）全部保留并由 FIELD_TYPES 对
    非法 qty 阻断，绝不 2 条记录 + 全 pass。"""
    path = _write_table(
        tmp_path / "amount_is_price.xlsx",
        ["Part Code", "Qty", "Unit Price", "Amount", "Factor", "Price Copy"],
        [["SYN-A", 2, 4, 8, 1, 4],
         ["SYN-B", 3, 5, 15, 1, 5],
         ["TOTAL", "ON REQUEST", 9, None, None, None]])
    bundle = _bundle(path)
    region = bundle.regions[0]
    p = _proposal(bundle, region, [
        ("part_code", _header("Part Code")),
        ("qty", _header("Qty")),
        ("unit_price", _header("Unit Price")),
        ("amount", _index(3)),   # Unit Price 列 == 声明 amount 列
    ])
    v = validate_mapping(bundle, p)
    boundary = _boundary(v)
    assert boundary.status == "fail"
    assert any("单价列" in str(item.get("reason"))
               for item in boundary.observed)
    assert v.blocking
    # 金额锚是独立语义列 D（Amount），不是声明同列的 C。
    assert v.stop_contexts[region.region_id]["amount_anchors"] == \
        frozenset({4})
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, p)


def test_amount_index_pointing_to_unit_price_header_blocked(tmp_path):
    """amount index 指向 Unit Price 表头列（即使未声明 unit_price 映射）：
    已知列角色的语义证据足以拒绝金额聚合权（角色检测不依赖同列声明）。"""
    path = _write_table(
        tmp_path / "amount_is_price_header.xlsx",
        ["Part Code", "Qty", "Unit Price", "Amount"],
        [["SYN-A", 2, 4, 8],
         ["SYN-B", 3, 5, 15],
         ["TOTAL", None, None, 23]])
    bundle = _bundle(path)
    region = bundle.regions[0]
    p = _proposal(bundle, region, [
        ("part_code", _header("Part Code")),
        ("qty", _header("Qty")),
        ("amount", _index(3)),
    ])
    v = validate_mapping(bundle, p)
    boundary = _boundary(v)
    assert boundary.status == "fail"
    assert any("unit_price" in str(item.get("reason"))
               for item in boundary.observed)
    assert v.blocking


def test_amount_index_pointing_to_hs_column_blocked(tmp_path):
    """amount index 指向已知 HS 列（CHN HS Code，kit 受控词表）：HS 数字
    永不取得金额聚合权，映射与证据冲突 → HEADER_BOUNDARY 阻断。"""
    path = _write_table(
        tmp_path / "amount_is_hs.xlsx",
        ["Part Code", "CHN HS Code", "Qty", "Unit Price", "Amount"],
        [["SYN-A", "8414809090", 2, 4, 8],
         ["SYN-B", "8414809090", 3, 5, 15],
         ["TOTAL", None, None, None, 23]])
    bundle = _bundle(path)
    region = bundle.regions[0]
    p = _proposal(bundle, region, [
        ("part_code", _header("Part Code")),
        ("qty", _header("Qty")),
        ("unit_price", _header("Unit Price")),
        ("amount", _index(2)),
    ])
    v = validate_mapping(bundle, p)
    boundary = _boundary(v)
    assert boundary.status == "fail"
    assert any("hs_code" in str(item.get("reason"))
               for item in boundary.observed)
    assert v.blocking
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, p)


def test_amount_index_pointing_to_identity_column_blocked(tmp_path):
    """amount index 指向身份列：身份列永无金额聚合权（同列冲突明确拒绝）。"""
    path = _write_table(
        tmp_path / "amount_is_identity.xlsx",
        ["Part Code", "Qty", "Unit Price", "Amount"],
        [["SYN-A", 2, 4, 8],
         ["SYN-B", 3, 5, 15],
         ["TOTAL", None, None, 23]])
    bundle = _bundle(path)
    region = bundle.regions[0]
    p = _proposal(bundle, region, [
        ("part_code", _header("Part Code")),
        ("qty", _header("Qty")),
        ("unit_price", _header("Unit Price")),
        ("amount", _index(1)),
    ])
    v = validate_mapping(bundle, p)
    boundary = _boundary(v)
    assert boundary.status == "fail"
    assert any("身份列" in str(item.get("reason"))
               for item in boundary.observed)
    assert v.blocking


def test_amount_index_pointing_to_sets_column_blocked(tmp_path):
    """amount index 指向 sets 列（SET QTY，kit 受控词表）：sets 数字永不
    取得金额聚合权。"""
    path = _write_table(
        tmp_path / "amount_is_sets.xlsx",
        ["Part Code", "SET QTY", "Qty", "Unit Price", "T'Price"],
        [["SYN-A", 3, 2, 4, 8],
         ["SYN-B", 3, 3, 5, 15],
         ["TOTAL", None, None, None, 23]])
    bundle = _bundle(path)
    region = bundle.regions[0]
    p = _proposal(bundle, region, [
        ("part_code", _header("Part Code")),
        ("qty", _header("Qty")),
        ("unit_price", _header("Unit Price")),
        ("amount", _index(2)),
    ])
    v = validate_mapping(bundle, p)
    boundary = _boundary(v)
    assert boundary.status == "fail"
    assert any("sets" in str(item.get("reason"))
               for item in boundary.observed)
    assert v.blocking


def test_invalid_qty_with_amount_coincidence_is_not_total(tmp_path):
    """非法 qty（ON REQUEST）+ 金额恰等于明细累计：非法业务值不能成为
    排除商品的依据；该行不得被当合计吞掉，必须保留并由 FIELD_TYPES 阻断。"""
    path = _write_table(
        tmp_path / "invalid_qty_amount_sum.xlsx",
        ["Part Code", "Qty", "Unit Price", "Amount"],
        [["SYN-A", 2, 4, 8],
         ["SYN-B", 3, 5, 15],
         ["TOTAL", "ON REQUEST", 9, 23]])
    bundle = _bundle(path)
    region = bundle.regions[0]
    p = _proposal(bundle, region, [
        ("part_code", _header("Part Code")),
        ("qty", _header("Qty")),
        ("unit_price", _header("Unit Price")),
        ("amount", _header("Amount")),
    ])
    v = validate_mapping(bundle, p)
    assert v.blocking
    field_types = v.check("FIELD_TYPES")
    assert field_types.status == "fail"
    assert any(item.get("row") == 4 for item in field_types.observed)
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, p)


def test_numeric_identity_protected_before_qty_anchor(tmp_path):
    """数值身份在 qty 锚直接判合计之前受保护：受控 TOTAL 标签 + 数值
    料号 5 + qty=5（恰等于明细合计）**不是**严格 ``TOTAL | N`` 两格
    版式（行内还有 qty 数值），必须保留为歧义商品行并由 FIELD_TYPES
    对缺失单价阻断，绝不吞行后全 pass。"""
    path = _write_table(
        tmp_path / "numeric_id_qty_coincidence.xlsx",
        ["Marker", None, "Part Code", "Qty", "Unit Price", "Amount"],
        [["KIT", None, "SYN-A", 2, 4, 8],
         ["KIT", None, "SYN-B", 3, 5, 15],
         ["TOTAL", None, 5, 5, None, None]])
    bundle = _bundle(path)
    region = bundle.regions[0]
    p = _proposal(bundle, region, [
        ("part_code", _header("Part Code")),
        ("qty", _header("Qty")),
        ("unit_price", _header("Unit Price")),
        ("amount", _header("Amount")),
    ])
    v = validate_mapping(bundle, p)
    assert v.blocking
    field_types = v.check("FIELD_TYPES")
    assert field_types.status == "fail"
    assert any(item.get("row") == 4 for item in field_types.observed)


def test_strict_total_with_numeric_identity_in_column_still_passes(tmp_path):
    """已证明的 ``TOTAL | N`` 版式（数量写在身份列）：身份格是行内唯一
    数值（5），qty 锚为空且累计恰为 5 → 合法合计行，2 条记录、全 check
    通过（不得误伤已支持版式）。"""
    path = _write_table(
        tmp_path / "strict_total_identity.xlsx",
        ["Marker", None, "Part Code", "Qty", "Unit Price", "Amount"],
        [["KIT", None, "SYN-A", 2, 4, 8],
         ["KIT", None, "SYN-B", 3, 5, 15],
         ["TOTAL", None, 5, None, None, None]])
    bundle = _bundle(path)
    region = bundle.regions[0]
    p = _proposal(bundle, region, [
        ("part_code", _header("Part Code")),
        ("qty", _header("Qty")),
        ("unit_price", _header("Unit Price")),
        ("amount", _header("Amount")),
    ])
    v = validate_mapping(bundle, p)
    assert not v.blocking, [c.rule_id for c in v.checks if c.status == "fail"]
    result = build_standard_records(bundle, p)
    assert sorted(r["record_key"] for r in result["records"]) == \
        ["SYN-A", "SYN-B"]


def test_caller_authorized_header_cannot_authorize_amount_anchor(tmp_path):
    """trusted_scope 的调用方边界授权只建立覆盖边界，不能为金额角色背书：
    表头含未注册字段文本（Mystery）时 HEADER_BOUNDARY 因授权通过，但该行
    未通过注册别名语义确认，不得用于金额锚点定位；words 合计行因此不被
    识别，未归属行/缺字段由 ROW_COVERAGE/FIELD_TYPES 显式阻断。"""
    path = _write_table(
        tmp_path / "caller_boundary.xlsx",
        ["Part Code", "Qty", "Unit Price", "Amount", "Mystery"],
        [["SYN-A", 2, 4, 8, "X1"],
         ["SYN-B", 3, 5, 15, "X2"],
         ["TOTAL", None, None, 23, None]])
    bundle = _bundle(path)
    region = bundle.regions[0]
    p = _proposal(bundle, region, [
        ("part_code", _header("Part Code")),
        ("qty", _header("Qty")),
        ("unit_price", _header("Unit Price")),
        ("amount", _index(4)),
        ("hs_code", _header("Mystery")),
    ])
    trusted = {"source_ids": [bundle.sources[0].source_id],
               "boundaries": {region.region_id: {"header_rows": [1]}}}
    v = validate_mapping(bundle, p, trusted_scope=trusted)
    assert _boundary(v).status == "pass"  # 授权建立覆盖边界
    assert v.stop_contexts[region.region_id]["amount_anchors"] == \
        frozenset()                     # 但金额聚合锚仍无授权
    assert v.check("FIELD_TYPES").status == "fail"  # 合计行未被吞
    assert v.blocking


def test_declared_amount_column_alone_never_gets_aggregation_authority(
        tmp_path):
    """声明 amount index 指向无表头的 Price Copy 列：它不因声明取得聚合
    权；合计锚仍是受控金额表头 Amount 列，words 合计靠该语义锚识别，
    声明列不被当成合计证据。"""
    path = _write_table(
        tmp_path / "declared_unlabeled_amount.xlsx",
        ["Part Code", "Qty", "Unit Price", "Amount", "Price Copy"],
        [["SYN-A", 2, 4, 8, 4],
         ["SYN-B", 3, 5, 15, 5],
         ["TOTAL", None, None, 23, None]])
    bundle = _bundle(path)
    region = bundle.regions[0]
    p = _proposal(bundle, region, [
        ("part_code", _header("Part Code")),
        ("qty", _header("Qty")),
        ("unit_price", _header("Unit Price")),
        ("amount", _index(5)),   # Price Copy 不是金额语义
    ])
    v = validate_mapping(bundle, p)
    assert v.stop_contexts[region.region_id]["amount_anchors"] == \
        frozenset({4})
    assert v.check("ROW_COVERAGE").status == "pass"
    assert not v.blocking
    result = build_standard_records(bundle, p)
    assert len(result["records"]) == 2
    # 绝不把错误提案的 amount 静默替换成真实金额列：记录仍取声明列
    # （Price Copy 的 4/5），错误映射留给既有执行期核对拒绝。
    assert [r["fields"]["amount"]["raw"] for r in result["records"]] == [4, 5]


# ----------------------------------------------------------------------
# 0a66d5b 复核：冒号/全角冒号不是任意商品尾文本的合计授权
# ----------------------------------------------------------------------

_COLON_NEGATIVE_LABELS = [
    "Total: Seal Kit",
    "TOTAL: SEAL KIT",
    "TOTAL：SEAL KIT",
    "  total :  seal kit  ",
    "TOTAL AMOUNT: SEAL KIT",
    "TOTAL AMOUNT：SEAL KIT",
    "TOTAL AMOUNT:SEAL KIT",
    "TOTAL AMOUNT (IN WORDS): SEAL KIT",
    "TOTAL:SAY SEAL KIT",
]


@pytest.mark.parametrize("label", _COLON_NEGATIVE_LABELS)
def test_colon_does_not_authorize_arbitrary_total_label(tmp_path, label):
    """协调者精确反例：料号 `Total: Seal Kit`（同形 `TOTAL AMOUNT:
    SEAL KIT`、全角冒号/大小写/空白）不得被冒号后的任意商品文本授权成
    纯合计标签。3 行全部保留，缺单价由 FIELD_TYPES 阻断，绝不 2 条
    记录 + all pass。"""
    path = _write_table(
        tmp_path / "colon_product_code.xlsx",
        ["Part Code", "Qty", "Unit Price", "Amount"],
        [["SYN-A", 2, 4, 8],
         ["SYN-B", 3, 5, 15],
         [label, 5, None, 23]])
    bundle = _bundle(path)
    region = bundle.regions[0]
    p = _proposal(bundle, region, [
        ("part_code", _header("Part Code")),
        ("qty", _header("Qty")),
        ("unit_price", _header("Unit Price")),
        ("amount", _header("Amount")),
    ])
    v = validate_mapping(bundle, p)
    assert v.blocking
    assert v.check("ROW_COVERAGE").status == "pass"  # 第 3 行身份保留
    field_types = v.check("FIELD_TYPES")
    assert field_types.status == "fail"
    missing = [i for i in field_types.observed
               if i.get("row") == 4 and i.get("problem") == "missing"]
    assert any(i.get("field") == "unit_price" for i in missing)
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, p)


@pytest.mark.parametrize("label", ["Total: Seal Kit", "TOTAL AMOUNT: SEAL KIT"])
def test_colon_label_with_missing_qty_and_price_blocks(tmp_path, label):
    """冒号商品尾文本 + 缺 qty/price：不得把“缺字段商品”改名合计来消除
    必填错误；该行保留为身份行，两个缺失字段都由 FIELD_TYPES 阻断。"""
    path = _write_table(
        tmp_path / "colon_missing_fields.xlsx",
        ["Part Code", "Qty", "Unit Price", "Amount"],
        [["SYN-A", 2, 4, 8],
         ["SYN-B", 3, 5, 15],
         [label, None, None, 23]])
    bundle = _bundle(path)
    region = bundle.regions[0]
    p = _proposal(bundle, region, [
        ("part_code", _header("Part Code")),
        ("qty", _header("Qty")),
        ("unit_price", _header("Unit Price")),
        ("amount", _header("Amount")),
    ])
    v = validate_mapping(bundle, p)
    assert v.blocking
    field_types = v.check("FIELD_TYPES")
    assert field_types.status == "fail"
    missing_fields = {i["field"] for i in field_types.observed
                      if i.get("row") == 4 and i.get("problem") == "missing"}
    assert {"qty", "unit_price"} <= missing_fields
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, p)


@pytest.mark.parametrize("label,row_tail", [
    ("TOTAL:", [5, None, None]),
    ("  total  :   ", [5, None, None]),
    ("TOTAL AMOUNT:", [None, None, 23]),
    ("TOTAL QTY:", [5, None, None]),
    ("TOTAL AMOUNT (IN WORDS): SAY SYNTHETIC US DOLLARS",
     [None, None, 23]),
    ("Total Amount In Words: Say X", [None, None, 23]),
    ("TOTAL AMOUNT（IN WORDS）：SAY X", [None, None, 23]),
])
def test_controlled_colon_labels_and_words_prefix_still_pass(
        tmp_path, label, row_tail):
    """真正 bare TOTAL、TOTAL: 空尾、受控量词与已支持 words 合计前缀
    （含全角冒号/大小写/空白）仍是合法合计标签：合计行正确终结，2 条
    明细记录全部通过。"""
    path = _write_table(
        tmp_path / "colon_positive.xlsx",
        ["Part Code", "Qty", "Unit Price", "Amount"],
        [["SYN-A", 2, 4, 8],
         ["SYN-B", 3, 5, 15],
         [label] + row_tail])
    bundle = _bundle(path)
    region = bundle.regions[0]
    p = _proposal(bundle, region, [
        ("part_code", _header("Part Code")),
        ("qty", _header("Qty")),
        ("unit_price", _header("Unit Price")),
        ("amount", _header("Amount")),
    ])
    v = validate_mapping(bundle, p)
    assert not v.blocking, [c.rule_id for c in v.checks if c.status == "fail"]
    result = build_standard_records(bundle, p)
    assert sorted(r["record_key"] for r in result["records"]) == [
        "SYN-A", "SYN-B"]
