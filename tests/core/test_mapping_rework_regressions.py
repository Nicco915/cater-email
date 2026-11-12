"""协调者审核返工反例（A-G）：逐行数值、validation 复用、可信边界、
截断 fail-closed、跨区 join、严格反序列化、可执行资格。

所有输入为临时目录合成数据；复现协调者独立构造的复现路径。
"""
import copy

import openpyxl
import pytest

from cater.core.evidence import (BundleSchemaError, extract_workbook,
                                 load_bundle)
from cater.core.mapping import (MappingRejectedError,
                                build_standard_records, validate_mapping)

from test_mapping_validation import SHEET, _proposal, _write_invoice


def _bundle_with_rows(tmp_path, rows, name="rw.xlsx"):
    path = tmp_path / name
    _write_invoice(path, rows)
    bundle = extract_workbook(str(path))
    return bundle, _proposal(bundle, bundle.regions[0])


# ----------------------------------------------------------------------
# A：逐行必填与 finite/合理量级（正式入口统一结构化拒绝）
# ----------------------------------------------------------------------

@pytest.mark.parametrize("bad_qty", [None, "NaN", "Infinity", "-Infinity",
                                       "1e99999", "not-a-number", True])
def test_per_row_numeric_rejected(tmp_path, bad_qty):
    bundle, p = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", bad_qty, 4.25)])
    validation = validate_mapping(bundle, p)
    assert validation.blocking
    assert validation.check("FIELD_TYPES").status == "fail"
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, p)


def test_blank_qty_row_blocks_and_no_leakage(tmp_path):
    """缺 qty 的行既不产出也不让 Decimal 异常泄漏。"""
    bundle, p = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", None, 4.25)])
    with pytest.raises(MappingRejectedError) as exc:
        build_standard_records(bundle, p)
    assert "REQUIRED" in str(exc.value) or "FIELD_TYPES" in str(exc.value)


def test_scalar_broadcast_validated(tmp_path):
    """标量映射取值同样过 finite/量级校验，不与逐行必填混同。"""
    path = tmp_path / "scalar.xlsx"
    _write_invoice(path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    wb = openpyxl.load_workbook(path)
    wb[SHEET]["E1"] = "Infinity"
    wb.save(path)
    bundle = extract_workbook(str(path))
    p = _proposal(bundle, bundle.regions[0])
    p["field_mappings"].append({
        "field": "amount", "role": "scalar",
        "op": {"op": "cell", "region": bundle.regions[0].region_id,
               "cell": "E1"}})
    with pytest.raises(MappingRejectedError, match="SCALAR_NUMERIC_INVALID"):
        build_standard_records(bundle, p)


# ----------------------------------------------------------------------
# B：ValidationResult 不是审批凭据
# ----------------------------------------------------------------------

def test_reused_validation_with_forged_digest_rejected(tmp_path):
    bundle, p = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    good_validation = validate_mapping(bundle, p)
    bad = copy.deepcopy(p)
    bad["bundle_digest"] = "0" * 64
    with pytest.raises(MappingRejectedError, match="BUNDLE_DIGEST"):
        build_standard_records(bundle, bad, validation=good_validation)


def test_reused_validation_with_tampered_mapping_rejected(tmp_path):
    """同 proposal_id 改映射后复用旧 validation 同样无效。"""
    bundle, p = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    good_validation = validate_mapping(bundle, p)
    tampered = copy.deepcopy(p)
    tampered["field_mappings"] = tampered["field_mappings"][:1]
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, tampered, validation=good_validation)


def test_empty_checks_result_not_credential(tmp_path):
    from cater.core.mapping import ValidationResult
    bundle, p = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    fake = ValidationResult(bundle_id=bundle.bundle_id,
                            proposal_id=p["proposal_id"], checks=[])
    assert fake.blocking is False  # 空结果本身“不阻断”
    tampered = copy.deepcopy(p)
    tampered["bundle_digest"] = "0" * 64
    with pytest.raises(MappingRejectedError):
        # 空 checks 的“通过”结果不能作为放行凭据：适配器总是复核
        build_standard_records(bundle, tampered, validation=fake)


# ----------------------------------------------------------------------
# C：可信覆盖边界（模型裁剪范围不能自证完整）与全局 incomplete
# ----------------------------------------------------------------------

def test_cropped_rows_do_not_prove_coverage(tmp_path):
    bundle, p = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    crop = copy.deepcopy(p)
    for m in crop["field_mappings"]:
        m["op"]["rows"] = {"kind": "explicit", "first": 9, "last": 9}
    v = validate_mapping(bundle, crop)
    assert v.check("ROW_COVERAGE").status == "fail"
    assert v.blocking
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, crop)


