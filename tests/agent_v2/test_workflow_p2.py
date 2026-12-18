"""Synthetic P2 tests: declaration package validator, L1/L2/L3 policy, repair loop.

All fixtures are invented via ``synthetic_p2`` or built from scratch under
``tmp_path``. No real ``input/``, ``output/``, or ``database/`` paths are read,
and no Docker daemon is required: the P2 sandbox and SDK runner are faked while
the core template writers and ``template_readback`` checks run for real behind
a thin ``write_and_verify`` shim matching Grok's pinned adapter signature.
"""
from __future__ import annotations

import copy
import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from openpyxl import Workbook

from cater.agent_v2 import adapter, evidence, synthetic_p2, template_readback, workflow
from cater.agent_v2.validator import (
    DeclarationValidationError,
    compare_declaration_blind_review,
    manifest_digest,
    validate_declaration_package,
)
from cater.core.api import _template_dir, process_standard


# ---------------------------------------------------------------------------
# Test doubles: offline sandbox, scripted SDK runner, real-core writer shim
# ---------------------------------------------------------------------------


class FakeP2Sandbox:
    instances: list["FakeP2Sandbox"] = []

    def __init__(self, source, workspace, candidate=None, *, sources=None):
        self.source = source
        self.workspace = Path(workspace)
        self.candidate = Path(candidate) if candidate is not None else None
        self.sources = dict(sources or {})
        FakeP2Sandbox.instances.append(self)

    def run(self, code: str) -> dict[str, Any]:
        return {"ok": True, "output": "ok", "error": ""}


class P2Runner:
    """Scripted async SDK runner recording every call and session boundary."""

    def __init__(self, bundle: dict, *, verdicts=None, submissions=None, blinds=None,
                 session_prefix="s"):
        self.bundle = bundle
        self.verdicts = None if verdicts is None else list(verdicts)
        self.submissions = submissions  # list of dicts/callables or None
        self.blinds = blinds
        self.session_prefix = session_prefix
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, cwd, prompt, resume=None, run_python=None, api_key=None,
                       timeout_seconds=None):
        cwd = Path(cwd)
        outcome = run_python("print('ok')")
        assert outcome["ok"] is True
        candidate_mounted = self._mounted_candidate(cwd)
        if cwd.name == "generator":
            phase = "generate"
            round_no = sum(1 for c in self.calls if c["phase"] == "generate")
            expected_session = f"{self.session_prefix}-gen"
            if resume is not None:
                assert resume == expected_session
            assert not candidate_mounted
            payload = self._payload(self.submissions, round_no, self.bundle.get("expected_declaration"))
        elif cwd.name.startswith("reviewer_r"):
            round_no = int(cwd.name.rsplit("_r", 1)[1])
            if resume is None:
                phase = "blind"
                expected_session = f"{self.session_prefix}-rev-r{round_no}"
                assert not candidate_mounted
                payload = self._payload(self.blinds, round_no, self.bundle.get("expected_declaration"))
            else:
                phase = "compare"
                expected_session = f"{self.session_prefix}-rev-r{round_no}"
                assert resume == expected_session
                assert candidate_mounted
                default_verdict = {
                    "verdict": "pass",
                    "level": "L1",
                    "reason": "matched",
                    "differences": [],
                }
                payload = self._payload(self.verdicts, round_no, default_verdict)
        else:  # pragma: no cover - defensive
            raise AssertionError(f"unexpected cwd {cwd}")

        self.calls.append({
            "phase": phase,
            "round": round_no,
            "cwd": cwd,
            "resume": resume,
            "session_id": expected_session,
            "candidate_mounted": candidate_mounted,
            "prompt": prompt,
        })
        return {
            "session_id": expected_session,
            "text": json.dumps(payload, ensure_ascii=False),
            "observed_responses": 1,
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }

    @staticmethod
    def _payload(script, round_no: int, default: Any) -> Any:
        if script is None:
            return copy.deepcopy(default)
        item = script[min(round_no, len(script) - 1)]
        return copy.deepcopy(item() if callable(item) else item)

    @staticmethod
    def _mounted_candidate(cwd: Path) -> Path | None:
        assert FakeP2Sandbox.instances, "SDK call did not construct a Sandbox"
        sandbox = FakeP2Sandbox.instances[-1]
        assert sandbox.sources, "P2 sandbox must mount the manifest sources"
        if sandbox.candidate is not None:
            assert sandbox.candidate.is_file()
        return sandbox.candidate


@pytest.fixture
def p2_env(tmp_path, monkeypatch):
    """Patch Sandbox + adapter P2 hooks, keeping real core writing/readback."""
    FakeP2Sandbox.instances = []
    monkeypatch.setattr(workflow, "Sandbox", FakeP2Sandbox)

    def template_digests(business_type: str) -> dict[str, str]:
        if business_type == "parts":
            return {"parts_ledger": adapter.parts_template_sha256()}
        if business_type == "machine":
            digests = {}
            for key, spec in (("machine_materials", template_readback.MACHINE_MATERIALS_SPEC),
                              ("machine_comm", template_readback.MACHINE_COMM_SPEC)):
                digests[key] = hashlib.sha256(
                    (_template_dir() / spec.template_filename).read_bytes()
                ).hexdigest()
            return digests
        raise ValueError(business_type)

    bundles: dict[str, dict] = {}

    def write_and_verify(verified, destination_dir, *, review_digest, expected_rows=None,
                         expected_totals=None):
        from cater.agent_v2.sandbox import ensure_real_dir

        bundle = bundles[verified.ticket_id]
        destination = ensure_real_dir(Path(destination_dir))
        response = process_standard(
            verified.ticket_id, verified.business_type, verified.standard,
            verified.destination, destination, references=verified.references,
            mail_rows=verified.mail_rows,
        )
        if response["status"] != "ready":
            raise ValueError(f"writer failed: {response['issues']}")
        reports = []
        outputs = {}
        for artifact in response["artifacts"]:
            key = Path(artifact["template"]).stem
            spec_key = {
                "parts_ledger": "parts_ledger",
                "machine_materials": "machine_materials",
                "machine_comm": "machine_comm",
            }.get(key, key)
            spec = template_readback.PARTS_LEDGER_SPEC if spec_key == "parts_ledger" else (
                template_readback.MACHINE_MATERIALS_SPEC if spec_key == "machine_materials"
                else template_readback.MACHINE_COMM_SPEC
            )
            if verified.business_type == "parts":
                rows = expected_rows or bundle["expected_rows"]
                totals = expected_totals or bundle["expected_totals"]
            else:
                rows_key = "expected_material_rows" if spec_key == "machine_materials" else "expected_comm_rows"
                rows = expected_rows or bundle[rows_key]
                totals = expected_totals or bundle["expected_totals"][spec_key]
            report = template_readback.verify_template_readback(
                artifact["path"],
                _template_dir() / spec.template_filename,
                spec_key,
                rows,
                expected_totals=totals,
                declaration_digest=verified.declaration_digest,
                review_digest=review_digest,
                expected_template_sha256=artifact["template_sha256"],
                require_review_binding=True,
            )
            if not report.ok:
                raise ValueError(f"readback failed: {report.to_dict()}")
            reports.append(report)
            outputs[spec_key] = str(artifact["path"])

        if verified.business_type == "machine":
            pair = template_readback.verify_machine_pair_readback(
                reports[0], reports[1], reports[0].output_path, reports[1].output_path
            )
            if pair:
                raise ValueError(f"machine pair failed: {pair}")

        delivery = template_readback.build_delivery_manifest(
            verified.ticket_id, verified.input_revision,
            verified.declaration_digest, review_digest, reports,
        )
        return {
            "business_type": verified.business_type,
            "outputs": outputs,
            "primary_output": next(iter(outputs.values())),
            "template_digests": template_digests(verified.business_type),
            "readback_reports": {r.spec_key: r.to_dict() for r in reports},
            "delivery_manifest": delivery,
        }

    monkeypatch.setattr(adapter, "template_digests", template_digests, raising=False)
    monkeypatch.setattr(adapter, "write_and_verify", write_and_verify, raising=False)
    return bundles


