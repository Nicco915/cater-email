"""Run every independent P4 audit probe in a fresh subprocess and aggregate.

Each probe is deliberately run with:
  * an empty environment except PATH/HOME (all inherited CATER_* removed);
  * PYTHONPATH pointing at THIS audit worktree's src;
  * a non-existent temporary CATER_ENV_FILE (dotenv-specific probes would opt
    out inside their own temporary cwd, but none of these probes loads dotenv);
  * the installed interpreter supplied by the coordinator.

A probe that *finds* a contract violation exits nonzero; that is expected and
is recorded here as the audit's finding, not as a runner failure. A probe that
crashes without producing parseable JSON is recorded as INCONCLUSIVE with the
tail of its stderr/stdout, never as PASS.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PYTHON = sys.executable
PROBES = [
    ("P4-A1", "probe_01_ambiguous_legacy.py"),
    ("P4-A2", "probe_02_computed_inputs.py"),
    ("P4-A3", "probe_03_version_binding.py"),
    ("P4-A4", "probe_04_batch_trace_gap.py"),
    ("P4-A5", "probe_05_source_scope_hash.py"),
    ("P4-A6", "probe_06_permissions_cleanup.py"),
]


def parse_payload(text: str):
    text = text.strip()
    if not text:
        return None
    for start in (text.rfind("\n["), text.rfind("\n{")):
        if start != -1:
            try:
                return json.loads(text[start + 1:])
            except ValueError:
                continue
    for opener in ("[", "{"):
        index = text.find(opener)
        if index != -1:
            try:
                return json.loads(text[index:])
            except ValueError:
                continue
    try:
        return json.loads(text)
    except ValueError:
        return None


def main() -> int:
    results_dir = HERE / "results"
    results_dir.mkdir(exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="p4-audit-run-"))
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(run_dir),
        "PYTHONPATH": str(REPO / "src"),
        "CATER_ENV_FILE": str(run_dir / "no-such-env-file.env"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    all_results: list[dict] = []
    runs: list[dict] = []
    for probe_id, script in PROBES:
        workdir = run_dir / probe_id
        workdir.mkdir(parents=True, exist_ok=True)
        completed = subprocess.run(
            [PYTHON, str(HERE / script)],
            cwd=str(workdir), env=env, capture_output=True, text=True,
            timeout=900,
        )
        payload = parse_payload(completed.stdout)
        if payload is None:
            payload = [{
                "probe": probe_id,
                "verdict": "INCONCLUSIVE",
                "classification": "runner_error",
                "title": f"{script} produced no parseable JSON result",
                "observed": {
                    "exit": completed.returncode,
                    "stdout_tail": completed.stdout[-2000:],
                    "stderr_tail": completed.stderr[-2000:],
                },
                "generated_at": datetime.now(timezone.utc).isoformat(
                    timespec="seconds"),
            }]
        if isinstance(payload, dict):
            payload = [payload]
        all_results.extend(payload)
        runs.append({
            "probe": probe_id,
            "script": script,
            "exit": completed.returncode,
            "result_count": len(payload),
            "verdicts": [item.get("verdict") for item in payload],
            "stderr_tail": completed.stderr[-500:] if completed.returncode > 2 else "",
        })
        print(f"{probe_id:<7} exit={completed.returncode} "
              f"verdicts={[item.get('verdict') for item in payload]}")
    summary = {
        "audit": "P4 independent (DeepSeek Harness)",
        "candidate": "86738bb5c6af6618b7f0c95b2e908a0ae80d1cd0",
        "base": "d215e54",
        "worktree": str(REPO),
        "branch": "Nicco915/cater-ai-p4-audit",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "environment": {
            "interpreter": PYTHON,
            "python_version": sys.version.split()[0],
            "cwd": str(run_dir),
            "cater_env_file": env["CATER_ENV_FILE"],
            "inherited_cater_vars": "removed",
            "network": "loopback-only synthetic fixture; fake provider; no real services",
        },
        "runs": runs,
        "verdict_counts": {
            verdict: sum(1 for item in all_results if item.get("verdict") == verdict)
            for verdict in ("PASS", "FAIL", "BLOCKED", "INCONCLUSIVE", "INFO")
        },
        "results": all_results,
    }
    (results_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8")
    print(json.dumps({key: summary[key] for key in
                      ("verdict_counts", "runs")}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
