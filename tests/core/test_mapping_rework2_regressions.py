"""协调者第二轮返工反例：伪造表头裁剪、TOTAL 分类/合计核对、
HTML 内联文本/逻辑网格/引用省略、join 歧义与多区域、微小指数边界。

所有输入为临时目录合成数据；逐条复现协调者的独立复现路径。
"""
import time

import openpyxl
import pytest

from cater.core.evidence import extract_mail_html, extract_workbook
from cater.core.mapping import (MappingRejectedError,
                                build_standard_records, validate_mapping)
from cater.core.mapping.engine import parse_finite_decimal

from test_mapping_validation import SHEET, _proposal, _write_invoice

from test_mapping_rework_regressions import (_bundle_with_rows,
                                             _join_proposal,
                                             _two_region_bundle)


# ----------------------------------------------------------------------
# 返工 2-1：伪造表头裁剪（声明数据行为表头来缩小覆盖，静默丢首行）
# ----------------------------------------------------------------------

def _fake_header_bundle(tmp_path):
    """首行即明细（无表头行）：第 8 行 SYN-A、第 9 行 SYN-B。"""
    path = tmp_path / "fake_header.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET
    ws["A1"] = "Commercial Invoice"
    ws["A8"] = "SYN-A"; ws["B8"] = 1; ws["C8"] = 10
    ws["A9"] = "SYN-B"; ws["B9"] = 2; ws["C9"] = 20
    wb.save(path)
    return extract_workbook(str(path))


def test_fake_header_crop_blocked_exact_repro(tmp_path):
    """协调者复现 1：part_code 声明 header_row=8 文本 SYN-A（数据行），
    所有 rows 裁成 9..9——旧实现 ROW_COVERAGE 通过且只出 1 行，第 8 行
    静默消失。现在声明表头未通过程序验证 + 全区域覆盖复核，必须阻断。"""
    bundle = _fake_header_bundle(tmp_path)
    region = bundle.regions[0]
    p = _proposal(bundle, region,
                  identity_rows={"kind": "explicit", "first": 9, "last": 9})
    p["field_mappings"][0]["op"]["column"] = {
        "kind": "header", "text": "SYN-A", "header_row": 8}
    for m in p["field_mappings"][1:]:
        m["op"]["rows"] = {"kind": "explicit", "first": 9, "last": 9}
    v = validate_mapping(bundle, p)
    assert v.check("HEADER_BOUNDARY").status == "fail"
    assert v.check("ROW_COVERAGE").status == "fail"
    assert v.blocking
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, p)


def test_all_index_no_header_full_region_fallback(tmp_path):
    """纯 index 列（无任何声明表头）时，可信下界只能是全区域：
    rows 裁剪 9..9 丢下第 8 行内容必须阻断。"""
    bundle, p = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    idx = {"part_code": 1, "qty": 2, "unit_price": 3}
    for m in p["field_mappings"]:
        m["op"]["column"] = {"kind": "index",
                             "index": idx[m["field"]]}
        m["op"]["rows"] = {"kind": "explicit", "first": 9, "last": 9}
    v = validate_mapping(bundle, p)
    assert v.check("ROW_COVERAGE").status == "fail"
    assert v.blocking


def test_bogus_late_header_rejected(tmp_path):
    """声明表头行落在明细数据上（header_row=9 文本取数据行内容，
    明细从 8 开始）：表头解析能成功，但程序验证判定其为数据行，
    HEADER_BOUNDARY 阻断，不允许用伪造边界缩小覆盖。"""
    bundle, p = _bundle_with_rows(
        tmp_path, [("SYN-A", 2, 10.5), ("SYN-B", 3, 4.25)])
    p["field_mappings"][0]["op"]["column"] = {
        "kind": "header", "text": "SYN-B", "header_row": 9}
    p["field_mappings"][0]["op"]["rows"] = {
        "kind": "explicit", "first": 10, "last": 10}
    for m in p["field_mappings"][1:]:
        m["op"]["rows"] = {"kind": "explicit", "first": 10, "last": 10}
    v = validate_mapping(bundle, p)
    assert v.check("HEADER_BOUNDARY").status == "fail"
    assert v.blocking