def _register(p2_env, bundle):
    p2_env[bundle["ticket_id"]] = bundle
    return bundle


def _pass_verdict(level="L1", checks=None, *, business_type="parts", **overrides):
    if checks is None:
        checks = workflow.required_checks_for_level(business_type, level)
    verdict = {
        "verdict": "pass",
        "level": level,
        "reason": "Independent evidence and totals matched.",
        "differences": [],
        "checks_completed": list(checks),
        "independent_evidence_summary": {"invoice_no": "SYN-P-1001", "method": "openpyxl replay"},
        "coverage_scope": "All detail rows and summary cells on the active sheet.",
    }
    verdict.update(overrides)
    return verdict


def _repair_verdict(tag: str, level="L2"):
    return {
        "verdict": "repair",
        "level": level,
        "reason": f"Discrepancy {tag} requires regeneration.",
        "differences": [f"items[1].qty: candidate=99 vs source=4 ({tag})"],
        "checks_completed": workflow.required_checks_for_level("parts", level),
        "repair_instructions": f"Re-read row 6 qty and totals ({tag}).",
    }


def _run_p2(root: Path, bundle: dict, runner: P2Runner, **overrides):
    kwargs = {
        "manifest": bundle["manifest"],
        "business_type": bundle["business_type"],
        "references": bundle["references"],
        "confirmations": bundle["confirmations"],
        "runner": runner,
    }
    kwargs.update(overrides)
    return workflow.run_ticket(root, bundle["ticket_id"], **kwargs)


# ---------------------------------------------------------------------------
# Deliverable 1: validator.validate_declaration_package & blind comparison
# ---------------------------------------------------------------------------


def test_validate_declaration_package_parts_machine_and_order_independence(tmp_path):
    parts = synthetic_p2.build_parts_normal(tmp_path)
    verified = validate_declaration_package(
        parts["expected_declaration"], parts["manifest"],
        references=parts["references"], confirmations=parts["confirmations"],
    )
    assert verified.business_type == "parts"
    assert verified.destination == {"alpha3": "ARE", "name": "阿联酋"}
    assert verified.declaration_digest == verified.report.declaration_digest
    assert len(verified.manifest_digest) == 64

    shuffled = list(reversed(parts["manifest"]))
    assert manifest_digest(shuffled) == verified.manifest_digest
    changed = copy.deepcopy(parts["manifest"])
    changed[0]["sha256"] = "0" * 64
    assert manifest_digest(changed) != verified.manifest_digest

    reversed_items = copy.deepcopy(parts["expected_declaration"])
    reversed_items["items"] = list(reversed(reversed_items["items"]))
    matched = compare_declaration_blind_review(verified, reversed_items)
    assert matched["matched"] is True
    assert matched["blind_digest"] == evidence.canonical_declaration_digest(reversed_items)
    assert "items" in matched["checked_fields"]

    # Independent reviewers may use different descriptive names for the
    # same sum operands. The rule version and cited workbook cells still bind.
    renamed = copy.deepcopy(parts["expected_declaration"])
    atoms = renamed["summary"]["declared_total"]["evidence"]
    for index, operand in enumerate(atoms[0]["inputs"]):
        operand["name"] = f"review_line_{index}"
    assert compare_declaration_blind_review(verified, renamed)["matched"] is True
    atoms[0]["rule_version"] = "different-sum-rule-v1"
    with pytest.raises(ValueError, match="summary.declared_total"):
        compare_declaration_blind_review(verified, renamed)

    machine = synthetic_p2.build_machine_normal(tmp_path)
    mv = validate_declaration_package(
        machine["expected_declaration"], machine["manifest"],
        references=machine["references"], confirmations=machine["confirmations"],
    )
    assert mv.business_type == "machine"
    assert mv.destination["alpha3"] == "BRA"
    assert len(mv.mail_rows) == 3
    reordered = copy.deepcopy(machine["expected_declaration"])
    reordered["machines"] = list(reversed(reordered["machines"]))
    reordered["weight_groups"][0]["msos"] = list(reversed(reordered["weight_groups"][0]["msos"]))
    assert compare_declaration_blind_review(mv, reordered)["matched"] is True


def test_blind_comparison_allows_supplementary_corroborating_cells(tmp_path):
    bundle = synthetic_p2.build_parts_normal(tmp_path)
    wb_path = Path(bundle["files"]["workbook"])
    wb = openpyxl.load_workbook(wb_path)
    wb["Packing List"]["G10"] = "SYN-P-1001"
    wb.save(wb_path)
    wb.close()
    manifest = copy.deepcopy(bundle["manifest"])
    manifest[0]["sha256"] = workflow._sha256(wb_path)
    decl = bundle["expected_declaration"]
    verified = validate_declaration_package(
        decl, manifest, references=bundle["references"], confirmations=bundle["confirmations"])

    corroborated = copy.deepcopy(decl)
    corroborated["invoice_no"]["evidence"].append({
        "kind": "workbook", "file_id": "f1", "sheet": "Packing List",
        "cell": "G10", "raw": "SYN-P-1001", "operation": "exact",
    })
    assert compare_declaration_blind_review(verified, corroborated)["matched"] is True

    # Substituting an unrelated cell with no shared coordinate still blocks.
    substituted = copy.deepcopy(corroborated)
    substituted["invoice_no"]["evidence"] = [substituted["invoice_no"]["evidence"][-1]]
    with pytest.raises(ValueError, match="invoice_no"):
        compare_declaration_blind_review(verified, substituted)