def test_leading_rows_outside_declared_range_flagged(tmp_path):
    """首行裁剪（first=8,last=8 丢下尾行）同样被可信上界检出。"""
    bundle, p = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    crop = copy.deepcopy(p)
    for m in crop["field_mappings"]:
        m["op"]["rows"] = {"kind": "explicit", "first": 8, "last": 8}
    v = validate_mapping(bundle, crop)
    assert v.check("ROW_COVERAGE").status == "fail"


def test_global_incomplete_fails_closed(tmp_path):
    """max_sheets 等全局 incomplete（被触碰区域未 truncated）也阻断。"""
    from cater.core.evidence import WorkbookLimits
    path = tmp_path / "g.xlsx"
    _write_invoice(path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    wb = openpyxl.load_workbook(path)
    for i in range(70):
        wb.create_sheet(f"S{i}")["A1"] = i
    wb.save(path)
    bundle = extract_workbook(str(path), limits=WorkbookLimits(max_sheets=8))
    assert bundle.coverage["complete"] is False
    p = _proposal(bundle, bundle.regions[0])
    v = validate_mapping(bundle, p)
    assert v.check("GLOBAL_COVERAGE").status == "fail"
    assert v.blocking


def test_total_row_bounds_detail_scan(tmp_path):
    """TOTAL 行结束明细块：其下方的备注行不算未解释。"""
    bundle, p = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    prop = copy.deepcopy(p)
    for m in prop["field_mappings"]:
        m["op"]["rows"] = {"kind": "explicit", "first": 8, "last": 9}
    v = validate_mapping(bundle, prop)
    assert not v.blocking, [c.reason for c in v.checks if c.status == "fail"]


# ----------------------------------------------------------------------
# D：截断 fail-closed（值/全局状态），严格反序列化防线
# ----------------------------------------------------------------------

def test_cell_text_truncation_marks_incomplete(tmp_path):
    from cater.core.evidence import WorkbookLimits
    path = tmp_path / "tv.xlsx"
    _write_invoice(path, [("SYN-A-LONG-CODE", 2, 10.5), ("SYN-B", 3, 4.25)])
    bundle = extract_workbook(str(path), limits=WorkbookLimits(max_cell_text=4))
    assert bundle.coverage["complete"] is False
    codes = {r["code"] for r in bundle.coverage["incomplete_reasons"]}
    assert "TRUNCATED_VALUE" in codes
    p = _proposal(bundle, bundle.regions[0])
    v = validate_mapping(bundle, p)
    assert v.check("GLOBAL_COVERAGE").status == "fail"


def test_load_bundle_rejects_bool_schema_version(tmp_path):
    bundle, _ = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    data = bundle.to_dict()
    data["schema_version"] = True  # True == 1，必须是真 int
    with pytest.raises(BundleSchemaError):
        load_bundle(data)


def test_load_bundle_rejects_fake_string_completeness(tmp_path):
    bundle, _ = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    data = bundle.to_dict()
    data["coverage"] = {"complete": "false", "incomplete_reasons": []}
    data["digest"] = None  # 先绕过 digest，单测结构防线
    with pytest.raises(BundleSchemaError):
        load_bundle(data)


def test_load_bundle_validates_derived_ids_and_uniqueness(tmp_path):
    bundle, _ = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    # 交换两个单元格的 evidence_id（伪造派生 ID）
    data = bundle.to_dict()
    cells = data["regions"][0]["cells"]
    if len(cells) >= 2:
        cells[0]["evidence_id"], cells[1]["evidence_id"] = \
            cells[1]["evidence_id"], cells[0]["evidence_id"]
        data["digest"] = None
        with pytest.raises(BundleSchemaError, match="evidence_id"):
            load_bundle(data)
    # 重复坐标
    data = bundle.to_dict()
    cells = data["regions"][0]["cells"]
    if len(cells) >= 2:
        cells[1]["locator"] = dict(cells[0]["locator"])
        data["digest"] = None
        with pytest.raises(BundleSchemaError, match="重复坐标"):
            load_bundle(data)


def test_load_bundle_accepts_dataclass_path_with_same_guards(tmp_path):
    bundle, _ = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    assert load_bundle(bundle) is bundle  # dataclass 复核路径
    bundle.regions[0].cells[0].raw_type = "hologram"
    with pytest.raises(BundleSchemaError, match="raw_type"):
        load_bundle(bundle)


# ----------------------------------------------------------------------
# E：跨 region 结合与真实 join
# ----------------------------------------------------------------------

def _two_region_bundle(tmp_path):
    """同票两个工作表：表1 明细（料号乱序），表2 同 ID 另一顺序。"""
    path = tmp_path / "two.xlsx"
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Invoice"
    ws1["A7"] = "Part Code"; ws1["B7"] = "Qty"; ws1["C7"] = "Unit Price"
    ws1["A8"] = "SYN-B"; ws1["B8"] = 3; ws1["C8"] = 4.25
    ws1["A9"] = "SYN-A"; ws1["B9"] = 2; ws1["C9"] = 10.5
    ws2 = wb.create_sheet("Supplement")
    ws2["A1"] = "Part Code"; ws2["B1"] = "COO"
    ws2["A2"] = "SYN-A"; ws2["B2"] = "CN"
    ws2["A3"] = "SYN-B"; ws2["B3"] = "DE"
    wb.save(path)
    return extract_workbook(str(path))


def _join_proposal(bundle, reg_inv, reg_sup, *, link_field="part_code_supp"):
    """跨表 join 提案：补充表身份列以辅助字段名映射，仅供 link 配对。"""
    return {
        "schema_version": 1,
        "proposal_id": "mp_join",
        "bundle_id": bundle.bundle_id,
        "bundle_digest": bundle.digest(),
        "candidate_scope": {"kind": "parts",
                            "source_ids": [bundle.sources[0].source_id]},
        "region_refs": [reg_inv.region_id, reg_sup.region_id],
        "profile_refs": [{"name": "parts_invoice_v1", "params": {}}],
        "field_mappings": [
            {"field": "part_code", "role": "detail",
             "op": {"op": "column", "region": reg_inv.region_id,
                    "column": {"kind": "header", "text": "Part Code",
                               "header_row": 7},
                    "rows": {"kind": "explicit", "first": 8, "last": 9}}},
            {"field": "qty", "role": "detail",
             "op": {"op": "column", "region": reg_inv.region_id,
                    "column": {"kind": "index", "index": 2},
                    "rows": {"kind": "explicit", "first": 8, "last": 9}}},
            {"field": "unit_price", "role": "detail",
             "op": {"op": "column", "region": reg_inv.region_id,
                    "column": {"kind": "index", "index": 3},
                    "rows": {"kind": "explicit", "first": 8, "last": 9}}},
            {"field": "coo", "role": "detail",
             "op": {"op": "column", "region": reg_sup.region_id,
                    "column": {"kind": "header", "text": "COO",
                               "header_row": 1},
                    "rows": {"kind": "explicit", "first": 2, "last": 3}}},
            {"field": link_field, "role": "detail",
             "op": {"op": "column", "region": reg_sup.region_id,
                    "column": {"kind": "header", "text": "Part Code",
                               "header_row": 1},
                    "rows": {"kind": "explicit", "first": 2, "last": 3}}},
        ],
        "identity_links": [{
            "left": {"field": "part_code", "region": reg_inv.region_id},
            "right": {"field": link_field, "region": reg_sup.region_id},
        }],
    }


def test_cross_region_field_requires_link(tmp_path):
    """跨区域字段未声明 identity_link → 拒绝（不按相同行号拼接）。"""
    bundle = _two_region_bundle(tmp_path)
    reg_inv, reg_sup = bundle.regions[0], bundle.regions[1]
    src = bundle.sources[0].source_id
    p = {
        "schema_version": 1, "proposal_id": "mp_xr",
        "bundle_id": bundle.bundle_id, "bundle_digest": bundle.digest(),
        "candidate_scope": {"kind": "parts", "source_ids": [src]},
        "region_refs": [reg_inv.region_id, reg_sup.region_id],
        "profile_refs": [{"name": "parts_invoice_v1", "params": {}}],
        "field_mappings": [
            {"field": "part_code", "role": "detail",
             "op": {"op": "column", "region": reg_inv.region_id,
                    "column": {"kind": "header", "text": "Part Code",
                               "header_row": 7},
                    "rows": {"kind": "explicit", "first": 8, "last": 9}}},
            {"field": "qty", "role": "detail",
             "op": {"op": "column", "region": reg_inv.region_id,
                    "column": {"kind": "index", "index": 2},
                    "rows": {"kind": "explicit", "first": 8, "last": 9}}},
            {"field": "coo", "role": "detail",
             "op": {"op": "column", "region": reg_sup.region_id,
                    "column": {"kind": "header", "text": "COO",
                               "header_row": 1},
                    "rows": {"kind": "explicit", "first": 2, "last": 3}}},
        ],
    }
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, p)


