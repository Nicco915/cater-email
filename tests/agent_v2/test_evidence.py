"""Synthetic unit tests for cater.agent_v2.evidence (P2 evidence & validation).

All fixtures are 100% synthetic and built inside pytest's ``tmp_path``.
"""
from __future__ import annotations

import copy
import hashlib
import json
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from cater.agent_v2.evidence import (CARE_KIT_RULE_ID, ManifestError,
                                     SourceManifest, canonical_declaration_digest,
                                     declaration_to_machine_standard,
                                     declaration_to_parts_standard,
                                     replay_evidence, validate_declaration)
from cater.agent_v2.sandbox import SandboxError
from cater.core.api import process_standard
from cater.core.numbertext import normalize_so

DB_VERSION = "ref-v2026-12"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _env(value, *atoms):
    return {"value": value, "evidence": list(atoms)}


def _wb(file_id, sheet, cell, raw, **kw):
    return {"kind": "workbook", "file_id": file_id, "sheet": sheet,
            "cell": cell, "raw": raw, **kw}


def _mail(file_id, table_index, row, col, raw, **kw):
    return {"kind": "mail_html", "file_id": file_id, "table_index": table_index,
            "row": row, "col": col, "raw": raw, **kw}


def _conf(question_id, message_id, field, **kw):
    return {"kind": "confirmation", "question_id": question_id,
            "message_id": message_id, "field": field, **kw}


def _ref(db_kind, match_key, field, **kw):
    return {"kind": "reference", "db_kind": db_kind, "db_version": DB_VERSION,
            "match_key": match_key, "field": field, **kw}


def _derived(op, inputs, precision=2, unit="USD", rule_version="rv1", **kw):
    return {"kind": "derived", "operation": op, "inputs": inputs,
            "precision": precision, "unit": unit, "rule_version": rule_version, **kw}


def _save_xlsx(path: Path, sheets: dict, hidden: set[str] = (), *,
               file_id: str | None = None) -> dict:
    wb = openpyxl.Workbook()
    first = True
    for name, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet()
        first = False
        ws.title = name
        if name in hidden:
            ws.sheet_state = "hidden"
        for r_idx, row in enumerate(rows, start=1):
            for c_idx, val in enumerate(row, start=1):
                if val is not None:
                    ws.cell(r_idx, c_idx).value = val
    wb.save(path)
    return {
        "file_id": file_id or path.stem, "path": str(path), "filename": path.name,
        "kind": "workbook", "sha256": _sha256(path),
        "ticket_id": "T-PARTS", "input_revision": 1,
    }


def _references():
    return {
        "db_version": DB_VERSION,
        "countries": [
            {"alpha3": "BRA", "name": "巴西", "aliases": ["Brazil"]},
            {"alpha3": "CHN", "name": "中国", "aliases": ["China"]},
            {"alpha3": "COD", "name": "刚果民主共和国"},
            {"alpha3": "COG", "name": "刚果共和国"},
        ],
        "machines": [
            {"model": "915F", "destination_scope": "default",
             "hs_code": "84295900", "product_name": "装载机",
             "declaration": "1|装载机|915F|110KW", "english_name": "Wheel Loader"},
            {"model": "915F", "destination_scope": "BRA", "special_rule_confirmed": True,
             "hs_code": "84295900", "product_name": "装载机",
             "declaration": "1|装载机|915F|123KW", "english_name": "Wheel Loader"},
            {"model": "SEM520", "destination_scope": "BRA", "special_rule_confirmed": False,
             "special": "A=巴西", "source_row": 9,
             "hs_code": "84295900", "product_name": "装载机",
             "declaration": "1|装载机|SEM520|110KW"},
        ],
        "machine_aliases": {"SEM520高配": "SEM520"},
    }


# ----------------------------------------------------------------------
# Manifest safety & hash verification
# ----------------------------------------------------------------------

def test_manifest_sha256_mismatch_blocks_on_open(tmp_path):
    xlsx = tmp_path / "parts.xlsx"
    entry = _save_xlsx(xlsx, {"Invoice": [["abc"]]})
    manifest = SourceManifest([entry], ticket_id="T-PARTS")
    xlsx.write_bytes(b"tampered")
    issues = replay_evidence("abc", [_wb("parts", "Invoice", "A1", "abc")],
                             manifest=manifest, ticket_id="T-PARTS")
    assert [i.code for i in issues] == ["MANIFEST_HASH_MISMATCH"]


def test_manifest_rejects_unregistered_and_cross_ticket_file_id(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {"Invoice": [["abc"]]})
    manifest = SourceManifest([entry], ticket_id="T-PARTS")
    unknown = replay_evidence("abc", [_wb("other", "Invoice", "A1", "abc")],
                              manifest=manifest, ticket_id="T-PARTS")
    assert unknown[0].code == "FILE_NOT_IN_MANIFEST"
    other_ticket = SourceManifest([entry], ticket_id="T-OTHER")
    issues = replay_evidence("abc", [_wb("parts", "Invoice", "A1", "abc")],
                             manifest=other_ticket, ticket_id="T-OTHER")
    assert issues[0].code == "FILE_NOT_IN_MANIFEST"


def test_manifest_rejects_symlink(tmp_path, portable_symlink):
    real = tmp_path / "real.xlsx"
    _save_xlsx(real, {"Invoice": [["abc"]]})
    link = tmp_path / "link.xlsx"
    portable_symlink(link, real)
    with pytest.raises((ManifestError, SandboxError)):
        SourceManifest([{
            "file_id": "link", "path": str(link), "filename": "link.xlsx",
            "kind": "workbook", "sha256": _sha256(real),
            "ticket_id": "T-PARTS", "input_revision": 1,
        }])


def test_manifest_rejects_path_traversal(tmp_path):
    real = tmp_path / "real.xlsx"
    _save_xlsx(real, {"Invoice": [["abc"]]})
    with pytest.raises(ManifestError) as excinfo:
        SourceManifest([{
            "file_id": "trav", "path": "../outside.xlsx", "filename": "outside.xlsx",
            "kind": "workbook", "sha256": _sha256(real),
            "ticket_id": "T-PARTS", "input_revision": 1,
        }], base_dir=tmp_path)
    assert excinfo.value.code == "SOURCE_PATH_TRAVERSAL"