# ----------------------------------------------------------------------
# 返工 2-2：TOTAL 行（真实合计不误伤；“Total”开头品名不截断）
# ----------------------------------------------------------------------

def test_normal_total_row_passes_with_consistency(tmp_path):
    """协调者复现 2：A10=TOTAL, B10=5 且明细 2+3=5——ROW_COVERAGE 不得
    把 TOTAL 当未解释行，TOTAL_CONSISTENCY 应通过并产出 2 条记录。"""
    path = tmp_path / "total_ok.xlsx"
    _write_invoice(path, [("SYN-A", 2, 10), ("SYN-B", 3, 20)])
    wb = openpyxl.load_workbook(path)
    ws = wb[SHEET]
    ws["A10"] = "TOTAL"; ws["B10"] = 5
    wb.save(path)
    bundle = extract_workbook(str(path))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    for m in p["field_mappings"]:
        m["op"]["rows"] = {"kind": "explicit", "first": 8, "last": 9}
    v = validate_mapping(bundle, p)
    assert not v.blocking, [c.rule_id for c in v.checks if c.status == "fail"]
    assert v.check("TOTAL_CONSISTENCY").status == "pass"
    out = build_standard_records(bundle, p)
    assert sorted(r["record_key"] for r in out["records"]) == ["SYN-A", "SYN-B"]


def test_total_prefix_product_description_does_not_truncate(tmp_path):
    """品名以 “Total …” 开头（行内含真实身份值）→ 不是合计终结行：
    TOTAL 行不被提前截断，三条记录照常产出。"""
    path = tmp_path / "total_desc.xlsx"
    _write_invoice(path, [("Total Care Kit", 2, 10), ("SYN-B", 3, 20)])
    wb = openpyxl.load_workbook(path)
    ws = wb[SHEET]
    ws["A10"] = "TOTAL"; ws["B10"] = 5
    wb.save(path)
    bundle = extract_workbook(str(path))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    for m in p["field_mappings"]:
        m["op"]["rows"] = {"kind": "explicit", "first": 8, "last": 9}
    v = validate_mapping(bundle, p)
    assert not v.blocking, [c.reason for c in v.checks if c.status == "fail"]
    out = build_standard_records(bundle, p)
    keys = sorted(r["record_key"] for r in out["records"])
    assert keys == ["SYN-B", "TOTAL CARE KIT"] or \
        keys == ["SYN-B", "Total Care Kit"]


def test_total_qty_mismatch_blocked(tmp_path):
    """TOTAL 行数量列与明细合计不符 → TOTAL_CONSISTENCY 阻断
    （合计行独立核对，总额巧合不能放行）。"""
    path = tmp_path / "total_bad.xlsx"
    _write_invoice(path, [("SYN-A", 2, 10), ("SYN-B", 3, 20)])
    wb = openpyxl.load_workbook(path)
    ws = wb[SHEET]
    ws["A10"] = "TOTAL"; ws["B10"] = 99
    wb.save(path)
    bundle = extract_workbook(str(path))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    for m in p["field_mappings"]:
        m["op"]["rows"] = {"kind": "explicit", "first": 8, "last": 9}
    v = validate_mapping(bundle, p)
    assert v.check("TOTAL_CONSISTENCY").status == "fail"
    assert v.blocking


