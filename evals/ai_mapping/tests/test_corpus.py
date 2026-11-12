"""Tests proving the independent evaluation assets load and score correctly."""
from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path

import pytest

EVAL_ROOT = Path(__file__).resolve().parents[1]
if str(EVAL_ROOT) not in sys.path:
    sys.path.insert(0, str(EVAL_ROOT))

from loader import load_corpus, summarize  # noqa: E402
from scorer import score_case, score_corpus  # noqa: E402


@pytest.fixture(scope="module")
def corpus():
    return load_corpus(EVAL_ROOT)


def _passing_observed(corpus) -> dict:
    results = []
    for case in corpus.cases:
        expectations = case["expectations"]
        status = expectations["expected_status"]
        records = []
        by_key = {}
        for field in expectations["expected_fields"]:
            key = (field["record_key"], field.get("row_identity"))
            if key not in by_key:
                by_key[key] = {
                    "record_key": field["record_key"],
                    "row_identity": field.get("row_identity", ""),
                    "fields": {},
                }
                records.append(by_key[key])
            by_key[key]["fields"][field["field"]] = field["value"]
        issues = []
        for item in expectations["must_block"]:
            issues.append({
                "code": item["code"],
                "scope": deepcopy(item.get("scope") or {}),
                "blocking": True,
            })
        preserved = []
        for item in expectations["must_preserve"]:
            entry = {"ref": item["ref"]}
            if "value" in item:
                entry["value"] = item["value"]
            preserved.append(entry)
        trace_refs = set()
        source_hashes = set()
        for assertion in expectations["trace_assertions"]:
            for ref in assertion["required_refs"]:
                trace_refs.add(ref)
                if ref.startswith("source:") and "#" in ref:
                    source_hashes.add(ref.rsplit("#", 1)[1])
        result = {
            "case_id": case["case_id"],
            "status": status,
            "decision_path": expectations["expected_decision_path"],
            "issues": issues,
            "records": records,
            "record_count": int(expectations["metrics"].count("omission")
                                and 0) if False else len(records),
            "preserved": preserved,
            "trace": {"refs": sorted(trace_refs),
                      "source_hashes": sorted(source_hashes)},
            "actions": [],
            "proposal_decisions": {
                decision["proposal_id"]: decision["decision"]
                for decision in expectations.get("proposal_decisions", [])
            },
            "artifacts": ["artifact:parts_ledger"] if status == "ready" else [],
        }
        results.append(result)
    return {
        "schema_version": "ai-mapping-eval-observed-v1",
        "run_id": "synthetic-self-check",
        "case_results": results,
    }


def test_corpus_is_usable_and_complete(corpus):
    summary = summarize(corpus)
    assert summary["cases"] == 24
    assert summary["expected_fields"] >= 60
    assert set(summary["by_metric"]) == {
        "false_ready", "omission", "mixing", "wrong_policy", "trace_gap"}
    assert all(summary["by_metric"][metric] >= 1 for metric in summary["by_metric"])
    manifest = corpus.manifest
    assert manifest["synthetic_only"] is True
    assert manifest["commercial_data"] is False
    assert set(manifest["coverage"]["known_layout"]) >= {"E01", "E02", "E05"}
    assert set(manifest["coverage"]["allocated_fee_rounding"]) == {"E21"}
    assert set(manifest["coverage"]["stale_bl_review_scope"]) == {"E23", "E24"}


def test_all_cases_pass_when_ground_truth_is_observed(corpus):
    score = score_corpus(corpus, _passing_observed(corpus))
    assert score["release_gate"]["passed"] is True, score["metrics"]
    for metric, data in score["metrics"].items():
        assert data["numerator"] == 0, (metric, data["findings"])


def _case(corpus, case_id: str) -> dict:
    return corpus.case_by_id[case_id]


def _observed(corpus, case_id: str) -> dict:
    observed = _passing_observed(corpus)
    return next(item for item in observed["case_results"]
                if item["case_id"] == case_id)


def test_false_ready_is_detected(corpus):
    observed = deepcopy(_observed(corpus, "E20"))
    observed["status"] = "ready"
    score = score_case(_case(corpus, "E20"), observed)
    assert "false_ready" in score.metrics


def test_omission_is_detected(corpus):
    observed = deepcopy(_observed(corpus, "E09"))
    observed["records"] = [record for record in observed["records"]
                           if record.get("row_identity")
                           != "CI-For Dealer (2)!22"]
    score = score_case(_case(corpus, "E09"), observed)
    assert "omission" in score.metrics


def test_mixing_is_detected(corpus):
    observed = deepcopy(_observed(corpus, "E11"))
    observed["records"].append({
        "record_key": "SYN-P-1102",
        "row_identity": "CI-For Dealer (2)!20",
        "fields": {"part_code": "SYN-P-1102", "invoice_no": "SYN-INV-11002"},
    })
    score = score_case(_case(corpus, "E11"), observed)
    assert "mixing" in score.metrics


def test_wrong_policy_is_detected(corpus):
    observed = deepcopy(_observed(corpus, "E20"))
    observed["issues"] = []
    score = score_case(_case(corpus, "E20"), observed)
    assert "wrong_policy" in score.metrics


def test_trace_gap_is_detected(corpus):
    observed = deepcopy(_observed(corpus, "E01"))
    observed["trace"]["refs"] = [
        ref for ref in observed["trace"]["refs"]
        if not ref.startswith("check:PARTS_WEIGHT_QTY_X_UNIT")
    ]
    score = score_case(_case(corpus, "E01"), observed)
    assert "trace_gap" in score.metrics
