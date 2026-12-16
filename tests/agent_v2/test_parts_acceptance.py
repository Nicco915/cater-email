"""Synthetic workbook acceptance cases for the P1 parts pipeline."""

import json
import shutil
import subprocess
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook

from cater.agent_v2.adapter import write_parts
from cater.agent_v2.validator import compare_parts, validate_parts
from cater.core.ooxml_writer import sheet_path


@pytest.fixture
def parts_source(tmp_path):
    workbook = Workbook()
    workbook.active.title = "Current"
    current = workbook.active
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
    submissions = []
    for sheet in (current, archived):
        def evidence(address, value):
            sheet[address] = value
            return {"value": value, "evidence": {
                "file_id": "f1", "sheet": sheet.title, "cell": address, "raw": value,
            }}

        declaration = {}
        for index, (field, (address, value)) in enumerate(summary.items(), 1):
            sheet[f"A{index}"] = field
            declaration[field] = evidence(address, value)
        sheet.append(columns)
        declaration["lines"] = [
            {field: evidence(f"{column}{index}", value)
             for field, column, value in zip(columns, "ABCDEFGH", row)}
            for index, row in enumerate(rows, 9)
        ]
        submissions.append(declaration)
    source = tmp_path / "synthetic-parts.xlsx"
    workbook.save(source)
    workbook.close()
    return source, *submissions


def assert_ledger(path):
    workbook = load_workbook(path)
    try:
        assert workbook.sheetnames == ["导入模板"]
        sheet = workbook.active
        assert (sheet["B6"].value, sheet["B7"].value) == ("000123", "000456")
        assert (sheet["T6"].value, sheet["T7"].value) == ("0012345678", "0087654321")
        assert (sheet["M6"].value, sheet["M7"].value) == ("CHN", "USA")
        assert (sheet["N6"].value, sheet["N7"].value) == ("CAN", "CAN")
        assert (sheet["G6"].value, sheet["G7"].value) == ("USD", "USD")
        assert (sheet["J6"].value, sheet["J7"].value) == (4, 2.25)
        assert (sheet["K6"].value, sheet["L6"].value) == (8, 2)
        assert (sheet["U6"].value, sheet["V6"].value) == ("合成配件甲", "1|钢")
        assert sheet["AA6"].value == "SYN-P1-001"
        assert sheet["AA7"].value is None
        assert (sheet["D6"].value, sheet["D7"].value) == (2, 3)
        assert sum(Decimal(str(sheet[f"H{row}"].value)) * sheet[f"D{row}"].value
                   for row in (6, 7)) == Decimal("34.25")
        assert all(cell.data_type != "e" for row in sheet.iter_rows() for cell in row)
        assert sheet["B8"].value is None
    finally:
        workbook.close()
    template = Path(__file__).resolve().parents[2] / "templates" / "parts_ledger.xlsx"
    with ZipFile(template) as expected, ZipFile(path) as actual:
        target = sheet_path(expected, "导入模板")
        assert set(actual.namelist()) == set(expected.namelist())
        for member in expected.namelist():
            if member != target:
                assert actual.read(member) == expected.read(member)


def test_parts_acceptance_round_trip(parts_source, tmp_path):
    source, declaration, _ = parts_source
    verified = validate_parts(source, declaration)
    compare_parts(verified, deepcopy(declaration))
    assert_ledger(write_parts(verified, tmp_path / "result"))


def test_wrong_page_passes_math_but_fails_blind_review(parts_source):
    source, independent, stale = parts_source
    verified = validate_parts(source, stale)
    with pytest.raises(ValueError, match="different source coordinates"):
        compare_parts(verified, independent)


def test_changed_source_fails_before_publication(parts_source, tmp_path):
    source, declaration, _ = parts_source
    verified = validate_parts(source, declaration)
    workbook = load_workbook(source)
    workbook.active["B2"] = "France"
    workbook.save(source)
    workbook.close()
    output = tmp_path / "result"
    with pytest.raises(ValueError, match="source changed"):
        write_parts(verified, output)
    assert not list(output.iterdir())


