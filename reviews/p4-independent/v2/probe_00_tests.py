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
        [lib.PYTHON, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
        cwd=str(cwd), env=pytest_env(cwd), capture_output=True, text=True,
        timeout=timeout)
    return {"exit": completed.returncode, "stdout": completed.stdout,
            "stderr": completed.stderr}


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
                     "stderr_tail": targeted["stderr"][-1500:]},
        "app_suite": {"exit": app["exit"], "counts": app_counts,
                      "stderr_tail": app["stderr"][-1500:]},
        "config": {"exit": config["exit"], "counts": config_counts,
                   "stderr_tail": config["stderr"][-1500:]},
    }
    checks = {
        "targeted_p4_tests_exit_zero": targeted["exit"] == 0,
        "targeted_p4_tests_38_pass": targeted_counts.get("passed") == 38
        and not targeted_counts.get("failed") and not targeted_counts.get("error"),
        "app_suite_exit_zero": app["exit"] == 0,
        "app_suite_705_pass_7_skip": app_counts.get("passed") == 705
        and app_counts.get("skipped") == 7
        and not app_counts.get("failed") and not app_counts.get("error"),
        "config_14_pass": config_counts.get("passed") == 14
        and config["exit"] == 0,
        "imports_are_from_selected_checkout":
            imports["cater_file"].startswith(str(lib.CHECKOUT / "src"))
            and imports["helpers_file"].startswith(
                str(lib.CHECKOUT / "tests" / "app")),
    }
    payload = lib.result(
        "V2-00", "Author test counts on the exact candidate",
        "claims", expected=(
            "38 P4+migration tests; 705 application tests passed/7 skipped "
            "(691 excluding config + 14 config); no failures; imports come "
            "from the selected checkout, not the audit tree."),
        observations=observations, checks=checks,
        required=list(checks),
        notes="Counts are claims to verify, not P4 acceptance evidence.")
    lib.emit(payload)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