def test_care_kit_boundaries_and_non_leak(tmp_path):
    five = synthetic_p2.build_parts_care_kit_boundary(tmp_path, residual_cents=5)
    ok = validate_declaration_package(
        five["expected_declaration"], five["manifest"],
        references=five["references"], confirmations=five["confirmations"],
        approved_rules={"care_kit_2dp_v1"},
    )
    assert ok.report.summary["care_kit_residual"] == "0.05"
    assert ok.approved_rules == frozenset({"care_kit_2dp_v1"})

    with pytest.raises(DeclarationValidationError) as unapproved:
        validate_declaration_package(
            five["expected_declaration"], five["manifest"],
            references=five["references"], confirmations=five["confirmations"],
        )
    assert "UNAPPROVED_RULE" in unapproved.value.codes
    assert unapproved.value.report.ok is False

    leaked = copy.deepcopy(five["expected_declaration"])
    leaked["summary"]["rule_id"] = "line_sum_v1"
    with pytest.raises(DeclarationValidationError) as leak:
        validate_declaration_package(
            leaked, five["manifest"], references=five["references"],
            confirmations=five["confirmations"], approved_rules={"care_kit_2dp_v1"},
        )
    assert "TOTAL_MISMATCH" in leak.value.codes

    six = synthetic_p2.build_parts_care_kit_boundary(tmp_path, residual_cents=6)
    with pytest.raises(DeclarationValidationError) as over:
        validate_declaration_package(
            six["expected_declaration"], six["manifest"],
            references=six["references"], confirmations=six["confirmations"],
            approved_rules={"care_kit_2dp_v1"},
        )
    assert "CARE_KIT_RESIDUAL_EXCEEDED" in over.value.codes


def test_tampered_manifest_hash_and_disk_change_rejected(tmp_path):
    bundle = synthetic_p2.build_parts_normal(tmp_path)
    bad_manifest = copy.deepcopy(bundle["manifest"])
    bad_manifest[0]["sha256"] = "f" * 64
    with pytest.raises(DeclarationValidationError) as exc:
        validate_declaration_package(
            bundle["expected_declaration"], bad_manifest,
            references=bundle["references"], confirmations=bundle["confirmations"],
        )
    assert "MANIFEST_HASH_MISMATCH" in exc.value.codes

    verified = validate_declaration_package(
        bundle["expected_declaration"], bundle["manifest"],
        references=bundle["references"], confirmations=bundle["confirmations"],
    )
    wb_path = Path(bundle["files"]["workbook"])
    wb_path.write_bytes(wb_path.read_bytes() + b"tampered")
    with pytest.raises(DeclarationValidationError) as exc2:
        compare_declaration_blind_review(verified, bundle["expected_declaration"])
    assert "MANIFEST_HASH_MISMATCH" in exc2.value.codes


def test_machine_weight_group_and_serial_errors(tmp_path):
    cases = synthetic_p2.build_machine_planted_errors(tmp_path)
    serial = cases["wrong_serial_number"]
    with pytest.raises(DeclarationValidationError) as exc:
        validate_declaration_package(
            serial["expected_declaration"], serial["manifest"],
            references=serial["references"], confirmations=serial["confirmations"],
        )
    assert "MISSING_CROSS_SOURCE_EVIDENCE" in exc.value.codes

    missing_wg = cases["missing_weight_group_mso"]
    with pytest.raises(DeclarationValidationError) as exc2:
        validate_declaration_package(
            missing_wg["expected_declaration"], missing_wg["manifest"],
            references=missing_wg["references"], confirmations=missing_wg["confirmations"],
        )
    assert "WEIGHT_GROUP_COVERAGE_MISMATCH" in exc2.value.codes

    normal = synthetic_p2.build_machine_normal(tmp_path)
    verified = validate_declaration_package(
        normal["expected_declaration"], normal["manifest"],
        references=normal["references"], confirmations=normal["confirmations"],
    )
    # Move a machine serial evidence to another cell -> coordinate mismatch.
    blind = copy.deepcopy(normal["expected_declaration"])
    blind["machines"][0]["serial_number"]["evidence"][0]["row"] = 3
    with pytest.raises(ValueError, match="serial_number"):
        compare_declaration_blind_review(verified, blind)

    bad_net = copy.deepcopy(normal["expected_declaration"])
    bad_net["weight_groups"][0]["net_weight"]["value"] = "99999"
    with pytest.raises(DeclarationValidationError) as exc3:
        validate_declaration_package(
            bad_net, normal["manifest"], references=normal["references"],
            confirmations=normal["confirmations"],
        )
    assert "WEIGHT_RECOMPUTE_MISMATCH" in exc3.value.codes


# ---------------------------------------------------------------------------
# Deliverable 2a: compute_review_policy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("signals", [None, {}, {"known_layout": True}, {"known_rules": True}])
def test_policy_unknown_maturity_defaults_to_l2(signals):
    policy = workflow.compute_review_policy("parts", signals)
    assert policy["min_level"] == "L2"
    assert policy["required_checks"] == workflow.required_checks_for_level("parts", "L2")


@pytest.mark.parametrize("business_type,extra", [
    ("parts", "coverage_and_spot_check"),
    ("machine", "serial_mapping_and_weight_groups"),
])
def test_policy_known_maturity_and_triggers(business_type, extra):
    base = ["invoice_no", "destination", "totals", "qty_weights_packages", extra]
    known = {"known_layout": True, "known_rules": True}
    l1 = workflow.compute_review_policy(business_type, known)
    assert l1["min_level"] == "L1"
    assert l1["required_checks"] == base

    for trigger in ("new_layout", "new_tool", "fee_allocation", "abnormal_conversion", "spot_check_anomaly"):
        policy = workflow.compute_review_policy(business_type, {**known, trigger: True})
        assert policy["min_level"] == "L2", trigger
        assert policy["required_checks"] == base + [
            "independent_recalculation", "cross_sheet_or_cross_source_check"
        ]

    for trigger in ("key_fact_conflict", "suspected_fabrication", "repeated_failure", "unknown_business_rule"):
        policy = workflow.compute_review_policy(business_type, {**known, trigger: True})
        assert policy["min_level"] == "L3", trigger
        assert policy["required_checks"] == base + [
            "independent_recalculation", "cross_sheet_or_cross_source_check",
            "independent_full_reextraction", "line_by_line_diff",
        ]


