"""End-to-end P2 acceptance tests covering exit criteria A1, A2, A3, and A9.

Runs the real integrated stack without mocks on sandbox, validator, workflow,
adapter, template_readback, knowledge, or cater.core.api.process_standard.
Only the SDK runner callable is synthetic; all files are 100% synthetic under
pytest's ``tmp_path``.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
from pathlib import Path

import openpyxl
import pytest

from cater.agent_v2 import knowledge, template_readback, workflow
from cater.agent_v2.evidence import CARE_KIT_RULE_ID
from cater.agent_v2.synthetic_p2 import (
    build_machine_normal,
    build_machine_planted_errors,
    build_machine_unfamiliar_layout,
    build_parts_care_kit_boundary,
    build_parts_normal,
    build_parts_planted_errors,
    build_parts_unfamiliar_layout,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _pass_verdict(business_type: str, level: str, *, upgrade_reason: str | None = None) -> dict:
    payload = {
        "verdict": "pass",
        "level": level,
        "reason": f"independent {level} review verified all facts and coordinates",
        "differences": [],
        "checks_completed": workflow.required_checks_for_level(business_type, level),
        "independent_evidence_summary": {"verified": True, "level": level},
        "coverage_scope": f"full {business_type} declaration and source coordinates",
    }
    if upgrade_reason is not None:
        payload["upgrade_reason"] = upgrade_reason
    return payload


class _ScriptedRunner:
    """Deterministic async runner matching ``agent.run`` for P2 acceptance."""

    def __init__(self, *, generates, blinds, compares):
        self._generates = list(generates)
        self._blinds = list(blinds)
        self._compares = list(compares)
        self.calls: list[dict] = []
        self._gen_session = "sess-gen-1"
        self._rev_counter = 0
        self._rev_sessions: dict[str, str] = {}

    async def __call__(self, cwd, prompt, resume=None, run_python=None,
                       api_key=None, timeout_seconds=None):
        cwd_path = Path(cwd)
        role_dir = cwd_path.name
        self.calls.append({
            "role_dir": role_dir,
            "cwd": str(cwd_path),
            "resume": resume,
            "prompt": prompt,
        })
        if role_dir == "generator":
            payload = self._generates.pop(0)
            session_id = resume or self._gen_session
        elif resume is None:
            payload = self._blinds.pop(0)
            self._rev_counter += 1
            session_id = f"sess-rev-{self._rev_counter}"
            self._rev_sessions[role_dir] = session_id
        else:
            payload = self._compares.pop(0)
            session_id = resume
        return {
            "session_id": session_id,
            "text": json.dumps(payload, ensure_ascii=False),
            "observed_responses": 1,
            "usage": {
                "input_tokens": 200,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 50,
                "output_tokens": 120,
            },
        }


def _output_files(root: Path, ticket_id: str) -> list[Path]:
    out_dir = root / ticket_id / "output"
    if not out_dir.exists():
        return []
    return [p for p in out_dir.iterdir() if p.is_file()]


# ---------------------------------------------------------------------------
# A1: Unfamiliar layouts (parts & machine) through the same generic kernel
# ---------------------------------------------------------------------------

def test_a1_parts_unfamiliar_layout_end_to_end(tmp_path: Path) -> None:
    fixtures_root = tmp_path / "fx"
    fixtures_root.mkdir()
    run_root = tmp_path / "run"
    run_root.mkdir()
    bundle = build_parts_unfamiliar_layout(fixtures_root)
    decl = bundle["expected_declaration"]
    runner = _ScriptedRunner(
        generates=[decl],
        blinds=[decl],
        compares=[_pass_verdict("parts", "L2")],
    )

    result = workflow.run_ticket(
        run_root,
        bundle["ticket_id"],
        runner=runner,
        manifest=bundle["manifest"],
        business_type="parts",
        references=bundle["references"],
        confirmations=bundle["confirmations"],
        risk_signals={"new_layout": True},
    )
    assert result["status"] == "complete", result
    assert result["review"]["min_level"] == "L2"
    assert result["review"]["level"] == "L2"
    assert Path(result["outputs"]["parts_ledger"]).is_file()
    assert template_readback.verify_delivery_manifest(
        result["delivery_manifest"],
        expected_declaration_digest=result["digests"]["declaration_digest"],
        expected_review_digest=result["digests"]["review_digest"],
    ) == []

    # Re-entry starts zero SDK runs.
    calls_before = len(runner.calls)
    again = workflow.run_ticket(
        run_root,
        bundle["ticket_id"],
        runner=runner,
        manifest=bundle["manifest"],
        business_type="parts",
        references=bundle["references"],
        confirmations=bundle["confirmations"],
        risk_signals={"new_layout": True},
    )
    assert again["status"] == "complete"
    assert len(runner.calls) == calls_before


def test_a1_machine_unfamiliar_layout_end_to_end(tmp_path: Path) -> None:
    fixtures_root = tmp_path / "fx"
    fixtures_root.mkdir()
    run_root = tmp_path / "run"
    run_root.mkdir()
    bundle = build_machine_unfamiliar_layout(fixtures_root)
    decl = bundle["expected_declaration"]
    runner = _ScriptedRunner(
        generates=[decl],
        blinds=[decl],
        compares=[_pass_verdict("machine", "L2")],
    )

    result = workflow.run_ticket(
        run_root,
        bundle["ticket_id"],
        runner=runner,
        manifest=bundle["manifest"],
        business_type="machine",
        references=bundle["references"],
        confirmations=bundle["confirmations"],
        risk_signals={"new_layout": True},
    )
    assert result["status"] == "complete", result
    assert set(result["outputs"]) == {"machine_materials", "machine_comm"}
    for path in result["outputs"].values():
        assert Path(path).is_file()
    assert template_readback.verify_delivery_manifest(
        result["delivery_manifest"],
        expected_declaration_digest=result["digests"]["declaration_digest"],
        expected_review_digest=result["digests"]["review_digest"],
    ) == []

    # Verify leading zero on SO survived in published machine_comm.
    wb = openpyxl.load_workbook(result["outputs"]["machine_comm"])
    try:
        ws = wb["Sheet1"]
        assert ws["F3"].value == "0620186623"
        assert ws["F3"].data_type in ("s", "inlineStr")
    finally:
        wb.close()


def test_a1_windows_extraction_slips_recover_via_bounded_validation_feedback(tmp_path: Path) -> None:
    """Simulate the Windows DeepSeek slips: header cited as value, '2 UNITS' as net
    weight, and MSO cell cited for weight-group qty; validator feedback repairs them."""
    fixtures_root = tmp_path / "fx"
    fixtures_root.mkdir()
    run_root = tmp_path / "run"
    run_root.mkdir()
    bundle = build_machine_unfamiliar_layout(fixtures_root)
    honest = bundle["expected_declaration"]

    flawed = copy.deepcopy(honest)
    flawed["invoice_no"] = "SYN-M-A1-001"  # bare scalar -> INVALID_FIELD_ENVELOPE
    flawed["weight_groups"][0]["net_weight"] = {
        "value": "2 UNITS",
        "evidence": [{
            "kind": "workbook", "file_id": "f1", "sheet": "Weight_Summary",
            "cell": "D4", "raw": "2 UNITS", "operation": "exact",
        }],
    }
    flawed["weight_groups"][0]["qty"] = {
        "value": "SYN-MSO-U1",
        "evidence": [{
            "kind": "workbook", "file_id": "f1", "sheet": "Weight_Summary",
            "cell": "B4", "raw": "SYN-MSO-U1", "operation": "exact",
        }],
    }
    runner = _ScriptedRunner(
        generates=[flawed, honest],
        blinds=[honest],
        compares=[_pass_verdict("machine", "L2")],
    )
    result = workflow.run_ticket(
        run_root,
        bundle["ticket_id"],
        runner=runner,
        manifest=bundle["manifest"],
        business_type="machine",
        references=bundle["references"],
        confirmations=bundle["confirmations"],
        risk_signals={"new_layout": True},
    )
    assert result["status"] == "complete", result
    assert result["repair_count"] == 1
    assert [c["role_dir"] for c in runner.calls] == ["generator", "generator", "reviewer_r1", "reviewer_r1"]
    repair_prompt = runner.calls[1]["prompt"]
    assert "INVALID_FIELD_ENVELOPE" in repair_prompt
    assert "expected" in repair_prompt and "actual" in repair_prompt
    assert set(result["outputs"]) == {"machine_materials", "machine_comm"}


def test_p2_prompts_expose_ticket_context_and_unfamiliar_layout_rules(tmp_path: Path) -> None:
    fx = tmp_path / "fx"
    fx.mkdir()
    bundle = build_machine_unfamiliar_layout(fx)
    decl = bundle["expected_declaration"]
    runner = _ScriptedRunner(
        generates=[decl], blinds=[decl], compares=[_pass_verdict("machine", "L2")]
    )
    result = workflow.run_ticket(
        tmp_path / "run", bundle["ticket_id"], runner=runner,
        manifest=bundle["manifest"], business_type="machine",
        references=bundle["references"], confirmations=bundle["confirmations"],
    )
    assert result["status"] == "complete"
    for call in runner.calls[:2]:
        prompt = call["prompt"]
        assert '"input_revision": "rev-1"' in prompt
        assert "q-syn-machine-a1-dest" in prompt
        assert "msg-syn-machine-a1-dest" in prompt
        assert '"syn-ref-v1"' in prompt
        assert '"SYN915F-ALIAS": "SYN915F"' in prompt
        assert "never a bare scalar" in prompt
        assert "extract_text" in prompt
        assert "non-empty coverage across ALL item rows" in prompt
        assert "Simplified Chinese" in prompt

    # Prescan prompt must stay lightweight and check confirmations first.
    prescan_runner = _ScriptedRunner(
        generates=[{"action": "ready_to_generate", "summary": "ready"}],
        blinds=[], compares=[],
    )
    workflow.run_ticket(
        tmp_path / "run_prescan", bundle["ticket_id"], runner=prescan_runner,
        manifest=bundle["manifest"], business_type="machine",
        references=bundle["references"], confirmations=bundle["confirmations"],
        stop_after_prescan=True,
    )
    assert "keep prescan lightweight" in prescan_runner.calls[0]["prompt"]
    assert "never spend many turns building the full declaration" in prescan_runner.calls[0]["prompt"]


# ---------------------------------------------------------------------------
# A2: Planted errors & arithmetically-valid wrong visible sheet (blind audit)
# ---------------------------------------------------------------------------

def test_a2_parts_and_machine_planted_errors_zero_output(tmp_path: Path) -> None:
    fx = tmp_path / "fx"
    fx.mkdir()
    run_root = tmp_path / "run"
    run_root.mkdir()

    parts_cases = build_parts_planted_errors(fx)
    for name in ("wrong_destination_ambiguous", "missing_row", "duplicate_row", "amount_tampered"):
        bundle = parts_cases[name]
        decl = bundle["expected_declaration"]
        runner = _ScriptedRunner(generates=[decl] * 3, blinds=[], compares=[])
        res = workflow.run_ticket(
            run_root,
            bundle["ticket_id"],
            runner=runner,
            manifest=bundle["manifest"],
            business_type="parts",
            references=bundle["references"],
            confirmations=bundle["confirmations"],
        )
        assert res["status"] == "blocked", f"{name}: {res}"
        assert res["reason"] in ("validation_failed", "repeated_failure"), f"{name}: {res}"
        assert _output_files(run_root, bundle["ticket_id"]) == []

    # Care Kit 0.06 USD must block with zero output.
    d6 = fx / "ck6"
    d6.mkdir()
    ck6 = build_parts_care_kit_boundary(d6, residual_cents=6)
    runner = _ScriptedRunner(generates=[ck6["expected_declaration"]], blinds=[], compares=[])
    res_ck6 = workflow.run_ticket(
        run_root,
        ck6["ticket_id"],
        runner=runner,
        manifest=ck6["manifest"],
        business_type="parts",
        references=ck6["references"],
        confirmations=ck6["confirmations"],
        approved_rules={CARE_KIT_RULE_ID},
    )
    assert res_ck6["status"] == "blocked"
    assert res_ck6["reason"] == "validation_failed"
    assert _output_files(run_root, ck6["ticket_id"]) == []

    # Machine planted errors must block with zero output.
    machine_cases = build_machine_planted_errors(fx)
    for name in ("wrong_serial_number", "missing_weight_group_mso", "wrong_destination_ambiguous"):
        bundle = machine_cases[name]
        decl = bundle["expected_declaration"]
        runner = _ScriptedRunner(generates=[decl] * 3, blinds=[], compares=[])
        res = workflow.run_ticket(
            run_root,
            bundle["ticket_id"],
            runner=runner,
            manifest=bundle["manifest"],
            business_type="machine",
            references=bundle["references"],
            confirmations=bundle["confirmations"],
        )
        assert res["status"] == "blocked", f"{name}: {res}"
        # Identical repeated serial defect stops early on round 1 instead of a 3rd SDK call.
        assert res["reason"] in ("validation_failed", "repeated_failure"), f"{name}: {res}"
        assert _output_files(run_root, bundle["ticket_id"]) == []


def test_a2_arithmetically_valid_wrong_visible_sheet_caught_by_blind_review(tmp_path: Path) -> None:
    fx = tmp_path / "fx"
    fx.mkdir()
    run_root = tmp_path / "run"
    run_root.mkdir()
    bundle = build_parts_normal(fx)
    wb_path = Path(bundle["files"]["workbook"])

    # Add a SECOND VISIBLE sheet with valid internal arithmetic but wrong invoice/prices.
    wb = openpyxl.load_workbook(wb_path)
    try:
        decoy = wb.create_sheet("Quote_Old_Visible")
        decoy["A1"] = "Invoice No"
        decoy["B1"] = "SYN-P-OLD-VIS"
        for col, title in zip("ABCDEFGHI", ["Part Code", "Name", "Qty", "Unit Price",
                                            "Amount", "Net Weight", "COO", "HS", "Spec"]):
            decoy[f"{col}4"] = title
        decoy["A5"], decoy["B5"], decoy["C5"], decoy["D5"], decoy["E5"] = "0012-SYN-A", "合成滤芯", 2, 20, 40
        decoy["F5"], decoy["G5"], decoy["H5"], decoy["I5"] = 1.25, "CHN", "0843149990", "1|SYN|A"
        decoy["A6"], decoy["B6"], decoy["C6"], decoy["D6"], decoy["E6"] = "SYN-0099-B", "合成密封圈", 4, 5, 20
        decoy["F6"], decoy["G6"], decoy["H6"], decoy["I6"] = 0.5, "USA", "8421999090", "1|SYN|B"
        decoy["A8"], decoy["E8"] = "TOTAL", 60
        wb.save(wb_path)
    finally:
        wb.close()

    # Refresh manifest sha256 after adding the visible decoy tab.
    manifest = copy.deepcopy(bundle["manifest"])
    manifest[0]["sha256"] = _sha256(wb_path)

    # Generator mistakenly reads Quote_Old_Visible (passes programmatic math!);
    # blind reviewer independently reads Invoice.
    honest_decl = bundle["expected_declaration"]
    wrong_sheet_decl = copy.deepcopy(honest_decl)
    wrong_sheet_decl["invoice_no"] = {
        "value": "SYN-P-OLD-VIS",
        "evidence": [{"kind": "workbook", "file_id": "f1", "sheet": "Quote_Old_Visible",
                      "cell": "B1", "raw": "SYN-P-OLD-VIS", "operation": "exact"}],
    }
    wrong_sheet_decl["coverage"]["sheet"] = "Quote_Old_Visible"
    for item, price, amount in zip(wrong_sheet_decl["items"], ("20", "5"), ("40", "20")):
        for key in ("part_code", "qty", "unit_price", "line_amount", "net_weight",
                    "coo", "hs_code", "product_name", "spec"):
            item[key]["evidence"][0]["sheet"] = "Quote_Old_Visible"
        item["unit_price"]["value"] = price
        item["unit_price"]["evidence"][0]["raw"] = int(price)
        item["line_amount"]["value"] = amount
        item["line_amount"]["evidence"][0]["raw"] = int(amount)
    wrong_sheet_decl["summary"]["source_invoice_total"] = {
        "value": "60",
        "evidence": [{"kind": "workbook", "file_id": "f1", "sheet": "Quote_Old_Visible",
                      "cell": "E8", "raw": 60, "operation": "exact"}],
    }
    wrong_sheet_decl["summary"]["declared_total"] = "60"

    # Even if compare step mistakenly claims "pass", host comparison blocks!
    runner = _ScriptedRunner(
        generates=[wrong_sheet_decl],
        blinds=[honest_decl],
        compares=[_pass_verdict("parts", "L2")],
    )
    res = workflow.run_ticket(
        run_root,
        bundle["ticket_id"],
        runner=runner,
        manifest=manifest,
        business_type="parts",
        references=bundle["references"],
        confirmations=bundle["confirmations"],
    )
    assert res["status"] == "blocked"
    assert res["reason"] == "comparison_mismatch"
    assert _output_files(run_root, bundle["ticket_id"]) == []


# ---------------------------------------------------------------------------
# A3: L1 / L2 / L3 dynamic review, self-upgrade, and max-2-repair cap
# ---------------------------------------------------------------------------

def test_a3_l1_l2_l3_tiers_and_self_upgrade(tmp_path: Path) -> None:
    fx = tmp_path / "fx"
    fx.mkdir()
    run_root = tmp_path / "run"
    run_root.mkdir()

    # 1. Normal known-maturity parts ticket: min L1, reviewer self-upgrades to L2.
    normal = build_parts_normal(fx)
    decl_n = normal["expected_declaration"]
    runner_l1 = _ScriptedRunner(
        generates=[decl_n],
        blinds=[decl_n],
        compares=[_pass_verdict("parts", "L2", upgrade_reason="verified all line arithmetic independently")],
    )
    res_l1 = workflow.run_ticket(
        run_root,
        normal["ticket_id"],
        runner=runner_l1,
        manifest=normal["manifest"],
        business_type="parts",
        references=normal["references"],
        confirmations=normal["confirmations"],
        risk_signals={"known_layout": True, "known_rules": True},
    )
    assert res_l1["status"] == "complete", res_l1
    assert res_l1["review"]["min_level"] == "L1"
    assert res_l1["review"]["level"] == "L2"
    assert res_l1["review"]["upgraded"] is True

    # 2. Care Kit 0.05 fee ticket: auto-elevates to L2, blocks L1 downgrade, passes at L2.
    ck_dir = fx / "ck5"
    ck_dir.mkdir()
    ck5 = build_parts_care_kit_boundary(ck_dir, residual_cents=5)
    decl_ck = ck5["expected_declaration"]
    runner_downgrade = _ScriptedRunner(
        generates=[decl_ck],
        blinds=[decl_ck],
        compares=[_pass_verdict("parts", "L1")],
    )
    res_low = workflow.run_ticket(
        run_root,
        ck5["ticket_id"],
        runner=runner_downgrade,
        manifest=ck5["manifest"],
        business_type="parts",
        references=ck5["references"],
        confirmations=ck5["confirmations"],
        approved_rules={CARE_KIT_RULE_ID},
        risk_signals={"known_layout": True, "known_rules": True},
    )
    assert res_low["status"] == "blocked"
    assert res_low["reason"] == "review_level_too_low"
    assert _output_files(run_root, ck5["ticket_id"]) == []

    run_root_ck_ok = tmp_path / "run_ck_ok"
    run_root_ck_ok.mkdir()
    runner_ck_ok = _ScriptedRunner(
        generates=[decl_ck],
        blinds=[decl_ck],
        compares=[_pass_verdict("parts", "L2")],
    )
    res_ck_ok = workflow.run_ticket(
        run_root_ck_ok,
        ck5["ticket_id"],
        runner=runner_ck_ok,
        manifest=ck5["manifest"],
        business_type="parts",
        references=ck5["references"],
        confirmations=ck5["confirmations"],
        approved_rules={CARE_KIT_RULE_ID},
        risk_signals={"known_layout": True, "known_rules": True},
    )
    assert res_ck_ok["status"] == "complete", res_ck_ok
    assert res_ck_ok["review"]["min_level"] == "L2"
    assert Path(res_ck_ok["outputs"]["parts_ledger"]).is_file()

    # 3. Conflict machine ticket: min L3 enforced, passes at L3 with both templates.
    mach = build_machine_normal(fx)
    decl_m = mach["expected_declaration"]
    runner_l3 = _ScriptedRunner(
        generates=[decl_m],
        blinds=[decl_m],
        compares=[_pass_verdict("machine", "L3")],
    )
    res_l3 = workflow.run_ticket(
        run_root,
        mach["ticket_id"],
        runner=runner_l3,
        manifest=mach["manifest"],
        business_type="machine",
        references=mach["references"],
        confirmations=mach["confirmations"],
        risk_signals={"key_fact_conflict": True},
    )
    assert res_l3["status"] == "complete", res_l3
    assert res_l3["review"]["min_level"] == "L3"
    assert res_l3["review"]["level"] == "L3"
    assert set(res_l3["outputs"]) == {"machine_materials", "machine_comm"}


def test_a3_repair_fresh_reviewer_and_max_two_repairs(tmp_path: Path) -> None:
    fx = tmp_path / "fx"
    fx.mkdir()
    bundle = build_parts_normal(fx)
    decl = bundle["expected_declaration"]

    # Scenario A: 1 repair round succeeds; verify fresh blank reviewer session & workspace.
    run_ok = tmp_path / "run_ok"
    run_ok.mkdir()
    runner_ok = _ScriptedRunner(
        generates=[decl, decl],
        blinds=[decl, decl],
        compares=[
            {
                "verdict": "repair",
                "level": "L2",
                "reason": "clarify spec note on round 0",
                "differences": [{"field": "items[0].spec", "note": "round-0"}],
                "checks_completed": workflow.required_checks_for_level("parts", "L2"),
                "repair_instructions": "recheck item 0 spec",
            },
            _pass_verdict("parts", "L2"),
        ],
    )
    res_ok = workflow.run_ticket(
        run_ok,
        bundle["ticket_id"],
        runner=runner_ok,
        manifest=bundle["manifest"],
        business_type="parts",
        references=bundle["references"],
        confirmations=bundle["confirmations"],
    )
    assert res_ok["status"] == "complete", res_ok
    assert res_ok["repair_count"] == 1
    blind_calls = [c for c in runner_ok.calls if c["role_dir"].startswith("reviewer_r") and c["resume"] is None]
    assert len(blind_calls) == 2
    assert blind_calls[0]["role_dir"] == "reviewer_r0"
    assert blind_calls[1]["role_dir"] == "reviewer_r1"
    assert blind_calls[0]["cwd"] != blind_calls[1]["cwd"]
    assert res_ok["sessions"]["reviewer_r0"] != res_ok["sessions"]["reviewer_r1"]

    # Scenario B: 2 repairs still unresolved -> stops at max_repairs_exceeded, NEVER starts 3rd repair.
    run_cap = tmp_path / "run_cap"
    run_cap.mkdir()
    repairs = [
        {
            "verdict": "repair",
            "level": "L2",
            "reason": f"unresolved discrepancy round {i}",
            "differences": [{"field": "items[0].unit_price", "round": i}],
            "checks_completed": workflow.required_checks_for_level("parts", "L2"),
            "repair_instructions": f"fix round {i}",
        }
        for i in range(3)
    ]
    runner_cap = _ScriptedRunner(
        generates=[decl, decl, decl],
        blinds=[decl, decl, decl],
        compares=repairs,
    )
    res_cap = workflow.run_ticket(
        run_cap,
        bundle["ticket_id"],
        runner=runner_cap,
        manifest=bundle["manifest"],
        business_type="parts",
        references=bundle["references"],
        confirmations=bundle["confirmations"],
    )
    assert res_cap["status"] == "blocked"
    assert res_cap["reason"] == "max_repairs_exceeded"
    assert res_cap["repair_count"] == 2
    assert len([c for c in runner_cap.calls if c["role_dir"] == "generator"]) == 3  # initial + 2 repairs only
    assert _output_files(run_cap, bundle["ticket_id"]) == []


# ---------------------------------------------------------------------------
# A9: Unapproved ticket candidate deliverable-not-shared + budget exhaustion
# ---------------------------------------------------------------------------

def _init_knowledge_repo(repo: Path) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_AUTHOR_NAME": "Synthetic",
        "GIT_AUTHOR_EMAIL": "syn@cater.local",
        "GIT_COMMITTER_NAME": "Synthetic",
        "GIT_COMMITTER_EMAIL": "syn@cater.local",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    })
    repo.mkdir(parents=True, exist_ok=True)
    skills_src = Path(__file__).resolve().parents[2] / "src" / "cater" / "agent_v2" / "skills"
    for src in sorted(skills_src.glob("*/SKILL.md")):
        dst = repo / "src" / "cater" / "agent_v2" / "skills" / src.parent.name / "SKILL.md"
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())

    def git(*args: str) -> str:
        proc = subprocess.run(
            ["git", "-c", "safe.directory=*", "-c", "commit.gpgsign=false",
             "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
            check=True, capture_output=True, env=env,
        )
        return proc.stdout.decode("utf-8").strip()

    git("init", "-b", "main")
    git("add", "-A")
    git("commit", "-m", "pin approved P2 skills")
    return git("rev-parse", "HEAD")


def test_a9_unapproved_candidate_isolated_and_budget_exhaustion(tmp_path: Path) -> None:
    fx = tmp_path / "fx"
    fx.mkdir()
    run_root = tmp_path / "run"
    run_root.mkdir()
    repo = tmp_path / "krepo"
    rev = _init_knowledge_repo(repo)

    bundle = build_parts_normal(fx)
    decl = bundle["expected_declaration"]

    # Submit an unapproved temporary tool/skill candidate inside Ticket A's candidates/.
    saved = knowledge.submit_candidate(
        run_root,
        bundle["ticket_id"],
        {
            "name": "合成单票临时工具候选",
            "summary": "仅用于单票验证的合成汇总脚本说明。",
            "content": "按单价乘数量复算合成明细，不跨票共享。",
            "purpose": "演示 A9 候选隔离。",
            "boundary": "仅限合成测试票。",
            "dependencies": [],
            "sample": "SYN-P-1001 合成样例。",
            "tests": "更改票号与金额仍只做乘法。",
        },
    )
    assert saved["id"]
    assert saved["status"] == "pending"
    assert knowledge.list_candidates(run_root, bundle["ticket_id"]) == [saved]

    # Ticket A still passes normal review and delivers.
    runner_a = _ScriptedRunner(
        generates=[decl],
        blinds=[decl],
        compares=[_pass_verdict("parts", "L2")],
    )
    res_a = workflow.run_ticket(
        run_root,
        bundle["ticket_id"],
        runner=runner_a,
        knowledge_repo=repo,
        knowledge_revision=rev,
        manifest=bundle["manifest"],
        business_type="parts",
        references=bundle["references"],
        confirmations=bundle["confirmations"],
        risk_signals={"new_tool": True},
    )
    assert res_a["status"] == "complete", res_a
    assert Path(res_a["outputs"]["parts_ledger"]).is_file()

    # Unapproved candidate MUST NOT be visible in approved knowledge search or Ticket B.
    hits = knowledge.search_skills(repo, rev, "generator", query="合成单票临时工具候选")
    assert all(hit["name"] != "合成单票临时工具候选" for hit in hits)
    assert knowledge.list_candidates(run_root, "syn-other-ticket") == []

    # Budget exhaustion (launch_limit=2): stops before compare with launch_cap & zero output.
    run_budget = tmp_path / "run_budget"
    run_budget.mkdir()
    runner_cap = _ScriptedRunner(
        generates=[decl],
        blinds=[decl],
        compares=[_pass_verdict("parts", "L2")],
    )
    res_cap = workflow.run_ticket(
        run_budget,
        bundle["ticket_id"],
        runner=runner_cap,
        manifest=bundle["manifest"],
        business_type="parts",
        references=bundle["references"],
        confirmations=bundle["confirmations"],
        launch_limit=2,
    )
    assert res_cap["status"] == "blocked"
    assert res_cap["reason"] == "launch_cap"
    assert res_cap["sdk_launches"] == 2
    assert _output_files(run_budget, bundle["ticket_id"]) == []


def test_p2_real_docker_multi_file_sandbox_read_only(tmp_path: Path) -> None:
    """Verify multi-file read-only mount works inside the real offline P0 Docker image."""
    from cater.agent_v2.sandbox import IMAGE, Sandbox, sandbox_mount_map

    probe = subprocess.run(
        ["docker", "image", "inspect", IMAGE],
        capture_output=True, check=False,
    )
    if probe.returncode != 0:
        pytest.skip(f"fixed image {IMAGE} is not built")

    fx = tmp_path / "fx"
    fx.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    bundle = build_machine_normal(fx)
    mounts = sandbox_mount_map(bundle["manifest"])
    sandbox = Sandbox(None, ws, candidate=None, sources=mounts)

    code = (
        "import json, openpyxl\n"
        "from pathlib import Path\n"
        "wb = openpyxl.load_workbook('/input/f1_machine.xlsx', data_only=True)\n"
        "inv = wb['Machine List']['B1'].value\n"
        "html = Path('/input/m1_mail.html').read_text(encoding='utf-8')\n"
        "ro_blocked = False\n"
        "try:\n"
        "    Path('/input/m1_mail.html').write_text('x', encoding='utf-8')\n"
        "except OSError:\n"
        "    ro_blocked = True\n"
        "print(json.dumps({'inv': inv, 'has_mso': 'SYN-MSO-915A' in html, 'ro_blocked': ro_blocked}))\n"
    )
    outcome = sandbox.run(code)
    assert outcome["ok"] is True, outcome
    data = json.loads(outcome["output"].strip())
    assert data == {"inv": "SYN-M-2001", "has_mso": True, "ro_blocked": True}


def test_p2_real_docker_unfamiliar_machine_repairs_extraction_slip(tmp_path: Path) -> None:
    """End-to-end P2 repair loop with real Docker run_python reads on unfamiliar layout."""
    from cater.agent_v2.sandbox import IMAGE

    probe = subprocess.run(
        ["docker", "image", "inspect", IMAGE], capture_output=True, check=False,
    )
    if probe.returncode != 0:
        pytest.skip(f"fixed image {IMAGE} is not built")

    fx = tmp_path / "fx"
    fx.mkdir()
    bundle = build_machine_unfamiliar_layout(fx)
    honest = bundle["expected_declaration"]
    flawed = copy.deepcopy(honest)
    flawed["invoice_no"] = "SYN-M-A1-001"
    flawed["weight_groups"][0]["net_weight"] = {
        "value": "2 UNITS",
        "evidence": [{
            "kind": "workbook", "file_id": "f1", "sheet": "Weight_Summary",
            "cell": "D4", "raw": "2 UNITS", "operation": "exact",
        }],
    }
    run_root = tmp_path / "run"

    async def docker_sdk(cwd, prompt, resume=None, run_python=None, **kwargs):
        role_dir = Path(cwd).name
        if role_dir == "generator":
            probed = run_python(
                "import json, openpyxl\n"
                "wb = openpyxl.load_workbook('/input/f1_machine.xlsx', data_only=True)\n"
                "ws = wb['Weight_Summary']\n"
                "print(json.dumps({'d4': ws['D4'].value, 'e4': ws['E4'].value}))\n"
            )
            assert probed["ok"] is True, probed
            cells = json.loads(probed["output"])
            assert cells == {"d4": "2 UNITS", "e4": 24000}
            if "validation_issues" in prompt:
                text = json.dumps(honest, ensure_ascii=False)
            else:
                text = json.dumps(flawed, ensure_ascii=False)
        elif resume is None:
            probed = run_python(
                "import json, openpyxl\n"
                "wb = openpyxl.load_workbook('/input/f1_machine.xlsx', data_only=True)\n"
                "print(json.dumps({'inv': wb['Unit_Manifest']['B3'].value}))\n"
            )
            assert probed["ok"] is True, probed
            assert json.loads(probed["output"]) == {"inv": "SYN-M-A1-001"}
            text = json.dumps(honest, ensure_ascii=False)
        else:
            probed = run_python(
                "import json\n"
                "from pathlib import Path\n"
                "print(Path('/candidate/result.json').read_text(encoding='utf-8'))\n"
            )
            assert probed["ok"] is True, probed
            assert json.loads(probed["output"])["invoice_no"]["value"] == "SYN-M-A1-001"
            text = json.dumps(_pass_verdict("machine", "L2"), ensure_ascii=False)
        return {
            "session_id": resume or f"docker-{role_dir}-{len(prompt)}",
            "text": text,
            "observed_responses": 1,
            "usage": {"input_tokens": 10, "output_tokens": 10},
        }

    result = workflow.run_ticket(
        run_root, bundle["ticket_id"], runner=docker_sdk,
        manifest=bundle["manifest"], business_type="machine",
        references=bundle["references"], confirmations=bundle["confirmations"],
        risk_signals={"new_layout": True},
    )
    assert result["status"] == "complete", result
    assert result["repair_count"] == 1
    assert template_readback.verify_delivery_manifest(
        result["delivery_manifest"],
        expected_declaration_digest=result["digests"]["declaration_digest"],
        expected_review_digest=result["digests"]["review_digest"],
    ) == []