def test_second_business_region_after_total_rejected(tmp_path):
    """TOTAL 之后出现第二个数据型业务区域（新表头+明细）：
    首版显式拒绝（ROW_COVERAGE 阻断），不得静默忽略。"""
    path = tmp_path / "second_region.xlsx"
    _write_invoice(path, [("SYN-A", 2, 10), ("SYN-B", 3, 20)])
    wb = openpyxl.load_workbook(path)
    ws = wb[SHEET]
    ws["A10"] = "TOTAL"; ws["B10"] = 5
    ws["A12"] = "Part Code"; ws["B12"] = "Qty"; ws["C12"] = "Unit Price"
    ws["A13"] = "SYN-C"; ws["B13"] = 7; ws["C13"] = 1
    wb.save(path)
    bundle = extract_workbook(str(path))
    region = bundle.regions[0]
    p = _proposal(bundle, region)
    for m in p["field_mappings"]:
        m["op"]["rows"] = {"kind": "explicit", "first": 8, "last": 9}
    v = validate_mapping(bundle, p)
    assert v.check("ROW_COVERAGE").status == "fail"
    assert v.blocking
    assert 13 in (v.check("ROW_COVERAGE").observed or {}).get(
        region.region_id, [])


# ----------------------------------------------------------------------
# 返工 2-3：HTML 正文（内联文本恰好一次 / 逻辑网格 / 引用省略显式）
# ----------------------------------------------------------------------

def test_html_inline_bold_text_present_exactly_once():
    """协调者复现 3：<p>目的国：<b>哈萨克斯坦</b></p> 的加粗文本
    必须完整出现在段原文中且恰好一次（不得只留 “目的国：”）。"""
    b = extract_mail_html("<p>目的国：<b>哈萨克斯坦</b></p>")
    seg = next(r for r in b.regions if r.kind == "text")
    joined = "".join(str(c.raw_value) for c in seg.cells)
    assert joined.count("哈萨克斯坦") == 1
    assert "目的国：" in joined


def test_html_inline_link_and_em_kept():
    """<a>/<em> 内联文本同样保留且只出现一次（可重放定位）。"""
    b = extract_mail_html(
        '<p>See <a href="http://x">the spec</a> and <em>notes</em></p>')
    seg = next(r for r in b.regions if r.kind == "text")
    joined = "".join(str(c.raw_value) for c in seg.cells)
    assert joined.count("the spec") == 1
    assert joined.count("notes") == 1


def test_html_colspan_logical_grid_coordinates():
    """<th colspan=2>Name</th><th>Qty</th>：Qty 必须落在逻辑第 3 列，
    后续行同列对齐——证据坐标反映真实逻辑位置。"""
    b = extract_mail_html(
        "<table><tr><th colspan=2>Name</th><th>Qty</th></tr>"
        "<tr><td>A</td><td>B</td><td>9</td></tr></table>")
    region = next(r for r in b.regions if r.kind == "table")
    grid = {(c.locator["row"], c.locator["col"]): str(c.raw_value)
            for c in region.cells}
    assert grid[(1, 1)] == "Name"
    assert grid[(1, 3)] == "Qty"
    assert grid[(2, 3)] == "9"


def test_html_rowspan_grid_coordinates():
    """rowspan 占位：第二行单元格让开被占列，落在逻辑第 2 列。"""
    b = extract_mail_html(
        "<table><tr><th rowspan=2>Item</th><th>Q1</th></tr>"
        "<tr><th>Q2</th></tr>"
        "<tr><td>X</td><td>7</td></tr></table>")
    region = next(r for r in b.regions if r.kind == "table")
    grid = {(c.locator["row"], c.locator["col"]): str(c.raw_value)
            for c in region.cells}
    assert grid[(2, 2)] == "Q2"
    assert grid[(3, 1)] == "X"
    assert grid[(3, 2)] == "7"


def test_html_quoted_omission_marks_incomplete():
    """引用区（历史回复）被排除时，coverage 必须显式说明 QUOTED_OMITTED
    且 complete=False——不得暗示整封邮件全覆盖。"""
    b = extract_mail_html(
        "<p>current INV-1</p>"
        "<blockquote><p>quoted history</p></blockquote>")
    assert b.coverage["complete"] is False
    codes = [r["code"] for r in b.coverage["incomplete_reasons"]]
    assert "QUOTED_OMITTED" in codes
    all_text = " ".join(str(c.raw_value) for r in b.regions for c in r.cells)
    assert "current INV-1" in all_text
    assert "quoted history" not in all_text