def test_policy_care_kit_declaration_forces_l2(tmp_path):
    bundle = synthetic_p2.build_parts_care_kit_boundary(tmp_path, residual_cents=5)
    policy = workflow.compute_review_policy(
        "parts", {"known_layout": True, "known_rules": True},
        declaration=bundle["expected_declaration"],
    )
    assert policy["min_level"] == "L2"
    assert "rule:care_kit_2dp_v1" in policy["triggers"]


# ---------------------------------------------------------------------------
# Deliverable 2b: run_ticket P2 dynamic levels, repair loop, budget & re-entry
# ---------------------------------------------------------------------------


def test_p2_l1_normal_parts_and_machine_complete(p2_env, tmp_path):
    for name, bundle in (("parts", synthetic_p2.build_parts_normal(tmp_path)),
                         ("machine", synthetic_p2.build_machine_normal(tmp_path))):
        _register(p2_env, bundle)
        runner = P2Runner(bundle, verdicts=[_pass_verdict("L1", business_type=bundle["business_type"])])
        result = _run_p2(
            tmp_path / "run", bundle, runner,
            risk_signals={"known_layout": True, "known_rules": True},
        )
        assert result["status"] == "complete", result
        assert result["stage"] == "complete"
        assert result["sdk_launches"] == 3
        assert result["repair_count"] == 0
        assert Path(result["output"]).is_file()
        assert result["delivery_manifest"]["declaration_digest"] == result["digests"]["declaration_digest"]
        assert result["digests"]["review_digest"]
        assert result["digests"]["artifact_digests"]
        assert result["template_digests"]

        gen, blind, compare = runner.calls
        assert gen["resume"] is None and not gen["candidate_mounted"]
        assert blind["resume"] is None and blind["cwd"].name == "reviewer_r0"
        assert blind["cwd"] != gen["cwd"] and not blind["candidate_mounted"]
        assert compare["resume"] == blind["session_id"] and compare["candidate_mounted"]
        assert "Minimum independent review level: L1" in gen["prompt"]
        assert "/input/f1_" in blind["prompt"]
        assert "Minimum review level: L1" in compare["prompt"]

        again = _run_p2(
            tmp_path / "run", bundle, runner,
            risk_signals={"known_layout": True, "known_rules": True},
        )
        assert again == result
        assert len(runner.calls) == 3


def test_p2_l2_enforces_minimum_and_rejects_l1_downgrade(p2_env, tmp_path):
    bundle = _register(p2_env, synthetic_p2.build_parts_normal(tmp_path))
    runner = P2Runner(bundle, verdicts=[_pass_verdict("L1")])
    result = _run_p2(
        tmp_path / "run", bundle, runner,
        risk_signals={"known_layout": True, "known_rules": True, "fee_allocation": True},
    )
    assert result["status"] == "blocked"
    assert result["reason"] == "review_level_too_low"
    assert "L1" in result["detail"] and "L2" in result["detail"]
    assert not (tmp_path / "run" / bundle["ticket_id"] / "output").exists()

    bundle2 = _register(p2_env, synthetic_p2.build_machine_normal(tmp_path))
    runner2 = P2Runner(bundle2, verdicts=[_pass_verdict("L2", business_type="machine")])
    ok = _run_p2(
        tmp_path / "run2", bundle2, runner2,
        risk_signals={"known_layout": True, "known_rules": True, "new_tool": True},
    )
    assert ok["status"] == "complete"
    assert ok["review"]["level"] == "L2"


def test_p2_l3_enforced_and_reviewer_self_upgrade(p2_env, tmp_path):
    l3_bundle = _register(p2_env, synthetic_p2.build_parts_normal(tmp_path))
    low = P2Runner(l3_bundle, verdicts=[_pass_verdict("L2")])
    blocked = _run_p2(
        tmp_path / "r1", l3_bundle, low,
        risk_signals={"known_layout": True, "known_rules": True, "key_fact_conflict": True},
    )
    assert blocked["status"] == "blocked"
    assert blocked["reason"] == "review_level_too_low"

    l3_ok = P2Runner(l3_bundle, verdicts=[_pass_verdict("L3")])
    passed = _run_p2(
        tmp_path / "r2", l3_bundle, l3_ok,
        risk_signals={"known_layout": True, "known_rules": True, "key_fact_conflict": True},
    )
    assert passed["status"] == "complete"
    assert passed["review"]["level"] == "L3"
    assert passed["review"]["upgraded"] is False

    # Self-upgrade L2 -> L3 with full L3 checks.
    m_bundle = _register(p2_env, synthetic_p2.build_machine_normal(tmp_path))
    upgraded = P2Runner(m_bundle, verdicts=[_pass_verdict("L3", business_type="machine", upgrade_reason="Serial conflict")])
    ok = _run_p2(tmp_path / "r3", m_bundle, upgraded)
    assert ok["status"] == "complete"
    assert ok["review"]["upgraded"] is True
    assert ok["review"]["upgraded_from"] == "L2"
    assert ok["review"]["upgrade_reason"] == "Serial conflict"

    # Self-upgrade L1 -> L2 without the upgraded checks must fail.
    p_bundle = _register(p2_env, synthetic_p2.build_parts_normal(tmp_path))
    missing = P2Runner(p_bundle, verdicts=[_pass_verdict("L2", checks=_pass_verdict("L1")["checks_completed"])])
    bad = _run_p2(
        tmp_path / "r4", p_bundle, missing,
        risk_signals={"known_layout": True, "known_rules": True},
    )
    assert bad["status"] == "blocked"
    assert bad["reason"] == "incomplete_review_checks"
    assert "independent_recalculation" in bad["detail"]