def test_ambiguous_congo_stops_even_when_evidence_matches(parts_source):
    source, declaration, _ = parts_source
    workbook = load_workbook(source)
    workbook.active["B2"] = "Congo"
    workbook.save(source)
    workbook.close()
    declaration["destination"]["value"] = "Congo"
    declaration["destination"]["evidence"]["raw"] = "Congo"
    with pytest.raises(ValueError, match="explicit country confirmation"):
        validate_parts(source, declaration)


@pytest.mark.parametrize("mutation", ["price", "missing_row", "duplicate_row"])
def test_program_rejects_inconsistent_claims(parts_source, mutation):
    source, declaration, _ = parts_source
    lines = declaration["lines"]
    if mutation == "price":
        lines[0]["unit_price"]["value"] = 12
    elif mutation == "missing_row":
        lines.pop()
    else:
        lines.append(deepcopy(lines[0]))
    with pytest.raises(ValueError):
        validate_parts(source, declaration)


_EXTRACT_SYNTHETIC = """
import json
from pathlib import Path
from openpyxl import load_workbook

assert not Path("/candidate/result.json").exists()
workbook = load_workbook("/input/shipment.xlsx")
sheet = workbook["Prior copy"] if use_archive else next(
    page for page in workbook if page.sheet_state == "visible")

def field(cell):
    return {"value": cell.value, "evidence": {
        "file_id": "f1", "sheet": sheet.title, "cell": cell.coordinate, "raw": cell.value,
    }}

result = {name.value: field(value) for name, value in sheet["A1:B7"]}
headers = [cell.value for cell in sheet[8]]
result["lines"] = [
    {name: field(cell) for name, cell in zip(headers, row)}
    for row in sheet.iter_rows(min_row=9) if row[0].value is not None
]
print(json.dumps(result))
"""


@pytest.fixture
def approved_skills(tmp_path):
    repo = tmp_path / "approved-knowledge"
    skills = Path(__file__).resolve().parents[2] / "src" / "cater" / "agent_v2" / "skills"
    shutil.copytree(skills, repo / "src" / "cater" / "agent_v2" / "skills")
    git = ["git", "-C", str(repo), "-c", "user.name=Synthetic Review",
           "-c", "user.email=review@example.invalid", "-c", "commit.gpgsign=false",
           "-c", f"core.hooksPath={repo / 'disabled-hooks'}"]
    subprocess.run([*git, "init", "-q"], check=True, capture_output=True)
    subprocess.run([*git, "add", "src"], check=True, capture_output=True)
    subprocess.run([*git, "commit", "-qm", "Approve synthetic P1 skill snapshot"],
                   check=True, capture_output=True)
    revision = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    return repo, revision, git


def test_workflow_retrieves_approved_skills_by_role(parts_source, tmp_path, approved_skills):
    from cater.agent_v2.workflow import run_ticket

    repo, revision, _ = approved_skills
    source, declaration, _ = parts_source
    prompts = []

    async def scripted_sdk(cwd, prompt, resume=None, **kwargs):
        prompts.append(prompt)
        content = declaration if resume is None else {
            "verdict": "pass", "level": "L1", "reason": "Evidence matched", "differences": [],
        }
        return {
            "session_id": resume or f"synthetic-session-{len(prompts)}",
            "text": json.dumps(content), "usage": {"input_tokens": 1, "output_tokens": 1},
            "observed_responses": 1,
        }

    root = tmp_path / "runtime"
    outcome = run_ticket(root, "knowledge-integration", source, runner=scripted_sdk,
                         knowledge_repo=repo, knowledge_revision=revision)
    assert outcome["status"] == "complete"
    assert all(revision in prompt for prompt in prompts[:2])
    state_path = root / "knowledge-integration" / "workflow.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["knowledge_revision"] == revision
    names = {role: {item["name"] for item in entries}
             for role, entries in state["skills"].items()}
    assert len(names["generator"] - names["reviewer"]) == 1
    assert len(names["reviewer"] - names["generator"]) == 1


def test_approved_pin_ignores_git_replace_ref(approved_skills):
    from cater.agent_v2.knowledge import search_skills

    repo, revision, git = approved_skills
    originally_approved = search_skills(repo, revision, "generator")
    for skill in repo.glob("src/cater/agent_v2/skills/*/SKILL.md"):
        with skill.open("a", encoding="utf-8") as document:
            document.write("\nSynthetic replacement ref content.\n")
    subprocess.run([*git, "commit", "-qam", "Create a synthetic replacement"],
                   check=True, capture_output=True)
    replacement = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    subprocess.run([*git, "replace", revision, replacement], check=True, capture_output=True)
    assert search_skills(repo, revision, "generator") == originally_approved


