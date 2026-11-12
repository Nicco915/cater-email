"""映射验证：伪造引用/越域/截断/丢行/重复料号/表头冲突/关联不符。

工作簿全部在临时目录以合成内容生成，不依赖 repository 商业样例。
"""
import openpyxl
import pytest

from cater.core.evidence import WorkbookLimits, extract_workbook
from cater.core.mapping import validate_mapping

SHEET = "CI-For Dealer (2)"


def _write_invoice(path, rows, extra=None, trailing=None):
    """rows: [(part_code, qty, unit_price), ...]；extra/trailing: {A1ref: value}。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET
    ws["A1"] = "Commercial Invoice"
    ws["A7"] = "Part Code"
    ws["B7"] = "Qty"
    ws["C7"] = "Unit Price"
    r = 8
    for part_code, qty, price in rows:
        ws.cell(r, 1).value = part_code
        ws.cell(r, 2).value = qty
        ws.cell(r, 3).value = price
        r += 1
    if extra:
        for cell, value in extra.items():
            ws[cell] = value
    if trailing is not None:
        for cell, value in trailing.items():
            ws[cell] = value
    wb.save(path)


def _proposal(bundle, region, **overrides):
    src = bundle.sources[0].source_id
    identity_rows = overrides.pop("identity_rows", None)
    qty_col = overrides.pop("qty_col", 2)
    price_col = overrides.pop("price_col", 3)
    p = {
        "schema_version": 1,
        "proposal_id": overrides.pop("proposal_id", "mp_t"),
        "bundle_id": bundle.bundle_id,
        "bundle_digest": bundle.digest(),
        "candidate_scope": {"kind": "parts", "source_ids": [src]},
        "region_refs": [region.region_id],
        "profile_refs": [{"name": "parts_invoice_v1", "params": {}}],
        "field_mappings": [{
            "field": "part_code", "role": "detail",
            "op": {"op": "column", "region": region.region_id,
                   "column": {"kind": "header", "text": "Part Code",
                              "header_row": 7},
                   "rows": identity_rows or {"kind": "explicit",
                                             "first": 8, "last": 9}},
        }, {
            "field": "qty", "role": "detail",
            "op": {"op": "column", "region": region.region_id,
                   "column": {"kind": "index", "index": qty_col},
                   "rows": {"kind": "explicit", "first": 8, "last": 9}},
        }, {
            "field": "unit_price", "role": "detail",
            "op": {"op": "column", "region": region.region_id,
                   "column": {"kind": "index", "index": price_col},
                   "rows": {"kind": "explicit", "first": 8, "last": 9}},
        }],
    }
    p.update(overrides)
    return p


def _good(path):
    _write_invoice(path, [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    bundle = extract_workbook(str(path))
    region = bundle.regions[0]
    return bundle, region, _proposal(bundle, region)


def test_full_valid_mapping_not_blocking(tmp_path):
    bundle, region, p = _good(tmp_path / "ok.xlsx")
    v = validate_mapping(bundle, p)
    assert not v.blocking, [c.rule_id for c in v.checks if c.status == "fail"]
    assert v.check("SCHEMA_VALID").status == "pass"
    assert v.check("ROW_COVERAGE").status == "pass"


def test_forged_bundle_digest_blocked(tmp_path):
    bundle, region, p = _good(tmp_path / "a.xlsx")
    p["bundle_digest"] = "c" * 64
    v = validate_mapping(bundle, p)
    assert v.blocking
    c = v.check("BUNDLE_DIGEST")
    assert c.status == "fail" and c.blocking


def test_reference_to_missing_region_blocked(tmp_path):
    bundle, region, p = _good(tmp_path / "b.xlsx")
    p["field_mappings"][0]["op"]["region"] = "reg_" + "0" * 24
    v = validate_mapping(bundle, p)
    assert v.blocking
    assert v.check("REFS_EXIST").status == "fail"


def test_cross_source_region_out_of_scope(tmp_path):
    """多来源证据束中，映射触碰票域之外来源的区域 → SCOPE_SOURCES 阻断。

    区域 ID 由内容寻址派生：跨票伪造的区域在本束内根本不存在
    （REFS_EXIST 同样阻断），此处覆盖“区域真实存在但越域”的防线。
    """
    _write_invoice(tmp_path / "main.xlsx", [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    bundle = extract_workbook(str(tmp_path / "main.xlsx"))
    mail = __import__("cater.core.evidence", fromlist=["extract_mail_text"]
                      ).extract_mail_text(
        "Order 0P1 confirmed", message_id="<other-ticket>")
    bundle.add_source(mail.sources[0])
    bundle.add_region(mail.regions[0])
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    p["candidate_scope"]["source_ids"] = [bundle.sources[0].source_id]
    # 把身份映射指向同一束内另一来源（另一票正文）的区域
    p["field_mappings"][0]["op"]["region"] = mail.regions[0].region_id
    v = validate_mapping(bundle, p)
    assert v.blocking
    assert v.check("SCOPE_SOURCES").status == "fail"


def test_foreign_region_reference_blocked(tmp_path):
    """跨票伪造的区域 ID（另一文件的同名区域）在本束内不存在。"""
    _write_invoice(tmp_path / "main.xlsx", [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    _write_invoice(tmp_path / "other.xlsx", [("0Q1", 1, 1.0), ("0Q2", 1, 1.0)])
    b1 = extract_workbook(str(tmp_path / "main.xlsx"))
    b2 = extract_workbook(str(tmp_path / "other.xlsx"))
    p = _proposal(b1, b1.regions[0])
    p["field_mappings"][0]["op"]["region"] = b2.regions[0].region_id
    v = validate_mapping(b1, p)
    assert v.blocking
    assert v.check("REFS_EXIST").status == "fail"


def test_truncated_region_blocks_delivery(tmp_path):
    _write_invoice(tmp_path / "t.xlsx", [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    bundle = extract_workbook(str(tmp_path / "t.xlsx"),
                              limits=WorkbookLimits(max_cells_per_sheet=5))
    region = bundle.regions[0]
    assert region.truncated
    p = _proposal(bundle, region)
    v = validate_mapping(bundle, p)
    assert v.blocking
    assert v.check("COVERAGE_COMPLETE").status == "fail"


def test_moved_columns_still_resolve(tmp_path):
    """移列反例：表头整体移到 D 列，语义表头定位仍工作。"""
    _write_invoice(tmp_path / "mv.xlsx", [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    wb = openpyxl.load_workbook(tmp_path / "mv.xlsx")
    ws = wb[SHEET]
    moved = {r: [ws.cell(r, c).value for c in (1, 2, 3)] for r in (7, 8, 9)}
    for r in (7, 8, 9):
        for c in (1, 2, 3):
            ws.cell(r, c).value = None
    for r in (7, 8, 9):
        for offset, value in enumerate(moved[r]):
            ws.cell(r, 4 + offset).value = value
    wb.save(tmp_path / "mv.xlsx")
    bundle = extract_workbook(str(tmp_path / "mv.xlsx"))
    region = bundle.regions[0]
    p = _proposal(bundle, region, qty_col=5, price_col=6)
    # 身份列改为 header 文本定位（移列后原 index 1 已清空）
    p["field_mappings"][0]["op"]["column"] = {
        "kind": "header", "text": "Part Code", "header_row": 7}
    v = validate_mapping(bundle, p)
    assert not v.blocking, [(c.rule_id, c.reason) for c in v.checks
                            if c.status == "fail"]


def test_merged_header_resolves_to_anchor(tmp_path):
    """合并表头反例：两列表头合并，merge 区域记录、列解析正常。"""
    _write_invoice(tmp_path / "mg.xlsx", [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    wb = openpyxl.load_workbook(tmp_path / "mg.xlsx")
    ws = wb[SHEET]
    ws.merge_cells("A7:B7")
    ws["A7"] = "Part Code"
    wb.save(tmp_path / "mg.xlsx")
    bundle = extract_workbook(str(tmp_path / "mg.xlsx"))
    region = bundle.regions[0]
    assert any("A7:B7" in m or "A7" in m for m in region.merges)
    p = _proposal(bundle, region)
    v = validate_mapping(bundle, p)
    assert not v.blocking, [c.reason for c in v.checks if c.status == "fail"]


def test_two_line_header_supported(tmp_path):
    _write_invoice(tmp_path / "th.xlsx", [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    wb = openpyxl.load_workbook(tmp_path / "th.xlsx")
    ws = wb[SHEET]
    ws["A6"] = "Details"
    ws["A7"] = "Part Code"
    wb.save(tmp_path / "th.xlsx")
    bundle = extract_workbook(str(tmp_path / "th.xlsx"))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    # 表头行 7 识别不变
    v = validate_mapping(bundle, p)
    assert not v.blocking


def test_unexplained_rows_block(tmp_path):
    """明细区有内容但未归属、未排除的行 → UNEXPLAINED_ROWS 阻断。"""
    _write_invoice(tmp_path / "ur.xlsx",
                   [("0P1", 2, 10.5), ("0P2", 3, 4.25)],
                   trailing={"A10": "0P3-MISSING-MAPPING"})
    bundle = extract_workbook(str(tmp_path / "ur.xlsx"))
    region = bundle.regions[0]
    p = _proposal(bundle, region,
                  identity_rows={"kind": "explicit", "first": 8, "last": 9})
    v = validate_mapping(bundle, p)
    assert v.blocking
    c = v.check("ROW_COVERAGE")
    assert c.status == "fail"
    assert 10 in (c.observed or {}).get(region.region_id, [])


def test_exclusion_requires_review(tmp_path):
    _write_invoice(tmp_path / "ex.xlsx", [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    bundle = extract_workbook(str(tmp_path / "ex.xlsx"))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    p["exclusions"] = [{"region": region.region_id, "rows": [9],
                        "reason": "freight line"}]
    v = validate_mapping(bundle, p)
    assert v.blocking
    assert v.check("EXCLUSIONS_REVIEW").status == "fail"


def test_duplicate_part_code_requires_row_keyed(tmp_path):
    _write_invoice(tmp_path / "dup.xlsx", [("0P1", 2, 10.5), ("0P1", 3, 4.25)])
    bundle = extract_workbook(str(tmp_path / "dup.xlsx"))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    v = validate_mapping(bundle, p)
    assert v.blocking
    assert v.check("DUPLICATE_IDENTITY").status == "fail"
    p2 = _proposal(bundle, region, identity_strategy="row_keyed")
    v2 = validate_mapping(bundle, p2)
    c = v2.check("DUPLICATE_IDENTITY")
    assert c.status == "pass" and not c.blocking
    assert not v2.blocking


def test_header_ambiguity_conflict(tmp_path):
    """同一表头文本命中两列 → 多候选冲突，禁止猜测取一。"""
    _write_invoice(tmp_path / "am.xlsx", [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    wb = openpyxl.load_workbook(tmp_path / "am.xlsx")
    ws = wb[SHEET]
    ws["F7"] = "Part Code"
    wb.save(tmp_path / "am.xlsx")
    bundle = extract_workbook(str(tmp_path / "am.xlsx"))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    v = validate_mapping(bundle, p)
    c = v.check("REFS_RESOLVE")
    assert c.status == "fail"
    assert "多候选" in c.reason


def test_identity_link_mismatch_blocks(tmp_path):
    _write_invoice(tmp_path / "lk.xlsx", [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    bundle = extract_workbook(str(tmp_path / "lk.xlsx"))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    p["identity_links"] = [{
        "left": {"field": "part_code", "region": region.region_id},
        "right": {"field": "qty", "region": region.region_id},
    }]
    v = validate_mapping(bundle, p)
    assert v.blocking
    c = v.check("IDENTITY_LINK")
    assert c.status == "fail"


def test_identity_link_region_mismatch_blocks(tmp_path):
    _write_invoice(tmp_path / "lk2.xlsx", [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    bundle = extract_workbook(str(tmp_path / "lk2.xlsx"))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    p["identity_links"] = [{
        "left": {"field": "part_code", "region": region.region_id},
        "right": {"field": "qty", "region": "reg_" + "9" * 24},
    }]
    v = validate_mapping(bundle, p)
    assert v.blocking
    assert v.check("IDENTITY_LINK").status == "fail"


def test_numeric_type_check_via_profile(tmp_path):
    _write_invoice(tmp_path / "nt.xlsx", [("0P1", "not-a-number", 10.5),
                                          ("0P2", 3, 4.25)])
    bundle = extract_workbook(str(tmp_path / "nt.xlsx"))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    v = validate_mapping(bundle, p)
    assert v.blocking
    c = v.check("FIELD_TYPES")
    assert c.status == "fail"
    assert any(f["problem"] == "not_numeric_or_not_finite"
                   for f in c.observed)


def test_unknown_profile_blocks(tmp_path):
    _write_invoice(tmp_path / "up.xlsx", [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    bundle = extract_workbook(str(tmp_path / "up.xlsx"))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    p["profile_refs"] = [{"name": "kit_allocated_final_v9", "params": {}}]
    v = validate_mapping(bundle, p)
    assert v.blocking
    assert v.check("PROFILE_KNOWN").status == "fail"


def test_missing_required_field_via_profile(tmp_path):
    """缺 unit_price 必填字段 → FIELD_TYPES 阻断。"""
    _write_invoice(tmp_path / "mr.xlsx", [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    bundle = extract_workbook(str(tmp_path / "mr.xlsx"))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    p["field_mappings"] = [m for m in p["field_mappings"]
                           if m["field"] != "unit_price"]
    v = validate_mapping(bundle, p)
    assert v.blocking
    assert v.check("FIELD_TYPES").status == "fail"


def test_scalar_cell_op(tmp_path):
    """标量引用（如发票号单元格）可用 cell 操作，校验通过。"""
    _write_invoice(tmp_path / "sc.xlsx", [("0P1", 2, 10.5), ("0P2", 3, 4.25)],
                   extra={"E1": "INV-SYN-001"})
    bundle = extract_workbook(str(tmp_path / "sc.xlsx"))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    p["field_mappings"].append({
        "field": "invoice_no", "role": "scalar",
        "op": {"op": "cell", "region": region.region_id, "cell": "E1"},
    })
    v = validate_mapping(bundle, p)
    assert not v.blocking, [c.reason for c in v.checks if c.status == "fail"]


def test_empty_cell_reference_blocked(tmp_path):
    """引用空单元格作为取值依据 → REFS_RESOLVE 阻断。"""
    _write_invoice(tmp_path / "ec.xlsx", [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    bundle = extract_workbook(str(tmp_path / "ec.xlsx"))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    p["field_mappings"].append({
        "field": "invoice_no", "role": "scalar",
        "op": {"op": "cell", "region": region.region_id, "cell": "Z50"},
    })
    v = validate_mapping(bundle, p)
    assert v.blocking
    assert v.check("REFS_RESOLVE").status == "fail"


def test_unknown_op_fails_schema_not_engine(tmp_path):
    """任意表达式在 schema 层即被拒绝，验证器只产出失败 check 不抛异常。"""
    _write_invoice(tmp_path / "xo.xlsx", [("0P1", 2, 10.5), ("0P2", 3, 4.25)])
    bundle = extract_workbook(str(tmp_path / "xo.xlsx"))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    p["field_mappings"][0]["op"] = {"op": "excel_formula",
                                    "expr": "=SUM(B8:B9)*0.9"}
    v = validate_mapping(bundle, p)
    assert v.blocking
    assert v.check("SCHEMA_VALID").status == "fail"