@pytest.mark.parametrize("mutation,expected_reason", [
    ("missing_check", "incomplete_review_checks"),
    ("empty_summary", "invalid_review"),
    ("empty_scope", "invalid_review"),
    ("nonempty_differences", "invalid_review"),
])
def test_p2_pass_requires_complete_checks_evidence_and_scope(p2_env, tmp_path, mutation, expected_reason):
    bundle = _register(p2_env, synthetic_p2.build_parts_normal(tmp_path))
    verdict = _pass_verdict("L2")
    if mutation == "missing_check":
        verdict["checks_completed"].remove("cross_sheet_or_cross_source_check")
    elif mutation == "empty_summary":
        verdict["independent_evidence_summary"] = {}
    elif mutation == "empty_scope":
        verdict["coverage_scope"] = "  "
    elif mutation == "nonempty_differences":
        verdict["differences"] = ["row 6 differs"]
    runner = P2Runner(bundle, verdicts=[verdict])
    result = _run_p2(
        tmp_path / "run", bundle, runner,
        risk_signals={"known_layout": True, "known_rules": True, "new_layout": True},
    )
    assert result["status"] == "blocked"
    assert result["reason"] == expected_reason
    assert not (tmp_path / "run" / bundle["ticket_id"] / "output").exists()


def test_p2_first_repair_uses_fresh_blank_reviewer_session(p2_env, tmp_path):
    bundle = _register(p2_env, synthetic_p2.build_parts_normal(tmp_path))
    runner = P2Runner(bundle, verdicts=[_repair_verdict("r0"), _pass_verdict("L2")])
    result = _run_p2(
        tmp_path / "run", bundle, runner,
        risk_signals={"known_layout": True, "known_rules": True, "new_layout": True},
    )
    assert result["status"] == "complete"
    assert result["repair_count"] == 1
    assert result["sdk_launches"] == 6
    assert len(result["review_history"]) == 2

    phases = [c["phase"] for c in runner.calls]
    assert phases == ["generate", "blind", "compare", "generate", "blind", "compare"]
    gen0, _, cmp0, gen1, blind1, cmp1 = runner.calls
    assert gen1["resume"] == gen0["session_id"]
    assert "Repair round 1" in gen1["prompt"]
    assert blind1["resume"] is None
    assert blind1["session_id"] != cmp0["session_id"]
    assert blind1["session_id"] != gen1["session_id"]
    assert blind1["cwd"].name == "reviewer_r1"
    assert blind1["cwd"] != cmp0["cwd"]
    assert blind1["cwd"].parent.name == "sdk"
    assert blind1["cwd"].name != (tmp_path / "run" / bundle["ticket_id"] / "workspace" / "reviewer_r0").name
    assert (tmp_path / "run" / bundle["ticket_id"] / "workspace" / "reviewer_r0").is_dir()
    assert (tmp_path / "run" / bundle["ticket_id"] / "workspace" / "reviewer_r1").is_dir()
    assert cmp1["resume"] == blind1["session_id"]


def test_p2_two_repairs_exhausted_never_starts_third(p2_env, tmp_path):
    bundle = _register(p2_env, synthetic_p2.build_parts_normal(tmp_path))
    runner = P2Runner(bundle, verdicts=[
        _repair_verdict("r0"), _repair_verdict("r1"), _repair_verdict("r2"),
    ])
    result = _run_p2(
        tmp_path / "run", bundle, runner,
        risk_signals={"known_layout": True, "known_rules": True, "new_layout": True},
    )
    assert result["status"] == "blocked"
    assert result["reason"] == "max_repairs_exceeded"
    assert result["repair_count"] == 2
    assert result["sdk_launches"] == 9
    assert [c["round"] for c in runner.calls if c["phase"] == "blind"] == [0, 1, 2]
    assert not (tmp_path / "run" / bundle["ticket_id"] / "sdk" / "reviewer_r3").exists()
    assert not (tmp_path / "run" / bundle["ticket_id"] / "output").exists()

    again = _run_p2(
        tmp_path / "run", bundle, runner,
        risk_signals={"known_layout": True, "known_rules": True, "new_layout": True},
    )
    assert again["reason"] == "max_repairs_exceeded"
    assert len(runner.calls) == 9


def test_p2_repeated_identical_failure_stops_early(p2_env, tmp_path):
    bundle = _register(p2_env, synthetic_p2.build_parts_normal(tmp_path))
    runner = P2Runner(bundle, verdicts=[_repair_verdict("same"), _repair_verdict("same")])
    result = _run_p2(
        tmp_path / "run", bundle, runner,
        risk_signals={"known_layout": True, "known_rules": True, "new_layout": True},
    )
    assert result["status"] == "blocked"
    assert result["reason"] == "repeated_failure"
    assert result["repair_count"] == 1
    assert result["sdk_launches"] == 6
    assert not (tmp_path / "run" / bundle["ticket_id"] / "output").exists()


def test_p2_waiting_business_and_tech_blocked_stop_cleanly(p2_env, tmp_path):
    for verdict, expected_status, expected_reason in (
        ({"verdict": "waiting_business", "level": "L2", "reason": "Confirm destination Congo",
          "differences": ["destination ambiguous"], "checks_completed": []},
         "waiting_business", "waiting_business"),
        ({"verdict": "tech_blocked", "level": "L2", "reason": "Unsupported formula cache",
          "differences": [], "checks_completed": []},
         "blocked", "tech_blocked"),
        ({"verdict": "reject", "level": "L2", "reason": "Fabricated part code",
          "differences": ["part_code"], "checks_completed": []},
         "blocked", "review_rejected"),
    ):
        bundle = _register(p2_env, synthetic_p2.build_parts_normal(tmp_path))
        runner = P2Runner(bundle, verdicts=[verdict])
        root = tmp_path / f"run-{expected_reason}"
        result = _run_p2(root, bundle, runner)
        assert result["status"] == expected_status
        assert result["stage"] == expected_status
        assert result["reason"] == expected_reason
        assert result["detail"]
        assert not (root / bundle["ticket_id"] / "output").exists()
        assert len(runner.calls) == 3

        again = _run_p2(root, bundle, runner)
        assert again["status"] == expected_status
        assert again["reason"] == expected_reason
        assert len(runner.calls) == 3


@pytest.mark.parametrize(("limits", "launch_limit", "expected_calls", "reason"), [
    ((40, 5_000_000), 2, 2, "launch_cap"),
    ((3, 5_000_000), 12, 3, "response_budget"),
    ((40, 1), 12, 1, "cost_budget"),
])
def test_p2_budget_shared_across_repairs(p2_env, tmp_path, limits, launch_limit, expected_calls, reason):
    bundle = _register(p2_env, synthetic_p2.build_parts_normal(tmp_path))
    runner = P2Runner(bundle, verdicts=[_repair_verdict("r0"), _pass_verdict("L2")])
    result = _run_p2(
        tmp_path / "run", bundle, runner, limits=limits, launch_limit=launch_limit,
    )
    assert result["status"] == "blocked"
    assert result["reason"] == reason
    assert len(runner.calls) == expected_calls
    assert result["sdk_launches"] == expected_calls
    assert not (tmp_path / "run" / bundle["ticket_id"] / "output").exists()


