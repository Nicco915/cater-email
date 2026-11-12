"""映射 → 标准记录适配器：行身份、前导零、复核拒绝、来源定位。"""
import pytest

from cater.core.evidence import extract_workbook
from cater.core.mapping import (MappingRejectedError, build_standard_records,
                                validate_mapping)

from test_mapping_validation import SHEET, _proposal, _write_invoice


def _adapt(tmp_path, rows, *, strategy=None, trailing=None, extra=None):
    path = tmp_path / "inv.xlsx"
    _write_invoice(path, rows, trailing=trailing, extra=extra)
    bundle = extract_workbook(str(path))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    if strategy:
        p["identity_strategy"] = strategy
    validation = validate_mapping(bundle, p)
    return bundle, p, validation, build_standard_records(
        bundle, p, validation=validation)


def test_standard_records_with_sources_and_identity(tmp_path):
    _, _, validation, out = _adapt(
        tmp_path, [("0LEAD-001", 2, 10.5), ("0LEAD-002", 3, 4.25)])
    assert not validation.blocking
    assert out["adapter"] == "parts_invoice_v1"
    assert [r["record_key"] for r in out["records"]] == ["0LEAD-001", "0LEAD-002"]
    first = out["records"][0]
    assert first["fields"]["part_code"]["value"] == "0LEAD-001"  # 前导零保留
    src = first["fields"]["part_code"]["sources"][0]
    assert src["sheet"] == SHEET and src["cell"] == "A8"
    assert src["evidence_id"].startswith("ev_")
    qty = first["fields"]["qty"]
    assert qty["value"] == "2" and qty["raw"] == 2  # Decimal 规范值与原值并存


def test_duplicate_part_code_kept_as_distinct_rows(tmp_path):
    """重复料号：row_keyed 策略下按物理行保留，绝不 dict 覆盖丢行。"""
    _, _, validation, out = _adapt(
        tmp_path, [("0P1", 2, 10.5), ("0P1", 3, 4.25)],
        strategy="row_keyed")
    assert not validation.blocking
    keys = [r["record_key"] for r in out["records"]]
    assert keys == ["0P1", "0P1#row9"]
    assert out["records"][0]["fields"]["qty"]["value"] == "2"
    assert out["records"][1]["fields"]["qty"]["value"] == "3"
    assert out["records"][0]["row"] != out["records"][1]["row"]


def test_reconcile_mismatch_rejected(tmp_path):
    """数量×单件重 ≠ 总净重 → 适配复核拒绝（代码实现的业务规则）。"""
    path = tmp_path / "inv.xlsx"
    _write_invoice(path, [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    import openpyxl
    wb = openpyxl.load_workbook(path)
    ws = wb[SHEET]
    ws["D7"] = "U Weight"
    ws["E7"] = "Net Weight"
    ws["D8"] = 1.5
    ws["E8"] = 99.0   # 2×1.5=3 ≠ 99
    ws["D9"] = 1.0
    ws["E9"] = 3.0    # 3×1.0=3 ✓
    wb.save(path)
    bundle = extract_workbook(str(path))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    p["field_mappings"] += [
        {"field": "unit_weight", "role": "detail",
         "op": {"op": "column", "region": region.region_id,
                "column": {"kind": "header", "text": "U Weight",
                           "header_row": 7},
                "rows": {"kind": "explicit", "first": 8, "last": 9}}},
        {"field": "net_weight", "role": "detail",
         "op": {"op": "column", "region": region.region_id,
                "column": {"kind": "header", "text": "Net Weight",
                           "header_row": 7},
                "rows": {"kind": "explicit", "first": 8, "last": 9}}},
    ]
    validation = validate_mapping(bundle, p)
    assert not validation.blocking
    with pytest.raises(MappingRejectedError, match="NET_WEIGHT_MISMATCH"):
        build_standard_records(bundle, p, validation=validation)


def test_reconcile_consistent_passes(tmp_path):
    path = tmp_path / "inv.xlsx"
    _write_invoice(path, [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    import openpyxl
    wb = openpyxl.load_workbook(path)
    ws = wb[SHEET]
    ws["D7"] = "U Weight"
    ws["E7"] = "Net Weight"
    ws["D8"] = 1.5; ws["E8"] = 3.0
    ws["D9"] = 1.0; ws["E9"] = 3.0
    wb.save(path)
    bundle = extract_workbook(str(path))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    for field, hdr in (("unit_weight", "U Weight"), ("net_weight", "Net Weight")):
        p["field_mappings"].append({
            "field": field, "role": "detail",
            "op": {"op": "column", "region": region.region_id,
                   "column": {"kind": "header", "text": hdr,
                              "header_row": 7},
                   "rows": {"kind": "explicit", "first": 8, "last": 9}}})
    validation = validate_mapping(bundle, p)
    out = build_standard_records(bundle, p, validation=validation)
    assert not validation.blocking and not out["issues"]


def test_blocking_mapping_rejected(tmp_path):
    """验证有 blocking 失败时适配器拒绝产出（不得绕过验证）。"""
    path = tmp_path / "inv.xlsx"
    _write_invoice(path, [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    bundle = extract_workbook(str(path))
    p = _proposal(bundle, bundle.regions[0])
    p["bundle_digest"] = "d" * 64  # 伪造
    with pytest.raises(MappingRejectedError, match="BUNDLE_DIGEST"):
        build_standard_records(bundle, p)


def test_scalar_field_included(tmp_path):
    _, _, validation, out = _adapt(
        tmp_path, [("0P1", 2, 10.5), ("0P2", 3, 4.25)],
        extra={"E1": "INV-SYN-9"})
    # invoice_no 不在 parts_invoice_v1 profile 必填中；通过显式映射带出
    path = tmp_path / "inv.xlsx"
    bundle = extract_workbook(str(path))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    p["field_mappings"].append({
        "field": "invoice_no", "role": "scalar",
        "op": {"op": "cell", "region": region.region_id, "cell": "E1"}})
    validation = validate_mapping(bundle, p)
    assert not validation.blocking
    out = build_standard_records(bundle, p, validation=validation)
    assert all(r["fields"]["invoice_no"]["value"] == "INV-SYN-9"
               for r in out["records"])


def test_output_json_serializable(tmp_path):
    import json
    _, _, _, out = _adapt(tmp_path, [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    json.dumps(out, ensure_ascii=False)  # 不抛异常即可
    assert out["bundle_id"].startswith("eb_")
    assert len(out["bundle_digest"]) == 64
    assert out["result_id"].startswith("vr_")
