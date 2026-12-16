"""Synthetic tests for the P1 local single-ticket workflow."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from cater.agent_v2 import workflow
from cater.agent_v2.agent import SdkRunError
from cater.agent_v2.validator import validate_parts


def _evidence(sheet: str, cell: str, value):
    return {
        "value": value,
        "evidence": {"file_id": "f1", "sheet": sheet, "cell": cell, "raw": value},
    }


def _declaration(sheet: str, *, invoice: str = "SYN-P1-001", amount=34.25):
    summary = {
        "invoice_no": ("B1", invoice),
        "destination": ("B2", "Canada"),
        "packages": ("B3", 2),
        "gross_weight": ("B4", 8),
        "quantity_total": ("B5", 5),
        "net_total": ("B6", 6.25),
        "amount_total": ("B7", amount),
    }
    columns = ("part_code", "qty", "unit_price", "net_weight", "coo",
               "hs_code", "product_name", "spec")
    rows = (
        ("000123", 2, 13, 4, "CN", "0012345678", "合成配件甲", "1|钢"),
        ("000456", 3, 2.75, 2.25, "US", "0087654321", "合成配件乙", "1|铜"),
    )
    declaration = {
        field: _evidence(sheet, address, value)
        for field, (address, value) in summary.items()
    }
    declaration["lines"] = [
        {
            field: _evidence(sheet, f"{column}{row_index}", value)
            for field, column, value in zip(columns, "ABCDEFGH", row)
        }
        for row_index, row in enumerate(rows, 9)
    ]
    return declaration


@pytest.fixture
def source(tmp_path):
    workbook = Workbook()
    current = workbook.active
    current.title = "Current"
    archived = workbook.create_sheet("Prior copy")
    archived.sheet_state = "hidden"
    summary = {
        "invoice_no": ("B1", "SYN-P1-001"),
        "destination": ("B2", "Canada"),
        "packages": ("B3", 2),
        "gross_weight": ("B4", 8),
        "quantity_total": ("B5", 5),
        "net_total": ("B6", 6.25),
        "amount_total": ("B7", 34.25),
    }
    columns = ("part_code", "qty", "unit_price", "net_weight", "coo",
               "hs_code", "product_name", "spec")
    rows = (
        ("000123", 2, 13, 4, "CN", "0012345678", "合成配件甲", "1|钢"),
        ("000456", 3, 2.75, 2.25, "US", "0087654321", "合成配件乙", "1|铜"),
    )
    for sheet, stale in ((current, False), (archived, True)):
        for index, (field, (address, value)) in enumerate(summary.items(), 1):
            sheet[f"A{index}"] = field
            sheet[address] = 81.24 if stale and field == "amount_total" else value
        for column, header in zip("ABCDEFGH", columns):
            sheet[f"{column}8"] = header
        for row_index, row in enumerate(rows, 9):
            if stale and row_index == 9:
                row = ("000123", 2, 36.495, 4, "CN", "0012345678", "合成配件甲", "1|钢")
            for column, value in zip("ABCDEFGH", row):
                sheet[f"{column}{row_index}"] = value
    path = tmp_path / "synthetic-parts.xlsx"
    workbook.save(path)
    workbook.close()
    return path


class FakeRunner:
    """Records SDK calls and asserts phase isolation while returning canned JSON."""

    def __init__(self, root: Path, ticket_id: str, *, generator=None, blind=None, compare=None):
        self.root = root
        self.ticket_id = ticket_id
        self.calls = []
        self.generator = generator or (lambda: _declaration("Current"))
        self.blind = blind or (lambda: _declaration("Current"))
        self.compare = compare or (lambda: {
            "verdict": "pass", "level": "L1", "reason": "matched", "differences": [],
        })

    async def __call__(self, cwd, prompt, resume=None, run_python=None, api_key=None,
                       timeout_seconds=None):
        cwd = Path(cwd)
        role = cwd.name
        candidate = self.root / self.ticket_id / "candidates" / "submission.json"
        outcome = run_python("print('ok')")
        assert outcome["ok"] is True
        assert outcome["output"].strip() == "ok"
        self.calls.append({
            "cwd": cwd,
            "prompt": prompt,
            "resume": resume,
            "candidate_exists": candidate.exists(),
            "api_key": api_key,
            "timeout_seconds": timeout_seconds,
        })
        if role == "generator":
            assert resume is None
            assert not candidate.exists()
            self.generator_cwd = cwd
            payload = self.generator()
            if isinstance(payload, dict) and "error" in payload:
                raise SdkRunError(payload["error"], reason=payload["reason"],
                                  result={"observed_responses": 1,
                                          "usage": {"output_tokens": 1}})
            return self._result("gen-session", payload)
        assert role == "reviewer"
        if hasattr(self, "generator_cwd"):
            assert cwd != self.generator_cwd
        if resume is None:
            assert not candidate.exists()
            return self._result("rev-session", self.blind())
        assert resume == "rev-session"
        assert candidate.exists()
        return self._result("rev-session", self.compare())

    @staticmethod
    def _result(session_id, payload):
        if isinstance(payload, str):
            text = payload
        else:
            text = json.dumps(payload, ensure_ascii=False)
        return {
            "session_id": session_id,
            "text": text,
            "observed_responses": 1,
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }


def test_happy_path_blind_then_compare_and_publish(source, tmp_path):
    root = tmp_path / "run"
    runner = FakeRunner(root, "t1", blind=lambda: f"```json\n{json.dumps(_declaration('Current'))}\n```")
    result = workflow.run_ticket(root, "t1", source, runner=runner)

    assert result["status"] == "complete"
    output = Path(result["output"])
    assert output.is_file()
    assert result["sdk_launches"] == 3
    assert result["observed_responses"] == 3
    assert result["estimated_microusd"] > 0
    digests = result["digests"]
    assert all(len(digests[key]) == 64 for key in (
        "input_sha256", "submission_sha256", "blind_sha256", "artifact_sha256"))

    generator_call, blind_call, compare_call = runner.calls
    assert generator_call["cwd"] != blind_call["cwd"]
    assert blind_call["resume"] is None
    assert compare_call["resume"] == "rev-session"
    assert [call["candidate_exists"] for call in runner.calls] == [False, False, True]
    assert _declaration("Current")["invoice_no"]["value"] not in blind_call["prompt"]

    workbook = load_workbook(output)
    try:
        assert workbook.sheetnames == ["导入模板"]
        assert workbook.active["AA6"].value == "SYN-P1-001"
        assert workbook.active["N6"].value == "CAN"
    finally:
        workbook.close()

    state = json.loads((root / "t1" / "workflow.json").read_text(encoding="utf-8"))
    assert state["stage"] == "complete"
    assert state["pending"] is None
    assert state["digests"] == digests

    again = workflow.run_ticket(root, "t1", source, runner=runner)
    assert again == result
    assert len(runner.calls) == 3


def test_wrong_sheet_passes_math_but_fails_programmatic_comparison(source, tmp_path):
    """Even if the LLM reviewer says pass, a stale/hidden sheet fails compare_parts."""
    # Move the hidden sheet's summary values from column B to column C: the
    # arithmetic still checks out, but the source coordinates differ.
    workbook = load_workbook(source)
    archived = workbook["Prior copy"]
    for row in range(1, 8):
        archived[f"C{row}"] = archived[f"B{row}"].value
        archived[f"B{row}"] = None
    workbook.save(source)
    workbook.close()

    stale = _declaration("Prior copy", amount=81.24)
    stale["lines"][0]["unit_price"] = _evidence("Prior copy", "C9", 36.495)
    for field in ("invoice_no", "destination", "packages", "gross_weight",
                  "quantity_total", "net_total", "amount_total"):
        stale[field]["evidence"]["cell"] = stale[field]["evidence"]["cell"].replace("B", "C")

    root = tmp_path / "run"
    runner = FakeRunner(
        root, "t1",
        generator=lambda: stale,
        blind=lambda: _declaration("Current"),
    )
    result = workflow.run_ticket(root, "t1", source, runner=runner)
    assert result["status"] == "blocked"
    assert result["reason"] == "comparison_mismatch"
    assert "different source coordinates" in result["detail"]
    assert len(runner.calls) == 3
    output = root / "t1" / "output"
    assert not output.exists() or not list(output.iterdir())


def test_reviewer_rejection_blocks_without_artifact(source, tmp_path):
    root = tmp_path / "run"
    runner = FakeRunner(root, "t1", compare=lambda: {
        "verdict": "reject", "reason": "amount_total mismatch", "differences": ["B7"],
    })
    result = workflow.run_ticket(root, "t1", source, runner=runner)
    assert result["status"] == "blocked"
    assert result["reason"] == "review_rejected"
    assert result["detail"] == "amount_total mismatch"
    assert len(runner.calls) == 3
    output = root / "t1" / "output"
    assert not output.exists() or not list(output.iterdir())


def test_invalid_submission_blocks_before_blind_review(source, tmp_path):
    root = tmp_path / "run"
    runner = FakeRunner(root, "t1", generator=lambda: _declaration("Current", amount=1))
    result = workflow.run_ticket(root, "t1", source, runner=runner)
    assert result["status"] == "blocked"
    assert result["reason"] == "validation_failed"
    assert len(runner.calls) == 1
    state = json.loads((root / "t1" / "workflow.json").read_text(encoding="utf-8"))
    assert state["blind"] is None
    assert not (root / "t1" / "output").exists()


@pytest.mark.parametrize(("limits", "launch_limit", "expected_calls", "reason"), [
    ((40, 5_000_000), 2, 2, "launch_cap"),
    ((2, 5_000_000), 8, 2, "response_budget"),
    ((40, 1), 8, 1, "cost_budget"),
])
def test_budget_shared_across_roles(source, tmp_path, monkeypatch, limits, launch_limit,
                                    expected_calls, reason):
    monkeypatch.setattr(workflow, "DEFAULT_LIMITS", limits)
    monkeypatch.setattr(workflow, "DEFAULT_LAUNCH_LIMIT", launch_limit)
    root = tmp_path / "run"
    runner = FakeRunner(root, "t1")
    result = workflow.run_ticket(root, "t1", source, runner=runner)
    assert result["status"] == "blocked"
    assert result["reason"] == reason
    assert len(runner.calls) == expected_calls
    assert result["sdk_launches"] == expected_calls
    assert workflow.run_ticket(root, "t1", source, runner=runner)["reason"] == reason
    assert len(runner.calls) == expected_calls


def test_sdk_stop_blocks_restart_without_another_launch(source, tmp_path):
    root = tmp_path / "run"
    calls = []

    async def failing(cwd, prompt, resume=None, **kwargs):
        calls.append(cwd.name)
        if cwd.name == "reviewer":
            raise SdkRunError("network down", reason="network",
                              result={"observed_responses": 1,
                                      "usage": {"input_tokens": 5, "output_tokens": 1}})
        return FakeRunner._result("gen-session", _declaration("Current"))

    first = workflow.run_ticket(root, "t1", source, runner=failing)
    assert first["status"] == "blocked"
    assert first["reason"] == "network"
    assert first["sdk_launches"] == 2
    second = workflow.run_ticket(root, "t1", source, runner=failing)
    assert second["reason"] == "network"
    assert calls == ["generator", "reviewer"]


def test_crash_after_blind_freeze_resumes_compare_with_frozen_state(source, tmp_path):
    root = tmp_path / "run"
    state_file = root / "t1" / "workflow.json"

    async def crash_on_compare(cwd, prompt, resume=None, run_python=None, **kwargs):
        if cwd.name == "generator":
            return FakeRunner._result("gen-session", _declaration("Current"))
        if resume is None:
            return FakeRunner._result("rev-session", _declaration("Current"))
        raise RuntimeError("simulated host crash")

    with pytest.raises(RuntimeError):
        workflow.run_ticket(root, "t1", source, runner=crash_on_compare)
    frozen = json.loads(state_file.read_text(encoding="utf-8"))
    assert frozen["blind"] is not None
    # Simulate operator reconciliation of the interrupted launch reservation.
    frozen["pending"] = None
    state_file.write_text(json.dumps(frozen), encoding="utf-8")

    runner = FakeRunner(root, "t1")
    result = workflow.run_ticket(root, "t1", source, runner=runner)
    assert result["status"] == "complete"
    # Only the compare step ran again; the reviewer resumed its frozen session.
    assert [call["resume"] for call in runner.calls] == ["rev-session"]
    assert result["sdk_launches"] == 4


def test_source_change_stops_ticket_and_preserves_budget_and_pending(source, tmp_path):
    root = tmp_path / "run"
    first_runner = FakeRunner(root, "t1")
    assert workflow.run_ticket(root, "t1", source, runner=first_runner)["status"] == "complete"
    state_file = root / "t1" / "workflow.json"
    before = state_file.read_bytes()

    workbook = load_workbook(source)
    workbook.active["B2"] = "France"
    workbook.save(source)
    workbook.close()

    second_runner = FakeRunner(root, "t1")
    result = workflow.run_ticket(root, "t1", source, runner=second_runner)
    assert result["status"] == "blocked"
    assert result["reason"] == "source_changed"
    assert "output" not in result
    assert result["sdk_launches"] == 3
    assert second_runner.calls == []
    assert state_file.read_bytes() == before


def test_complete_reentry_checks_artifact_digest_and_knowledge_revision(source, tmp_path):
    root = tmp_path / "run"
    runner = FakeRunner(root, "t1")
    result = workflow.run_ticket(root, "t1", source, runner=runner)
    assert result["status"] == "complete"

    assert workflow.run_ticket(
        root, "t1", source, runner=runner, knowledge_repo=tmp_path / "kb",
        knowledge_revision="rev-2",
    )["reason"] == "knowledge_changed"

    output = Path(result["output"])
    output.write_bytes(output.read_bytes() + b"tampered")
    tampered = workflow.run_ticket(root, "t1", source, runner=runner)
    assert tampered["status"] == "blocked"
    assert tampered["reason"] == "artifact_changed"
    assert len(runner.calls) == 3


@pytest.mark.parametrize("bad_verdict", [
    {"verdict": "pass", "level": "L4", "reason": "ok", "differences": []},
    {"verdict": "pass", "level": "L1", "reason": "  ", "differences": []},
    {"verdict": "pass", "level": "L2", "reason": "ok", "differences": ["line 1 differs"]},
    {"verdict": "pass", "level": "L1", "reason": "ok"},
])
def test_pass_verdict_requires_level_reason_and_empty_differences(source, tmp_path, bad_verdict):
    root = tmp_path / "run"
    runner = FakeRunner(root, "t1", compare=lambda: bad_verdict)
    result = workflow.run_ticket(root, "t1", source, runner=runner)
    assert result["status"] == "blocked"
    assert result["reason"] == "invalid_review"
    assert not (root / "t1" / "output").exists()


def test_generator_and_reviewer_session_ids_must_differ(source, tmp_path):
    root = tmp_path / "run"

    async def colliding(cwd, prompt, resume=None, **kwargs):
        return FakeRunner._result("same-session", _declaration("Current"))

    result = workflow.run_ticket(root, "t1", source, runner=colliding)
    assert result["status"] == "blocked"
    assert result["reason"] == "session_collision"
    assert not (root / "t1" / "output").exists()


def test_knowledge_skills_are_scoped_by_role(source, tmp_path, monkeypatch):
    from cater.agent_v2 import knowledge

    seen = []

    def search_skills(repo, revision, role, query=""):
        seen.append((repo, revision, role, query))
        return [{
            "name": f"{role}-skill",
            "summary": f"{role} summary",
            "content": f"SECRET-{role.upper()}-CONTENT",
            "revision": revision,
        }]

    monkeypatch.setattr(knowledge, "search_skills", search_skills)
    root = tmp_path / "run"
    runner = FakeRunner(root, "t1")
    repo = tmp_path / "knowledge"
    result = workflow.run_ticket(
        root, "t1", source, runner=runner,
        knowledge_repo=repo, knowledge_revision="abc123",
    )
    assert result["status"] == "complete"
    assert [item[2] for item in seen] == ["generator", "reviewer"]
    assert "SECRET-GENERATOR-CONTENT" in runner.calls[0]["prompt"]
    assert "SECRET-REVIEWER-CONTENT" not in runner.calls[0]["prompt"]
    assert "SECRET-REVIEWER-CONTENT" in runner.calls[1]["prompt"]
    assert "SECRET-GENERATOR-CONTENT" not in runner.calls[1]["prompt"]
    state = json.loads((root / "t1" / "workflow.json").read_text(encoding="utf-8"))
    assert state["knowledge_revision"] == "abc123"
    assert state["skills"]["generator"] == [{"name": "generator-skill", "revision": "abc123"}]


def test_knowledge_requires_both_repo_and_revision(source, tmp_path):
    with pytest.raises(ValueError, match="together"):
        workflow.run_ticket(tmp_path / "run", "t1", source,
                            runner=FakeRunner(tmp_path, "t1"), knowledge_repo=tmp_path)


def test_invalid_blind_blocks_before_candidate_is_exposed(source, tmp_path):
    root = tmp_path / "run"
    runner = FakeRunner(root, "t1", blind=lambda: _declaration("Current", amount=1))
    result = workflow.run_ticket(root, "t1", source, runner=runner)
    assert result["status"] == "blocked"
    assert result["reason"] == "validation_failed"
    assert [call["candidate_exists"] for call in runner.calls] == [False, False]
    assert not (root / "t1" / "output").exists()


def test_tampered_checkpoint_blocks_resume_without_sdk_calls(source, tmp_path):
    root = tmp_path / "run"
    state_file = root / "t1" / "workflow.json"

    async def crash_on_compare(cwd, prompt, resume=None, **kwargs):
        if cwd.name == "generator":
            return FakeRunner._result("gen-session", _declaration("Current"))
        if resume is None:
            return FakeRunner._result("rev-session", _declaration("Current"))
        raise RuntimeError("simulated host crash")

    with pytest.raises(RuntimeError):
        workflow.run_ticket(root, "t1", source, runner=crash_on_compare)
    state = json.loads(state_file.read_text(encoding="utf-8"))
    state["pending"] = None
    state["blind"]["amount_total"]["value"] = 1
    state_file.write_text(json.dumps(state), encoding="utf-8")

    runner = FakeRunner(root, "t1")
    result = workflow.run_ticket(root, "t1", source, runner=runner)
    assert result["status"] == "blocked"
    assert result["reason"] == "checkpoint_mismatch"
    assert runner.calls == []


def test_template_drift_blocks_before_write_and_on_reentry(source, tmp_path, monkeypatch):
    from cater.agent_v2 import adapter

    root = tmp_path / "run"
    original = adapter.parts_template_sha256()

    def drift_during_compare():
        return original

    runner = FakeRunner(root, "t1", compare=lambda: _drift_verdict(monkeypatch, adapter, original))
    result = workflow.run_ticket(root, "t1", source, runner=runner)
    assert result["status"] == "blocked"
    assert result["reason"] == "template_changed"
    assert not (root / "t1" / "output").exists()

    monkeypatch.setattr(adapter, "parts_template_sha256", lambda: original)
    root2 = tmp_path / "run2"
    assert workflow.run_ticket(root2, "t1", source, runner=FakeRunner(root2, "t1"))["status"] == "complete"
    monkeypatch.setattr(adapter, "parts_template_sha256", lambda: "f" * 64)
    again = workflow.run_ticket(root2, "t1", source, runner=FakeRunner(root2, "t1"))
    assert again["status"] == "blocked"
    assert again["reason"] == "template_changed"


def _drift_verdict(monkeypatch, adapter, original):
    monkeypatch.setattr(adapter, "parts_template_sha256", lambda: "e" * 64)
    return {"verdict": "pass", "level": "L1", "reason": "matched", "differences": []}


def test_non_xlsx_and_symlink_sources_refused(tmp_path):
    text_file = tmp_path / "notes.txt"
    text_file.write_text("not a workbook", encoding="utf-8")
    with pytest.raises(ValueError, match="XLSX"):
        workflow.run_ticket(tmp_path / "run", "t1", text_file, runner=FakeRunner(tmp_path, "t1"))

    workbook_path = workflow.create_synthetic_parts_workbook(tmp_path / "real.xlsx")
    link = tmp_path / "link.xlsx"
    try:
        link.symlink_to(workbook_path)
    except OSError:
        pytest.skip("symlink creation not permitted")
    with pytest.raises(ValueError, match="symlink"):
        workflow.run_ticket(tmp_path / "run", "t1", link, runner=FakeRunner(tmp_path, "t1"))


def test_cli_init_synthetic_workbook_passes_real_validator(tmp_path):
    path = workflow.create_synthetic_parts_workbook(tmp_path / "cli" / "shipment.xlsx")
    source_before = path.read_bytes()
    with pytest.raises(FileExistsError):
        workflow.create_synthetic_parts_workbook(path)
    assert path.read_bytes() == source_before
    runner = FakeRunner(tmp_path / "run", "cli")
    result = workflow.run_ticket(tmp_path / "run", "cli", path, runner=runner)
    assert result["status"] == "complete"
    verified = validate_parts(path, _declaration("Current"))
    assert verified.destination == {"alpha3": "CAN"}
