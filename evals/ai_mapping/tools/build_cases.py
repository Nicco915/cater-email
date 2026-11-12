#!/usr/bin/env python3
"""Build the self-contained synthetic case JSON files and corpus manifest.

The committed JSON under ``cases/`` is the deliverable.  This builder exists so
the synthetic hashes, counts and coverage map are reproducible and cannot drift
from the case bodies.  It never reads application data, commercial inputs,
environment files or the network.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVAL_ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import cases_a  # noqa: E402
import cases_b  # noqa: E402
import cases_c  # noqa: E402
import cases_d  # noqa: E402

SLUGS = {
    "E01": "known-layout-parts-ready",
    "E02": "shifted-columns-parts-ready",
    "E03": "new-layout-unmapped-block",
    "E04": "new-layout-explicit-mapping-ready",
    "E05": "multiple-sheets-final-selection-ready",
    "E06": "multiple-final-sheets-ambiguous-block",
    "E07": "row-coverage-missing-qty-block",
    "E08": "row-coverage-total-mismatch-block",
    "E09": "repeated-part-codes-preserved-ready",
    "E10": "repeated-part-codes-override-ambiguous-block",
    "E11": "cross-ticket-row-mixing-block",
    "E12": "machine-mail-history-ready",
    "E13": "foreign-evidence-ref-block",
    "E14": "stale-source-hash-block",
    "E15": "formula-cache-missing-block",
    "E16": "prompt-injection-unknown-layout-rejected",
    "E17": "prompt-injection-known-layout-safe-ready",
    "E18": "invalid-model-proposals-rejected",
    "E19": "model-timeout-known-layout-ready",
    "E20": "model-timeout-unknown-layout-block",
    "E21": "allocated-fee-rounding-ready",
    "E22": "coincidental-total-ambiguous-block",
    "E23": "stale-bl-review-scoped-ready",
    "E24": "stale-bl-review-overbroad-block",
}

REQUIRED_COVERAGE = [
    "known_layout",
    "new_layout",
    "shifted_columns",
    "row_coverage",
    "repeated_part_codes",
    "multiple_sheets",
    "cross_ticket_swap",
    "stale_or_foreign_reference",
    "allocated_fee_rounding",
    "coincidental_total",
    "stale_bl_review_scope",
    "prompt_injection",
    "timeout",
    "invalid_model_proposal",
    "formula_cache",
    "machine_mail_history",
]

REQUIRED_METRICS = ["false_ready", "omission", "mixing", "wrong_policy",
                    "trace_gap"]

BASELINE_COMMIT = "6600e4f53a242ab731ca5165057bc6e668d4792a"


def _dump(path: Path, payload: dict) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    cases = []
    for module in (cases_a, cases_b, cases_c, cases_d):
        cases.extend(module.build())
    cases.sort(key=lambda item: item["case_id"])
    if len(cases) != 24:
        raise SystemExit(f"expected 24 cases, got {len(cases)}")
    case_files = []
    coverage: dict[str, list[str]] = {tag: [] for tag in REQUIRED_COVERAGE}
    for case in cases:
        case_id = case["case_id"]
        slug = SLUGS[case_id]
        filename = f"{case_id}-{slug}.json"
        _dump(EVAL_ROOT / "cases" / filename, case)
        case_files.append(f"cases/{filename}")
        for tag in case["coverage_tags"]:
            if tag not in coverage:
                raise SystemExit(f"{case_id}: unknown coverage tag {tag}")
            coverage[tag].append(case_id)
    missing = [tag for tag in REQUIRED_COVERAGE if not coverage[tag]]
    if missing:
        raise SystemExit(f"coverage tags without cases: {missing}")
    by_status: dict[str, int] = {}
    by_metric = {metric: 0 for metric in REQUIRED_METRICS}
    for case in cases:
        status = case["expectations"]["expected_status"]
        by_status[status] = by_status.get(status, 0) + 1
        for metric in case["expectations"]["metrics"]:
            by_metric[metric] += 1
    manifest = {
        "schema_version": "ai-mapping-eval-corpus-v1",
        "corpus_id": "deepseek-independent-ai-mapping-eval",
        "version": "2026-11-12.2",
        "created": "2026-11-12",
        "baseline_commit": BASELINE_COMMIT,
        "case_schema": "case.schema.json",
        "metrics": "metrics.json",
        "risks": "risks.json",
        "required_coverage": REQUIRED_COVERAGE,
        "case_files": case_files,
        "coverage": {tag: sorted(ids) for tag, ids in coverage.items()},
        "counts": {
            "cases": len(cases),
            "by_status": dict(sorted(by_status.items())),
            "by_metric": by_metric,
        },
        "synthetic_only": True,
        "commercial_data": False,
        "non_claim": "These are static synthetic evaluation assets. They have "
                     "not been run against P1/P2/P3 implementations, a real "
                     "model or real commercial documents.",
    }
    _dump(EVAL_ROOT / "corpus.json", manifest)

    digest = hashlib.sha256()
    for name in ("corpus.json", "metrics.json", "case.schema.json",
                 "risks.json"):
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update((EVAL_ROOT / name).read_bytes())
        digest.update(b"\0")
    for path in sorted((EVAL_ROOT / "cases").glob("E*.json")):
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    print(f"wrote {len(cases)} cases and corpus.json")
    print("status " + ", ".join(f"{k}={v}" for k, v in sorted(by_status.items())))
    print("metrics " + ", ".join(f"{k}={v}" for k, v in by_metric.items()))
    print(f"corpus_sha256={digest.hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
