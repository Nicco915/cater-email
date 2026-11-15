"""P4 audit v3 strict runner.

This is an audit-tool repair, not a new business audit. It binds an exact
checkout (resolved full commit + clean tracked tree + actual module import +
source/test tree hashes), runs probes from a versioned manifest, judges raw
observations against fixed required check/case coverage and a successful child
exit, and exits 0 only for a complete all-PASS strict gate.

Exit codes:
  0  complete strict gate PASS (all required probes/checks/cases, stable target)
  1  any probe FAIL/BLOCKED/INCONCLUSIVE, child nonzero/timeout, invalid output,
     coverage missing, raw-integrity failure, or target change during execution
  2  usage/binding/manifest/selection error (no probe executed)
  3  explicitly scoped diagnostic PASS (never acceptance; gate_pass is false)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

V3_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(V3_DIR))
from judge_v3 import judge_payload  # noqa: E402

DEFAULT_PYTHON = "/Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python"
HEX40 = re.compile(r"^[0-9a-f]{40}$")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def git(checkout: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(checkout), *args],
                          capture_output=True, text=True)


def resolve_head(checkout: Path, expected: str) -> tuple[str | None, str | None]:
    """Resolve exactly one commit; no ambiguous prefix assumptions."""
    if not expected or not expected.strip():
        return None, "empty --expected-head"
    resolved = git(checkout, "rev-parse", "--verify", "--quiet",
                   f"{expected.strip()}^{{commit}}")
    if resolved.returncode != 0:
        return None, (f"--expected-head {expected!r} does not resolve to one "
                      "commit in this checkout")
    full = resolved.stdout.strip()
    if not HEX40.match(full):
        return None, f"resolved expected head is not a full commit: {full!r}"
    return full, None


def tree_sha(root: Path) -> str:
    digest = hashlib.sha256()
    if not root.is_dir():
        return "missing:" + str(root)
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        if "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
            continue
        digest.update(str(path.relative_to(root)).encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def capture_binding(checkout: Path, python: str, import_module: str) -> dict:
    head = git(checkout, "rev-parse", "HEAD").stdout.strip()
    branch = git(checkout, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    tracked = git(checkout, "status", "--porcelain",
                  "--untracked-files=no").stdout
    src = checkout / "src"
    tests = checkout / "tests"
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": tempfile.gettempdir(),
        "PYTHONPATH": f"{src}:{tests / 'app'}",
        "CATER_ENV_FILE": str(Path(tempfile.gettempdir())
                              / "p4-v3-no-such.env"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    code = (
        "import importlib,sys\n"
        "m=importlib.import_module(sys.argv[1])\n"
        "print(getattr(m,'__file__',None) or '')\n")
    imported = subprocess.run([python, "-c", code, import_module],
                              capture_output=True, text=True, env=env,
                              cwd=str(checkout))
    module_file = imported.stdout.strip()
    module_path = Path(module_file).resolve() if module_file else None
    module_ok = bool(module_file) and module_path is not None and (
        module_path == src or src in module_path.parents)
    return {
        "head": head,
        "branch": branch,
        "tracked_status": tracked,
        "src_tree_sha256": tree_sha(src),
        "tests_tree_sha256": tree_sha(tests),
        "import_module": import_module,
        "import_exit": imported.returncode,
        "import_file": module_file,
        "import_ok": module_ok,
        "captured_at": now(),
    }


def binding_errors(binding: dict, checkout: Path, expected_full: str) -> list[str]:
    errors = []
    if binding["head"] != expected_full:
        errors.append(
            f"HEAD changed/mismatch: {binding['head']!r} != "
            f"{expected_full!r}")
    if binding["tracked_status"]:
        errors.append("tracked tree is dirty: "
                      + binding["tracked_status"][:1000])
    if not (checkout / "src").is_dir():
        errors.append("checkout has no src directory")
    if not (checkout / "tests" / "app").is_dir():
        errors.append("checkout has no tests/app directory")
    if binding["import_exit"] != 0 or not binding["import_ok"]:
        errors.append(
            f"selected module did not import from checkout src: "
            f"exit={binding['import_exit']} file={binding['import_file']!r}")
    return errors


def read_manifest(path: Path) -> tuple[dict | None, list[str]]:
    errors = []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, [f"manifest unreadable: {type(exc).__name__}: {exc}"]
    if not isinstance(data, dict):
        return None, ["manifest root must be an object"]
    if data.get("schema_version") != 3:
        errors.append("manifest schema_version must be 3")
    import_module = data.get("import_module")
    if not isinstance(import_module, str) or not import_module.strip():
        errors.append("manifest import_module must be a non-empty string")
    probes = data.get("probes")
    if not isinstance(probes, list) or not probes:
        errors.append("manifest probes must be a non-empty list")
        probes = []
    ids, scripts, basenames = set(), set(), set()
    normalized = []
    for index, raw in enumerate(probes):
        if not isinstance(raw, dict):
            errors.append(f"probes[{index}] must be an object")
            continue
        probe_id = str(raw.get("id") or "").strip()
        script = str(raw.get("script") or "").strip()
        checks = raw.get("required_checks")
        cases = raw.get("required_cases", [])
        if not probe_id:
            errors.append(f"probes[{index}].id is empty")
        elif probe_id in ids:
            errors.append(f"duplicate probe id {probe_id!r}")
        else:
            ids.add(probe_id)
        if not script:
            errors.append(f"probes[{index}].script is empty")
        elif script in scripts:
            errors.append(f"duplicate probe script {script!r}")
        else:
            scripts.add(script)
            basename = Path(script).name
            if basename in basenames:
                errors.append(
                    f"duplicate probe script basename {basename!r} makes "
                    "--only ambiguous")
            basenames.add(basename)
        if not isinstance(checks, list) or not checks or not all(
                isinstance(item, str) and item.strip() for item in checks):
            errors.append(
                f"probes[{index}].required_checks must be a non-empty list "
                "of non-empty strings")
            checks = []
        if not isinstance(cases, list) or not all(
                isinstance(item, str) and item.strip() for item in cases):
            errors.append(
                f"probes[{index}].required_cases must be a list of "
                "non-empty strings")
            cases = []
        if len(set(checks)) != len(checks):
            errors.append(f"probes[{index}] duplicate required checks")
        if len(set(cases)) != len(cases):
            errors.append(f"probes[{index}] duplicate required cases")
        if not checks and not cases:
            errors.append(
                f"probes[{index}] must declare required checks or cases")
        script_path = Path(script)
        if not script_path.is_absolute():
            script_path = path.parent / script_path
        if not script_path.is_file():
            errors.append(f"probe script not found: {script_path}")
        normalized.append({
            "id": probe_id,
            "script": script,
            "script_path": str(script_path),
            "required_checks": list(checks),
            "required_cases": list(cases),
        })
    if not normalized:
        errors.append("manifest has no usable probes")
    return ({
        "schema_version": data.get("schema_version"),
        "profile": str(data.get("profile") or path.stem),
        "import_module": import_module,
        "probes": normalized,
    }, errors)


def select_probes(probes: list[dict], only: list[str] | None,
                  mode: str) -> tuple[list[dict] | None, list[str]]:
    if only is None:
        return list(probes), []
    if mode == "strict":
        return None, ["--only is not allowed in strict mode: a subset cannot "
                      "be a complete acceptance gate; use --mode diagnostic"]
    if not only or all(not str(item).strip() for item in only):
        return None, ["--only requires at least one exact probe id"]
    cleaned = [str(item).strip() for item in only if str(item).strip()]
    if len(set(cleaned)) != len(cleaned):
        return None, ["--only contains duplicate selections"]
    by_id = {probe["id"]: probe for probe in probes}
    by_script = {Path(probe["script"]).name: probe for probe in probes}
    selected = []
    for item in cleaned:
        probe = by_id.get(item) or by_script.get(item)
        if probe is None:
            return None, [f"unknown --only selection {item!r}"]
        selected.append(probe)
    if len({probe["id"] for probe in selected}) != len(selected):
        return None, ["--only selects the same probe more than once"]
    return selected, []


def parse_child_stdout(text: str) -> tuple[dict | None, str | None]:
    stripped = (text or "").strip()
    if not stripped:
        return None, "empty stdout"
    decoder = json.JSONDecoder()
    try:
        value, end = decoder.raw_decode(stripped)
    except ValueError as exc:
        return None, f"invalid JSON: {exc}"
    trailing = stripped[end:].strip()
    if trailing:
        return None, f"trailing data after JSON object: {trailing[:80]!r}"
    if not isinstance(value, dict):
        return None, "JSON root is not an object"
    return value, None


def write_verified_raw(path: Path, record: dict, tamper: bool = False) -> tuple[str, str | None]:
    data = json.dumps(record, ensure_ascii=False, sort_keys=True,
                      default=str).encode("utf-8")
    path.write_bytes(data)
    if tamper:
        with path.open("ab") as handle:
            handle.write(b" ")
    reread = path.read_bytes()
    digest = hashlib.sha256(reread).hexdigest()
    original = hashlib.sha256(data).hexdigest()
    if digest != original:
        return digest, f"raw file hash changed on reread: {digest} != {original}"
    try:
        reread_payload = json.loads(reread.decode("utf-8"))
    except ValueError as exc:
        return digest, f"raw file not parseable on reread: {exc}"
    if reread_payload != record:
        return digest, "raw file content changed on reread"
    return digest, None


def run_one(probe: dict, args, cwd: Path, env: dict,
            timeout: int) -> dict:
    started = time.time()
    timed_out = False
    stdout = ""
    stderr = ""
    try:
        completed = subprocess.run(
            [args.python, probe["script_path"]],
            cwd=str(cwd), env=env, capture_output=True, text=True,
            timeout=timeout)
        exit_code = completed.returncode
        stdout = completed.stdout
        stderr = completed.stderr
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = None
        stdout = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        stderr = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
    return {
        "probe": probe["id"],
        "script": probe["script"],
        "exit": exit_code,
        "timed_out": timed_out,
        "duration_seconds": round(time.time() - started, 3),
        "stdout": stdout,
        "stderr": stderr,
        "frozen_at": now(),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkout", required=True)
    parser.add_argument("--expected-head", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--python", default=DEFAULT_PYTHON)
    parser.add_argument("--mode", choices=("strict", "diagnostic"),
                        default="strict")
    parser.add_argument("--only", nargs="*", default=None)
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()

    checkout = Path(args.checkout).expanduser().resolve()
    output = Path(args.output).expanduser()
    if not output.is_absolute():
        output = (V3_DIR / output).resolve()
    if not checkout.is_dir():
        print(json.dumps({"gate_pass": False,
                          "errors": [f"checkout not found: {checkout}"]},
                         ensure_ascii=False, indent=2))
        return 2
    output.mkdir(parents=True, exist_ok=True)
    raw_dir = output / "raw"
    judgement_dir = output / "judgements"
    raw_dir.mkdir(exist_ok=True)
    judgement_dir.mkdir(exist_ok=True)

    expected_full, error = resolve_head(checkout, args.expected_head)
    if error:
        summary = {"gate_pass": False, "acceptance_complete": False,
                   "errors": [error], "generated_at": now()}
        (output / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 2
    manifest_path = Path(args.manifest).resolve()
    manifest_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    manifest, manifest_errors = read_manifest(manifest_path)
    if manifest_errors:
        summary = {"gate_pass": False, "acceptance_complete": False,
                   "errors": manifest_errors, "generated_at": now()}
        (output / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 2
    probes, selection_errors = select_probes(
        manifest["probes"], args.only, args.mode)
    if selection_errors:
        summary = {"gate_pass": False, "acceptance_complete": False,
                   "errors": selection_errors, "generated_at": now()}
        (output / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 2

    binding_before = capture_binding(
        checkout, args.python, manifest["import_module"])
    before_errors = binding_errors(binding_before, checkout, expected_full)
    if before_errors:
        summary = {
            "gate_pass": False, "acceptance_complete": False,
            "errors": before_errors, "binding_before": binding_before,
            "manifest": {"profile": manifest["profile"],
                         "required_probes": [p["id"] for p in manifest["probes"]]},
            "generated_at": now(),
        }
        (output / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 2

    work_root = Path(tempfile.mkdtemp(prefix="p4-v3-run-"))
    records = []
    judgements = []
    target_error = None
    for probe in probes:
        current = capture_binding(checkout, args.python,
                                  manifest["import_module"])
        errors = binding_errors(current, checkout, expected_full)
        if errors:
            target_error = {"probe": probe["id"], "errors": errors,
                            "phase": "before_probe",
                            "binding": current}
            break
        cwd = work_root / probe["id"]
        cwd.mkdir(parents=True, exist_ok=True)
        env = {
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(cwd),
            "PYTHONPATH": (f"{checkout / 'src'}:"
                           f"{checkout / 'tests' / 'app'}:{V3_DIR}:"
                           f"{Path(probe['script_path']).parent}"),
            "CATER_ENV_FILE": str(cwd / "no-such-env-file.env"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "P4_V3_CHECKOUT": str(checkout),
            "P4_V3_EXPECTED_HEAD": expected_full,
            "P4_V3_MANIFEST": str(Path(args.manifest).resolve()),
            "P4_V3_OUTPUT": str(output),
            "P4_V3_PROBE": probe["id"],
            "P4_V3_FIXTURE": str(checkout),
            # Compatibility aliases for historical v2 probe scripts.
            "P4_AUDIT_CHECKOUT": str(checkout),
            "P4_AUDIT_HEAD": expected_full,
            "P4_AUDIT_PYTHON": args.python,
            "P4_AUDIT_WORKDIR": str(cwd),
        }
        record = run_one(probe, args, cwd, env, args.timeout)
        payload, parse_error = parse_child_stdout(record["stdout"])
        record["payload"] = payload
        record["parse_error"] = parse_error
        raw_path = raw_dir / f"{probe['id']}.json"
        tamper = bool(os.environ.get("P4_V3_SELFCHECK_TAMPER_RAW"))
        raw_sha, raw_error = write_verified_raw(raw_path, record, tamper)
        record["raw_sha256"] = raw_sha
        record["raw_integrity_error"] = raw_error
        records.append(record)
        if raw_error:
            target_error = {"probe": probe["id"], "errors": [raw_error],
                            "phase": "raw_integrity"}
            break
        # Judge only from the frozen file reread, never the in-memory claim.
        frozen = json.loads(raw_path.read_text(encoding="utf-8"))
        judgement = judge_payload(
            frozen.get("payload"), {**probe, "probe": probe["id"]},
            {"exit": frozen.get("exit"),
             "timed_out": frozen.get("timed_out"),
             "parse_error": frozen.get("parse_error")})
        judgement["probe"] = probe["id"]
        judgement["raw_sha256"] = raw_sha
        judgements.append(judgement)
        (judgement_dir / f"{probe['id']}.json").write_text(
            json.dumps(judgement, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        after = capture_binding(checkout, args.python,
                                manifest["import_module"])
        after_errors = binding_errors(after, checkout, expected_full)
        if (after["src_tree_sha256"] != current["src_tree_sha256"]
                or after["tests_tree_sha256"] != current["tests_tree_sha256"]):
            after_errors.append("source/test tree changed during probe")
        if after["head"] != current["head"]:
            after_errors.append("HEAD changed during probe")
        if after_errors:
            target_error = {"probe": probe["id"], "errors": after_errors,
                            "phase": "after_probe", "binding": after}
            break

    binding_after = capture_binding(checkout, args.python,
                                    manifest["import_module"])
    final_errors = binding_errors(binding_after, checkout, expected_full)
    if (binding_after["src_tree_sha256"] != binding_before["src_tree_sha256"]
            or binding_after["tests_tree_sha256"]
            != binding_before["tests_tree_sha256"]):
        final_errors.append("source/test tree changed during the gate")
    if binding_after["head"] != binding_before["head"]:
        final_errors.append("HEAD changed during the gate")

    import judge_v3  # noqa: PLC0415
    judge_selfcheck = judge_v3.selfcheck_judge()
    expected_ids = [probe["id"] for probe in manifest["probes"]]
    executed_ids = [item["probe"] for item in judgements]
    required_checks = sum(len(p["required_checks"]) for p in manifest["probes"])
    required_cases = sum(len(p["required_cases"]) for p in manifest["probes"])
    observed_checks = sum(len(j["evidence"]["observed_checks"])
                          for j in judgements)
    observed_cases = sum(len(j["evidence"]["observed_cases"])
                         for j in judgements)
    full_selection = [probe["id"] for probe in probes] == expected_ids
    coverage_complete = (
        full_selection and len(judgements) == len(manifest["probes"])
        and all(j["coverage"]["complete_required_coverage"]
                for j in judgements))
    all_pass = bool(judgements) and all(
        j["verdict"] == "PASS" for j in judgements)
    complete_count = full_selection and len(judgements) == len(expected_ids)
    diagnostic = args.mode == "diagnostic"
    acceptance_complete = (
        not diagnostic and complete_count and coverage_complete
        and all_pass and not final_errors and not target_error
        and judge_selfcheck.get("ok") is True)
    gate_pass = acceptance_complete
    if diagnostic:
        scoped_pass = all_pass and not final_errors and not target_error \
            and judge_selfcheck.get("ok") is True
        exit_code = 3 if scoped_pass else 1
    else:
        exit_code = 0 if gate_pass else 1

    summary = {
        "tool": "P4 audit v3",
        "generated_at": now(),
        "candidate": expected_full,
        "expected_head": expected_full,
        "checkout": str(checkout),
        "branch": binding_before["branch"],
        "profile": manifest["profile"],
        "manifest_path": str(manifest_path),
        "manifest_sha256": manifest_sha,
        "mode": args.mode,
        "diagnostic": diagnostic,
        "diagnostic_scoped_pass": (
            diagnostic and exit_code == 3),
        "acceptance_complete": acceptance_complete,
        "gate_pass": gate_pass,
        "exit_code": exit_code,
        "coverage": {
            "required_probes": expected_ids,
            "selected_probes": [probe["id"] for probe in probes],
            "executed_probes": executed_ids,
            "missing_probes": [item for item in expected_ids
                               if item not in executed_ids],
            "required_checks": required_checks,
            "observed_checks": observed_checks,
            "required_cases": required_cases,
            "observed_cases": observed_cases,
            "full_selection": full_selection,
            "complete_required_coverage": coverage_complete,
        },
        "judge_selfcheck": judge_selfcheck,
        "binding_before": binding_before,
        "binding_after": binding_after,
        "binding_errors_final": final_errors,
        "target_error": target_error,
        "probes": [
            {"probe": item["probe"], "verdict": j["verdict"],
             "reasons": j["reasons"], "raw_sha256": j["raw_sha256"],
             "child_exit": j["child_exit"],
             "child_timed_out": j["child_timed_out"],
             "coverage": j["coverage"]}
            for item, j in zip(records, judgements)
        ],
        "raw_integrity": [
            {"probe": item["probe"], "sha256": item["raw_sha256"],
             "error": item["raw_integrity_error"]}
            for item in records
        ],
    }
    (output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    print(json.dumps({key: summary[key] for key in
                      ("candidate", "profile", "mode", "diagnostic",
                       "acceptance_complete", "gate_pass", "exit_code",
                       "coverage", "judge_selfcheck",
                       "binding_errors_final", "target_error",
                       "probes")}, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
