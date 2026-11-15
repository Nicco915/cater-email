"""P4 v2 probe 00 — reproduce the author's test-count claims on the exact
selected checkout, without commercial fixtures.

Runs only the changed-boundary P4/rework/migration tests plus the application
suite (which does not need commercial input/database files). The full core
suite is deliberately not repeated here; its commercial-fixture failures are
not P4 evidence.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_lib as lib  # noqa: E402

TARGETED = [
    "tests/app/test_p4_rework1.py",
    "tests/app/test_p4_review_trace.py",
    "tests/app/test_migrations.py",
]


def pytest_env(cwd: Path) -> dict:
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(cwd),
        "PYTHONPATH": f"{lib.CHECKOUT / 'src'}:{lib.CHECKOUT / 'tests' / 'app'}",
        # No CATER_ENV_FILE here: dotenv tests create their own temporary cwd
        # and must be allowed to read their own .env. All inherited CATER_*
        # variables are already removed by constructing this env from scratch.
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def run_pytest(cwd: Path, args: list[str], timeout: int = 600) -> dict:
    cwd.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        [lib.PYTHON, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider",
         *args],
        cwd=str(cwd), env=pytest_env(cwd), capture_output=True, text=True,
        timeout=timeout)
    return {"exit": completed.returncode, "stdout": completed.stdout,
            "stderr": completed.stderr}


def skip_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines()
            if line.strip().startswith("SKIPPED")]


def counts(text: str) -> dict:
    tail = text.strip().splitlines()[-1] if text.strip() else ""
    numbers = {}
    for match in re.finditer(r"(\d+) (passed|failed|skipped|error|errors)", tail):
        numbers[match.group(2)] = int(match.group(1))
    numbers["tail"] = tail
    return numbers


def main() -> int:
    cwd = Path(os.environ["P4_AUDIT_WORKDIR"])
    imports = lib.assert_candidate_imports()
    targeted = run_pytest(cwd / "targeted", [str(lib.CHECKOUT / p)
                                             for p in TARGETED])
    app = run_pytest(cwd / "app", [str(lib.CHECKOUT / "tests" / "app")],
                     timeout=900)
    config = run_pytest(cwd / "config", [
        str(lib.CHECKOUT / "tests" / "app" / "test_config.py")])
    targeted_counts = counts(targeted["stdout"])
    app_counts = counts(app["stdout"])
    config_counts = counts(config["stdout"])
    observations = {
        "imports": imports,
        "targeted": {"exit": targeted["exit"],
                     "counts": targeted_counts,
                     "skip_lines": skip_lines(targeted["stdout"]),
                     "stderr_tail": targeted["stderr"][-1500:]},
        "app_suite": {"exit": app["exit"], "counts": app_counts,
                      "skip_lines": skip_lines(app["stdout"]),
                      "stderr_tail": app["stderr"][-1500:]},
        "config": {"exit": config["exit"], "counts": config_counts,
                   "skip_lines": skip_lines(config["stdout"]),
                   "stderr_tail": config["stderr"][-1500:]},
    }
    checks = {
        # Counts are recorded, not made the safety criterion. The selected
        # files must actually run and pass; failures/errors are never hidden.
        "targeted_selected_files_exit_zero": targeted["exit"] == 0,
        "targeted_selected_files_pass": targeted_counts.get("passed", 0) > 0
        and not targeted_counts.get("failed")
        and not targeted_counts.get("error") and not targeted_counts.get("errors"),
        "app_suite_exit_zero": app["exit"] == 0,
        "app_suite_no_failures": app_counts.get("passed", 0) > 0
        and not app_counts.get("failed")
        and not app_counts.get("error") and not app_counts.get("errors"),
        "config_suite_exit_zero": config["exit"] == 0,
        "config_suite_pass": config_counts.get("passed", 0) > 0
        and not config_counts.get("failed") and not config_counts.get("error"),
        "skipped_tests_have_recorded_reasons": (
            (app_counts.get("skipped", 0) == 0
             or bool(observations["app_suite"]["skip_lines"]))
            and (targeted_counts.get("skipped", 0) == 0
                 or bool(observations["targeted"]["skip_lines"]))),
        "imports_are_from_selected_checkout":
            imports["cater_file"].startswith(str(lib.CHECKOUT / "src"))
            and imports["helpers_file"].startswith(
                str(lib.CHECKOUT / "tests" / "app")),
    }
    payload = lib.result(
        "V4-00", "Author test counts on the exact candidate",
        "claims", expected=(
            "The selected P4/migration files and the application suite "
            "actually execute and pass with no hidden failures; the config "
            "suite also passes, and imports come from the selected checkout. "
            "Actual collected/passed/skipped counts and skip reasons are "
            "recorded rather than hardcoded as a safety gate."),
        observations=observations, checks=checks,
        required=list(checks),
        notes=("Counts are recorded observations/claim reconciliation, not a "
               "hardcoded acceptance threshold; skipped tests and reasons are "
               "kept visible."))
    lib.emit(payload)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
