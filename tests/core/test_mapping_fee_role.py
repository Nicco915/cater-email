"""受控费用行角色（parts_invoice_kit_v1，P2 三审）的引擎/适配器测试。

费用行是版本化、代码实现的业务角色，不是通用 exclusion：
- 正例：身份列空 + 唯一受控词表 label + 金额列有限正值 + 无其它内容
  → ROW_COVERAGE 归属、FEE_ROW_ROLE 通过、fee_rows 带来源证据输出；
- 反例：词表 label 混入未知内容（伪费用吞商品）、多费用候选、金额缺失/
  非正、label 不在词表（维持未归属而非猜费用）全部阻断；
- 旧 profile parts_invoice_v1 行为不变（费用行仍 ROW_COVERAGE 阻断）。
"""
from __future__ import annotations

import openpyxl
import pytest

from cater.core.evidence import extract_workbook
from cater.core.mapping import (MappingRejectedError,
                                build_standard_records, validate_mapping)

from test_mapping_validation import SHEET


def _write_kit_invoice(path, *, fee_cells=None, parts=(("0P1", 2, 10.5),
                                                        ("0P2", 3, 4.25))):
    """kit 版式发票：表头行 7（Part Code/Qty/Unit Price/T'Price），
    明细 8..8+n-1，费用行（可选），TOTAL 行。fee_cells: {A1ref: value}
    在费用行（第 8+len(parts) 行）上追加写入。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET
    ws["A1"] = "Commercial Invoice"
    ws["A7"] = "Kit No"
    ws["B7"] = "Part Code"
    ws["C7"] = "Qty"
    ws["D7"] = "Unit Price"
    ws["E7"] = "T'Price"
    r = 8
    for part_code, qty, price in parts:
        ws.cell(r, 1).value = "SYN-KIT-001"
        ws.cell(r, 2).value = part_code
        ws.cell(r, 3).value = qty
        ws.cell(r, 4).value = price
        ws.cell(r, 5).value = round(qty * price, 2)
        r += 1
    if fee_cells is not None:
        for cell, value in fee_cells.items():
            ws[cell] = value
        r += 1
    ws.cell(r, 1).value = "TOTAL"
    ws.cell(r, 2).value = sum(q for _, q, _ in parts)
    return wb.save(path) or path


def _kit_proposal(bundle, region, *, profile="parts_invoice_kit_v1",
                  amount_col=5):
    """kit profile 提案：part_code/qty/unit_price/amount 四列映射。"""
    src = bundle.sources[0].source_id
    rows = {"kind": "explicit", "first": 8, "last": 10}

    def _op(field, column):
        return {"op": "column", "region": region.region_id,
                "column": column, "rows": dict(rows)}

    return {
        "schema_version": 1,
        "proposal_id": "mp_kit_fee",
        "bundle_id": bundle.bundle_id,
        "bundle_digest": bundle.digest(),
        "candidate_scope": {"kind": "parts", "source_ids": [src]},
        "region_refs": [region.region_id],
        "profile_refs": [{"name": profile, "params": {}}],
        "field_mappings": [
            {"field": "part_code", "role": "detail",
             "op": _op("part_code", {"kind": "header", "text": "Part Code",
                                     "header_row": 7})},
            {"field": "qty", "role": "detail",
             "op": _op("qty", {"kind": "header", "text": "Qty",
                               "header_row": 7})},
            {"field": "unit_price", "role": "detail",
             "op": _op("unit_price", {"kind": "header",
                                      "text": "Unit Price",
                                      "header_row": 7})},
            {"field": "amount", "role": "detail",
             "op": _op("amount", {"kind": "index", "index": amount_col})},
        ],
    }


def _kit_bundle(tmp_path, **kwargs):
    path = tmp_path / "kit_fee.xlsx"
    _write_kit_invoice(path, **kwargs)
    bundle = extract_workbook(str(path))
    return bundle, bundle.regions[0]


def test_fee_row_attributed_with_evidence(tmp_path):
    """正例：受控费用行被覆盖账本归属（ROW_COVERAGE 通过）、FEE_ROW_ROLE
    通过、fee_rows 带 label/金额/来源证据且不产出为商品记录。"""
    bundle, region = _kit_bundle(
        tmp_path, fee_cells={"A10": "APPLY TO CUTOMS CHARGE", "D10": 30,
                             "E10": 30})
    p = _kit_proposal(bundle, region)
    v = validate_mapping(bundle, p)
    assert v.check("ROW_COVERAGE").status == "pass"
    assert v.check("FEE_ROW_ROLE").status == "pass"
    assert len(v.fee_rows) == 1
    fee = v.fee_rows[0]
    assert fee["row"] == 10 and fee["amount"] == "30"
    assert "charge" in fee["label"].lower()
    assert any(s.get("cell") == "E10" for s in fee["sources"])
    result = build_standard_records(bundle, p)
    assert result["fee_rows"] == v.fee_rows
    assert [r["fields"]["part_code"]["value"]
            for r in result["records"]] == ["0P1", "0P2"]
    assert all("fee" not in r["fields"] for r in result["records"])


def test_old_profile_fee_row_still_blocks(tmp_path):
    """旧 profile parts_invoice_v1 语义不变：费用行仍 ROW_COVERAGE 阻断，
    不受新角色影响（新语义只在新 profile/pin 下生效）。"""
    bundle, region = _kit_bundle(
        tmp_path, fee_cells={"A10": "APPLY TO CUTOMS CHARGE", "D10": 30,
                             "E10": 30})
    p = _kit_proposal(bundle, region, profile="parts_invoice_v1")
    v = validate_mapping(bundle, p)
    assert v.check("ROW_COVERAGE").status == "fail"
    assert v.check("FEE_ROW_ROLE").status == "pass"  # 旧 profile 不参与判费
    assert v.blocking


def test_fake_fee_with_goods_content_blocked(tmp_path):
    """伪费用吞商品：词表 label 行里混入商品字段（HS 值）→ FEE_ROW_ROLE
    阻断（不得把商品/业务字段藏进费用行逃避覆盖）。"""
    bundle, region = _kit_bundle(
        tmp_path,
        fee_cells={"A10": "APPLY TO CUTOMS CHARGE", "D10": 30, "E10": 30,
                   "F10": "8429401900"})
    p = _kit_proposal(bundle, region)
    v = validate_mapping(bundle, p)
    assert v.check("FEE_ROW_ROLE").status == "fail"
    assert v.blocking
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, p)


def test_multiple_fee_candidates_blocked(tmp_path):
    """多费用候选（两行都命中词表 label）→ 歧义阻断，绝不猜配。"""
    path = tmp_path / "kit_fee_multi.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET
    ws["A7"] = "Kit No"; ws["B7"] = "Part Code"; ws["C7"] = "Qty"
    ws["D7"] = "Unit Price"; ws["E7"] = "T'Price"
    ws["A8"] = "SYN-KIT-001"; ws["B8"] = "0P1"; ws["C8"] = 2
    ws["D8"] = 10.5; ws["E8"] = 21.0
    ws["A9"] = "SYN-KIT-001"; ws["B9"] = "0P2"; ws["C9"] = 3
    ws["D9"] = 4.25; ws["E9"] = 12.75
    ws["A10"] = "CUSTOMS CHARGE"; ws["E10"] = 30
    ws["A11"] = "BANK CHARGE"; ws["E11"] = 5
    ws["A12"] = "TOTAL"; ws["C12"] = 5
    wb.save(path)
    bundle = extract_workbook(str(path))
    region = bundle.regions[0]
    p = _kit_proposal(bundle, region)
    for m in p["field_mappings"]:
        m["op"]["rows"] = {"kind": "explicit", "first": 8, "last": 11}
    v = validate_mapping(bundle, p)
    assert v.check("FEE_ROW_ROLE").status == "fail"
    assert v.blocking


def test_fee_missing_amount_blocked(tmp_path):
    """费用行金额缺失 → 费用数值没有可信来源，阻断。"""
    bundle, region = _kit_bundle(
        tmp_path, fee_cells={"A10": "APPLY TO CUTOMS CHARGE"})
    p = _kit_proposal(bundle, region)
    v = validate_mapping(bundle, p)
    assert v.check("FEE_ROW_ROLE").status == "fail"
    assert v.blocking


def test_unknown_label_stays_unexplained_not_fee(tmp_path):
    """label 不在受控词表：该行维持未归属由 ROW_COVERAGE 阻断，绝不猜
    费用；无料号本身不构成费用证据。"""
    bundle, region = _kit_bundle(
        tmp_path,
        fee_cells={"A10": "FREIGHT ADJUSTMENT NOTES", "E10": 30})
    p = _kit_proposal(bundle, region)
    v = validate_mapping(bundle, p)
    assert v.check("FEE_ROW_ROLE").status == "pass"
    assert v.check("ROW_COVERAGE").status == "fail"
    assert not v.fee_rows
    assert v.blocking


def test_goods_row_named_charge_still_goods(tmp_path):
    """商品行即使叫 CHARGE 仍是商品：身份列有料号即明细行，费用分类器
    不吞商品；该行被正常消费，覆盖不受影响。"""
    bundle, region = _kit_bundle(
        tmp_path, parts=(("0P1", 2, 10.5), ("CUSTOMS CHARGE", 3, 4.25)))
    p = _kit_proposal(bundle, region)  # amount 指向真实 T'Price 列
    for m in p["field_mappings"]:
        m["op"]["rows"] = {"kind": "explicit", "first": 8, "last": 9}
    v = validate_mapping(bundle, p)
    assert v.check("ROW_COVERAGE").status == "pass"
    assert v.check("FEE_ROW_ROLE").status == "pass"
    result = build_standard_records(bundle, p)
    assert [r["fields"]["part_code"]["value"]
            for r in result["records"]] == ["0P1", "CUSTOMS CHARGE"]


def test_fee_value_relation_enforced(tmp_path):
    """费用行数值关系：qty×unit_price 必须≈amount（原价/原额不被 O/P
    语义混淆）；关系不成立 → FEE_ROW_ROLE 阻断。"""
    bundle, region = _kit_bundle(
        tmp_path, fee_cells={"A10": "APPLY TO CUTOMS CHARGE", "C10": 2,
                             "D10": 10, "E10": 30})   # 2×10 ≠ 30
    p = _kit_proposal(bundle, region)
    v = validate_mapping(bundle, p)
    assert v.check("FEE_ROW_ROLE").status == "fail"
    assert v.blocking
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, p)


def test_detail_structure_relation_enforced(tmp_path):
    """明细行结构关系（qty×price≈amount 的连续结构列假设）不成立时，
    费用角色不可信：出现费用候选即阻断，绝不猜配。"""
    path = tmp_path / "kit_bad_shape.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET
    ws["A7"] = "Kit No"; ws["B7"] = "Part Code"; ws["C7"] = "Qty"
    ws["D7"] = "Unit Price"; ws["E7"] = "T'Price"
    ws["A8"] = "SYN-KIT-001"; ws["B8"] = "0P1"; ws["C8"] = 2
    ws["D8"] = 10.5; ws["E8"] = 999.0      # 2×10.5 ≠ 999
    ws["A9"] = "SYN-KIT-001"; ws["B9"] = "0P2"; ws["C9"] = 3
    ws["D9"] = 4.25; ws["E9"] = 12.75
    ws["A10"] = "APPLY TO CUTOMS CHARGE"; ws["E10"] = 30
    ws["A11"] = "TOTAL"; ws["C11"] = 5
    wb.save(path)
    bundle = extract_workbook(str(path))
    region = bundle.regions[0]
    p = _kit_proposal(bundle, region)
    for m in p["field_mappings"]:
        m["op"]["rows"] = {"kind": "explicit", "first": 8, "last": 10}
    v = validate_mapping(bundle, p)
    assert v.check("FEE_ROW_ROLE").status == "fail"
    assert v.blocking


def test_profile_definition_digest_covers_execution_semantics():
    """定义摘要覆盖 profile 全部执行语义键：fee_row_role 词表或
    price_policy 版本变化（版本号不变）也必须改变摘要，旧确认重放
    被显式拒绝。"""
    import copy
    from cater.core.mapping.frozen import profile_definition_digest
    from cater.core.mapping.profiles import (PARTS_INVOICE_KIT_V1,
                                             PARTS_INVOICE_V1)

    base = profile_definition_digest(PARTS_INVOICE_KIT_V1)
    tampered_vocab = copy.deepcopy(PARTS_INVOICE_KIT_V1)
    tampered_vocab["fee_row_role"]["label_vocab"].append("misc fee")
    assert profile_definition_digest(tampered_vocab) != base
    tampered_policy = copy.deepcopy(PARTS_INVOICE_KIT_V1)
    tampered_policy["price_policy"]["version"] = 2
    assert profile_definition_digest(tampered_policy) != base
    tampered_amount = copy.deepcopy(PARTS_INVOICE_KIT_V1)
    tampered_amount["fee_row_role"]["amount_field"] = "unit_price"
    assert profile_definition_digest(tampered_amount) != base
    # 旧 profile 摘要稳定且与 kit profile 不同
    assert profile_definition_digest(PARTS_INVOICE_V1) != base