def test_p2_generator_repairs_invalid_envelope_before_blind_review(p2_env, tmp_path):
    bundle = _register(p2_env, synthetic_p2.build_parts_normal(tmp_path))
    valid = bundle["expected_declaration"]
    invalid = copy.deepcopy(valid)
    invalid["items"][0]["part_code"] = "000123"
    runner = P2Runner(bundle, submissions=[invalid, valid], verdicts=[_pass_verdict("L2")])
    result = _run_p2(tmp_path / "run", bundle, runner)
    assert result["status"] == "complete"
    assert [call["phase"] for call in runner.calls] == ["generate", "generate", "blind", "compare"]
    assert "INVALID_FIELD_ENVELOPE" in runner.calls[1]["prompt"]
    assert runner.calls[1]["resume"] == "s-gen"


def test_validator_rejects_missing_summary_fields_and_matches_alpha3(tmp_path):
    bundle = synthetic_p2.build_parts_normal(tmp_path)
    incomplete = copy.deepcopy(bundle["expected_declaration"])
    del incomplete["summary"]["total_qty"]
    del incomplete["summary"]["total_net_weight"]
    with pytest.raises(DeclarationValidationError) as exc:
        validate_declaration_package(
            incomplete, bundle["manifest"],
            references=bundle["references"], confirmations=bundle["confirmations"],
        )
    assert "MISSING_SUMMARY" in exc.value.codes
    paths = {i.field_path for i in exc.value.report.blocking_issues if i.code == "MISSING_SUMMARY"}
    assert paths == {"summary.total_qty", "summary.total_net_weight"}

    verified = validate_declaration_package(
        bundle["expected_declaration"], bundle["manifest"],
        references=bundle["references"], confirmations=bundle["confirmations"],
    )
    english_name = copy.deepcopy(bundle["expected_declaration"])
    english_name["destination"]["name"] = "United Arab Emirates"
    assert compare_declaration_blind_review(verified, english_name)["matched"] is True

    wrong_alpha3 = copy.deepcopy(bundle["expected_declaration"])
    wrong_alpha3["destination"]["value"] = "SAU"
    with pytest.raises(ValueError, match="destination"):
        compare_declaration_blind_review(verified, wrong_alpha3)


def test_p2_malformed_json_repairs_and_repeated_failure_stops_early(p2_env, tmp_path):
    # 1. Malformed JSON on first attempt -> validator feedback -> valid JSON completes.
    bundle = _register(p2_env, synthetic_p2.build_parts_normal(tmp_path))
    valid = bundle["expected_declaration"]

    class RawTextRunner(P2Runner):
        async def __call__(self, cwd, prompt, resume=None, **kwargs):
            result = await super().__call__(cwd, prompt, resume=resume, **kwargs)
            if len(self.calls) == 1:
                result["text"] = "Here is the declaration: {not valid json"
            return result

    runner = RawTextRunner(bundle, verdicts=[_pass_verdict("L2")])
    ok = _run_p2(tmp_path / "run_ok", bundle, runner)
    assert ok["status"] == "complete"
    assert [c["phase"] for c in runner.calls] == ["generate", "generate", "blind", "compare"]
    assert "GENERATION_JSON_INVALID" in runner.calls[1]["prompt"]

    # 2. Identical validation failure twice -> repeated_failure on 2nd launch (saves 3rd).
    bad = copy.deepcopy(valid)
    bad["items"][0]["part_code"] = "bare-scalar"
    rep_runner = P2Runner(bundle, submissions=[bad, bad, valid], verdicts=[_pass_verdict("L2")])
    stopped = _run_p2(tmp_path / "run_repeat", bundle, rep_runner)
    assert stopped["status"] == "blocked"
    assert stopped["reason"] == "repeated_failure"
    assert stopped["repair_count"] == 1
    assert len(rep_runner.calls) == 2
    assert not (tmp_path / "run_repeat" / bundle["ticket_id"] / "output").exists()

    # 3. Distinct validation failures on every attempt -> bounded at 3 generate calls.
    bad2 = copy.deepcopy(valid)
    bad2["items"][1]["hs_code"]["value"] = "abc"  # different field -> different signature
    bad3 = copy.deepcopy(valid)
    bad3["packages"] = "2"  # third distinct failure -> hits MAX_REVIEW_REPAIRS
    cap_runner = P2Runner(bundle, submissions=[bad, bad2, bad3], verdicts=[_pass_verdict("L2")])
    capped = _run_p2(tmp_path / "run_cap", bundle, cap_runner)
    assert capped["status"] == "blocked"
    assert capped["reason"] == "validation_failed"
    assert capped["repair_count"] == 2
    assert len(cap_runner.calls) == 3
    assert not (tmp_path / "run_cap" / bundle["ticket_id"] / "output").exists()


def test_p2_prescan_full_declaration_repair_yields_then_completes(p2_env, tmp_path):
    bundle = _register(p2_env, synthetic_p2.build_parts_normal(tmp_path))
    valid = bundle["expected_declaration"]
    flawed = copy.deepcopy(valid)
    flawed["gross_weight"] = "8.5"  # bare scalar -> INVALID_FIELD_ENVELOPE

    # Prescan shortcut with a correctable error yields the slot without blocking or blind.
    runner = P2Runner(bundle, submissions=[flawed, valid], verdicts=[_pass_verdict("L2")])
    first = _run_p2(tmp_path / "run", bundle, runner, stop_after_prescan=True)
    assert first["status"] == "prescanned"
    assert first["stage"] == "prescanned"
    assert first["repair_count"] == 1
    assert len(runner.calls) == 1
    assert runner.calls[0]["phase"] == "generate"
    assert "Prescan protocol" in runner.calls[0]["prompt"]

    # Next scheduler tick runs full generation with validator feedback and completes.
    second = _run_p2(tmp_path / "run", bundle, runner, stop_after_prescan=True)
    assert second["status"] == "complete"
    assert second["repair_count"] == 1
    assert [c["phase"] for c in runner.calls] == ["generate", "generate", "blind", "compare"]
    assert "INVALID_FIELD_ENVELOPE" in runner.calls[1]["prompt"]
    assert "Prescan protocol" not in runner.calls[1]["prompt"]

    # Non-repairable policy defect during prescan blocks immediately with zero output.
    six = _register(p2_env, synthetic_p2.build_parts_care_kit_boundary(tmp_path, residual_cents=6))
    ck_runner = P2Runner(six)
    blocked = _run_p2(
        tmp_path / "run_ck", six, ck_runner,
        approved_rules={"care_kit_2dp_v1"}, stop_after_prescan=True,
    )
    assert blocked["status"] == "blocked"
    assert blocked["reason"] == "validation_failed"
    assert len(ck_runner.calls) == 1
    assert not (tmp_path / "run_ck" / six["ticket_id"] / "output").exists()