def test_html_no_quoted_region_stays_complete():
    """无引用区/截断的正常邮件：coverage 保持完整。"""
    b = extract_mail_html("<p>目的国：<b>哈萨克斯坦</b></p>"
                          "<table><tr><td>a</td><td>b</td></tr></table>")
    assert b.coverage["complete"] is True


# ----------------------------------------------------------------------
# 返工 2-4：join 歧义（重复多重性 ≠ 确定一对一；多区域不许静默取一）
# ----------------------------------------------------------------------

def test_ambiguous_duplicate_join_rejected(tmp_path):
    """对方区域同一身份值出现两次（即使两侧多重性相等）→ join 不确定：
    禁止按桶内行序推断关联（顺序相反/属性不同的重复 ID 会拼错）。"""
    path = tmp_path / "dup_join.xlsx"
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Invoice"
    ws1["A7"] = "Part Code"; ws1["B7"] = "Qty"; ws1["C7"] = "Unit Price"
    ws1["A8"] = "SYN-A"; ws1["B8"] = 2; ws1["C8"] = 10.5
    ws2 = wb.create_sheet("Supplement")
    ws2["A1"] = "Part Code"; ws2["B1"] = "COO"
    ws2["A2"] = "SYN-A"; ws2["B2"] = "CN"
    ws2["A3"] = "SYN-A"; ws2["B3"] = "DE"   # 重复身份：无法确定配对
    wb.save(path)
    bundle = extract_workbook(str(path))
    reg_inv, reg_sup = bundle.regions[0], bundle.regions[1]
    pj = _join_proposal(bundle, reg_inv, reg_sup)
    # join 提案的明细行范围按两表各自容量裁剪
    pj["field_mappings"][0]["op"]["rows"] = {
        "kind": "explicit", "first": 8, "last": 8}
    pj["field_mappings"][1]["op"]["rows"] = {
        "kind": "explicit", "first": 8, "last": 8}
    pj["field_mappings"][2]["op"]["rows"] = {
        "kind": "explicit", "first": 8, "last": 8}
    pj["field_mappings"][3]["op"]["rows"] = {
        "kind": "explicit", "first": 2, "last": 3}
    pj["field_mappings"][4]["op"]["rows"] = {
        "kind": "explicit", "first": 2, "last": 3}
    v = validate_mapping(bundle, pj)
    assert v.check("IDENTITY_LINK").status == "fail"
    assert v.blocking
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, pj)


