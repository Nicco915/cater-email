"""P4 v2 independent audit runner (checkout-bound, strict gate).

Usage:
  python run_v2.py --checkout /Users/nz/orca/workspaces/cater/cater-ai-p4 \
      --expected-head 8705e353f1ae71e99e3db407a001a234c4a714b5 \
      --output reviews/p4-independent/v2/results/gate

The default gate exits 0 ONLY when every required probe is PASS and the
checkout was clean/exact before and after execution. Any FAIL/BLOCKED/
INCONCLUSIVE, missing payload, child timeout/nonzero, wrong head, dirty
tracked tree, or selfcheck failure exits nonzero. ``--mode diagnostic`` still
prints the gate and still exits nonzero on failure; it is never a green gate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

V2_DIR = Path(__file__).resolve().parent
AUDIT_ROOT = V2_DIR.parents[1]
PYTHON_DEFAULT = "/Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python"
PROBES = [
    "probe_00_tests.py",
    "probe_01_f1_f3.py",
    "probe_02_f4_f9_f10.py",
    "probe_03_f5_f6.py",
    "probe_04_f7_template.py",
    "probe_05_f8_preview.py",
    "probe_06_f2_e2e.py",
    "probe_07_publication.py",
    "probe_08_security.py",
]
TIMEOUT_SECONDS = 900


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def git(checkout: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(checkout), *args],
                          capture_output=True, text=True)


def head_of(checkout: Path) -> str:
    return git(checkout, "rev-parse", "HEAD").stdout.strip()


def tracked_status(checkout: Path) -> str:
    return git(checkout, "status", "--porcelain", "--untracked-files=no").stdout


def binding(checkout: Path) -> dict:
    return {
        "checkout": str(checkout),
        "head": head_of(checkout),
        "branch": git(checkout, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(),
        "tracked_status": tracked_status(checkout),
        "src": str(checkout / "src"),
        "tests": str(checkout / "tests"),
        "src_present": (checkout / "src" / "cater").is_dir(),
        "tests_present": (checkout / "tests" / "app").is_dir(),
        "python": os.environ.get("P4_AUDIT_PYTHON", PYTHON_DEFAULT),
        "checked_at": now(),
    }


def parse_payload(stdout: str):
    text = (stdout or "").strip()
    if not text:
        return None
    # Probe prints exactly one JSON object/list; find the outermost JSON tail.
    for start in range(len(text)):
        if text[start] in "[{":
            try:
                return json.loads(text[start:])
            except ValueError:
                continue
    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkout", required=True)
    parser.add_argument("--expected-head", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--python", default=PYTHON_DEFAULT)
    parser.add_argument("--mode", choices=("strict", "diagnostic"),
                        default="strict")
    parser.add_argument("--only", nargs="*", default=None)
    parser.add_argument("--timeout", type=int, default=TIMEOUT_SECONDS)
    args = parser.parse_args()

    checkout = Path(args.checkout).expanduser().resolve()
    output = Path(args.output).expanduser()
    if not output.is_absolute():
        output = (AUDIT_ROOT / output).resolve()
    raw_dir = output / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    expected = args.expected_head.strip().lower()
    bind_before = binding(checkout)
    errors = []
    if not bind_before["head"].lower().startswith(expected) or len(expected) < 12:
        errors.append(
            f"checkout head {bind_before['head']!r} does not match "
            f"--expected-head {args.expected_head!r}")
    if bind_before["tracked_status"]:
        errors.append("checkout tracked tree is not clean before execution: "
                      + bind_before["tracked_status"][:1000])
    if not bind_before["src_present"] or not bind_before["tests_present"]:
        errors.append("checkout does not contain src/cater and tests/app")
    (output / "binding.json").write_text(
        json.dumps(bind_before, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    if errors:
        summary = {"gate_pass": False, "errors": errors,
                   "binding": bind_before, "generated_at": now()}
        (output / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 2

    probes = PROBES
    if args.only:
        probes = [p for p in PROBES if p in args.only or Path(p).stem in args.only]
    env_base = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "P4_AUDIT_CHECKOUT": str(checkout),
        "P4_AUDIT_HEAD": bind_before["head"],
        "P4_AUDIT_PYTHON": str(Path(args.python).absolute()),
        "PYTHONPATH": f"{checkout / 'src'}:{checkout / 'tests' / 'app'}:{V2_DIR}",
    }
    work_root = Path(tempfile.mkdtemp(prefix="p4-v2-gate-"))
    runs = []
    for script in probes:
        name = Path(script).stem
        cwd = work_root / name
        cwd.mkdir(parents=True, exist_ok=True)
        env = {**env_base,
               "HOME": str(cwd),
               "CATER_ENV_FILE": str(cwd / "no-such-env-file.env"),
               "P4_AUDIT_WORKDIR": str(cwd)}
        started = time.time()
        try:
            completed = subprocess.run(
                [str(Path(args.python).absolute()), str(V2_DIR / script)],
                cwd=str(cwd), env=env, capture_output=True, text=True,
                timeout=args.timeout)
            exit_code = completed.returncode
            stdout = completed.stdout
            stderr = completed.stderr
            timed_out = False
        except subprocess.TimeoutExpired as exc:
            exit_code = -9
            stdout = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
            stderr = ((exc.stderr or "") if isinstance(exc.stderr, str) else "")
            timed_out = True
        duration = round(time.time() - started, 2)
        payload = parse_payload(stdout)
        raw = {
            "script": script,
            "checkout": str(checkout),
            "head": bind_before["head"],
            "exit": exit_code,
            "timed_out": timed_out,
            "duration_seconds": duration,
            "stdout": stdout,
            "stderr": stderr,
            "payload": payload,
            "frozen_at": now(),
        }
        raw_bytes = json.dumps(raw, ensure_ascii=False, sort_keys=True,
                               default=str).encode("utf-8")
        (raw_dir / f"{name}.json").write_bytes(raw_bytes)
        raw_sha = hashlib.sha256(raw_bytes).hexdigest()
        runs.append({
            "script": script,
            "exit": exit_code,
            "timed_out": timed_out,
            "duration_seconds": duration,
            "raw_file": f"raw/{name}.json",
            "raw_sha256": raw_sha,
            "payload_present": payload is not None,
        })

    # Judging happens only from the frozen files, never from a live claim.
    sys.path.insert(0, str(V2_DIR))
    import judge  # noqa: PLC0415

    judged = []
    for run in runs:
        frozen = json.loads((output / run["raw_file"]).read_text(
            encoding="utf-8"))
        payload = frozen.get("payload")
        if frozen.get("timed_out"):
            verdict = "INCONCLUSIVE"
            failed = ["timeout"]
        elif payload is None:
            verdict = "INCONCLUSIVE"
            failed = ["no parseable result payload"]
        else:
            verdict = judge.verdict_for(payload)
            failed = judge.failed_checks(payload)
        judged.append({
            **run,
            "probe": (payload or {}).get("probe")
            if isinstance(payload, dict) else None,
            "title": (payload or {}).get("title")
            if isinstance(payload, dict) else None,
            "requirement": (payload or {}).get("requirement")
            if isinstance(payload, dict) else None,
            "component": (payload or {}).get("component")
            if isinstance(payload, dict) else None,
            "blocked": (payload or {}).get("blocked")
            if isinstance(payload, dict) else None,
            "verdict": verdict,
            "failed_checks": failed,
        })
    selfcheck = judge.selfcheck()
    bind_after = binding(checkout)
    stable = (bind_after["head"] == bind_before["head"]
              and bind_after["tracked_status"] == "")
    all_pass = all(item["verdict"] == "PASS" for item in judged)
    gate_pass = bool(all_pass and selfcheck.get("ok") and stable
                     and len(judged) == len(probes))
    summary = {
        "audit": "P4 independent re-audit v2",
        "candidate": bind_before["head"],
        "expected_head": args.expected_head,
        "checkout": str(checkout),
        "branch": bind_before["branch"],
        "audit_worktree": str(AUDIT_ROOT),
        "mode": args.mode,
        "diagnostic_not_a_green_gate": args.mode == "diagnostic",
        "binding_before": bind_before,
        "binding_after": bind_after,
        "binding_stable": stable,
        "selfcheck": selfcheck,
        "probes": judged,
        "counts": {
            verdict: sum(1 for item in judged if item["verdict"] == verdict)
            for verdict in ("PASS", "FAIL", "BLOCKED", "INCONCLUSIVE")
        },
        "gate_pass": gate_pass,
        "generated_at": now(),
    }
    (output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8")
    print(json.dumps({
        "candidate": summary["candidate"],
        "branch": summary["branch"],
        "binding_stable": stable,
        "selfcheck_ok": selfcheck.get("ok"),
        "counts": summary["counts"],
        "gate_pass": gate_pass,
        "probes": [
            {"probe": item.get("probe") or item["script"],
             "verdict": item["verdict"],
             "failed": item["failed_checks"],
             "title": item.get("title")}
            for item in judged
        ],
    }, ensure_ascii=False, indent=2))
    shutil.rmtree(work_root, ignore_errors=True)
    return 0 if gate_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