def test_validate_declaration_reports_manifest_symlink_as_blocking(tmp_path, portable_symlink):
    real = tmp_path / "real.xlsx"
    entry = _save_xlsx(real, {"Invoice": [["abc"]]})
    link = tmp_path / "link.xlsx"
    portable_symlink(link, real)
    entry["path"] = str(link)
    report = validate_declaration(_parts_declaration(entry), [entry])
    assert not report.ok
    assert "SOURCE_SYMLINK" in [i.code for i in report.blocking_issues]


# ----------------------------------------------------------------------
# Workbook & mail HTML atom replay
# ----------------------------------------------------------------------

def test_workbook_exact_and_extract_text_replay(tmp_path):
    xlsx = tmp_path / "parts.xlsx"
    entry = _save_xlsx(xlsx, {"Sheet2": [[None, "Document ID ABC-001"],
                                          [None, 100.50],
                                          [None, "01012100"]]})
    manifest = SourceManifest([entry], ticket_id="T-PARTS")
    ok = replay_evidence("ABC-001", [
        _wb("parts", "Sheet2", "B1", "Document ID ABC-001",
            operation="extract_text", start=12, end=19)
    ], manifest=manifest, ticket_id="T-PARTS")
    assert ok == []

    num_ok = replay_evidence(100.5, [_wb("parts", "Sheet2", "B2", 100.5)],
                             manifest=manifest, ticket_id="T-PARTS")
    assert num_ok == []

    leading_zero = replay_evidence("01012100", [_wb("parts", "Sheet2", "B3", "01012100")],
                                   manifest=manifest, ticket_id="T-PARTS")
    assert leading_zero == []
    stripped_zero = replay_evidence("1012100", [_wb("parts", "Sheet2", "B3", "01012100")],
                                    manifest=manifest, ticket_id="T-PARTS")
    assert stripped_zero[0].code == "EVIDENCE_VALUE_MISMATCH"

    for bad in (
        _wb("parts", "Sheet2", "B1", "Document ID ABC-001", operation="extract_text", start=-1, end=5),
        _wb("parts", "Sheet2", "B1", "Document ID ABC-001", operation="extract_text", start=5, end=5),
        _wb("parts", "Sheet2", "B1", "Document ID ABC-001", operation="extract_text", start=0, end=99),
    ):
        issues = replay_evidence("ABC-001", [bad], manifest=manifest, ticket_id="T-PARTS")
        assert issues[0].code == "EVIDENCE_SLICE_OUT_OF_BOUNDS"

    wrong_slice = replay_evidence("ABC-002", [
        _wb("parts", "Sheet2", "B1", "Document ID ABC-001", operation="extract_text", start=12, end=19)
    ], manifest=manifest, ticket_id="T-PARTS")
    assert wrong_slice[0].code == "EVIDENCE_VALUE_MISMATCH"


def test_workbook_rejects_bool_nan_and_hidden_sheet(tmp_path):
    xlsx = tmp_path / "parts.xlsx"
    entry = _save_xlsx(xlsx, {"Sheet2": [[100.5]], "Old": [["old-value"]]}, hidden={"Old"})
    manifest = SourceManifest([entry], ticket_id="T-PARTS")
    assert replay_evidence(True, [_wb("parts", "Sheet2", "A1", 100.5)],
                           manifest=manifest, ticket_id="T-PARTS")[0].code == "EVIDENCE_VALUE_MISMATCH"
    assert replay_evidence(float("nan"), [_wb("parts", "Sheet2", "A1", 100.5)],
                           manifest=manifest, ticket_id="T-PARTS")[0].code == "EVIDENCE_VALUE_MISMATCH"
    hidden = replay_evidence("old-value", [_wb("parts", "Old", "A1", "old-value")],
                             manifest=manifest, ticket_id="T-PARTS")
    assert hidden[0].code == "HIDDEN_SHEET_EVIDENCE"
    opted_in = replay_evidence("old-value", [_wb("parts", "Old", "A1", "old-value")],
                               manifest=manifest, ticket_id="T-PARTS",
                               allow_hidden_sheets=True)
    assert opted_in == []


def test_mail_html_zero_based_table_and_one_based_cell_replay(tmp_path):
    html = tmp_path / "mail.html"
    html.write_text(
        "<html><body>"
        "<blockquote><table><tr><td>OLD-MSO</td></tr></table></blockquote>"
        "<div id='lark-mail-quote-1'><table><tr><td>LARK-OLD</td></tr></table></div>"
        "<table><tr><th>MSO</th><th>Price</th></tr>"
        "<tr><td>MSO-9</td><td>Document ID ABC-001</td></tr></table>"
        "</body></html>", encoding="utf-8")
    entry = {
        "file_id": "m1", "path": str(html), "filename": "mail.html",
        "kind": "mail_html", "sha256": _sha256(html),
        "ticket_id": "T-PARTS", "input_revision": 1,
    }
    manifest = SourceManifest([entry], ticket_id="T-PARTS")
    # Quoted tables occupy 0-based indices 0 and 1; current business table is #2.
    assert replay_evidence("MSO-9", [_mail("m1", 2, 2, 1, "MSO-9")],
                           manifest=manifest, ticket_id="T-PARTS") == []
    assert replay_evidence("ABC-001", [
        _mail("m1", 2, 2, 2, "Document ID ABC-001", operation="extract_text", start=12, end=19)
    ], manifest=manifest, ticket_id="T-PARTS") == []
    quoted = replay_evidence("OLD-MSO", [_mail("m1", 0, 1, 1, "OLD-MSO")],
                             manifest=manifest, ticket_id="T-PARTS")
    assert quoted[0].code == "QUOTED_MAIL_TABLE"


def test_eml_manifest_extracts_html_table(tmp_path):
    eml = tmp_path / "ticket.eml"
    html_body = "<table><tr><th>MSO</th></tr><tr><td>EML-1</td></tr></table>"
    eml.write_text(
        "From: sender@example.com\nTo: cater@example.com\nSubject: Synthetic\n"
        "Message-ID: <msg-eml-1@example.com>\nContent-Type: text/html; charset=utf-8\n\n"
        + html_body, encoding="utf-8")
    entry = {
        "file_id": "e1", "path": str(eml), "filename": "ticket.eml",
        "kind": "eml", "sha256": _sha256(eml),
        "ticket_id": "T-PARTS", "input_revision": 1,
    }
    issues = replay_evidence("EML-1", [_mail("e1", 0, 2, 1, "EML-1")],
                             manifest=SourceManifest([entry], ticket_id="T-PARTS"),
                             ticket_id="T-PARTS")
    assert issues == []


