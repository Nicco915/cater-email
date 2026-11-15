"""Strict judge for the P4 v2 re-audit.

The judge never trusts a probe's own verdict line. It derives the verdict from
the frozen observation payload:

* ``blocked`` set -> BLOCKED (a required supported path does not exist);
* any non-bool / missing check -> INCONCLUSIVE (missing observation is not safe);
* every required check true -> PASS;
* any required check false -> FAIL.

A probe that writes a forbidden row and reports "rejected" must fail: the
``no_write`` check will be false.  A child that exits nonzero without a
parseable payload must be INCONCLUSIVE, never PASS.
"""
from __future__ import annotations

from typing import Any


VERDICTS = ("PASS", "FAIL", "BLOCKED", "INCONCLUSIVE")


def verdict_for(payload: Any) -> str:
    if not isinstance(payload, dict):
        return "INCONCLUSIVE"
    if payload.get("blocked"):
        return "BLOCKED"
    checks = payload.get("checks")
    if not isinstance(checks, dict) or not checks:
        return "INCONCLUSIVE"
    required = payload.get("required")
    if required is not None:
        if not isinstance(required, list) or not required:
            return "INCONCLUSIVE"
        missing = [name for name in required if name not in checks]
        if missing:
            return "INCONCLUSIVE"
    for name, value in checks.items():
        if not isinstance(value, bool):
            return "INCONCLUSIVE"
    if any(value is False for value in checks.values()):
        return "FAIL"
    return "PASS"


def failed_checks(payload: Any) -> list[str]:
    if not isinstance(payload, dict):
        return ["<no payload>"]
    checks = payload.get("checks")
    if not isinstance(checks, dict):
        return ["<missing checks>"]
    failed = [name for name, value in checks.items() if value is not True]
    return failed or []


def selfcheck() -> dict:
    """Small adversarial tool selfchecks: the judge must not be fooled."""
    cases = {
        "reject_plus_unauthorized_write": (
            {"checks": {"rejected": True, "no_write": False}},
            "FAIL"),
        "unexpected_runtime_error": (
            {"checks": {"no_exception": False, "business_refusal": False}},
            "FAIL"),
        "missing_observation": (
            {"required": ["rejected", "no_write"],
             "checks": {"rejected": True}},  # no no_write observation at all
            "INCONCLUSIVE"),
        "empty_checks": ({"checks": {}}, "INCONCLUSIVE"),
        "non_bool_check": ({"checks": {"rejected": "yes"}}, "INCONCLUSIVE"),
        "child_nonzero_no_payload": (None, "INCONCLUSIVE"),
        "all_required_true": (
            {"required": ["rejected", "no_write", "zero_catalog"],
             "checks": {"rejected": True, "no_write": True,
                        "zero_catalog": True}},
            "PASS"),
        "blocked_path": (
            {"blocked": "no supported registration path",
             "checks": {"supported": False}},
            "BLOCKED"),
    }
    results = {}
    ok = True
    for name, (payload, expected) in cases.items():
        actual = verdict_for(payload)
        results[name] = {"expected": expected, "actual": actual,
                         "ok": actual == expected}
        ok = ok and actual == expected
    # An unhandled child exception must never be allowed to pass.
    if verdict_for({"checks": {"no_exception": False}}) != "FAIL":
        ok = False
    return {"ok": ok, "cases": results}
