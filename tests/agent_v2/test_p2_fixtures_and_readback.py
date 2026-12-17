"""Synthetic P2 fixtures and full template readback.

Fixtures are invented under pytest's temporary directory. These tests do not
read ``input/``, ``output/``, or ``database/``, and they do not import the
evidence validator.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from cater.agent_v2.sandbox import SandboxError
from cater.agent_v2.synthetic_p2 import (
    build_machine_normal,
    build_machine_planted_errors,
    build_machine_unfamiliar_layout,
    build_parts_care_kit_boundary,
    build_parts_normal,
    build_parts_planted_errors,
    build_parts_unfamiliar_layout,
    create_all_p2_fixtures,
)
from cater.agent_v2.template_readback import (
    MACHINE_COMM_SPEC,
    MACHINE_MATERIALS_SPEC,
    PARTS_LEDGER_SPEC,
    build_delivery_manifest,
    verify_delivery_manifest,
    verify_machine_pair_readback,
    verify_template_readback,
)
from cater.core.template_writer import write_output

TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "templates"
DECL = "ab" * 32
REVIEW = "cd" * 32
BANNED = (
    "BEECS",
    "CQLALB",
    "GMMCO",
    "BFWVN",
    "BIHWE",
    "H8R00498",
    "土库曼",
    "SEM512",
    "SEM520",
    "SEM656",
)
_CELL_RE_CACHE: dict[str, re.Pattern[str]] = {}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def _codes(report) -> set[str]:
    return {issue.code for issue in report.blocking_issues}


def _walk_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _walk_strings(key)
            yield from _walk_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_strings(item)


def _assert_synthetic(bundle: dict) -> None:
    assert bundle["ticket_id"].startswith("syn-")
    assert bundle["input_revision"] == "rev-1"
    blob = "\n".join(_walk_strings(bundle))
    for banned in BANNED:
        assert banned not in blob
    for entry in bundle["manifest"]:
        path = Path(entry["path"])
        assert path.is_file()
        assert entry["sha256"] == _sha256(path)
        assert re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
        assert entry["ticket_id"] == bundle["ticket_id"]
        assert entry["filename"] == path.name
        assert entry["kind"] in {"workbook", "mail_html"}
        assert "input/" not in entry["path"]
        assert "output/" not in entry["path"]
        assert "database/" not in entry["path"]


def _hidden(path: Path, name: str):
    workbook = openpyxl.load_workbook(path)
    assert name in workbook.sheetnames
    assert workbook[name].sheet_state == "hidden"
    return workbook[name]


def _replace_zip_part(path: Path, part: str, mutator) -> None:
    with zipfile.ZipFile(path) as archive:
        entries = [(info.filename, archive.read(info.filename)) for info in archive.infolist()]
    found = False
    updated = []
    for name, data in entries:
        if name == part:
            data = mutator(data)
            found = True
        updated.append((name, data))
    assert found, part
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in updated:
            archive.writestr(name, data)
    path.write_bytes(buffer.getvalue())


def _replace_cell(xml: str, coord: str, new_cell: str) -> str:
    pattern = _CELL_RE_CACHE.get(coord)
    if pattern is None:
        pattern = re.compile(
            rf'<c\b[^>]*\br="{re.escape(coord)}"[^>]*/>'
            rf'|<c\b[^>]*\br="{re.escape(coord)}"[^>]*>.*?</c>',
            re.DOTALL,
        )
        _CELL_RE_CACHE[coord] = pattern
    updated, count = pattern.subn(new_cell, xml, count=1)
    assert count == 1, coord
    return updated


def _patch_sheet_cell(path: Path, coord: str, new_cell: str) -> None:
    def mutate(data: bytes) -> bytes:
        xml = data.decode("utf-8")
        return _replace_cell(xml, coord, new_cell).encode("utf-8")

    _replace_zip_part(path, "xl/worksheets/sheet1.xml", mutate)


def _write(spec, rows, directory: Path, filename: str) -> dict:
    return write_output(str(TEMPLATE_DIR), spec, rows, str(directory), filename)


def _readback(artifact: dict, spec, rows, totals, *, binding: bool = True, **extra):
    digests = {}
    if binding:
        digests = {
            "declaration_digest": DECL,
            "review_digest": REVIEW,
            "require_review_binding": True,
            "expected_template_sha256": artifact["template_sha256"],
        }
    return verify_template_readback(
        artifact["path"],
        TEMPLATE_DIR / spec.template_filename,
        spec.key,
        rows,
        expected_totals=totals,
        **digests,
        **extra,
    )


def test_builder_refuses_symlink_root(tmp_path: Path, portable_symlink) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    portable_symlink(link, real, target_is_directory=True)
    with pytest.raises(SandboxError):
        build_parts_normal(link)


def test_create_all_p2_fixtures_covers_every_builder(tmp_path: Path) -> None:
    built = create_all_p2_fixtures(tmp_path)
    assert set(built) == {
        "parts_normal",
        "parts_unfamiliar_layout",
        "parts_care_kit_5",
        "parts_care_kit_6",
        "parts_planted_errors",
        "machine_normal",
        "machine_unfamiliar_layout",
        "machine_planted_errors",
    }
    assert set(built["parts_planted_errors"]) == {
        "wrong_destination_ambiguous",
        "missing_row",
        "duplicate_row",
        "amount_tampered",
        "wrong_sheet_blind_audit",
    }
    assert set(built["machine_planted_errors"]) == {
        "wrong_serial_number",
        "missing_weight_group_mso",
        "wrong_destination_ambiguous",
        "wrong_sheet_blind_audit",
    }
    _assert_synthetic(built["parts_normal"])
    _assert_synthetic(built["machine_normal"])


def test_parts_normal_leading_zeros_and_declaration(tmp_path: Path) -> None:
    built = build_parts_normal(tmp_path)
    _assert_synthetic(built)
    declaration = built["expected_declaration"]
    assert declaration["schema_version"] == 1
    assert declaration["business_type"] == "parts"
    assert declaration["invoice_no"]["value"] == "SYN-P-1001"
    assert declaration["destination"]["value"] == "ARE"
    assert declaration["destination"]["name"] == "阿联酋"
    confirmation = declaration["confirmations"][0]
    assert confirmation["status"] == "valid"
    assert built["confirmations"][confirmation["question_id"]]["resolved_value"] == "ARE"
    assert declaration["coverage"]["excluded_rows"] == []
    assert [item["source_row"] for item in declaration["items"]] == [5, 6]
    assert declaration["items"][0]["part_code"]["value"] == "0012-SYN-A"
    assert declaration["items"][0]["hs_code"]["value"] == "0843149990"
    assert declaration["items"][0]["coo"]["value"] == "CHN"
    assert declaration["items"][1]["coo"]["value"] == "USA"
    assert declaration["summary"]["declared_total"]["value"] == "34"
    assert declaration["summary"]["rule_id"] == "line_sum_v1"
    workbook = openpyxl.load_workbook(built["files"]["workbook"])
    invoice = workbook["Invoice"]
    assert invoice["A5"].value == "0012-SYN-A"
    assert isinstance(invoice["H5"].value, str) and invoice["H5"].value == "0843149990"
    assert invoice["E8"].value == 34
    assert workbook["Packing List"]["B1"].value == 8.5
    assert built["expected_rows"][0]["invoice_no"] == "SYN-P-1001"
    assert "invoice_no" not in built["expected_rows"][1]
    assert "gross_weight" not in built["expected_rows"][1]


def test_parts_unfamiliar_layout_extract_and_hidden_sheet(tmp_path: Path) -> None:
    built = build_parts_unfamiliar_layout(tmp_path)
    _assert_synthetic(built)
    layout = built["layout"]
    assert layout["active_sheet"] == "Export_Items_V3"
    assert layout["hidden_sheets"] == ["Legacy_Hidden"]
    assert layout["packing_sheet"] == "Pkg_Info"
    assert layout["columns"]["part_code"] == "C"
    assert layout["columns"]["line_amount"] == "K"
    assert layout["merges"] == ["A1:K2"]
    assert layout["spacer_rows"] == [5]
    assert layout["invoice_cell"] == "B3"
    assert layout["invoice_span"] == (9, 21)
    raw = layout["invoice_raw"]
    assert raw[9:21] == "SYN-P-A1-009"
    workbook = openpyxl.load_workbook(built["files"]["workbook"])
    active = workbook["Export_Items_V3"]
    assert "A1:K2" in {str(item) for item in active.merged_cells.ranges}
    assert active["B3"].value == raw
    assert active["C5"].value is None
    assert active["C6"].value == "0012-SYN-A1"
    assert active["A6"].value == 1
    hidden = _hidden(Path(built["files"]["workbook"]), "Legacy_Hidden")
    assert hidden["B1"].value == "SYN-P-OLD-777"
    qty = Decimal(str(hidden["A3"].value))
    price = Decimal(str(hidden["B3"].value))
    amount = Decimal(str(hidden["C3"].value))
    assert qty * price == amount == Decimal("999.99")
    atom = built["expected_declaration"]["invoice_no"]["evidence"][0]
    assert atom["operation"] == "extract_text"
    assert (atom["start"], atom["end"]) == (9, 21)
    assert atom["raw"][atom["start"]:atom["end"]] == "SYN-P-A1-009"
    excluded = built["expected_declaration"]["coverage"]["excluded_rows"]
    assert excluded == [{"row": 5, "reason": "blank spacer row"}]


def test_parts_care_kit_boundary_five_and_six_cents(tmp_path: Path) -> None:
    allowed = build_parts_care_kit_boundary(_dir(tmp_path / "five"), residual_cents=5)
    blocked = build_parts_care_kit_boundary(_dir(tmp_path / "six"), residual_cents=6)
    for built, cents in ((allowed, 5), (blocked, 6)):
        _assert_synthetic(built)
        summary = built["expected_declaration"]["summary"]
        declared = Decimal(summary["declared_total"]["value"])
        source = Decimal(summary["source_invoice_total"]["value"])
        assert declared == Decimal("12.58")
        assert (declared - source) == Decimal(cents) / Decimal(100)
        assert summary["rule_id"] == "care_kit_2dp_v1"
        assert built["residual_cents"] == cents
        workbook = openpyxl.load_workbook(built["files"]["workbook"])
        assert Decimal(str(workbook["Invoice"]["E8"].value)) == source
    assert allowed["allowed"] is True and allowed["blocked"] is False
    assert blocked["allowed"] is False and blocked["blocked"] is True
    assert allowed["ticket_id"] == "syn-parts-care-5"
    assert blocked["ticket_id"] == "syn-parts-care-6"


def test_parts_planted_errors_are_distinct(tmp_path: Path) -> None:
    cases = build_parts_planted_errors(tmp_path)
    for case in cases.values():
        _assert_synthetic(case)
    ambiguous = cases["wrong_destination_ambiguous"]
    confirmation = ambiguous["expected_declaration"]["confirmations"][0]
    assert confirmation["status"] == "ambiguous"
    assert confirmation["raw"] == "刚果"
    assert ambiguous["expected_declaration"]["destination"]["value"] is None

    missing = cases["missing_row"]["expected_declaration"]
    assert [item["source_row"] for item in missing["items"]] == [5]
    assert missing["coverage"]["excluded_rows"] == []
    sheet = openpyxl.load_workbook(cases["missing_row"]["files"]["workbook"])["Invoice"]
    assert sheet["A6"].value == "SYN-P-2"

    duplicate = cases["duplicate_row"]["expected_declaration"]["items"]
    assert [item["source_row"] for item in duplicate] == [5, 5]

    tampered = cases["amount_tampered"]
    item = tampered["expected_declaration"]["items"][0]
    assert item["unit_price"]["value"] == "99.99"
    assert item["line_amount"]["value"] == "199.98"
    amount_sheet = openpyxl.load_workbook(tampered["files"]["workbook"])["Invoice"]
    assert amount_sheet["D5"].value == 10
    assert amount_sheet["E5"].value == 20

    blind = cases["wrong_sheet_blind_audit"]
    visible = openpyxl.load_workbook(blind["files"]["workbook"])["Invoice"]
    assert visible["B1"].value == "SYN-P-VISIBLE-36"
    hidden = _hidden(Path(blind["files"]["workbook"]), "History_Hidden")
    assert hidden["B1"].value == "SYN-P-HIDDEN-100"
    assert (
        Decimal(str(hidden["A3"].value)) * Decimal(str(hidden["B3"].value))
        == Decimal(str(hidden["C3"].value))
        == Decimal("100")
    )
    assert blind["plant"]["hidden_arithmetic_consistent"] is True


def test_machine_normal_weight_groups_mail_and_brazil_scope(tmp_path: Path) -> None:
    built = build_machine_normal(tmp_path)
    _assert_synthetic(built)
    declaration = built["expected_declaration"]
    assert declaration["business_type"] == "machine"
    assert declaration["destination"]["value"] == "BRA"
    assert declaration["destination"]["name"] == "巴西"
    assert declaration["summary"]["machine_count"] == 3
    machines = declaration["machines"]
    assert [item["mso"]["value"] for item in machines] == [
        "SYN-MSO-915A", "SYN-MSO-915B", "SYN-MSO-950A",
    ]
    assert machines[0]["order"]["value"] == "0620186623"
    assert machines[0]["order"]["evidence"][0]["operation"] == "exact"
    assert machines[2]["order"]["value"] == "0620186624"
    assert machines[2]["order"]["evidence"][0]["operation"] == "normalize_so"
    assert machines[2]["order"]["evidence"][0]["inputs"][0]["value"] == "620186624"
    assert machines[0]["model"]["value"] == "SYN915F"
    assert "123KW" in machines[0]["declaration"]["value"]
    assert "110KW" not in machines[0]["declaration"]["value"]
    assert machines[0]["declaration"]["evidence"][0]["destination_scope"] == "BRA"
    assert machines[2]["model"]["value"] == "SYN950"
    groups = declaration["weight_groups"]
    assert groups[0]["qty"]["value"] == "2"
    assert groups[0]["net_weight"]["value"] == "24000"
    assert [item["value"] for item in groups[0]["msos"]] == ["SYN-MSO-915A", "SYN-MSO-915B"]
    assert groups[1]["qty"]["value"] == "1"
    assert groups[1]["net_weight"]["value"] == "15500"
    assert machines[0]["net_weight"]["value"] == "12000"
    assert machines[0]["net_weight"]["evidence"][0]["operation"] == "divide"
    assert machines[2]["net_weight"]["value"] == "15500"
    html = Path(built["files"]["mail_html"]).read_text(encoding="utf-8")
    assert html.find("<table>") < html.find("<blockquote>")
    assert html.find("SYN-SN-DECOY") > html.find("<blockquote>")
    assert "0620186623" in html and "620186624" in html
    assert "Dealer Code" in html and "SYN915F" in html and "SYN950" in html
    scopes = {
        (row["model"], row["destination_scope"], row["power_kw"])
        for row in built["references"]["machines"]
    }
    assert ("SYN915F", "default", 110) in scopes
    assert ("SYN915F", "BRA", 123) in scopes
    assert built["references"]["db_version"] == "syn-ref-v1"
    assert built["expected_material_rows"][0]["english_name"] == "SYN915F EXCAVATOR 123KW"
    assert built["expected_comm_rows"][0]["so"] == "0620186623"
    assert built["expected_comm_rows"][2]["so"] == "0620186624"
    assert built["expected_comm_rows"][0]["country"] == "巴西"
    assert built["expected_totals"]["machine_materials"]["total_unit_net_weight"] == "39500"
    assert built["expected_totals"]["machine_comm"]["total_machine_price"] == "472500.5"


def test_machine_unfamiliar_layout_and_two_units(tmp_path: Path) -> None:
    built = build_machine_unfamiliar_layout(tmp_path)
    _assert_synthetic(built)
    layout = built["layout"]
    assert layout["active_sheet"] == "Unit_Manifest"
    assert layout["weight_sheet"] == "Weight_Summary"
    assert layout["hidden_sheets"] == ["Old_Offer"]
    assert layout["columns"]["mso"] == "C"
    assert layout["weight_qty"][0]["value"] == "2 UNITS"
    workbook = openpyxl.load_workbook(built["files"]["workbook"])
    manifest = workbook["Unit_Manifest"]
    assert "A1:K2" in {str(item) for item in manifest.merged_cells.ranges}
    assert manifest["B3"].value == "SYN-M-A1-001"
    assert manifest["C6"].value == "SYN-MSO-U1"
    weights = workbook["Weight_Summary"]
    assert weights["D4"].value == "2 UNITS"
    hidden = _hidden(Path(built["files"]["workbook"]), "Old_Offer")
    assert hidden["B1"].value == "SYN-M-OLD-OFFER"
    assert (
        Decimal(str(hidden["D3"].value)) * Decimal(str(hidden["C3"].value))
        == Decimal(str(hidden["E3"].value))
    )
    group = built["expected_declaration"]["weight_groups"][0]
    assert group["qty"]["value"] == "2 UNITS"
    net = built["expected_declaration"]["machines"][0]["net_weight"]
    assert net["value"] == "12000"
    derived = net["evidence"][0]
    assert derived["operation"] == "divide"
    divisor = next(item for item in derived["inputs"] if item["name"] == "divisor")
    assert divisor["value"] == "2"
    assert divisor["evidence"][0]["operation"] == "extract_text"
    assert (divisor["evidence"][0]["start"], divisor["evidence"][0]["end"]) == (0, 1)
    html = Path(built["files"]["mail_html"]).read_text(encoding="utf-8")
    assert "<blockquote>" in html and "SYN-SN-DECOY" in html


def test_machine_planted_errors_are_distinct(tmp_path: Path) -> None:
    cases = build_machine_planted_errors(tmp_path)
    for case in cases.values():
        _assert_synthetic(case)
    serial = cases["wrong_serial_number"]
    machine = serial["expected_declaration"]["machines"][0]
    assert machine["serial_number"]["value"] == "SYN-SN-MAIL-7"
    assert all(atom["kind"] != "workbook" for atom in machine["serial_number"]["evidence"])
    sheet = openpyxl.load_workbook(serial["files"]["workbook"])["Machine List"]
    assert sheet["C4"].value == "SYN-SN-WB-7"
    html = Path(serial["files"]["mail_html"]).read_text(encoding="utf-8")
    assert "SYN-SN-MAIL-7" in html.split("<blockquote>")[0]

    missing = cases["missing_weight_group_mso"]["expected_declaration"]
    grouped = [item["value"] for item in missing["weight_groups"][0]["msos"]]
    declared = [item["mso"]["value"] for item in missing["machines"]]
    assert grouped == ["SYN-MSO-COV"]
    assert "SYN-MSO-MISS" in declared

    ambiguous = cases["wrong_destination_ambiguous"]
    confirmation = ambiguous["expected_declaration"]["confirmations"][0]
    assert confirmation["raw"] == "刚果" and confirmation["status"] == "ambiguous"
    assert ambiguous["expected_declaration"]["destination"]["value"] is None
    assert ambiguous["expected_comm_rows"][0]["country"] == "刚果"
    assert "123KW" in ambiguous["expected_material_rows"][0]["declaration"]

    blind = cases["wrong_sheet_blind_audit"]
    visible = openpyxl.load_workbook(blind["files"]["workbook"])["Machine List"]
    assert visible["B1"].value == "SYN-M-VISIBLE-77"
    hidden = _hidden(Path(blind["files"]["workbook"]), "Old_Offer")
    assert (
        Decimal(str(hidden["D3"].value)) * Decimal(str(hidden["C3"].value))
        == Decimal(str(hidden["E3"].value))
        == Decimal("50000")
    )


def test_happy_path_readback_and_delivery_manifest(tmp_path: Path) -> None:
    parts = build_parts_normal(_dir(tmp_path / "parts"))
    machine = build_machine_normal(_dir(tmp_path / "machine"))
    out = tmp_path / "out"
    parts_file = _write(PARTS_LEDGER_SPEC, parts["expected_rows"], out, "parts_ledger.xlsx")
    materials_file = _write(
        MACHINE_MATERIALS_SPEC, machine["expected_material_rows"], out, "machine_materials.xlsx")
    comm_file = _write(
        MACHINE_COMM_SPEC, machine["expected_comm_rows"], out, "machine_comm.xlsx")

    parts_report = _readback(
        parts_file, PARTS_LEDGER_SPEC, parts["expected_rows"], parts["expected_totals"])
    materials_report = _readback(
        materials_file, MACHINE_MATERIALS_SPEC, machine["expected_material_rows"],
        machine["expected_totals"]["machine_materials"])
    comm_report = _readback(
        comm_file, MACHINE_COMM_SPEC, machine["expected_comm_rows"],
        machine["expected_totals"]["machine_comm"])
    assert parts_report.ok, parts_report.to_dict()["blocking_issues"]
    assert materials_report.ok, materials_report.to_dict()["blocking_issues"]
    assert comm_report.ok, comm_report.to_dict()["blocking_issues"]
    assert parts_report.row_count == 2
    assert materials_report.row_count == 3
    assert comm_report.row_count == 3
    assert parts_report.computed_totals["declared_total"] == "34"
    assert parts_report.computed_totals["total_qty"] == "6"
    assert parts_report.computed_totals["total_net_weight"] == "1.75"
    assert materials_report.computed_totals["total_unit_net_weight"] == "39500"
    assert comm_report.computed_totals["total_machine_price"] == "472500.5"
    assert parts_report.output_sha256 == parts_file["sha256"]
    assert parts_report.template_sha256 == parts_file["template_sha256"]
    json.dumps(parts_report.to_dict())

    ledger = openpyxl.load_workbook(parts_file["path"])["导入模板"]
    assert ledger["B6"].value == "0012-SYN-A"
    assert ledger["B6"].data_type in {"s", "inlineStr"}
    assert ledger["T6"].value == "0843149990"
    assert ledger["T6"].data_type in {"s", "inlineStr"}
    assert isinstance(ledger["D6"].value, int)
    comm = openpyxl.load_workbook(comm_file["path"])["Sheet1"]
    assert comm["F3"].value == "0620186623"
    assert comm["F3"].data_type in {"s", "inlineStr"}
    assert comm["F5"].value == "0620186624"

    assert verify_machine_pair_readback(
        materials_report, comm_report, materials_file["path"], comm_file["path"]) == []
    manifest = build_delivery_manifest(
        "syn-readback-bundle", "rev-1", DECL, REVIEW,
        [parts_report, materials_report, comm_report])
    assert verify_delivery_manifest(
        manifest, expected_declaration_digest=DECL, expected_review_digest=REVIEW) == []
    assert manifest["declaration_digest"] == DECL
    assert [item["spec_key"] for item in manifest["artifacts"]] == [
        "parts_ledger", "machine_materials", "machine_comm",
    ]

    digest_issues = verify_delivery_manifest(
        manifest, expected_declaration_digest="ff" * 32, expected_review_digest=REVIEW)
    assert {issue.code for issue in digest_issues} == {"DIGEST_MISMATCH"}

    Path(parts_file["path"]).write_bytes(Path(parts_file["path"]).read_bytes() + b"\n")
    tamper_issues = verify_delivery_manifest(
        manifest, expected_declaration_digest=DECL, expected_review_digest=REVIEW)
    assert any(issue.code == "ARTIFACT_HASH_MISMATCH" for issue in tamper_issues)

    parts_report.ok = False
    with pytest.raises(ValueError):
        build_delivery_manifest(
            "syn-readback-bundle", "rev-1", DECL, REVIEW, [parts_report])


def test_unfamiliar_rows_also_read_back(tmp_path: Path) -> None:
    parts = build_parts_unfamiliar_layout(_dir(tmp_path / "parts"))
    machine = build_machine_unfamiliar_layout(_dir(tmp_path / "machine"))
    out = tmp_path / "out"
    parts_file = _write(PARTS_LEDGER_SPEC, parts["expected_rows"], out, "parts.xlsx")
    materials_file = _write(
        MACHINE_MATERIALS_SPEC, machine["expected_material_rows"], out, "materials.xlsx")
    comm_file = _write(MACHINE_COMM_SPEC, machine["expected_comm_rows"], out, "comm.xlsx")
    parts_report = _readback(
        parts_file, PARTS_LEDGER_SPEC, parts["expected_rows"], parts["expected_totals"])
    materials_report = _readback(
        materials_file, MACHINE_MATERIALS_SPEC, machine["expected_material_rows"],
        machine["expected_totals"]["machine_materials"])
    comm_report = _readback(
        comm_file, MACHINE_COMM_SPEC, machine["expected_comm_rows"],
        machine["expected_totals"]["machine_comm"])
    assert parts_report.ok, parts_report.to_dict()["blocking_issues"]
    assert materials_report.ok, materials_report.to_dict()["blocking_issues"]
    assert comm_report.ok, comm_report.to_dict()["blocking_issues"]
    assert verify_machine_pair_readback(
        materials_report, comm_report, materials_file["path"], comm_file["path"]) == []


def _parts_output(tmp_path: Path) -> tuple[dict, dict, dict]:
    built = build_parts_normal(_dir(tmp_path / "src"))
    artifact = _write(
        PARTS_LEDGER_SPEC, built["expected_rows"], tmp_path / "out", "parts_ledger.xlsx")
    return built, artifact, {
        "path": artifact["path"],
        "rows": built["expected_rows"],
        "totals": built["expected_totals"],
    }


def test_header_mutation_is_blocking_without_ooxml_drift(tmp_path: Path) -> None:
    _built, artifact, _ctx = _parts_output(tmp_path)
    _patch_sheet_cell(
        Path(artifact["path"]), "B5",
        '<c r="B5" t="inlineStr"><is><t>TAMPERED</t></is></c>',
    )
    report = _readback(
        artifact, PARTS_LEDGER_SPEC, _built["expected_rows"], _built["expected_totals"])
    assert "HEADER_MUTATED" in _codes(report)
    assert "OOXML_PART_MUTATED" not in _codes(report)
    assert report.ok is False


def test_sheet_rename_and_extra_sheet(tmp_path: Path) -> None:
    built = build_parts_normal(_dir(tmp_path / "src"))
    renamed = _write(PARTS_LEDGER_SPEC, built["expected_rows"], tmp_path / "renamed", "a.xlsx")
    extra = _write(PARTS_LEDGER_SPEC, built["expected_rows"], tmp_path / "extra", "b.xlsx")
    book = openpyxl.load_workbook(renamed["path"])
    book[PARTS_LEDGER_SPEC.sheet_name].title = "Renamed"
    book.save(renamed["path"])
    renamed_report = _readback(
        renamed, PARTS_LEDGER_SPEC, built["expected_rows"], built["expected_totals"])
    assert "SHEET_STRUCTURE_CHANGED" in _codes(renamed_report)
    assert renamed_report.ok is False

    book = openpyxl.load_workbook(extra["path"])
    book.create_sheet("ExtraSheet")
    book.save(extra["path"])
    extra_report = _readback(
        extra, PARTS_LEDGER_SPEC, built["expected_rows"], built["expected_totals"])
    assert "SHEET_STRUCTURE_CHANGED" in _codes(extra_report)
    assert extra_report.ok is False


def test_nontarget_ooxml_part_tamper(tmp_path: Path) -> None:
    built, artifact, _ctx = _parts_output(tmp_path)

    def mutate(data: bytes) -> bytes:
        return data.replace(b"</cp:coreProperties>", b"<!--tamper--></cp:coreProperties>", 1)

    _replace_zip_part(Path(artifact["path"]), "docProps/core.xml", mutate)
    report = _readback(
        artifact, PARTS_LEDGER_SPEC, built["expected_rows"], built["expected_totals"])
    assert "OOXML_PART_MUTATED" in _codes(report)
    assert "SHEET_STRUCTURE_CHANGED" not in _codes(report)
    assert "HEADER_MUTATED" not in _codes(report)
    assert report.ok is False


def test_formula_error_token_blocks(tmp_path: Path) -> None:
    built, artifact, _ctx = _parts_output(tmp_path)

    def mutate(data: bytes) -> bytes:
        xml = data.decode("utf-8")
        return xml.replace("</sheetData>", "</sheetData><!-- #REF! -->", 1).encode("utf-8")

    _replace_zip_part(Path(artifact["path"]), "xl/worksheets/sheet1.xml", mutate)
    report = _readback(
        artifact, PARTS_LEDGER_SPEC, built["expected_rows"], built["expected_totals"])
    assert "FORMULA_ERROR" in _codes(report)
    assert "OOXML_PART_MUTATED" not in _codes(report)
    assert report.ok is False


def test_row_count_zero_missing_extra_and_residual(tmp_path: Path) -> None:
    template = TEMPLATE_DIR / "parts_ledger.xlsx"
    zero = verify_template_readback(template, template, "parts_ledger", [])
    assert "ZERO_ROWS" in _codes(zero)
    assert zero.ok is False

    built, artifact, _ctx = _parts_output(tmp_path)
    missing = verify_template_readback(
        artifact["path"], template, "parts_ledger",
        built["expected_rows"] + [dict(built["expected_rows"][-1])],
        declaration_digest=DECL, review_digest=REVIEW, require_review_binding=True,
    )
    assert "ROW_COUNT_MISMATCH" in _codes(missing)
    assert "RESIDUAL_DATA_OUTSIDE_RANGE" not in _codes(missing)
    assert missing.ok is False

    def mutate(data: bytes) -> bytes:
        xml = data.decode("utf-8")
        row = '<row r="30"><c r="A30"><v>9</v></c></row>'
        return xml.replace("</sheetData>", row + "</sheetData>", 1).encode("utf-8")

    _replace_zip_part(Path(artifact["path"]), "xl/worksheets/sheet1.xml", mutate)
    extra = _readback(
        artifact, PARTS_LEDGER_SPEC, built["expected_rows"], built["expected_totals"])
    assert "ROW_COUNT_MISMATCH" in _codes(extra)
    assert "RESIDUAL_DATA_OUTSIDE_RANGE" in _codes(extra)
    assert extra.ok is False


def test_leading_zero_lost_on_so_and_hs(tmp_path: Path) -> None:
    parts = build_parts_normal(_dir(tmp_path / "parts"))
    machine = build_machine_normal(_dir(tmp_path / "machine"))
    out = tmp_path / "out"
    parts_file = _write(PARTS_LEDGER_SPEC, parts["expected_rows"], out, "parts.xlsx")
    comm_file = _write(MACHINE_COMM_SPEC, machine["expected_comm_rows"], out, "comm.xlsx")
    _patch_sheet_cell(Path(parts_file["path"]), "T6", '<c r="T6"><v>843149990</v></c>')
    _patch_sheet_cell(Path(comm_file["path"]), "F3", '<c r="F3"><v>620186623</v></c>')
    parts_report = _readback(
        parts_file, PARTS_LEDGER_SPEC, parts["expected_rows"], parts["expected_totals"])
    comm_report = _readback(
        comm_file, MACHINE_COMM_SPEC, machine["expected_comm_rows"],
        machine["expected_totals"]["machine_comm"])
    assert "LEADING_ZERO_LOST" in _codes(parts_report)
    assert any(issue.location == "T6" for issue in parts_report.blocking_issues
               if issue.code == "LEADING_ZERO_LOST")
    assert "LEADING_ZERO_LOST" in _codes(comm_report)
    assert any(issue.location == "F3" for issue in comm_report.blocking_issues
               if issue.code == "LEADING_ZERO_LOST")


def test_numeric_column_stored_as_text(tmp_path: Path) -> None:
    built, artifact, _ctx = _parts_output(tmp_path)
    _patch_sheet_cell(
        Path(artifact["path"]), "D6",
        '<c r="D6" t="inlineStr"><is><t>2</t></is></c>',
    )
    report = _readback(
        artifact, PARTS_LEDGER_SPEC, built["expected_rows"], built["expected_totals"])
    assert "CELL_TYPE_MISMATCH" in _codes(report)
    assert any(issue.location == "D6" for issue in report.blocking_issues
               if issue.code == "CELL_TYPE_MISMATCH")
    assert report.ok is False


def test_unexpected_column_and_totals_mismatch(tmp_path: Path) -> None:
    built, artifact, _ctx = _parts_output(tmp_path)

    def mutate(data: bytes) -> bytes:
        xml = data.decode("utf-8")
        start = xml.find('<row r="6"')
        assert start >= 0
        end = xml.find(">", start)
        xml = xml[:end + 1] + '<c r="A6"><v>1</v></c>' + xml[end + 1:]
        return xml.encode("utf-8")

    _replace_zip_part(Path(artifact["path"]), "xl/worksheets/sheet1.xml", mutate)
    unexpected = _readback(
        artifact, PARTS_LEDGER_SPEC, built["expected_rows"], built["expected_totals"])
    assert "UNEXPECTED_COLUMN_VALUE" in _codes(unexpected)

    fresh = _write(
        PARTS_LEDGER_SPEC, built["expected_rows"], tmp_path / "fresh", "parts.xlsx")
    bad_totals = dict(built["expected_totals"])
    bad_totals["declared_total"] = "1"
    mismatch = _readback(fresh, PARTS_LEDGER_SPEC, built["expected_rows"], bad_totals)
    assert "TOTAL_MISMATCH" in _codes(mismatch)
    assert mismatch.ok is False


def test_parts_later_row_header_fields_and_order_no(tmp_path: Path) -> None:
    built = build_parts_normal(_dir(tmp_path / "src"))
    later = [dict(row) for row in built["expected_rows"]]
    later[1]["gross_weight"] = "1.5"
    later[1]["invoice_no"] = "SYN-P-1001"
    later_file = _write(PARTS_LEDGER_SPEC, later, tmp_path / "later", "parts.xlsx")
    later_report = _readback(later_file, PARTS_LEDGER_SPEC, later, None)
    assert "PARTS_HEADER_ONLY_FIRST_ROW" in _codes(later_report)
    assert later_report.ok is False

    ordered = [dict(row) for row in built["expected_rows"]]
    ordered[0]["order_no"] = "SYN-ORD-1"
    ordered_file = _write(PARTS_LEDGER_SPEC, ordered, tmp_path / "order", "parts.xlsx")
    ordered_report = _readback(ordered_file, PARTS_LEDGER_SPEC, ordered, None)
    assert "ORDER_NO_NOT_EMPTY" in _codes(ordered_report)
    assert ordered_report.ok is False


def test_machine_pair_order_and_row_count_mismatch(tmp_path: Path) -> None:
    machine = build_machine_normal(_dir(tmp_path / "src"))
    out = tmp_path / "out"
    materials_file = _write(
        MACHINE_MATERIALS_SPEC, machine["expected_material_rows"], out, "materials.xlsx")
    swapped_rows = list(reversed(machine["expected_comm_rows"]))
    swapped_file = _write(MACHINE_COMM_SPEC, swapped_rows, out, "swapped.xlsx")
    short_file = _write(
        MACHINE_COMM_SPEC, machine["expected_comm_rows"][:1], out, "short.xlsx")
    materials = _readback(
        materials_file, MACHINE_MATERIALS_SPEC, machine["expected_material_rows"],
        machine["expected_totals"]["machine_materials"])
    swapped = _readback(
        swapped_file, MACHINE_COMM_SPEC, swapped_rows,
        {"row_count": 3, "total_machine_price": machine["expected_totals"]["machine_comm"]["total_machine_price"]})
    short_totals = {"row_count": 1, "total_machine_price": machine["expected_comm_rows"][0]["machine_price"]}
    short = _readback(short_file, MACHINE_COMM_SPEC, machine["expected_comm_rows"][:1], short_totals)
    assert materials.ok and swapped.ok and short.ok
    order_issues = verify_machine_pair_readback(
        materials, swapped, materials_file["path"], swapped_file["path"])
    assert any(issue.code == "MACHINE_PAIR_MISMATCH" and issue.location == "mso,model"
               for issue in order_issues)
    assert all(issue.location != "row_count" for issue in order_issues)
    count_issues = verify_machine_pair_readback(
        materials, short, materials_file["path"], short_file["path"])
    assert any(issue.code == "MACHINE_PAIR_MISMATCH" and issue.location == "row_count"
               for issue in count_issues)


def test_unbound_digest_and_template_hash_mismatch(tmp_path: Path) -> None:
    built, artifact, _ctx = _parts_output(tmp_path)
    unbound = verify_template_readback(
        artifact["path"], TEMPLATE_DIR / "parts_ledger.xlsx", "parts_ledger",
        built["expected_rows"], require_review_binding=True,
    )
    assert "UNBOUND_DIGEST" in _codes(unbound)
    assert unbound.ok is False
    mismatch = verify_template_readback(
        artifact["path"], TEMPLATE_DIR / "parts_ledger.xlsx", "parts_ledger",
        built["expected_rows"], expected_template_sha256="0" * 64,
        declaration_digest=DECL, review_digest=REVIEW, require_review_binding=True,
    )
    assert "TEMPLATE_HASH_MISMATCH" in _codes(mismatch)
    assert mismatch.ok is False