def test_p2_blind_extraction_slip_uses_bounded_repair_round(p2_env, tmp_path):
    bundle = _register(p2_env, synthetic_p2.build_machine_normal(tmp_path))
    valid = bundle["expected_declaration"]
    flawed_blind = copy.deepcopy(valid)
    flawed_blind["machines"][0]["serial_number"] = "SYN-SN-915A"
    runner = P2Runner(
        bundle,
        submissions=[valid],
        blinds=[flawed_blind, valid],
        verdicts=[_pass_verdict("L2", business_type="machine")],
    )
    result = _run_p2(tmp_path / "run", bundle, runner)
    assert result["status"] == "complete"
    assert result["repair_count"] == 1
    assert [c["phase"] for c in runner.calls] == [
        "generate", "blind", "blind", "compare",
    ]
    assert "INVALID_FIELD_ENVELOPE" in runner.calls[2]["prompt"]
    assert runner.calls[2]["resume"] is None
    assert not runner.calls[2]["candidate_mounted"]


def test_p2_generation_validation_failure_blocks_without_output(p2_env, tmp_path):
    six = _register(p2_env, synthetic_p2.build_parts_care_kit_boundary(tmp_path, residual_cents=6))
    runner = P2Runner(six)
    result = _run_p2(tmp_path / "run", six, runner, approved_rules={"care_kit_2dp_v1"})
    assert result["status"] == "blocked"
    assert result["reason"] == "validation_failed"
    assert "CARE_KIT_RESIDUAL_EXCEEDED" in result["detail"]
    assert result["validation_issues"][0]["code"] == "CARE_KIT_RESIDUAL_EXCEEDED"
    assert len(runner.calls) == 1
    assert not (tmp_path / "run" / six["ticket_id"] / "output").exists()


def test_p2_reviewer_session_collision_across_rounds_blocked(p2_env, tmp_path):
    bundle = _register(p2_env, synthetic_p2.build_parts_normal(tmp_path))

    class CollidingRunner(P2Runner):
        async def __call__(self, cwd, prompt, resume=None, **kwargs):
            result = await super().__call__(cwd, prompt, resume=resume, **kwargs)
            if resume is None:
                result["session_id"] = "shared-reviewer-session"
            return result

    runner = CollidingRunner(bundle, verdicts=[_repair_verdict("r0"), _pass_verdict("L2")])
    result = _run_p2(tmp_path / "run", bundle, runner)
    assert result["status"] == "blocked"
    assert result["reason"] == "session_collision"
    assert not (tmp_path / "run" / bundle["ticket_id"] / "output").exists()


def _build_parts_with_visible_decoy(root: Path) -> dict:
    """Two visible parts sheets with internally consistent but distinct layouts."""
    directory = root / "parts-visible-decoy"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "parts.xlsx"
    wb = Workbook()
    true = wb.active
    true.title = "Invoice"
    true["B1"] = "SYN-P-VIS-36"
    headers = ["Part Code", "Name", "Qty", "Unit Price", "Amount", "Net Weight", "COO", "HS", "Spec"]
    for col, label in zip("ABCDEFGHI", headers):
        true[f"{col}4"] = label
    for col, val in zip("ABCDEFGHI", ["SYN-VIS-1", "合成可见件", 2, 18.2, 36.4, 1.1, "CHN", "0843149990", "1|SYN|VIS"]):
        true[f"{col}5"] = val
    true["A8"] = "TOTAL"
    true["E8"] = 36.4
    pack = wb.create_sheet("Packing List")
    pack["B1"] = 2.2
    pack["B2"] = 1

    decoy = wb.create_sheet("Summary_Visible")
    decoy["B1"] = "SYN-P-OLD-99"
    decoy_headers = ["Code", "Qty", "Price", "Amount", "Weight", "COO", "HS", "Name", "Spec"]
    for col, label in zip("ABCDEFGHI", decoy_headers):
        decoy[f"{col}2"] = label
    for col, val in zip("ABCDEFGHI", ["SYN-VIS-1", 2, 18.2, 36.4, 1.1, "CHN", "0843149990", "合成可见件", "1|SYN|VIS"]):
        decoy[f"{col}3"] = val
    decoy["A6"] = "TOTAL"
    decoy["D6"] = 36.4
    wb.active = true
    wb.save(path)
    wb.close()

    def build_decl(sheet: str) -> dict:
        inv_cell, hdr, row, tot_cell, cols = (
            ("B1", 4, 5, "E8", {"part_code": "A", "product_name": "B", "qty": "C",
                                "unit_price": "D", "line_amount": "E", "net_weight": "F",
                                "coo": "G", "hs_code": "H", "spec": "I"})
            if sheet == "Invoice" else
            ("B1", 2, 3, "D6", {"part_code": "A", "qty": "B", "unit_price": "C",
                                "line_amount": "D", "net_weight": "E", "coo": "F",
                                "hs_code": "G", "product_name": "H", "spec": "I"})
        )
        inv_val = "SYN-P-VIS-36" if sheet == "Invoice" else "SYN-P-OLD-99"
        dest_q = "q-visible-dest"
        conf = {
            "question_id": dest_q, "ticket_id": "syn-parts-visible", "input_revision": "rev-1",
            "message_id": "msg-visible-dest", "field": "destination", "raw": "阿联酋",
            "resolved_value": "ARE", "resolved_name": "阿联酋", "status": "valid", "evidence_digest": None,
        }
        wb_atom = lambda cell, raw: [{"kind": "workbook", "file_id": "f1", "sheet": sheet, "cell": cell, "raw": raw, "operation": "exact"}]
        pack_atom = lambda cell, raw: [{"kind": "workbook", "file_id": "f1", "sheet": "Packing List", "cell": cell, "raw": raw, "operation": "exact"}]
        items = [{
            "source_row": row,
            **{k: {"value": v, "evidence": wb_atom(f"{col}{row}", v)} for k, (v, col) in (
                ("part_code", ("SYN-VIS-1", cols["part_code"])),
                ("product_name", ("合成可见件", cols["product_name"])),
                ("qty", (2, cols["qty"])),
                ("unit_price", (18.2, cols["unit_price"])),
                ("line_amount", (36.4, cols["line_amount"])),
                ("net_weight", (1.1, cols["net_weight"])),
                ("coo", ("CHN", cols["coo"])),
                ("hs_code", ("0843149990", cols["hs_code"])),
                ("spec", ("1|SYN|VIS", cols["spec"])),
            )},
        }]
        return {
            "schema_version": 1, "ticket_id": "syn-parts-visible", "input_revision": "rev-1",
            "business_type": "parts",
            "invoice_no": {"value": inv_val, "evidence": wb_atom(inv_cell, inv_val)},
            "destination": {"value": "ARE", "name": "阿联酋", "evidence": [{
                "kind": "confirmation", "question_id": dest_q, "message_id": "msg-visible-dest",
                "field": "destination", "input_revision": "rev-1",
            }]},
            "gross_weight": {"value": "2.2", "evidence": pack_atom("B1", 2.2)},
            "packages": {"value": "1", "evidence": pack_atom("B2", 1)},
            "coverage": {"file_id": "f1", "sheet": sheet, "first_row": row, "last_row": row, "key_column": cols["part_code"]},
            "items": items,
            "summary": {
                "source_invoice_total": {"value": "36.4", "evidence": wb_atom(tot_cell, 36.4)},
                "declared_total": {"value": "36.4", "evidence": wb_atom(tot_cell, 36.4)},
                "total_qty": {"value": "2", "evidence": wb_atom(f"{cols['qty']}{row}", 2)},
                "total_net_weight": {"value": "1.1", "evidence": wb_atom(f"{cols['net_weight']}{row}", 1.1)},
                "rule_id": "line_sum_v1",
            },
        }

    manifest = [{
        "file_id": "f1", "path": str(path), "filename": path.name, "kind": "workbook",
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "ticket_id": "syn-parts-visible", "input_revision": "rev-1",
    }]
    return {
        "ticket_id": "syn-parts-visible", "business_type": "parts", "manifest": manifest,
        "references": {"db_version": "syn-ref-v1", "countries": [], "machines": [], "machine_aliases": {}},
        "confirmations": {"q-visible-dest": {
            "question_id": "q-visible-dest", "ticket_id": "syn-parts-visible", "input_revision": "rev-1",
            "message_id": "msg-visible-dest", "field": "destination", "raw": "阿联酋",
            "resolved_value": "ARE", "resolved_name": "阿联酋", "status": "valid", "evidence_digest": None,
        }},
        "true_decl": build_decl("Invoice"),
        "decoy_decl": build_decl("Summary_Visible"),
    }