# ----------------------------------------------------------------------
# Confirmation, derived, and reference replay
# ----------------------------------------------------------------------

def test_confirmation_replay_valid_ambiguous_stale_and_mismatch(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {"Sheet1": [["x"]]})
    manifest = SourceManifest([entry], ticket_id="T-PARTS")
    registry = {
        "Q-1": {
            "question_id": "Q-1", "ticket_id": "T-PARTS", "input_revision": 1,
            "message_id": "msg-1", "field": "destination", "raw": "目的国：巴西",
            "resolved_value": "BRA", "resolved_name": "巴西", "status": "valid",
            "evidence_digest": "digest-1",
        },
        "Q-2": {
            "question_id": "Q-2", "ticket_id": "T-PARTS", "input_revision": 1,
            "message_id": "msg-2", "field": "destination", "raw": "目的国：刚果",
            "resolved_value": "刚果", "resolved_name": None, "status": "ambiguous",
        },
    }
    good = replay_evidence("BRA", [_conf("Q-1", "msg-1", "destination", quote="巴西",
                                          input_revision=1, evidence_digest="digest-1")],
                           manifest=manifest, ticket_id="T-PARTS", input_revision=1,
                           confirmations=registry)
    assert good == []
    ambiguous = replay_evidence("刚果", [_conf("Q-2", "msg-2", "destination")],
                                manifest=manifest, ticket_id="T-PARTS", input_revision=1,
                                confirmations=registry)
    assert ambiguous[0].code == "AMBIGUOUS_CONFIRMATION"
    stale_rev = replay_evidence("BRA", [_conf("Q-1", "msg-1", "destination", input_revision=0)],
                                manifest=manifest, ticket_id="T-PARTS", input_revision=1,
                                confirmations=registry)
    assert stale_rev[0].code == "STALE_CONFIRMATION"
    stale_digest = replay_evidence("BRA", [_conf("Q-1", "msg-1", "destination", evidence_digest="old")],
                                   manifest=manifest, ticket_id="T-PARTS", input_revision=1,
                                   confirmations=registry)
    assert stale_digest[0].code == "STALE_CONFIRMATION"
    wrong_msg = replay_evidence("BRA", [_conf("Q-1", "msg-other", "destination")],
                                manifest=manifest, ticket_id="T-PARTS", input_revision=1,
                                confirmations=registry)
    assert wrong_msg[0].code == "CONFIRMATION_MISMATCH"
    bad_quote = replay_evidence("BRA", [_conf("Q-1", "msg-1", "destination", quote="刚果")],
                                manifest=manifest, ticket_id="T-PARTS", input_revision=1,
                                confirmations=registry)
    assert bad_quote[0].code == "CONFIRMATION_QUOTE_MISMATCH"


def test_derived_all_allowlisted_operations(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {
        "Sheet1": [[10, 4, 2.345, "620186623"], [1, 3, 100]],
    })
    manifest = SourceManifest([entry], ticket_id="T-PARTS")
    in_a = {"name": "a", "value": 10, "evidence": [_wb("parts", "Sheet1", "A1", 10)]}
    in_b = {"name": "b", "value": 4, "evidence": [_wb("parts", "Sheet1", "B1", 4)]}
    cases = [
        ("multiply", [in_a, in_b], 40, 0),
        ("divide", [in_a, in_b], 2.5, 1),
        ("add", [in_a, in_b], 14, 0),
        ("subtract", [in_a, in_b], 6, 0),
        ("sum", [in_a, in_b], 14, 0),
        ("round_half_up", [{"name": "x", "value": 2.345,
                            "evidence": [_wb("parts", "Sheet1", "C1", 2.345)]}], 2.35, 2),
        ("allocate_by_weight", [
            {"name": "weight", "value": 1, "evidence": [_wb("parts", "Sheet1", "A2", 1)]},
            {"name": "total_weight", "value": 3, "evidence": [_wb("parts", "Sheet1", "B2", 3)]},
            {"name": "amount", "value": 100, "evidence": [_wb("parts", "Sheet1", "C2", 100)]},
        ], 33.33, 2),
        ("normalize_so", [{"name": "order", "value": "620186623",
                           "evidence": [_wb("parts", "Sheet1", "D1", "620186623")]}],
         "0620186623", 0),
    ]
    for op, inputs, expected, precision in cases:
        atom = _derived(op, inputs, precision=precision)
        issues = replay_evidence(expected, [atom], manifest=manifest, ticket_id="T-PARTS")
        assert issues == [], f"{op}: {issues}"


def test_derived_rejects_tampered_or_mismatched_input_evidence(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {"Sheet1": [[10, 4]]})
    manifest = SourceManifest([entry], ticket_id="T-PARTS")
    tampered_raw = replay_evidence(40, [_derived("multiply", [
        {"name": "a", "value": 10, "evidence": [_wb("parts", "Sheet1", "A1", 999)]},
        {"name": "b", "value": 4, "evidence": [_wb("parts", "Sheet1", "B1", 4)]},
    ], precision=0)], manifest=manifest, ticket_id="T-PARTS")
    assert tampered_raw[0].code == "EVIDENCE_RAW_MISMATCH"

    wrong_cell = replay_evidence(2.5, [_derived("divide", [
        {"name": "a", "value": 10, "evidence": [_wb("parts", "Sheet1", "A1", 10)]},
        {"name": "b", "value": 3, "evidence": [_wb("parts", "Sheet1", "B1", 4)]},
    ], precision=1)], manifest=manifest, ticket_id="T-PARTS")
    assert wrong_cell[0].code == "EVIDENCE_VALUE_MISMATCH"

    missing_ev = replay_evidence(40, [_derived("multiply", [
        {"name": "a", "value": 10, "evidence": []},
        {"name": "b", "value": 4, "evidence": [_wb("parts", "Sheet1", "B1", 4)]},
    ], precision=0)], manifest=manifest, ticket_id="T-PARTS")
    assert missing_ev[0].code == "MISSING_EVIDENCE"