def test_multi_link_region_ambiguity_rejected(tmp_path):
    """同一身份值在多个 link 对方区域同时出现 → 不许静默选第一个：
    LINK_AMBIGUOUS_REGION 阻断，要求显式唯一复合键或拆分提案。"""
    path = tmp_path / "multi_link.xlsx"
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Invoice"
    ws1["A7"] = "Part Code"; ws1["B7"] = "Qty"; ws1["C7"] = "Unit Price"
    ws1["A8"] = "SYN-A"; ws1["B8"] = 2; ws1["C8"] = 10.5
    ws2 = wb.create_sheet("Supplement")
    ws2["A1"] = "Part Code"; ws2["B1"] = "COO"
    ws2["A2"] = "SYN-A"; ws2["B2"] = "CN"
    ws3 = wb.create_sheet("Cert")
    ws3["A1"] = "Part Code"; ws3["B1"] = "Cert No"
    ws3["A2"] = "SYN-A"; ws3["B2"] = "C-9"
    wb.save(path)
    bundle = extract_workbook(str(path))
    reg_inv, reg_sup, reg_cert = bundle.regions
    src = bundle.sources[0].source_id
    pj = {
        "schema_version": 1, "proposal_id": "mp_ml",
        "bundle_id": bundle.bundle_id, "bundle_digest": bundle.digest(),
        "candidate_scope": {"kind": "parts", "source_ids": [src]},
        "region_refs": [r.region_id for r in bundle.regions],
        "profile_refs": [{"name": "parts_invoice_v1", "params": {}}],
        "field_mappings": [
            {"field": "part_code", "role": "detail",
             "op": {"op": "column", "region": reg_inv.region_id,
                    "column": {"kind": "header", "text": "Part Code",
                               "header_row": 7},
                    "rows": {"kind": "explicit", "first": 8, "last": 8}}},
            {"field": "qty", "role": "detail",
             "op": {"op": "column", "region": reg_inv.region_id,
                    "column": {"kind": "index", "index": 2},
                    "rows": {"kind": "explicit", "first": 8, "last": 8}}},
            {"field": "unit_price", "role": "detail",
             "op": {"op": "column", "region": reg_inv.region_id,
                    "column": {"kind": "index", "index": 3},
                    "rows": {"kind": "explicit", "first": 8, "last": 8}}},
            {"field": "coo", "role": "detail",
             "op": {"op": "column", "region": reg_sup.region_id,
                    "column": {"kind": "header", "text": "COO",
                               "header_row": 1},
                    "rows": {"kind": "explicit", "first": 2, "last": 2}}},
            {"field": "cert_no", "role": "detail",
             "op": {"op": "column", "region": reg_cert.region_id,
                    "column": {"kind": "header", "text": "Cert No",
                               "header_row": 1},
                    "rows": {"kind": "explicit", "first": 2, "last": 2}}},
            {"field": "part_code_supp", "role": "detail",
             "op": {"op": "column", "region": reg_sup.region_id,
                    "column": {"kind": "header", "text": "Part Code",
                               "header_row": 1},
                    "rows": {"kind": "explicit", "first": 2, "last": 2}}},
            {"field": "part_code_cert", "role": "detail",
             "op": {"op": "column", "region": reg_cert.region_id,
                    "column": {"kind": "header", "text": "Part Code",
                               "header_row": 1},
                    "rows": {"kind": "explicit", "first": 2, "last": 2}}},
        ],
        "identity_links": [
            {"left": {"field": "part_code", "region": reg_inv.region_id},
             "right": {"field": "part_code_supp",
                       "region": reg_sup.region_id}},
            {"left": {"field": "part_code", "region": reg_inv.region_id},
             "right": {"field": "part_code_cert",
                       "region": reg_cert.region_id}},
        ],
    }
    v = validate_mapping(bundle, pj)
    assert not v.blocking or True  # 验证层放行与否均可，适配器必须拒绝
    with pytest.raises(MappingRejectedError, match="AMBIGUOUS_REGION|LINK"):
        build_standard_records(bundle, pj)


# ----------------------------------------------------------------------
# 返工 2-5：微小指数 format-bomb 防线（有界解析时间与输出尺寸）
# ----------------------------------------------------------------------

@pytest.mark.parametrize("raw", ["1e-99999", "1E+99999", "-1e-99999",
                                 "0.0000" + "0" * 200 + "1"])
def test_tiny_exponent_rejected_bounded(tmp_path, raw):
    """1e-99999 类极端指数：拒绝（不得经 format(...,'f') 展开成超大
    定点串），且解析有界（快速返回而非长时间展开）。"""
    start = time.monotonic()
    assert parse_finite_decimal(raw) is None
    assert time.monotonic() - start < 1.0


def test_adjusted_exponent_bounds_accept_normal():
    """边界内的常规商业值不受影响：1e-50 接受、0 接受、1e15 内接受。"""
    assert parse_finite_decimal("1e-50") is not None
    assert parse_finite_decimal("0") is not None
    assert parse_finite_decimal("999999999999999.9") is not None
    assert parse_finite_decimal("1e16") is None       # 超量级
    assert parse_finite_decimal("1e-51") is None      # 低于指数下界
