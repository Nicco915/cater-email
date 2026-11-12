"""证据束契约：稳定 ID 重放、digest 绑定、严格反序列化、截断标记。"""
import openpyxl
import pytest

from cater.core.evidence import (BundleSchemaError, WorkbookLimits,
                                 extract_workbook, load_bundle)


def _make_workbook(tmp_path, name="wb.xlsx"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet A"
    ws["A1"] = "Part Code"
    ws["B1"] = "Qty"
    ws["A2"] = "0LEAD-001"   # 前导零标识符必须按字符串保留
    ws["B2"] = 3
    path = tmp_path / name
    wb.save(path)
    return str(path)


def test_stable_ids_replay_same_file(tmp_path):
    path = _make_workbook(tmp_path)
    b1 = extract_workbook(path)
    b2 = extract_workbook(path)
    assert b1.bundle_id == b2.bundle_id
    assert b1.digest() == b2.digest()
    ids1 = [c.evidence_id for c in b1.regions[0].cells]
    ids2 = [c.evidence_id for c in b2.regions[0].cells]
    assert ids1 == ids2


def test_ids_change_with_content(tmp_path):
    p1 = _make_workbook(tmp_path, "a.xlsx")
    p2 = _make_workbook(tmp_path, "b.xlsx")
    import openpyxl as _o
    wb = _o.load_workbook(p2)
    wb["Sheet A"]["B2"] = 4
    wb.save(p2)
    b1, b2 = extract_workbook(p1), extract_workbook(p2)
    assert b1.digest() != b2.digest()
    assert b1.sources[0].source_id != b2.sources[0].source_id


def test_leading_zero_identifier_preserved(tmp_path):
    b = extract_workbook(_make_workbook(tmp_path))
    cell = next(c for c in b.regions[0].cells if c.locator["cell"] == "A2")
    assert cell.raw_type == "string"
    assert cell.raw_value == "0LEAD-001"


def test_json_roundtrip_preserves_digest(tmp_path):
    b = extract_workbook(_make_workbook(tmp_path))
    data = b.to_dict()
    assert data["schema_version"] == 1
    restored = load_bundle(data)
    assert restored.digest() == b.digest()
    assert restored.bundle_id == b.bundle_id
    assert [c.evidence_id for c in restored.regions[0].cells] == \
           [c.evidence_id for c in b.regions[0].cells]


def test_load_bundle_rejects_forged_digest(tmp_path):
    b = extract_workbook(_make_workbook(tmp_path))
    data = b.to_dict()
    data["digest"] = "0" * 64
    with pytest.raises(BundleSchemaError, match="digest"):
        load_bundle(data)


def test_load_bundle_rejects_forged_bundle_id(tmp_path):
    b = extract_workbook(_make_workbook(tmp_path))
    data = b.to_dict()
    data["bundle_id"] = "eb_" + "f" * 24
    with pytest.raises(BundleSchemaError, match="bundle_id"):
        load_bundle(data)


def test_load_bundle_rejects_unknown_version(tmp_path):
    b = extract_workbook(_make_workbook(tmp_path))
    data = b.to_dict()
    data["schema_version"] = 99
    with pytest.raises(BundleSchemaError, match="schema_version"):
        load_bundle(data)


def test_load_bundle_rejects_unknown_fields(tmp_path):
    b = extract_workbook(_make_workbook(tmp_path))
    data = b.to_dict()
    data["regions"][0]["cells"][0]["sql"] = "DROP TABLE x"
    with pytest.raises(BundleSchemaError, match="未知字段"):
        load_bundle(data)


def test_truncation_marks_coverage_incomplete(tmp_path):
    path = _make_workbook(tmp_path)
    limits = WorkbookLimits(max_cells_per_sheet=2)
    b = extract_workbook(path, limits=limits)
    assert b.regions[0].truncated is True
    assert b.coverage["complete"] is False
    codes = {r["code"] for r in b.coverage["incomplete_reasons"]}
    assert "TRUNCATED_CELLS" in codes
    # 截断后重放仍稳定
    b2 = extract_workbook(path, limits=limits)
    assert b2.digest() == b.digest()