def test_derived_precision_and_arbitrary_expression_rejected(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {"Sheet1": [[10, 3]]})
    manifest = SourceManifest([entry], ticket_id="T-PARTS")
    in_a = {"name": "a", "value": 10, "evidence": [_wb("parts", "Sheet1", "A1", 10)]}
    in_b = {"name": "b", "value": 3, "evidence": [_wb("parts", "Sheet1", "B1", 3)]}
    precision_mismatch = replay_evidence(3.333, [_derived("divide", [in_a, in_b], precision=2)],
                                         manifest=manifest, ticket_id="T-PARTS")
    assert precision_mismatch[0].code == "DERIVED_VALUE_MISMATCH"
    for bad in (
        _derived("eval", [in_a], 10),
        _derived("__import__('os').system('echo bad')", [in_a], 10),
        _derived("multiply", [in_a, in_b], expr="__import__('os')"),
        _derived("multiply", [in_a, in_b], python="print(1)"),
    ):
        issues = replay_evidence(10, [bad], manifest=manifest, ticket_id="T-PARTS")
        assert issues[0].code == "UNSUPPORTED_DERIVED_OPERATION"


def test_reference_machine_scope_version_and_unconfirmed_rule(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {"Sheet1": [["x"]]})
    manifest = SourceManifest([entry], ticket_id="T-PARTS")
    refs = _references()
    bra = replay_evidence("1|装载机|915F|123KW", [
        _ref("machine_library", "915F", "declaration", destination_scope="BRA")
    ], manifest=manifest, ticket_id="T-PARTS", references=refs)
    assert bra == []
    default = replay_evidence("1|装载机|915F|110KW", [
        _ref("machine_library", "915F", "declaration", destination_scope="default")
    ], manifest=manifest, ticket_id="T-PARTS", references=refs)
    assert default == []
    wrong_scope_val = replay_evidence("1|装载机|915F|110KW", [
        _ref("machine_library", "915F", "declaration", destination_scope="BRA")
    ], manifest=manifest, ticket_id="T-PARTS", references=refs)
    assert wrong_scope_val[0].code == "REFERENCE_VALUE_MISMATCH"
    version_bad = replay_evidence("1|装载机|915F|123KW", [
        _ref("machine_library", "915F", "declaration", destination_scope="BRA", db_version="old")
    ], manifest=manifest, ticket_id="T-PARTS", references=refs)
    assert version_bad[0].code == "REFERENCE_VERSION_MISMATCH"
    unconfirmed = replay_evidence("1|装载机|SEM520|110KW", [
        _ref("machine_library", "SEM520", "declaration", destination_scope="BRA")
    ], manifest=manifest, ticket_id="T-PARTS", references=refs)
    assert unconfirmed[0].code == "UNCONFIRMED_SPECIAL_RULE"
    country = replay_evidence("BRA", [_ref("country_index", "巴西", "alpha3")],
                              manifest=manifest, ticket_id="T-PARTS", references=refs)
    assert country == []


# ----------------------------------------------------------------------
# Full parts declaration validation
# ----------------------------------------------------------------------

def _parts_sheet_rows():
    return [
        [None, "INVOICE NO.: SYN-001"],     # row 1
        [None, "BRA"],                      # row 2
        [None, 35.00],                      # row 3: invoice total
        ["PartCode", "Qty", "UnitPrice", "Amount", "NetWeight", "COO", "HSCode", "Name", "Spec"],  # row 4
        ["P-100", 2, 10, 20, 1.5, "CHN", "01012100", "轴承", "1||规格"],   # row 5
        ["P-200", 1, 5, 5, 0.5, "CHN", "84099999", "密封件", "1|密封"],    # row 6
        ["P-200", 2, 5, 10, 1.0, "CHN", "84099999", "密封件", "1|密封"],   # row 7
        ["TOTAL", 5, None, 35, 3.0, None, None, None, 10.5],  # row 8
        ["P-400", 1, 7.5, 7.5, 0.5, "CHN", "84822000", "垫片", "1|垫片"],  # row 9
    ]


def _part_item(row, part_code, qty, price, net, hs="84099999", name="密封件", spec="1|密封"):
    return {
        "source_row": row,
        "part_code": _env(part_code, _wb("parts", "Invoice", f"A{row}", part_code)),
        "qty": _env(qty, _wb("parts", "Invoice", f"B{row}", qty)),
        "unit_price": _env(price, _wb("parts", "Invoice", f"C{row}", price)),
        "line_amount": _env(qty * price, _wb("parts", "Invoice", f"D{row}", qty * price)),
        "net_weight": _env(net, _wb("parts", "Invoice", f"E{row}", net)),
        "coo": _env("CHN", _wb("parts", "Invoice", f"F{row}", "CHN")),
        "hs_code": _env(hs, _wb("parts", "Invoice", f"G{row}", hs)),
        "product_name": _env(name, _wb("parts", "Invoice", f"H{row}", name)),
        "spec": _env(spec, _wb("parts", "Invoice", f"I{row}", spec)),
    }


def _parts_declaration(entry):
    return {
        "schema_version": 1,
        "ticket_id": "T-PARTS",
        "input_revision": 1,
        "business_type": "parts",
        "invoice_no": _env("SYN-001", _wb("parts", "Invoice", "B1", "INVOICE NO.: SYN-001",
                                           operation="extract_text", start=13, end=20)),
        "destination": _env("BRA", _conf("Q-DEST", "msg-1", "destination")),
        "gross_weight": _env(10.5, _wb("parts", "Invoice", "I8", 10.5),
                             _conf("Q-GW", "msg-1", "gross_weight")),
        "packages": _env(2, _conf("Q-PKG", "msg-1", "packages")),
        "coverage": {
            "file_id": "parts", "sheet": "Invoice", "first_row": 5, "last_row": 9,
            "key_column": "A",
            "excluded_rows": [{"row": 8, "reason": "TOTAL row"},
                              {"row": 9, "reason": "备件行，不在本发票"}],
        },
        "items": [
            _part_item(5, "P-100", 2, 10, 1.5, hs="01012100", name="轴承", spec="1||规格"),
            _part_item(6, "P-200", 1, 5, 0.5),
            _part_item(7, "P-200", 2, 5, 1.0),
        ],
        "summary": {
            "total_qty": _env(5, _wb("parts", "Invoice", "B8", 5)),
            "total_net_weight": _env(3.0, _wb("parts", "Invoice", "E8", 3.0)),
            "source_invoice_total": _env(35, _wb("parts", "Invoice", "B3", 35)),
        },
    }


def _parts_confirmations():
    return {
        "Q-GW": {"question_id": "Q-GW", "ticket_id": "T-PARTS", "input_revision": 1,
                 "message_id": "msg-1", "field": "gross_weight", "raw": "毛重 10.5 KG",
                 "resolved_value": 10.5, "status": "valid"},
        "Q-PKG": {"question_id": "Q-PKG", "ticket_id": "T-PARTS", "input_revision": 1,
                  "message_id": "msg-1", "field": "packages", "raw": "共 2 件",
                  "resolved_value": 2, "status": "valid"},
        "Q-DEST": {"question_id": "Q-DEST", "ticket_id": "T-PARTS", "input_revision": 1,
                   "message_id": "msg-1", "field": "destination", "raw": "目的国：巴西",
                   "resolved_value": "BRA", "status": "valid"},
    }