def test_interrupted_candidate_write_can_retry(tmp_path, monkeypatch):
    from cater.agent_v2 import knowledge

    candidate = {
        "name": "Synthetic row guard", "summary": "Check the synthetic item identifier",
        "content": "Walk the example rows and record each identifier.",
        "purpose": "Exercise the candidate archive", "boundary": "Synthetic rows only",
        "dependencies": [], "sample": "SYN-P1-ROW", "tests": "Check the example row",
    }
    with pytest.raises(knowledge.KnowledgeError, match="absolute path"):
        knowledge.submit_candidate(tmp_path, "ticket-a",
                                   {**candidate, "sample": "/synthetic-volume/input"})
    original_replace = knowledge.os.replace

    def fail_publish(src, dst):
        if Path(dst).name == "candidate.json":
            raise OSError("simulated interruption before final rename")
        return original_replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(knowledge.os, "replace", fail_publish)
        with pytest.raises(OSError, match="simulated interruption"):
            knowledge.submit_candidate(tmp_path, "ticket-a", candidate)
    assert not knowledge.list_candidates(tmp_path, "ticket-a")
    saved = knowledge.submit_candidate(tmp_path, "ticket-a", candidate)
    assert knowledge.read_candidate(tmp_path, "ticket-a", saved["id"])["sample"] == "SYN-P1-ROW"
    assert not knowledge.list_candidates(tmp_path, "ticket-b")


@pytest.mark.parametrize("scenario", ["ledger", "wrong-page", "compare-mismatch"])
def test_workflow_acceptance_with_docker(parts_source, tmp_path, scenario):
    from cater.agent_v2.sandbox import IMAGE
    from cater.agent_v2.workflow import run_ticket

    try:
        probe = subprocess.run(["docker", "image", "inspect", IMAGE],
                               capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("requires Docker")
    if probe.returncode:
        pytest.skip(f"requires Docker image {IMAGE}")

    source, _, _ = parts_source
    calls = []

    async def scripted_sdk(cwd, prompt, resume=None, run_python=None, api_key=None, **kwargs):
        calls.append((cwd, resume))
        if resume is None:
            use_archive = scenario != "ledger" and len(calls) == 1
            result = run_python(f"use_archive = {use_archive!r}\n" + _EXTRACT_SYNTHETIC)
            assert result["ok"], result
            text = result["output"]
        else:
            result = run_python(
                'from pathlib import Path\n'
                'print(Path("/candidate/result.json").read_text())\n'
            )
            assert result["ok"], result
            declaration = json.loads(result["output"])
            invoice_source = declaration["invoice_no"]["evidence"]["sheet"]
            rejected = scenario == "wrong-page" and invoice_source != "Current"
            text = json.dumps({
                "verdict": "reject" if rejected else "pass",
                "level": "L1",
                "reason": "Prior copy is hidden" if rejected else "Checked visible facts",
                "differences": ["invoice_no.evidence.sheet"] if rejected else [],
            })
        return {
            "session_id": resume or f"synthetic-session-{len(calls)}",
            "text": text, "usage": {"input_tokens": 1, "output_tokens": 1},
            "observed_responses": 1, "tool_calls": [], "tool_errors": [],
        }

    root = tmp_path / "runtime"
    outcome = run_ticket(root, "synthetic-p1", source, runner=scripted_sdk)
    assert calls[0][0] != calls[1][0]
    assert calls[0][1] is None and calls[1][1] is None
    assert len(calls) == 3
    assert calls[2] == (calls[1][0], "synthetic-session-2")
    ledgers = [path for path in root.rglob("*.xlsx")
               if path.name not in (source.name, "shipment.xlsx")]
    if scenario != "ledger":
        assert outcome["status"] == "blocked"
        assert outcome["reason"] == (
            "review_rejected" if scenario == "wrong-page" else "comparison_mismatch")
        assert ledgers == []
    else:
        assert outcome["status"] == "complete"
        assert len(ledgers) == 1
        assert_ledger(ledgers[0])
