"""Strict, coverage-fixed judge for the P4 v3 independent audit tooling.

The judge never trusts a child's own verdict or only the keys it chooses to
emit.  A versioned manifest fixes the required checks and cases per probe.
Verdict rules:

* child timeout / nonzero exit / negative signal return -> FAIL, even when the
  child printed an otherwise-PASS JSON payload;
* no/invalid JSON, missing required check/case, non-bool check -> INCONCLUSIVE
  (never PASS);
* wrong probe id -> FAIL (result/probe mismatch);
* any required check false or required case not PASS -> FAIL;
* only all required checks true, all required cases PASS and exit 0 -> PASS.

Raw process data (exit/stdout/stderr/parse error) is passed in separately from
the decoded payload so a PASS payload cannot hide a failed child.
"""
from __future__ import annotations

import json
from typing import Any

VERDICTS = ("PASS", "FAIL", "BLOCKED", "INCONCLUSIVE")


def normalize_cases(payload: dict) -> dict[str, str]:
    cases = payload.get("cases")
    if not isinstance(cases, dict):
        return {}
    return {str(key): str(value) for key, value in cases.items()}


def judge_payload(payload: Any, expected: dict, process: dict) -> dict:
    """Return a judgement dict. ``process`` holds exit/timeout/parse_error."""
    evidence = {
        "probe": expected.get("probe"),
        "expected_checks": list(expected.get("required_checks") or []),
        "expected_cases": list(expected.get("required_cases") or []),
        "child_exit": process.get("exit"),
        "child_timed_out": bool(process.get("timed_out")),
        "parse_error": process.get("parse_error"),
        "observed_checks": [],
        "observed_cases": [],
        "missing_checks": [],
        "missing_cases": [],
        "failed_checks": [],
        "nonpass_cases": [],
    }
    if process.get("timed_out"):
        return _result("FAIL", ["child timed out"], evidence)
    exit_code = process.get("exit")
    if not isinstance(exit_code, int) or exit_code != 0:
        return _result(
            "FAIL",
            [f"child exit code {exit_code!r} is not success (0); a PASS payload "
             "cannot override a failed child"], evidence)
    if process.get("parse_error"):
        return _result("INCONCLUSIVE",
                       [f"invalid child output: {process['parse_error']}"],
                       evidence)
    if not isinstance(payload, dict):
        return _result("INCONCLUSIVE",
                       ["child did not emit a JSON object"], evidence)
    if str(payload.get("probe") or "") != str(expected.get("probe") or ""):
        return _result(
            "FAIL",
            [f"result-probe mismatch: got {payload.get('probe')!r}, expected "
             f"{expected.get('probe')!r}"], evidence)

    checks = payload.get("checks")
    if not isinstance(checks, dict):
        checks = {}
    cases = normalize_cases(payload)
    evidence["observed_checks"] = sorted(checks)
    evidence["observed_cases"] = sorted(
        case for case, value in cases.items() if value == "PASS")
    required_checks = list(expected.get("required_checks") or [])
    required_cases = list(expected.get("required_cases") or [])
    evidence["missing_checks"] = [
        name for name in required_checks if name not in checks]
    evidence["missing_cases"] = [
        name for name in required_cases if name not in cases]
    evidence["failed_checks"] = [
        name for name in required_checks
        if name in checks and checks.get(name) is False]
    evidence["nonpass_cases"] = [
        name for name in required_cases
        if name in cases and cases.get(name) != "PASS"]

    malformed = [name for name in required_checks
                 if name in checks and not isinstance(checks.get(name), bool)]
    if evidence["missing_checks"] or evidence["missing_cases"] or malformed:
        reasons = []
        if evidence["missing_checks"]:
            reasons.append("missing required checks: "
                           + ", ".join(evidence["missing_checks"]))
        if evidence["missing_cases"]:
            reasons.append("missing required cases: "
                           + ", ".join(evidence["missing_cases"]))
        if malformed:
            reasons.append("non-boolean checks: " + ", ".join(malformed))
        return _result("INCONCLUSIVE", reasons, evidence)
    if evidence["failed_checks"] or evidence["nonpass_cases"]:
        reasons = []
        if evidence["failed_checks"]:
            reasons.append("failed checks: " + ", ".join(
                evidence["failed_checks"]))
        if evidence["nonpass_cases"]:
            reasons.append("non-PASS cases: " + ", ".join(
                evidence["nonpass_cases"]))
        return _result("FAIL", reasons, evidence)
    return _result("PASS", [], evidence)


