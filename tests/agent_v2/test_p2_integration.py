"""End-to-end P2 preparation integration tests (synthetic only).

Wires ``synthetic_p2`` -> ``evidence`` -> ``cater.core.api.process_standard``
-> ``template_readback`` without duplicating the P1 workflow loop or touching
Lite production or real delivery channels.
"""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path

import openpyxl
import pytest

from cater.agent_v2.evidence import (
    CARE_KIT_RULE_ID,
    canonical_declaration_digest,
    declaration_to_machine_standard,
    declaration_to_parts_standard,
    validate_declaration,
)
from cater.agent_v2.synthetic_p2 import (
    build_machine_normal,
    build_machine_planted_errors,
    build_machine_unfamiliar_layout,
    build_parts_care_kit_boundary,
    build_parts_normal,
    build_parts_planted_errors,
    build_parts_unfamiliar_layout,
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
from cater.core.api import process_standard

TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "templates"


def _review_digest(declaration_digest: str, tag: str = "syn-review") -> str:
    return hashlib.sha256(f"{tag}:{declaration_digest}".encode("utf-8")).hexdigest()


def _codes(report) -> set[str]:
    return {issue.code for issue in report.blocking_issues}


def _run_parts_pipeline(bundle: dict, out_dir: Path, *, approved_rules=()):
    declaration = bundle["expected_declaration"]
    report = validate_declaration(
        declaration,
        bundle["manifest"],
        references=bundle["references"],
        confirmations=bundle["confirmations"],
        approved_rules=approved_rules,
    )
    assert report.ok, report.to_dict()
    assert report.declaration_digest == canonical_declaration_digest(declaration)

    standard = declaration_to_parts_standard(
        declaration,
        bundle["manifest"],
        references=bundle["references"],
        confirmations=bundle["confirmations"],
        approved_rules=approved_rules,
    )
    assert standard.issues == []

    dest = declaration["destination"]
    destination = {"alpha3": dest["value"], "name": dest.get("name") or dest["value"]}
    result = process_standard(
        bundle["ticket_id"],
        "parts",
        standard,
        destination,
        str(out_dir),
        references=bundle["references"],
    )
    assert result["status"] == "ready", result["issues"]
    assert len(result["artifacts"]) == 1
    artifact = result["artifacts"][0]

    rev_digest = _review_digest(report.declaration_digest)
    readback = verify_template_readback(
        artifact["path"],
        TEMPLATE_DIR / PARTS_LEDGER_SPEC.template_filename,
        PARTS_LEDGER_SPEC.key,
        bundle["expected_rows"],
        expected_totals=bundle["expected_totals"],
        declaration_digest=report.declaration_digest,
        review_digest=rev_digest,
        expected_template_sha256=artifact["template_sha256"],
        require_review_binding=True,
    )
    assert readback.ok, readback.to_dict()

    delivery = build_delivery_manifest(
        bundle["ticket_id"],
        bundle["input_revision"],
        report.declaration_digest,
        rev_digest,
        [readback],
    )
    assert verify_delivery_manifest(
        delivery,
        expected_declaration_digest=report.declaration_digest,
        expected_review_digest=rev_digest,
    ) == []
    return report, artifact, readback, delivery


def _run_machine_pipeline(bundle: dict, out_dir: Path):
    declaration = bundle["expected_declaration"]
    report = validate_declaration(
        declaration,
        bundle["manifest"],
        references=bundle["references"],
        confirmations=bundle["confirmations"],
    )
    assert report.ok, report.to_dict()
    assert report.declaration_digest == canonical_declaration_digest(declaration)

    standard, mail_rows = declaration_to_machine_standard(
        declaration,
        bundle["manifest"],
        references=bundle["references"],
        confirmations=bundle["confirmations"],
    )
    assert standard.issues == []

    dest = declaration["destination"]
    destination = {"alpha3": dest["value"], "name": dest.get("name") or dest["value"]}
    result = process_standard(
        bundle["ticket_id"],
        "machine",
        standard,
        destination,
        str(out_dir),
        references=bundle["references"],
        mail_rows=mail_rows,
    )
    assert result["status"] == "ready", result["issues"]
    assert len(result["artifacts"]) == 2
    by_template = {item["template"]: item for item in result["artifacts"]}
    materials_art = by_template[MACHINE_MATERIALS_SPEC.key]
    comm_art = by_template[MACHINE_COMM_SPEC.key]

    rev_digest = _review_digest(report.declaration_digest)
    materials_rb = verify_template_readback(
        materials_art["path"],
        TEMPLATE_DIR / MACHINE_MATERIALS_SPEC.template_filename,
        MACHINE_MATERIALS_SPEC.key,
        bundle["expected_material_rows"],
        expected_totals=bundle["expected_totals"]["machine_materials"],
        declaration_digest=report.declaration_digest,
        review_digest=rev_digest,
        expected_template_sha256=materials_art["template_sha256"],
        require_review_binding=True,
    )
    comm_rb = verify_template_readback(
        comm_art["path"],
        TEMPLATE_DIR / MACHINE_COMM_SPEC.template_filename,
        MACHINE_COMM_SPEC.key,
        bundle["expected_comm_rows"],
        expected_totals=bundle["expected_totals"]["machine_comm"],
        declaration_digest=report.declaration_digest,
        review_digest=rev_digest,
        expected_template_sha256=comm_art["template_sha256"],
        require_review_binding=True,
    )
    assert materials_rb.ok, materials_rb.to_dict()
    assert comm_rb.ok, comm_rb.to_dict()

    pair_issues = verify_machine_pair_readback(
        materials_rb, comm_rb, materials_art["path"], comm_art["path"]
    )
    assert pair_issues == []

    delivery = build_delivery_manifest(
        bundle["ticket_id"],
        bundle["input_revision"],
        report.declaration_digest,
        rev_digest,
        [materials_rb, comm_rb],
    )
    assert verify_delivery_manifest(
        delivery,
        expected_declaration_digest=report.declaration_digest,
        expected_review_digest=rev_digest,
    ) == []
    return report, by_template, (materials_rb, comm_rb), delivery


def test_parts_normal_end_to_end_readback_and_delivery_binding(tmp_path: Path) -> None:
    bundle = build_parts_normal(tmp_path)
    report, artifact, readback, delivery = _run_parts_pipeline(bundle, tmp_path / "out")
    assert readback.row_count == 2
    assert readback.computed_totals["declared_total"] == "34"

    # Mutating the written workbook after readback must invalidate delivery binding.
    out_path = Path(artifact["path"])
    out_path.write_bytes(out_path.read_bytes() + b"\x00")
    issues = verify_delivery_manifest(
        delivery,
        expected_declaration_digest=report.declaration_digest,
        expected_review_digest=delivery["review_digest"],
    )
    assert {issue.code for issue in issues} == {"ARTIFACT_HASH_MISMATCH"}


def test_parts_unfamiliar_layout_a1_same_generic_kernel(tmp_path: Path) -> None:
    bundle = build_parts_unfamiliar_layout(tmp_path)
    _report, _artifact, readback, _delivery = _run_parts_pipeline(bundle, tmp_path / "out")
    assert readback.row_count == 2


def test_parts_care_kit_005_allowed_006_blocked_and_no_leak(tmp_path: Path) -> None:
    d5 = tmp_path / "five"
    d5.mkdir()
    five = build_parts_care_kit_boundary(d5, residual_cents=5)

    # Approved Care Kit rule allows 0.05 USD residual and writes cleanly.
    report_ok, _art, readback, _delivery = _run_parts_pipeline(
        five, tmp_path / "out5", approved_rules={CARE_KIT_RULE_ID}
    )
    assert report_ok.summary["care_kit_residual"] == "0.05"
    assert readback.ok

    # Same ticket without approval must be blocked.
    report_unapproved = validate_declaration(
        five["expected_declaration"],
        five["manifest"],
        references=five["references"],
        confirmations=five["confirmations"],
        approved_rules=(),
    )
    assert not report_unapproved.ok
    assert "UNAPPROVED_RULE" in _codes(report_unapproved)

    # Same 0.05 USD diff on a non-Care-Kit ticket must NOT inherit Care Kit tolerance.
    non_care = copy.deepcopy(five["expected_declaration"])
    non_care["summary"]["rule_id"] = "line_sum_v1"
    report_leak = validate_declaration(
        non_care,
        five["manifest"],
        references=five["references"],
        confirmations=five["confirmations"],
        approved_rules={CARE_KIT_RULE_ID},
    )
    assert not report_leak.ok
    assert "TOTAL_MISMATCH" in _codes(report_leak)

    # 0.06 USD residual must block even when Care Kit rule is approved.
    d6 = tmp_path / "six"
    d6.mkdir()
    six = build_parts_care_kit_boundary(d6, residual_cents=6)
    report_over = validate_declaration(
        six["expected_declaration"],
        six["manifest"],
        references=six["references"],
        confirmations=six["confirmations"],
        approved_rules={CARE_KIT_RULE_ID},
    )
    assert not report_over.ok
    assert "CARE_KIT_RESIDUAL_EXCEEDED" in _codes(report_over)


def test_parts_planted_errors_a2_blocked_and_blind_audit_boundary(tmp_path: Path) -> None:
    cases = build_parts_planted_errors(tmp_path)

    ambiguous = validate_declaration(
        cases["wrong_destination_ambiguous"]["expected_declaration"],
        cases["wrong_destination_ambiguous"]["manifest"],
        references=cases["wrong_destination_ambiguous"]["references"],
        confirmations=cases["wrong_destination_ambiguous"]["confirmations"],
    )
    assert not ambiguous.ok
    assert "AMBIGUOUS_CONFIRMATION" in _codes(ambiguous)

    missing = validate_declaration(
        cases["missing_row"]["expected_declaration"],
        cases["missing_row"]["manifest"],
        references=cases["missing_row"]["references"],
        confirmations=cases["missing_row"]["confirmations"],
    )
    assert not missing.ok
    assert "COVERAGE_MISSING_ROW" in _codes(missing)

    duplicate = validate_declaration(
        cases["duplicate_row"]["expected_declaration"],
        cases["duplicate_row"]["manifest"],
        references=cases["duplicate_row"]["references"],
        confirmations=cases["duplicate_row"]["confirmations"],
    )
    assert not duplicate.ok
    assert "COVERAGE_DUPLICATE_ROW" in _codes(duplicate)

    tampered = validate_declaration(
        cases["amount_tampered"]["expected_declaration"],
        cases["amount_tampered"]["manifest"],
        references=cases["amount_tampered"]["references"],
        confirmations=cases["amount_tampered"]["confirmations"],
    )
    assert not tampered.ok
    assert "EVIDENCE_VALUE_MISMATCH" in _codes(tampered)

    # Blind-audit fixture: active sheet passes; hidden decoy sheet is blocked.
    blind = cases["wrong_sheet_blind_audit"]
    honest = validate_declaration(
        blind["expected_declaration"],
        blind["manifest"],
        references=blind["references"],
        confirmations=blind["confirmations"],
    )
    assert honest.ok, honest.to_dict()

    hidden_claim = copy.deepcopy(blind["expected_declaration"])
    hidden_claim["invoice_no"] = {
        "value": "SYN-P-HIDDEN-100",
        "evidence": [{
            "kind": "workbook",
            "file_id": "f1",
            "sheet": "History_Hidden",
            "cell": "B1",
            "raw": "SYN-P-HIDDEN-100",
            "operation": "exact",
        }],
    }
    hidden_report = validate_declaration(
        hidden_claim,
        blind["manifest"],
        references=blind["references"],
        confirmations=blind["confirmations"],
    )
    assert not hidden_report.ok
    assert "HIDDEN_SHEET_EVIDENCE" in _codes(hidden_report)


def test_machine_normal_end_to_end_dual_template_readback(tmp_path: Path) -> None:
    bundle = build_machine_normal(tmp_path)
    _report, by_template, (mat_rb, comm_rb), _delivery = _run_machine_pipeline(
        bundle, tmp_path / "out"
    )
    assert mat_rb.row_count == 3
    assert comm_rb.row_count == 3

    # Verify leading-zero SO and BRA 123KW scope survived in reopened files.
    comm_wb = openpyxl.load_workbook(by_template[MACHINE_COMM_SPEC.key]["path"])
    try:
        comm_ws = comm_wb[MACHINE_COMM_SPEC.sheet_name]
        assert comm_ws["F3"].value == "0620186623"
        assert comm_ws["F3"].data_type in ("s", "inlineStr")
        assert comm_ws["F5"].value == "0620186624"
    finally:
        comm_wb.close()

    mat_wb = openpyxl.load_workbook(by_template[MACHINE_MATERIALS_SPEC.key]["path"])
    try:
        mat_ws = mat_wb[MACHINE_MATERIALS_SPEC.sheet_name]
        assert "123KW" in str(mat_ws["D6"].value)
        assert mat_ws["N6"].value == 12000
    finally:
        mat_wb.close()


def test_machine_unfamiliar_layout_a1_same_generic_kernel(tmp_path: Path) -> None:
    bundle = build_machine_unfamiliar_layout(tmp_path)
    _report, _arts, (mat_rb, comm_rb), _delivery = _run_machine_pipeline(
        bundle, tmp_path / "out"
    )
    assert mat_rb.row_count == 2
    assert comm_rb.row_count == 2


def test_machine_planted_errors_a2_blocked(tmp_path: Path) -> None:
    cases = build_machine_planted_errors(tmp_path)

    # Mail-only serial hiding workbook serial mismatch must be blocked.
    serial_case = cases["wrong_serial_number"]
    serial_missing_wb = validate_declaration(
        serial_case["expected_declaration"],
        serial_case["manifest"],
        references=serial_case["references"],
        confirmations=serial_case["confirmations"],
    )
    assert not serial_missing_wb.ok
    assert "MISSING_CROSS_SOURCE_EVIDENCE" in _codes(serial_missing_wb)

    # Dual-cited mismatched serial must also be blocked on workbook value replay.
    serial_dual = copy.deepcopy(serial_case["expected_declaration"])
    serial_dual["machines"][0]["serial_number"]["evidence"].append({
        "kind": "workbook",
        "file_id": "f1",
        "sheet": "Machine List",
        "cell": "C4",
        "raw": "SYN-SN-WB-7",
        "operation": "exact",
    })
    serial_mismatch = validate_declaration(
        serial_dual,
        serial_case["manifest"],
        references=serial_case["references"],
        confirmations=serial_case["confirmations"],
    )
    assert not serial_mismatch.ok
    assert "EVIDENCE_VALUE_MISMATCH" in _codes(serial_mismatch)

    missing_wg = validate_declaration(
        cases["missing_weight_group_mso"]["expected_declaration"],
        cases["missing_weight_group_mso"]["manifest"],
        references=cases["missing_weight_group_mso"]["references"],
        confirmations=cases["missing_weight_group_mso"]["confirmations"],
    )
    assert not missing_wg.ok
    assert "WEIGHT_GROUP_COVERAGE_MISMATCH" in _codes(missing_wg)

    ambiguous = validate_declaration(
        cases["wrong_destination_ambiguous"]["expected_declaration"],
        cases["wrong_destination_ambiguous"]["manifest"],
        references=cases["wrong_destination_ambiguous"]["references"],
        confirmations=cases["wrong_destination_ambiguous"]["confirmations"],
    )
    assert not ambiguous.ok
    assert "AMBIGUOUS_CONFIRMATION" in _codes(ambiguous)

    blind = cases["wrong_sheet_blind_audit"]
    assert validate_declaration(
        blind["expected_declaration"],
        blind["manifest"],
        references=blind["references"],
        confirmations=blind["confirmations"],
    ).ok
    hidden_claim = copy.deepcopy(blind["expected_declaration"])
    hidden_claim["invoice_no"] = {
        "value": "SYN-M-HIDDEN-50",
        "evidence": [{
            "kind": "workbook",
            "file_id": "f1",
            "sheet": "Old_Offer",
            "cell": "B1",
            "raw": "SYN-M-HIDDEN-50",
            "operation": "exact",
        }],
    }
    hidden_report = validate_declaration(
        hidden_claim,
        blind["manifest"],
        references=blind["references"],
        confirmations=blind["confirmations"],
    )
    assert not hidden_report.ok
    assert "HIDDEN_SHEET_EVIDENCE" in _codes(hidden_report)