def _validate_parts(tmp_path, decl=None, approved_rules=(), entry=None):
    entry = entry or _save_xlsx(tmp_path / "parts.xlsx", {"Invoice": _parts_sheet_rows()})
    decl = decl or _parts_declaration(entry)
    return validate_declaration(decl, [entry], references=_references(),
                                confirmations=_parts_confirmations(),
                                approved_rules=approved_rules)


def _codes(report):
    return {i.code for i in report.blocking_issues}


def test_parts_happy_path(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {"Invoice": _parts_sheet_rows()})
    decl = _parts_declaration(entry)
    report = validate_declaration(decl, [entry], references=_references(),
                                  confirmations=_parts_confirmations())
    assert report.ok, report.to_dict()
    assert report.declaration_digest == canonical_declaration_digest(decl)
    assert report.summary["declared_total"] == "35"
    json.dumps(report.to_dict(), ensure_ascii=False)


def test_parts_coverage_missing_duplicate_unexplained_and_cross_row(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {"Invoice": _parts_sheet_rows()})

    missing = _parts_declaration(entry)
    missing["coverage"]["excluded_rows"] = [{"row": 8, "reason": "TOTAL row"}]
    assert "COVERAGE_MISSING_ROW" in _codes(_validate_parts(tmp_path, missing))

    duplicate = _parts_declaration(entry)
    duplicate["items"].append(_part_item(5, "P-100-DUP", 2, 10, 1.5))
    assert "COVERAGE_DUPLICATE_ROW" in _codes(_validate_parts(tmp_path, duplicate))

    unexplained = _parts_declaration(entry)
    unexplained["coverage"]["excluded_rows"][1] = {"row": 9, "reason": "  "}
    assert "UNEXPLAINED_EXCLUDED_ROW" in _codes(_validate_parts(tmp_path, unexplained))

    cross_row = _parts_declaration(entry)
    cross_row["items"][0]["qty"] = _env(2, _wb("parts", "Invoice", "B6", 1))
    assert "CROSS_ROW_MISMATCH" in _codes(_validate_parts(tmp_path, cross_row))


def test_parts_split_and_merge_conservation(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {"Invoice": _parts_sheet_rows()})
    split_decl = _parts_declaration(entry)
    split_decl["coverage"]["splits"] = [
        {"source_row": 5, "target_indices": [0, 1], "reason": "按两种用途拆分"}
    ]

    def _half(source_env, name):
        return _env(float(Decimal(str(source_env["value"])) / 2), _derived("multiply", [
            {"name": name, "value": source_env["value"], "evidence": source_env["evidence"]},
            {"name": "share", "value": 0.5,
             "evidence": [_conf("Q-SPLIT", "msg-1", "split_share")]},
        ], precision=2, unit="USD"))

    src_item = _part_item(5, "P-100", 2, 10, 1.5, hs="01012100", name="轴承", spec="1||规格")
    split_items = []
    for suffix in ("A", "B"):
        item = _part_item(5, "P-100", 1, 10, 0.75, hs="01012100", name="轴承", spec="1||规格")
        item["qty"] = _half(src_item["qty"], "row_qty")
        item["line_amount"] = _half(src_item["line_amount"], "row_amount")
        item["net_weight"] = _half(src_item["net_weight"], "row_net")
        split_items.append(item)
    split_decl["items"] = split_items + [
        _part_item(6, "P-200", 1, 5, 0.5),
        _part_item(7, "P-200", 2, 5, 1.0),
    ]
    split_confs = _parts_confirmations()
    split_confs["Q-SPLIT"] = {
        "question_id": "Q-SPLIT", "ticket_id": "T-PARTS", "input_revision": 1,
        "message_id": "msg-1", "field": "split_share", "raw": "各占 50%",
        "resolved_value": 0.5, "status": "valid",
    }
    report = validate_declaration(split_decl, [entry], references=_references(),
                                  confirmations=split_confs)
    assert report.ok, report.to_dict()

    split_bad = copy.deepcopy(split_decl)
    split_bad["items"][0]["net_weight"] = _env(0.8, _wb("parts", "Invoice", "E5", 1.5))
    split_bad["items"][1]["net_weight"] = _env(0.8, _wb("parts", "Invoice", "E5", 1.5))
    assert "CONSERVATION_MISMATCH" in _codes(_validate_parts(tmp_path, split_bad))

    merge_decl = _parts_declaration(entry)
    merge_decl["coverage"]["merges"] = [
        {"source_rows": [6, 7], "target_index": 1, "reason": "同料号合并"}
    ]
    merge_decl["items"] = [
        _part_item(5, "P-100", 2, 10, 1.5, hs="01012100", name="轴承", spec="1||规格"),
        {
            "source_rows": [6, 7],
            "part_code": _env("P-200", _wb("parts", "Invoice", "A6", "P-200")),
            "qty": _env(3, _derived("sum", [
                {"name": "q6", "value": 1, "evidence": [_wb("parts", "Invoice", "B6", 1)]},
                {"name": "q7", "value": 2, "evidence": [_wb("parts", "Invoice", "B7", 2)]},
            ], precision=0, unit="PCS")),
            "unit_price": _env(5, _wb("parts", "Invoice", "C6", 5)),
            "line_amount": _env(15, _derived("sum", [
                {"name": "a6", "value": 5, "evidence": [_wb("parts", "Invoice", "D6", 5)]},
                {"name": "a7", "value": 10, "evidence": [_wb("parts", "Invoice", "D7", 10)]},
            ], precision=2, unit="USD")),
            "net_weight": _env(1.5, _derived("sum", [
                {"name": "n6", "value": 0.5, "evidence": [_wb("parts", "Invoice", "E6", 0.5)]},
                {"name": "n7", "value": 1.0, "evidence": [_wb("parts", "Invoice", "E7", 1.0)]},
            ], precision=2, unit="KG")),
            "coo": _env("CHN", _wb("parts", "Invoice", "F6", "CHN")),
            "hs_code": _env("84099999", _wb("parts", "Invoice", "G6", "84099999")),
            "product_name": _env("密封件", _wb("parts", "Invoice", "H6", "密封件")),
            "spec": _env("1|密封", _wb("parts", "Invoice", "I6", "1|密封")),
        },
    ]
    report = _validate_parts(tmp_path, merge_decl)
    assert report.ok, report.to_dict()

    merge_bad = copy.deepcopy(merge_decl)
    merge_bad["items"][1]["qty"] = _env(4, _wb("parts", "Invoice", "B6", 1))
    merge_bad["items"][1]["line_amount"] = _env(20, _wb("parts", "Invoice", "D6", 5))
    assert "CONSERVATION_MISMATCH" in _codes(_validate_parts(tmp_path, merge_bad))