def _result(verdict: str, reasons: list[str], evidence: dict) -> dict:
    if verdict not in VERDICTS:
        raise ValueError(verdict)
    return {
        "verdict": verdict,
        "reasons": list(reasons),
        "evidence": evidence,
        "coverage": {
            "required_checks": len(evidence["expected_checks"]),
            "observed_checks": len(evidence["observed_checks"]),
            "required_cases": len(evidence["expected_cases"]),
            "observed_cases": len(evidence["observed_cases"]),
            "complete_required_coverage": (
                evidence["child_exit"] == 0
                and not evidence["child_timed_out"]
                and not evidence["parse_error"]
                and bool(evidence["observed_checks"])
                and not evidence["missing_checks"]
                and not evidence["missing_cases"]),
        },
        "child_exit": evidence["child_exit"],
        "child_timed_out": evidence["child_timed_out"],
    }


def selfcheck_judge() -> dict:
    """Judge-only unit checks (the runner selfchecks exercise the subprocess)."""
    def expected(checks, cases=()):
        return {"probe": "S", "required_checks": list(checks),
                "required_cases": list(cases)}
    cases = {
        "ok": ({"probe": "S", "checks": {"a": True}, "cases": {"c": "PASS"}},
               expected(["a"], ["c"]), 0, "PASS"),
        "nonzero_valid_payload": (
            {"probe": "S", "checks": {"a": True}, "cases": {"c": "PASS"}},
            expected(["a"], ["c"]), 7, "FAIL"),
        "missing_check": ({"probe": "S", "checks": {}, "cases": {"c": "PASS"}},
                          expected(["a"], ["c"]), 0, "INCONCLUSIVE"),
        "false_check": ({"probe": "S", "checks": {"a": False},
                         "cases": {"c": "PASS"}},
                        expected(["a"], ["c"]), 0, "FAIL"),
        "partial_cases": ({"probe": "S", "checks": {"a": True},
                           "cases": {"c": "PASS"}},
                          expected(["a"], ["c", "d"]), 0, "INCONCLUSIVE"),
        "wrong_probe": ({"probe": "X", "checks": {"a": True},
                         "cases": {"c": "PASS"}},
                        expected(["a"], ["c"]), 0, "FAIL"),
        "reject_plus_unauthorized_write": (
            {"probe": "S", "checks": {"rejected": True, "no_write": False},
             "cases": {}}, expected(["rejected", "no_write"], []), 0, "FAIL"),
        "reject_missing_no_write": (
            {"probe": "S", "checks": {"rejected": True}, "cases": {}},
            expected(["rejected", "no_write"], []), 0, "INCONCLUSIVE"),
    }
    results = {}
    ok = True
    # A failed/timed-out/invalid child has no observed coverage and must not
    # be reported as complete merely because no key was missing.
    for label, proc in (
            ("nonzero", {"exit": 7, "timed_out": False,
                         "parse_error": None}),
            ("timeout", {"exit": None, "timed_out": True,
                         "parse_error": None}),
            ("invalid", {"exit": 0, "timed_out": False,
                         "parse_error": "empty stdout"})):
        judged = judge_payload(
            {"probe": "S", "checks": {"a": True}, "cases": {}},
            expected(["a"], []), proc)
        if judged["coverage"]["complete_required_coverage"] is not False:
            ok = False
    for name, (payload, exp, exit_code, want) in cases.items():
        got = judge_payload(payload, exp, {"exit": exit_code,
                                           "timed_out": False,
                                           "parse_error": None})["verdict"]
        results[name] = {"expected": want, "actual": got, "ok": got == want}
        ok = ok and got == want
    return {"ok": ok, "cases": results}
