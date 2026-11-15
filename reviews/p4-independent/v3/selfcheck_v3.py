"""Subprocess-level selfchecks for the v3 runner.

Uses tiny synthetic git fixture checkouts and stub probes only (no app code,
runtime, credentials, network or commercial data). Each case invokes the real
`run_v3.py` subprocess and asserts the actual exit code plus machine-readable
gate/acceptance/coverage/probe states.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

V3_DIR = Path(__file__).resolve().parent
RUNNER = V3_DIR / "run_v3.py"
PYTHON = sys.executable
ROOT = Path(tempfile.mkdtemp(prefix="p4-v3-selfcheck-"))
RESULTS: list[dict] = []


def git(fixture: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(fixture), *args],
                          capture_output=True, text=True)


def make_fixture(name: str) -> tuple[Path, str]:
    fixture = ROOT / name
    (fixture / "src").mkdir(parents=True)
    (fixture / "tests" / "app").mkdir(parents=True)
    (fixture / "src" / "stubmod.py").write_text(
        "VALUE = 'stub'\n", encoding="utf-8")
    (fixture / "tests" / "app" / ".keep").write_text("keep\n", encoding="utf-8")
    git(fixture, "init", "-q")
    git(fixture, "config", "user.email", "selfcheck@example.com")
    git(fixture, "config", "user.name", "Selfcheck")
    git(fixture, "add", "-A")
    commit = git(fixture, "commit", "-qm", "init")
    if commit.returncode != 0:
        raise RuntimeError(f"fixture commit failed: {commit.stderr}")
    return fixture, git(fixture, "rev-parse", "HEAD").stdout.strip()


def write_probe(directory: Path, name: str, body: str) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.py"
    path.write_text(body, encoding="utf-8")
    return f"probes/{path.name}"


def payload_body(probe: str, *, cases=None, checks=None, exit_code=0,
                 mutate_source=False, mutate_head=False, trailing=False,
                 no_json=False, exception=False, timeout=False,
                 signal_exit=False) -> str:
    cases = {"c1": "PASS"} if cases is None else cases
    checks = {"ok": True} if checks is None else checks
    lines = [
        "import json, os, signal, subprocess, sys, time",
        f"payload = {repr({'probe': probe, 'cases': cases, 'checks': checks})}",
        "fixture = os.environ.get('P4_V3_FIXTURE', '')",
    ]
    if mutate_source:
        lines += [
            "open(os.path.join(fixture, 'src', 'stubmod.py'), 'a').write('\\nMUTATED = True\\n')",
        ]
    if mutate_head:
        lines += [
            "open(os.path.join(fixture, 'src', 'stubmod.py'), 'a').write('\\nCOMMITTED = True\\n')",
            "subprocess.run(['git', '-C', fixture, '-c', 'user.email=s@x', '-c', 'user.name=s', 'commit', '-am', 'mutated'], check=False, capture_output=True)",
        ]
    if no_json:
        lines += ["print('this is not JSON')"]
    else:
        lines += ["print(json.dumps(payload, ensure_ascii=False))"]
    if trailing:
        lines += ["print('TRAILING GARBAGE')"]
    if exception:
        lines += ["raise RuntimeError('synthetic child exception')"]
    if timeout:
        lines += ["time.sleep(5)"]
    if signal_exit:
        lines += ["os.kill(os.getpid(), signal.SIGTERM)"]
    if exit_code is not None:
        lines += [f"sys.exit({exit_code})"]
    return "\n".join(lines) + "\n"


def make_manifest(root: Path, probes: list[dict], *,
                  import_module="stubmod") -> Path:
    path = root / "manifest.json"
    path.write_text(json.dumps({
        "schema_version": 3, "profile": "selfcheck",
        "import_module": import_module, "probes": probes}, ensure_ascii=False,
        indent=2) + "\n", encoding="utf-8")
    return path


def run_case(name: str, *, probes: list[dict], expected_exit: int,
             args_extra: list[str] | None = None,
             env_extra: dict | None = None,
             expected_probe_verdicts: dict | None = None,
             expect_gate: bool | None = None,
             expect_acceptance: bool | None = None,
             expect_diagnostic_pass: bool | None = None,
             expect_missing_probes: list[str] | None = None,
             expect_raw_error: bool = False,
             expect_summary: bool = True,
             expect_no_probe: bool = False,
             wrong_head: bool = False,
             checkout_override: str | None = None,
             fixture_mutation: str | None = None,
             timeout: int = 30) -> dict:
    root = ROOT / name
    root.mkdir(parents=True, exist_ok=True)
    fixture, head = make_fixture(name)
    if fixture_mutation == "dirty_before":
        (fixture / "src" / "stubmod.py").write_text(
            "VALUE = 'dirty'\n", encoding="utf-8")
    relative_probes = []
    for item in probes:
        script = write_probe(
            root / "probes", item["name"], payload_body(
                item.get("payload_probe") or item["id"],
                cases=item.get("cases"),
                checks=item.get("checks"),
                exit_code=item.get("exit_code"),
                mutate_source=item.get("mutate_source", False),
                mutate_head=item.get("mutate_head", False),
                trailing=item.get("trailing", False),
                no_json=item.get("no_json", False),
                exception=item.get("exception", False),
                timeout=item.get("timeout", False),
                signal_exit=item.get("signal_exit", False)))
        relative_probes.append({
            "id": item["id"], "script": script,
            "required_checks": item.get("required_checks", ["ok"]),
            "required_cases": item.get("required_cases", ["c1"]),
        })
    manifest = make_manifest(root, relative_probes)
    output = root / "out"
    env = {**os.environ,
           "PYTHONDONTWRITEBYTECODE": "1",
           "CATER_ENV_FILE": str(root / "no-such.env")}
    if env_extra:
        env.update(env_extra)
    command = [
        PYTHON, str(RUNNER),
        "--checkout", checkout_override or str(fixture),
        "--expected-head", ("deadbeef" * 5) if wrong_head else head,
        "--manifest", str(manifest), "--output", str(output),
        "--python", PYTHON, "--timeout", str(timeout),
    ]
    command.extend(args_extra or [])
    completed = subprocess.run(command, capture_output=True, text=True,
                               env=env, cwd=str(root), timeout=120)
    summary_path = output / "summary.json"
    summary = None
    if summary_path.is_file():
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
        except ValueError:
            summary = {"parse_error": "summary invalid"}
    checks = {
        "exit_code": completed.returncode == expected_exit,
    }
    if expect_summary:
        checks["summary_present"] = summary is not None
    if expect_no_probe:
        raw_files = list((output / "raw").glob("*")) if (output / "raw").is_dir() else []
        checks["no_probe_started"] = not raw_files
    if summary is not None:
        if expect_gate is not None:
            checks["gate_pass"] = summary.get("gate_pass") is expect_gate
        if expect_acceptance is not None:
            checks["acceptance_complete"] = (
                summary.get("acceptance_complete") is expect_acceptance)
        if expect_diagnostic_pass is not None:
            checks["diagnostic_scoped_pass"] = (
                summary.get("diagnostic_scoped_pass") is expect_diagnostic_pass)
        if expect_missing_probes is not None:
            checks["missing_probes"] = (
                summary.get("coverage", {}).get("missing_probes")
                == expect_missing_probes)
        if expected_probe_verdicts is not None:
            actual = {item.get("probe"): item.get("verdict")
                      for item in summary.get("probes", [])}
            checks["probe_verdicts"] = (
                all(actual.get(key) == value
                    for key, value in expected_probe_verdicts.items()))
        if expect_raw_error:
            checks["raw_error_recorded"] = any(
                item.get("error") for item in summary.get("raw_integrity", []))
    result = {
        "case": name,
        "expected_exit": expected_exit,
        "actual_exit": completed.returncode,
        "checks": checks,
        "passed": all(checks.values()),
        "stderr_tail": completed.stderr[-800:],
        "stdout_tail": completed.stdout[-800:],
        "summary": summary,
    }
    RESULTS.append(result)
    return result


def main() -> int:
    # Full positive control: two independent PASS probes, exact head, clean tree.
    run_case(
        "full_positive", probes=[
            {"name": "pass_a", "id": "S-PASS-A"},
            {"name": "pass_b", "id": "S-PASS-B"},
        ], expected_exit=0, expect_gate=True, expect_acceptance=True,
        expected_probe_verdicts={"S-PASS-A": "PASS", "S-PASS-B": "PASS"})

    # Failed child with a valid PASS payload must fail.
    run_case(
        "pass_payload_exit7", probes=[
            {"name": "pass_exit7", "id": "S-EXIT7", "exit_code": 7}],
        expected_exit=1, expect_gate=False, expect_acceptance=False,
        expected_probe_verdicts={"S-EXIT7": "FAIL"})
    run_case(
        "pass_payload_signal", probes=[
            {"name": "pass_signal", "id": "S-SIGNAL", "signal_exit": True}],
        expected_exit=1, expect_gate=False, expect_acceptance=False,
        expected_probe_verdicts={"S-SIGNAL": "FAIL"})
    run_case(
        "pass_payload_exception", probes=[
            {"name": "pass_exception", "id": "S-EXC", "exception": True}],
        expected_exit=1, expect_gate=False, expect_acceptance=False,
        expected_probe_verdicts={"S-EXC": "FAIL"})
    run_case(
        "timeout", probes=[
            {"name": "pass_timeout", "id": "S-TIMEOUT", "timeout": True}],
        expected_exit=1, expect_gate=False, expect_acceptance=False,
        expected_probe_verdicts={"S-TIMEOUT": "FAIL"}, timeout=1)

    # Output/coverage integrity.
    run_case(
        "no_json", probes=[{"name": "no_json", "id": "S-NOJSON",
                            "no_json": True}],
        expected_exit=1, expect_gate=False, expect_acceptance=False)
    run_case(
        "trailing_garbage", probes=[
            {"name": "trailing", "id": "S-TRAIL", "trailing": True}],
        expected_exit=1, expect_gate=False, expect_acceptance=False)
    run_case(
        "missing_required_check", probes=[
            {"name": "missing_check", "id": "S-MISSC",
             "required_checks": ["ok", "no_write"],
             "checks": {"ok": True}}],
        expected_exit=1, expect_gate=False, expect_acceptance=False)
    run_case(
        "required_case_partial", probes=[
            {"name": "partial_case", "id": "S-PARTC",
             "cases": {"c1": "PASS"},
             "required_cases": ["c1", "c2"]}],
        expected_exit=1, expect_gate=False, expect_acceptance=False)
    run_case(
        "false_required_check", probes=[
            {"name": "false_check", "id": "S-FALSEC",
             "checks": {"ok": False}}],
        expected_exit=1, expect_gate=False, expect_acceptance=False,
        expected_probe_verdicts={"S-FALSEC": "FAIL"})
    run_case(
        "refusal_plus_unauthorized_write", probes=[
            {"name": "refusal_write", "id": "S-REFWRITE",
             "checks": {"rejected": True, "no_write": False},
             "required_checks": ["rejected", "no_write"]}],
        expected_exit=1, expect_gate=False, expect_acceptance=False,
        expected_probe_verdicts={"S-REFWRITE": "FAIL"})
    run_case(
        "refusal_missing_no_write", probes=[
            {"name": "refusal_missing", "id": "S-REFMISS",
             "checks": {"rejected": True},
             "required_checks": ["rejected", "no_write"]}],
        expected_exit=1, expect_gate=False, expect_acceptance=False,
        expected_probe_verdicts={"S-REFMISS": "INCONCLUSIVE"})
    run_case(
        "wrong_result_probe", probes=[
            {"name": "wrong_probe", "id": "S-RIGHT",
             "payload_probe": "S-WRONG", "checks": {"ok": True}}],
        expected_exit=1, expect_gate=False, expect_acceptance=False,
        expected_probe_verdicts={"S-RIGHT": "FAIL"})
    run_case(
        "raw_tamper", probes=[
            {"name": "pass_a", "id": "S-PASS-A"}],
        expected_exit=1, expect_gate=False, expect_acceptance=False,
        env_extra={"P4_V3_SELFCHECK_TAMPER_RAW": "1"},
        expect_raw_error=True)

    # Target mutation during execution.
    run_case(
        "source_changed_during_probe", probes=[
            {"name": "mutate_source", "id": "S-MUTSRC",
             "mutate_source": True}],
        expected_exit=1, expect_gate=False, expect_acceptance=False)
    run_case(
        "head_changed_during_probe", probes=[
            {"name": "mutate_head", "id": "S-MUTHEAD",
             "mutate_head": True}],
        expected_exit=1, expect_gate=False, expect_acceptance=False)
    run_case(
        "dirty_before_start", probes=[
            {"name": "pass_a", "id": "S-DIRTY"}],
        expected_exit=2, expect_gate=False, expect_acceptance=False,
        fixture_mutation="dirty_before", expect_no_probe=True)

    # Binding/selection/manifest errors must be exit 2 with no probes.
    run_case(
        "wrong_head", probes=[
            {"name": "pass_a", "id": "S-WRONGHEAD"}],
        expected_exit=2, expect_gate=False, expect_acceptance=False,
        wrong_head=True, expect_no_probe=True)
    run_case(
        "wrong_checkout", probes=[
            {"name": "pass_a", "id": "S-WRONGCO"}],
        expected_exit=2, expect_gate=False, expect_acceptance=False,
        checkout_override=str(ROOT / "does-not-exist"), expect_summary=False)
    run_case(
        "strict_only_rejected", probes=[
            {"name": "pass_a", "id": "S-ONLY-A"},
            {"name": "pass_b", "id": "S-ONLY-B"}],
        expected_exit=2, expect_gate=False, expect_acceptance=False,
        args_extra=["--only", "S-ONLY-A"], expect_no_probe=True)
    run_case(
        "diagnostic_unknown_only", probes=[
            {"name": "pass_a", "id": "S-UNKNOWN"}],
        expected_exit=2, expect_gate=False, expect_acceptance=False,
        args_extra=["--mode", "diagnostic", "--only", "S-NOT-THERE"],
        expect_no_probe=True)
    run_case(
        "diagnostic_empty_only", probes=[
            {"name": "pass_a", "id": "S-EMPTY"}],
        expected_exit=2, expect_gate=False, expect_acceptance=False,
        args_extra=["--mode", "diagnostic", "--only"], expect_no_probe=True)

    # Explicitly scoped diagnostic: one of two probes, pass, exit 3, never
    # acceptance or a green complete gate.
    run_case(
        "diagnostic_subset_pass", probes=[
            {"name": "pass_a", "id": "S-SUB-A"},
            {"name": "pass_b", "id": "S-SUB-B"}],
        expected_exit=3, expect_gate=False, expect_acceptance=False,
        expect_diagnostic_pass=True,
        expect_missing_probes=["S-SUB-B"],
        args_extra=["--mode", "diagnostic", "--only", "S-SUB-A"])

    # Empty/duplicate manifest and duplicate --only selection.
    duplicate_root = ROOT / "duplicate_manifest"
    duplicate_root.mkdir(parents=True)
    fixture, head = make_fixture("duplicate_manifest_fixture")
    dup_manifest = duplicate_root / "manifest.json"
    dup_manifest.write_text(json.dumps({
        "schema_version": 3, "profile": "duplicate",
        "import_module": "stubmod",
        "probes": [
            {"id": "S-DUP", "script": "probes/a.py",
             "required_checks": ["ok"], "required_cases": []},
            {"id": "S-DUP", "script": "probes/b.py",
             "required_checks": ["ok"], "required_cases": []},
        ]}), encoding="utf-8")
    completed = subprocess.run([
        PYTHON, str(RUNNER), "--checkout", str(fixture),
        "--expected-head", head, "--manifest", str(dup_manifest),
        "--output", str(duplicate_root / "out"), "--python", PYTHON],
        capture_output=True, text=True,
        env={**os.environ, "CATER_ENV_FILE": str(duplicate_root / "no.env")})
    result = {"case": "duplicate_manifest_ids", "expected_exit": 2,
              "actual_exit": completed.returncode,
              "checks": {"exit_code": completed.returncode == 2},
              "passed": completed.returncode == 2}
    RESULTS.append(result)

    root = ROOT / "empty_manifest"
    root.mkdir(parents=True)
    fixture, head = make_fixture("empty_manifest_fixture")
    empty_manifest = root / "manifest.json"
    empty_manifest.write_text(json.dumps({
        "schema_version": 3, "profile": "empty",
        "import_module": "stubmod", "probes": []}), encoding="utf-8")
    completed = subprocess.run([
        PYTHON, str(RUNNER), "--checkout", str(fixture),
        "--expected-head", head, "--manifest", str(empty_manifest),
        "--output", str(root / "out"), "--python", PYTHON],
        capture_output=True, text=True, env={**os.environ,
                                            "CATER_ENV_FILE": str(root / "no.env")})
    result = {"case": "empty_manifest", "expected_exit": 2,
              "actual_exit": completed.returncode,
              "checks": {"exit_code": completed.returncode == 2},
              "passed": completed.returncode == 2}
    RESULTS.append(result)
    run_case(
        "duplicate_only_selection", probes=[
            {"name": "pass_a", "id": "S-DUP-A"},
            {"name": "pass_b", "id": "S-DUP-B"}],
        expected_exit=2, expect_gate=False, expect_acceptance=False,
        args_extra=["--mode", "diagnostic", "--only", "S-DUP-A", "S-DUP-A"])

    checks_ok = all(item["passed"] for item in RESULTS)
    summary = {
        "tool": "P4 audit v3 selfcheck",
        "generated_at": __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc).isoformat(timespec="seconds"),
        "runner": str(RUNNER),
        "python": PYTHON,
        "fixture_root": str(ROOT),
        "cases": RESULTS,
        "case_count": len(RESULTS),
        "passed": checks_ok,
    }
    results_dir = V3_DIR / "results"
    results_dir.mkdir(exist_ok=True)
    (results_dir / "selfcheck.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    print(json.dumps({
        "passed": checks_ok,
        "case_count": len(RESULTS),
        "cases": [{"case": item["case"], "passed": item["passed"],
                   "expected_exit": item["expected_exit"],
                   "actual_exit": item["actual_exit"],
                   "failed_checks": [name for name, ok in item["checks"].items()
                                     if not ok]}
                  for item in RESULTS],
    }, ensure_ascii=False, indent=2))
    return 0 if checks_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