def test_p2_wrong_visible_sheet_blind_audit_blocks_comparison_mismatch(p2_env, tmp_path):
    bundle = _build_parts_with_visible_decoy(tmp_path)
    verified_true = validate_declaration_package(
        bundle["true_decl"], bundle["manifest"],
        references=bundle["references"], confirmations=bundle["confirmations"],
    )
    # The wrong visible sheet is arithmetically valid, yet coordinates differ.
    validate_declaration_package(
        bundle["decoy_decl"], bundle["manifest"],
        references=bundle["references"], confirmations=bundle["confirmations"],
    )
    with pytest.raises(ValueError) as mismatch:
        compare_declaration_blind_review(verified_true, bundle["decoy_decl"])
    message = str(mismatch.value)
    assert "coverage.sheet" in message
    assert "Invoice" in message and "Summary_Visible" in message

    runner = P2Runner(bundle, verdicts=[_pass_verdict("L1")],
                      submissions=[bundle["decoy_decl"]], blinds=[bundle["true_decl"]])
    result = _run_p2(
        tmp_path / "run", bundle, runner,
        risk_signals={"known_layout": True, "known_rules": True},
    )
    assert result["status"] == "blocked"
    assert result["reason"] == "comparison_mismatch"
    assert "Summary_Visible" in result["detail"]
    assert not (tmp_path / "run" / bundle["ticket_id"] / "output").exists()
    assert len(runner.calls) == 3


def test_p2_complete_reentry_detects_artifact_and_template_tampering(p2_env, tmp_path, monkeypatch):
    bundle = _register(p2_env, synthetic_p2.build_parts_normal(tmp_path))
    runner = P2Runner(bundle, verdicts=[_pass_verdict("L2")])
    result = _run_p2(tmp_path / "run", bundle, runner)
    assert result["status"] == "complete"

    output = Path(result["output"])
    output.write_bytes(output.read_bytes() + b"\x00")
    tampered = _run_p2(tmp_path / "run", bundle, runner)
    assert tampered["status"] == "blocked"
    assert tampered["reason"] == "artifact_changed"
    assert len(runner.calls) == 3

    root2 = tmp_path / "run2"
    bundle2 = _register(p2_env, synthetic_p2.build_parts_normal(tmp_path))
    runner2 = P2Runner(bundle2, verdicts=[_pass_verdict("L2")])
    assert _run_p2(root2, bundle2, runner2)["status"] == "complete"
    monkeypatch.setattr(adapter, "template_digests", lambda btype: {"parts_ledger": "e" * 64})
    drift = _run_p2(root2, bundle2, runner2)
    assert drift["status"] == "blocked"
    assert drift["reason"] == "template_changed"
    assert len(runner2.calls) == 3


def test_p2_complete_reentry_without_p2_kwargs_uses_zero_sdk_calls(p2_env, tmp_path):
    bundle = _register(p2_env, synthetic_p2.build_machine_normal(tmp_path))
    runner = P2Runner(bundle, verdicts=[_pass_verdict("L2", business_type="machine")])
    result = _run_p2(tmp_path, bundle, runner)
    assert result["status"] == "complete"
    assert set(result["outputs"]) == {"machine_materials", "machine_comm"}
    assert len(runner.calls) == 3

    again = workflow.run_ticket(tmp_path, bundle["ticket_id"], runner=runner)
    assert again["status"] == "complete"
    assert again == result
    assert len(runner.calls) == 3

    fresh_runner = P2Runner(bundle, verdicts=[_pass_verdict("L2", business_type="machine")])
    fresh = workflow.run_ticket(tmp_path, bundle["ticket_id"], runner=fresh_runner)
    assert fresh["status"] == "complete"
    assert fresh_runner.calls == []