def test_parts_care_kit_boundary_and_unapproved_rule(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {"Invoice": _parts_sheet_rows()})

    def with_residual(diff, rule=CARE_KIT_RULE_ID):
        rows = _parts_sheet_rows()
        rows[2][1] = round(33.36 + diff, 2)
        rows[4][1], rows[4][2], rows[4][3] = 1, 3.335, 3.34
        rows[5][1], rows[5][2], rows[5][3] = 1, 10.005, 10.01
        rows[6][1], rows[6][2], rows[6][3] = 2, 10.005, 20.01
        rows[7][1], rows[7][4] = 4, 3.0
        local_entry = _save_xlsx(tmp_path / "care.xlsx", {"Invoice": rows}, file_id="parts")
        decl = _parts_declaration(local_entry)
        decl["items"] = [
            _part_item(5, "P-100", 1, 3.335, 1.5, hs="01012100", name="轴承", spec="1||规格"),
            _part_item(6, "P-200", 1, 10.005, 0.5),
            _part_item(7, "P-200", 2, 10.005, 1.0),
        ]
        decl["items"][0]["line_amount"] = _env(3.34, _wb("parts", "Invoice", "D5", 3.34))
        decl["items"][1]["line_amount"] = _env(10.01, _wb("parts", "Invoice", "D6", 10.01))
        decl["items"][2]["line_amount"] = _env(20.01, _wb("parts", "Invoice", "D7", 20.01))
        decl["summary"]["source_invoice_total"] = _env(
            rows[2][1], _wb("parts", "Invoice", "B3", rows[2][1]))
        decl["summary"]["total_qty"] = _env(4, _wb("parts", "Invoice", "B8", 4))
        decl["summary"]["total_net_weight"] = _env(3.0, _wb("parts", "Invoice", "E8", 3.0))
        if rule is not None:
            decl["summary"]["rule_id"] = rule
        return decl, local_entry

    pass_decl, pass_entry = with_residual(0.05)
    pass_report = _validate_parts(tmp_path, pass_decl, approved_rules={CARE_KIT_RULE_ID}, entry=pass_entry)
    assert pass_report.ok, pass_report.to_dict()
    assert Decimal(pass_report.summary["care_kit_residual"]) == Decimal("-0.05")

    over_decl, over_entry = with_residual(0.06)
    over = _validate_parts(tmp_path, over_decl, approved_rules={CARE_KIT_RULE_ID}, entry=over_entry)
    assert not over.ok and "CARE_KIT_RESIDUAL_EXCEEDED" in _codes(over)

    unapp_decl, unapp_entry = with_residual(0.01)
    unapproved = _validate_parts(tmp_path, unapp_decl, approved_rules=(), entry=unapp_entry)
    assert not unapproved.ok and "UNAPPROVED_RULE" in _codes(unapproved)

    norm_decl, norm_entry = with_residual(0.05, rule=None)
    normal = _validate_parts(tmp_path, norm_decl, entry=norm_entry)
    assert not normal.ok and "TOTAL_MISMATCH" in _codes(normal)


def test_parts_summary_accepts_plain_scalars_and_rejects_mismatch(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {"Invoice": _parts_sheet_rows()})
    decl = _parts_declaration(entry)
    decl["summary"]["total_qty"] = 5
    decl["summary"]["total_net_weight"] = "3.0"
    decl["summary"]["declared_total"] = 35
    report = validate_declaration(decl, [entry], references=_references(),
                                  confirmations=_parts_confirmations())
    assert report.ok, report.to_dict()

    decl["summary"]["declared_total"] = 34.99
    bad = validate_declaration(decl, [entry], references=_references(),
                               confirmations=_parts_confirmations())
    assert not bad.ok and "SUMMARY_TOTAL_MISMATCH" in _codes(bad)

    # source_invoice_total still requires a verified evidence envelope.
    decl["summary"]["declared_total"] = 35
    decl["summary"]["source_invoice_total"] = 35
    bad_total = validate_declaration(decl, [entry], references=_references(),
                                     confirmations=_parts_confirmations())
    assert not bad_total.ok and "INVALID_FIELD_ENVELOPE" in _codes(bad_total)


# ----------------------------------------------------------------------
# Full machine declaration validation
# ----------------------------------------------------------------------

def _machine_fixtures(tmp_path):
    wb_path = tmp_path / "machine.xlsx"
    wb_entry = _save_xlsx(wb_path, {
        "CI": [
            [None, "INVOICE NO.: MINV-001"],
            ["Model", "MSO", "Loader", "PIN", "Engine"],
            ["915F", "MSO-1001", "SN-0001", "PIN-A", "ENG-A"],
            ["915F", "MSO-1002", "SN-0002", "PIN-B", "ENG-B"],
        ],
        "PL": [
            ["Description", "Qty", "Net Weight", "Gross Weight"],
            ["915F--MSO-1001/MSO-1002", "2 UNITS", 12000, 13000],
        ],
    }, file_id="mmachine")
    wb_entry["ticket_id"] = "T-MACHINE"
    html_path = tmp_path / "machine.html"
    html_path.write_text(
        "<html><body><table>"
        "<tr><th>Cust. Purch. Order (MSO#)</th><th>Material</th><th>Serial Number</th>"
        "<th>Dealer</th><th>Dealer Order</th><th>Order</th><th>TotalSalesPrice</th></tr>"
        "<tr><td>MSO-1001</td><td>915F</td><td>SN-0001</td><td>D001</td>"
        "<td>DO-1</td><td>620186623</td><td>50000.00</td></tr>"
        "<tr><td>MSO-1002</td><td>915F</td><td>SN-0002</td><td>D001</td>"
        "<td>DO-1</td><td>0620186624</td><td>50000.00</td></tr>"
        "</table></body></html>", encoding="utf-8")
    mail_entry = {
        "file_id": "mmail", "path": str(html_path), "filename": "machine.html",
        "kind": "mail_html", "sha256": _sha256(html_path),
        "ticket_id": "T-MACHINE", "input_revision": 1,
    }
    return [wb_entry, mail_entry]