def test_cross_region_join_reversed_order_pairs_by_identity(tmp_path):
    """顺序相反的两表经 identity_link 按身份配对，不按行号。"""
    bundle = _two_region_bundle(tmp_path)
    reg_inv, reg_sup = bundle.regions[0], bundle.regions[1]
    pj = _join_proposal(bundle, reg_inv, reg_sup)
    out = build_standard_records(bundle, pj)
    by_key = {r["record_key"]: r for r in out["records"]}
    # SYN-A 在 Invoice 第 9 行、SYN-B 在第 8 行；补充表顺序相反；
    # 按身份配对后 coo 必须跟随料号而非行号。
    assert by_key["SYN-A"]["fields"]["coo"]["value"] == "CN"
    assert by_key["SYN-B"]["fields"]["coo"]["value"] == "DE"
    for r in out["records"]:
        assert r["row_id"].count("|") == 2  # source|region|row


def test_cross_region_join_count_mismatch_rejected(tmp_path):
    """对方表同一 ID 数量不同 → join 不确定，拒绝。"""
    path = tmp_path / "dupsupp.xlsx"
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Invoice"
    ws1["A7"] = "Part Code"; ws1["B7"] = "Qty"; ws1["C7"] = "Unit Price"
    ws1["A8"] = "SYN-B"; ws1["B8"] = 3; ws1["C8"] = 4.25
    ws1["A9"] = "SYN-A"; ws1["B9"] = 2; ws1["C9"] = 10.5
    ws2 = wb.create_sheet("Supplement")
    ws2["A1"] = "Part Code"; ws2["B1"] = "COO"
    ws2["A2"] = "SYN-A"; ws2["B2"] = "CN"
    ws2["A3"] = "SYN-A"; ws2["B3"] = "CN"   # SYN-A 重复，与主表数量不一致
    wb.save(path)
    bundle = extract_workbook(str(path))
    reg_inv, reg_sup = bundle.regions[0], bundle.regions[1]
    pj = _join_proposal(bundle, reg_inv, reg_sup)
    v = validate_mapping(bundle, pj)
    assert v.check("IDENTITY_LINK").status == "fail"
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, pj)


