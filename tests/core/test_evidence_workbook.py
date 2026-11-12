"""工作簿证据提取：公式/缓存状态、合并区域、表头候选、xls 支持、容量截断。"""
import re
import zipfile

import openpyxl
import pytest

from cater.core.evidence import WorkbookLimits, extract_workbook

FIXTURE_XLS = __import__("pathlib").Path(__file__).parent / "fixtures" / "flexible_machine.xls"


def _inject_cached_value(path, cell_ref, value):
    """在 openpyxl 生成的 xlsx 中给公式单元格注入缓存值（模拟 Excel 重算保存）。"""
    with zipfile.ZipFile(path) as zin:
        members = {m.filename: zin.read(m.filename) for m in zin.infolist()}
    sheet = "xl/worksheets/sheet1.xml"
    xml = members[sheet].decode("utf-8")
    pattern = re.compile(r'(<c r="%s"[^>]*>)(<f>.*?</f>)' % cell_ref)
    assert pattern.search(xml), f"formula cell {cell_ref} not found"
    xml = pattern.sub(r'\1\2<v>%s</v>' % value, xml)
    members[sheet] = xml.encode("utf-8")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zout:
        for name, data in members.items():
            zout.writestr(name, data)


def test_formula_without_cache_marked(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "S1"
    ws["A1"] = 2
    ws["B1"] = "=A1*10"
    path = tmp_path / "f.xlsx"
    wb.save(path)
    b = extract_workbook(str(path))
    cell = next(c for c in b.regions[0].cells if c.locator["cell"] == "B1")
    assert cell.formula == "=A1*10"
    assert cell.cache_present is False
    assert cell.cached_value is None


def test_formula_with_cache_value(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "S1"
    ws["A1"] = 2
    ws["B1"] = "=A1*10"
    path = tmp_path / "f.xlsx"
    wb.save(path)
    _inject_cached_value(str(path), "B1", "20")
    b = extract_workbook(str(path))
    cell = next(c for c in b.regions[0].cells if c.locator["cell"] == "B1")
    assert cell.formula == "=A1*10"
    assert cell.cache_present is True
    assert cell.cached_value == 20


def test_merged_ranges_recorded(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "S1"
    ws["A1"] = "Title"
    ws.merge_cells("A1:C1")
    path = tmp_path / "m.xlsx"
    wb.save(path)
    b = extract_workbook(str(path))
    assert "A1:C1" in b.regions[0].merges


def test_header_candidates_and_used_range(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "S1"
    ws["A3"] = "Part Code"; ws["B3"] = "Qty"; ws["C3"] = "Unit Price"
    ws["A4"] = "X-1"; ws["B4"] = 1; ws["C4"] = 2.5
    path = tmp_path / "h.xlsx"
    wb.save(path)
    region = extract_workbook(str(path)).regions[0]
    rows = [h["row"] for h in region.header_candidates]
    assert 3 in rows
    assert region.used_range["first_row"] == 3
    assert region.used_range["last_row"] == 4


def test_multiple_sheets_become_regions(tmp_path):
    wb = openpyxl.Workbook()
    wb.active.title = "One"
    wb.active["A1"] = "x"
    wb.create_sheet("Two")["A1"] = "y"
    path = tmp_path / "s.xlsx"
    wb.save(path)
    b = extract_workbook(str(path))
    assert [r.locator["sheet"] for r in b.regions] == ["One", "Two"]
    assert len({r.region_id for r in b.regions}) == 2


def test_xls_formula_info_absent_and_cache_none():
    if not FIXTURE_XLS.is_file():
        pytest.skip("synthetic xls fixture missing")
    b = extract_workbook(str(FIXTURE_XLS))
    assert b.regions, "xls fixture should yield regions"
    for region in b.regions:
        assert region.formula_info is False
        for cell in region.cells:
            assert cell.formula is None
            assert cell.cache_present is None


def test_row_limit_truncation(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    for i in range(1, 20):
        ws.cell(i, 1).value = f"row{i}"
    path = tmp_path / "r.xlsx"
    wb.save(path)
    b = extract_workbook(str(path), limits=WorkbookLimits(max_rows_per_sheet=5))
    assert b.regions[0].truncated is True
    assert b.coverage["complete"] is False
    codes = {r["code"] for r in b.coverage["incomplete_reasons"]}
    assert "TRUNCATED_ROWS" in codes