def _machine_row(idx, mso, serial, pin, engine, order, so_derived=False):
    wb_r = idx + 3
    mail_r = idx + 2
    mail_mso = _mail("mmail", 0, mail_r, 1, mso)
    if so_derived:
        order_env = _env(normalize_so(order), _derived("normalize_so", [{
            "name": "order", "value": order, "evidence": [_mail("mmail", 0, mail_r, 6, order)]
        }], precision=0, unit="SO"))
    else:
        order_env = _env(order, _mail("mmail", 0, mail_r, 6, order))
    group_net = _wb("mmachine", "PL", "C2", 12000)
    return {
        "mso": _env(mso, mail_mso),
        "model": _env("915F", _mail("mmail", 0, mail_r, 2, "915F")),
        "serial_number": _env(serial, _mail("mmail", 0, mail_r, 3, serial),
                              _wb("mmachine", "CI", f"C{wb_r}", serial)),
        "pin": _env(pin, _wb("mmachine", "CI", f"D{wb_r}", pin)),
        "engine": _env(engine, _wb("mmachine", "CI", f"E{wb_r}", engine)),
        "dealer_code": _env("D001", _mail("mmail", 0, mail_r, 4, "D001")),
        "dealer_order": _env("DO-1", _mail("mmail", 0, mail_r, 5, "DO-1")),
        "order": order_env,
        "total_sales_price": _env(50000, _mail("mmail", 0, mail_r, 7, "50000.00")),
        "net_weight": _env(6000, _derived("divide", [
            {"name": "group_net", "value": 12000, "evidence": [group_net]},
            {"name": "qty", "value": 2, "evidence": [
                _wb("mmachine", "PL", "B2", "2 UNITS", operation="extract_text", start=0, end=1)
            ]},
        ], precision=2, unit="KG")),
        "hs_code": _env("84295900", _ref("machine_library", "915F", "hs_code", destination_scope="BRA")),
        "product_name": _env("装载机", _ref("machine_library", "915F", "product_name", destination_scope="BRA")),
        "declaration": _env("1|装载机|915F|123KW", _ref("machine_library", "915F", "declaration", destination_scope="BRA")),
    }


def _machine_declaration(entries):
    return {
        "schema_version": 1,
        "ticket_id": "T-MACHINE",
        "input_revision": 1,
        "business_type": "machine",
        "invoice_no": _env("MINV-001", _wb("mmachine", "CI", "B1", "INVOICE NO.: MINV-001",
                                            operation="extract_text", start=13, end=21)),
        "destination": _env("BRA", _conf("Q-DEST", "msg-m1", "destination")),
        "machines": [
            _machine_row(0, "MSO-1001", "SN-0001", "PIN-A", "ENG-A", "620186623", so_derived=True),
            _machine_row(1, "MSO-1002", "SN-0002", "PIN-B", "ENG-B", "0620186624"),
        ],
        "weight_groups": [{
            "msos": [
                _env("MSO-1001", _mail("mmail", 0, 2, 1, "MSO-1001")),
                _env("MSO-1002", _mail("mmail", 0, 3, 1, "MSO-1002")),
            ],
            "qty": _env("2 UNITS", _wb("mmachine", "PL", "B2", "2 UNITS")),
            "net_weight": _env(12000, _wb("mmachine", "PL", "C2", 12000)),
            "gross_weight": _env(13000, _wb("mmachine", "PL", "D2", 13000)),
        }],
        "summary": {
            "machine_count": 2,
            "total_sales_price": _env(100000, _derived("sum", [
                {"name": "p1", "value": 50000, "evidence": [_mail("mmail", 0, 2, 7, "50000.00")]},
                {"name": "p2", "value": 50000, "evidence": [_mail("mmail", 0, 3, 7, "50000.00")]},
            ], precision=2, unit="USD")),
            "total_net_weight": _env(12000, _wb("mmachine", "PL", "C2", 12000)),
        },
    }


def _machine_confirmations():
    return {"Q-DEST": {"question_id": "Q-DEST", "ticket_id": "T-MACHINE",
                       "input_revision": 1, "message_id": "msg-m1", "field": "destination",
                       "raw": "目的国：巴西", "resolved_value": "BRA", "status": "valid"}}


def _validate_machine(tmp_path, decl=None):
    entries = _machine_fixtures(tmp_path)
    decl = decl or _machine_declaration(entries)
    return validate_declaration(decl, entries, references=_references(),
                                confirmations=_machine_confirmations())


def test_machine_happy_path(tmp_path):
    report = _validate_machine(tmp_path)
    assert report.ok, report.to_dict()
    assert report.summary["total_net_weight"] == "12000"


def test_machine_duplicate_mso_cross_row_and_weight_group_failures(tmp_path):
    entries = _machine_fixtures(tmp_path)

    dup_mso = _machine_declaration(entries)
    dup_mso["machines"][1]["mso"] = _env("MSO-1001", _mail("mmail", 0, 3, 1, "MSO-1002"))
    assert "DUPLICATE_MSO" in _codes(_validate_machine(tmp_path, dup_mso))

    cross = _machine_declaration(entries)
    cross["machines"][0]["dealer_code"] = _env("D001", _mail("mmail", 0, 3, 4, "D001"))
    assert "CROSS_ROW_MISMATCH" in _codes(_validate_machine(tmp_path, cross))

    gap = _machine_declaration(entries)
    gap["weight_groups"][0]["msos"] = [_env("MSO-1001", _mail("mmail", 0, 2, 1, "MSO-1001"))]
    gap["weight_groups"][0]["qty"] = _env("1", _wb("mmachine", "PL", "B2", "2 UNITS"))
    assert "WEIGHT_GROUP_COVERAGE_MISMATCH" in _codes(_validate_machine(tmp_path, gap))

    weight_bad = _machine_declaration(entries)
    weight_bad["machines"][0]["net_weight"] = _env(5000, _wb("mmachine", "PL", "C2", 12000))
    assert "WEIGHT_RECOMPUTE_MISMATCH" in _codes(_validate_machine(tmp_path, weight_bad))