def test_record_key_hash_collision_avoided(tmp_path):
    """料号本身含 "#rowN" 时展示键不互相覆盖。"""
    bundle, p = _bundle_with_rows(
        tmp_path, [("0P1#row9", 2, 10.5), ("0P1", 3, 4.25), ("0P1", 1, 2.0)],
        name="hash.xlsx")
    p["identity_strategy"] = "row_keyed"
    p["field_mappings"][0]["op"]["rows"] = {
        "kind": "explicit", "first": 8, "last": 10}
    for m in p["field_mappings"][1:]:
        m["op"]["rows"] = {"kind": "explicit", "first": 8, "last": 10}
    out = build_standard_records(bundle, p)
    keys = [r["record_key"] for r in out["records"]]
    assert len(keys) == len(set(keys)) == 3
    assert all(r["row_id"] for r in out["records"])


# ----------------------------------------------------------------------
# G：可执行资格（profile/unresolved_questions/trusted_scope）
# ----------------------------------------------------------------------

def test_no_profile_not_executable(tmp_path):
    bundle, p = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    p["profile_refs"] = []
    v = validate_mapping(bundle, p)
    assert v.check("PROFILE_KNOWN").status == "fail"
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, p)


def test_multiple_profiles_not_executable(tmp_path):
    bundle, p = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    p["profile_refs"].append({"name": "parts_invoice_v1", "params": {}})
    v = validate_mapping(bundle, p)
    assert v.check("PROFILE_KNOWN").status == "fail"


def test_unsupported_profile_params_not_executable(tmp_path):
    bundle, p = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    p["profile_refs"] = [{"name": "parts_invoice_v1",
                          "params": {"formula": "=B8*1.1"}}]
    v = validate_mapping(bundle, p)
    assert v.check("PROFILE_KNOWN").status == "fail"
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, p)


def test_unresolved_questions_block_adapter(tmp_path):
    """未解决问题：可展示为建议，不具备可执行资格。"""
    bundle, p = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    p["unresolved_questions"] = [
        {"question": "第二行是否费用行？", "evidence_refs": []}]
    v = validate_mapping(bundle, p)
    assert not v.blocking  # 验证不阻断（仍可展示）
    with pytest.raises(MappingRejectedError, match="unresolved_questions"):
        build_standard_records(bundle, p)


def test_trusted_scope_enforced_when_provided(tmp_path):
    """模型自行扩大 source_ids 不构成授权；trusted_scope 提供即强制。"""
    bundle, p = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    p["candidate_scope"]["source_ids"].append("src_" + "f" * 24)
    v = validate_mapping(bundle, p, trusted_scope={
        "source_ids": [bundle.sources[0].source_id]})
    assert v.check("TRUSTED_SCOPE").status == "fail"
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, p, trusted_scope={
            "source_ids": [bundle.sources[0].source_id]})
    # 未提供 trusted_scope：P1 独立用例可运行，输出如实标注
    out = build_standard_records(bundle, _proposal(bundle, bundle.regions[0]))
    assert out["trusted_scope_enforced"] is False