def test_machine_duplicate_serial_and_unknown_or_unconfirmed_model(tmp_path):
    entries = _machine_fixtures(tmp_path)

    dup_serial = _machine_declaration(entries)
    dup_serial["machines"][1]["serial_number"] = _env("SN-0001", _mail("mmail", 0, 3, 3, "SN-0002"))
    assert "DUPLICATE_SERIAL" in _codes(_validate_machine(tmp_path, dup_serial))

    unknown = _machine_declaration(entries)
    unknown["machines"][0]["model"] = _env("NOPE-1", _mail("mmail", 0, 2, 2, "915F"))
    assert "UNKNOWN_MODEL" in _codes(_validate_machine(tmp_path, unknown))

    unconfirmed = _machine_declaration(entries)
    unconfirmed["machines"][0]["model"] = _env("SEM520", _mail("mmail", 0, 2, 2, "915F"))
    assert "UNCONFIRMED_SPECIAL_RULE" in _codes(_validate_machine(tmp_path, unconfirmed))


def test_parts_missing_evidence_and_invalid_packages_blocked(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {"Invoice": _parts_sheet_rows()})
    decl = _parts_declaration(entry)
    decl["items"][0]["qty"] = {"value": 2, "evidence": []}
    decl["packages"] = _env(1.5, _wb("parts", "Invoice", "E5", 1.5))
    report = validate_declaration(decl, [entry], references=_references(),
                                  confirmations=_parts_confirmations())
    assert not report.ok
    assert "MISSING_EVIDENCE" in _codes(report)
    assert "INVALID_NUMBER" in _codes(report)


def test_machine_conversion_prefers_mail_atom_for_mail_row_source(tmp_path):
    entries = _machine_fixtures(tmp_path)
    decl = _machine_declaration(entries)
    decl["machines"][0]["mso"] = _env("MSO-1001", _wb("mmachine", "CI", "B3", "MSO-1001"))
    decl["machines"][1]["mso"] = _env(
        "MSO-1002",
        _wb("mmachine", "CI", "B4", "MSO-1002"),
        _mail("mmail", 0, 3, 1, "MSO-1002"),
    )
    report = _validate_machine(tmp_path, decl)
    assert report.ok, report.to_dict()
    _standard, mail_rows = declaration_to_machine_standard(
        decl, entries, references=_references(), confirmations=_machine_confirmations())
    assert mail_rows[0].source.type == "mail_html"
    assert (mail_rows[0].source.table_index, mail_rows[0].source.row) == (0, 2)
    assert mail_rows[1].source.type == "mail_html"
    assert (mail_rows[1].source.table_index, mail_rows[1].source.row) == (0, 3)


# ----------------------------------------------------------------------
# Pure conversion helpers -> core.api.process_standard
# ----------------------------------------------------------------------

def test_parts_conversion_feeds_process_standard_ready(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {"Invoice": _parts_sheet_rows()})
    decl = _parts_declaration(entry)
    standard = declaration_to_parts_standard(
        decl, [entry], references=_references(), confirmations=_parts_confirmations())
    assert standard.issues == []
    result = process_standard(
        task_id="p2-parts", kind="parts", standard=standard,
        destination={"name": "巴西", "alpha3": "BRA"},
        output_dir=str(tmp_path / "out_parts"), references=_references())
    assert result["status"] == "ready", result["issues"]
    assert len(result["artifacts"]) == 1
    out_wb = openpyxl.load_workbook(result["artifacts"][0]["path"], data_only=True)
    rows = list(out_wb.active.iter_rows(values_only=True))
    flat = [str(c) for r in rows for c in r if c is not None]
    assert "SYN-001" in flat and "01012100" in flat


def test_machine_conversion_feeds_process_standard_ready(tmp_path):
    entries = _machine_fixtures(tmp_path)
    decl = _machine_declaration(entries)
    standard, mail_rows = declaration_to_machine_standard(
        decl, entries, references=_references(), confirmations=_machine_confirmations())
    assert standard.issues == []
    result = process_standard(
        task_id="p2-machine", kind="machine", standard=standard,
        destination={"name": "巴西", "alpha3": "BRA"},
        output_dir=str(tmp_path / "out_machine"), references=_references(),
        mail_rows=mail_rows)
    assert result["status"] == "ready", result["issues"]
    assert len(result["artifacts"]) == 2
    provenance_text = json.dumps(result["provenance"], ensure_ascii=False)
    assert "0620186623" in provenance_text
    assert "1|装载机|915F|123KW" in provenance_text


def test_float_cache_noise_tolerated_but_cent_difference_and_leading_zero_rejected(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {"Invoice": _parts_sheet_rows()})
    decl = _parts_declaration(entry)
    decl["items"][0]["unit_price"]["value"] = "10.000000000000002"
    decl["items"][0]["unit_price"]["evidence"][0]["raw"] = 10.0
    decl["items"][0]["net_weight"]["value"] = 1.5
    decl["items"][0]["net_weight"]["evidence"][0]["raw"] = 1.5000000000000002
    assert _validate_parts(tmp_path, decl=decl).ok

    bad = copy.deepcopy(decl)
    bad["items"][0]["unit_price"]["value"] = "10.01"
    assert "EVIDENCE_VALUE_MISMATCH" in _codes(_validate_parts(tmp_path, decl=bad))
    leading = copy.deepcopy(decl)
    leading["items"][0]["qty"]["value"] = "02"
    assert "EVIDENCE_VALUE_MISMATCH" in _codes(_validate_parts(tmp_path, decl=leading))


def test_summary_sums_tolerate_float_noise_from_derived_inputs(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {"Invoice": _parts_sheet_rows()})
    decl = _parts_declaration(entry)
    noisy = 10.000000000000002
    decl["items"][0]["unit_price"]["value"] = str(noisy)
    decl["items"][0]["line_amount"]["value"] = str(2 * noisy)
    decl["summary"]["declared_total"] = "35.000000000000004"
    decl["summary"]["total_net_weight"]["value"] = "3.0000000000000004"
    assert _validate_parts(tmp_path, decl=decl).ok


def test_destination_requires_business_confirmation_not_workbook_text(tmp_path):
    entry = _save_xlsx(tmp_path / "parts.xlsx", {"Invoice": _parts_sheet_rows()})
    decl = _parts_declaration(entry)
    decl["destination"] = _env("BRA", _wb("parts", "Invoice", "B2", "BRA"))
    report = _validate_parts(tmp_path, decl=decl)
    assert not report.ok
    assert "MISSING_EVIDENCE" in _codes(report)
    assert all(
        issue.correctable for issue in report.blocking_issues
        if issue.code == "MISSING_EVIDENCE"
    )
