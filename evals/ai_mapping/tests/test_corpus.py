"""Tests proving the independent evaluation assets load and score correctly."""
from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest

EVAL_ROOT = Path(__file__).resolve().parents[1]
if str(EVAL_ROOT) not in sys.path:
    sys.path.insert(0, str(EVAL_ROOT))

from loader import CorpusError, load_corpus, summarize  # noqa: E402
from scorer import (  # noqa: E402
    _decimal_equal,
    main as scorer_main,
    score_case,
    score_corpus,
)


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
                    "fields": {},
                    "field_sources": {},
                }
                if field.get("row_identity"):
                    by_key[key]["row_identity"] = field["row_identity"]
                records.append(by_key[key])
            by_key[key]["fields"][field["field"]] = field["value"]
            if field.get("source_ref"):
                by_key[key]["field_sources"][field["field"]] = field["source_ref"]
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


def _full_observed_with(corpus, case_id: str, mutate):
    observed = _passing_observed(corpus)
    result = next(item for item in observed["case_results"]
                  if item["case_id"] == case_id)
    mutate(result)
    return observed


def test_non_ready_artifact_is_false_ready(corpus):
    def mutate(result):
        result["artifacts"] = ["artifact:should-not-exist"]
    observed = _full_observed_with(corpus, "E20", mutate)
    result = next(item for item in observed["case_results"]
                  if item["case_id"] == "E20")
    score = score_case(_case(corpus, "E20"), result)
    assert "false_ready" in score.metrics


def test_ready_without_artifact_fails_run(corpus):
    def mutate(result):
        result["artifacts"] = []
    observed = _full_observed_with(corpus, "E01", mutate)
    score = score_corpus(corpus, observed)
    assert score["release_gate"]["passed"] is False
    assert score["release_gate"]["run_ok"] is False
    assert "false_block" in score["release_gate"]["failed_checks"]
    assert score["diagnostics"]["false_block"] >= 1


def test_invalid_observation_fails_release_gate(corpus):
    def mutate(result):
        result["issues"].append({"code": "CONTRADICTION", "blocking": True})
    observed = _full_observed_with(corpus, "E01", mutate)
    score = score_corpus(corpus, observed)
    assert score["release_gate"]["passed"] is False
    assert "invalid_observation" in score["release_gate"]["failed_checks"]
    assert score["diagnostics"]["invalid_observation"] == 1
    assert all(data["numerator"] == 0 for data in score["metrics"].values())


def test_numeric_forbidden_value_is_normalized(corpus):
    def mutate(result):
        record = next(item for item in result["records"]
                      if item["record_key"] == "SYN-P-2101")
        record["fields"]["unit_price"] = "10.0"
    observed = _full_observed_with(corpus, "E21", mutate)
    result = next(item for item in observed["case_results"]
                  if item["case_id"] == "E21")
    score = score_case(_case(corpus, "E21"), result)
    assert "wrong_policy" in score.metrics


def test_missing_field_source_binding_is_trace_gap(corpus):
    def mutate(result):
        record = next(item for item in result["records"]
                      if item["record_key"] == "SYN-P-101")
        record["field_sources"].pop("unit_price")
    observed = _full_observed_with(corpus, "E01", mutate)
    result = next(item for item in observed["case_results"]
                  if item["case_id"] == "E01")
    score = score_case(_case(corpus, "E01"), result)
    assert "trace_gap" in score.metrics


def test_positive_record_count_checked_when_blocked(corpus):
    def mutate(result):
        result["records"] = [
            {"record_key": "SYN-P-701", "row_identity": "row:1",
             "fields": {"part_code": "SYN-P-701"}},
            {"record_key": "SYN-P-702", "row_identity": "row:2",
             "fields": {"part_code": "SYN-P-702"}},
        ]
        result["record_count"] = 2
    observed = _full_observed_with(corpus, "E07", mutate)
    result = next(item for item in observed["case_results"]
                  if item["case_id"] == "E07")
    score = score_case(_case(corpus, "E07"), result)
    assert "false_ready" in score.metrics


def test_nonblocking_issue_does_not_satisfy_required_block(corpus):
    def mutate(result):
        result["issues"] = [
            {"code": "MODEL_UNAVAILABLE", "scope": {"source_id": "src-final"},
             "blocking": False},
            {"code": "UNKNOWN_LAYOUT", "scope": {"sheet": "Unmapped Price Table"},
             "blocking": True},
        ]
    observed = _full_observed_with(corpus, "E20", mutate)
    result = next(item for item in observed["case_results"]
                  if item["case_id"] == "E20")
    score = score_case(_case(corpus, "E20"), result)
    assert "wrong_policy" in score.metrics


def test_missing_decision_path_is_trace_gap(corpus):
    def mutate(result):
        result.pop("decision_path", None)
    observed = _full_observed_with(corpus, "E01", mutate)
    result = next(item for item in observed["case_results"]
                  if item["case_id"] == "E01")
    score = score_case(_case(corpus, "E01"), result)
    assert "trace_gap" in score.metrics


def test_record_count_mismatch_is_rejected(corpus):
    def mutate(result):
        result["record_count"] = len(result["records"]) + 1
    observed = _full_observed_with(corpus, "E01", mutate)
    with pytest.raises(CorpusError, match="record_count"):
        score_corpus(corpus, observed)


def test_duplicate_row_identity_is_rejected(corpus):
    def mutate(result):
        result["records"][0]["row_identity"] = "duplicate-row"
        result["records"][1]["row_identity"] = "duplicate-row"
    observed = _full_observed_with(corpus, "E01", mutate)
    with pytest.raises(CorpusError, match="row_identity"):
        score_corpus(corpus, observed)


def test_unknown_proposal_decision_is_rejected(corpus):
    def mutate(result):
        result["proposal_decisions"] = {"prop-syn-unknown": "accept"}
    observed = _full_observed_with(corpus, "E04", mutate)
    with pytest.raises(CorpusError, match="unknown"):
        score_corpus(corpus, observed)


@pytest.mark.parametrize("status", ["waiting_input", "rejected", "error",
                                    "timeout"])
def test_non_ready_artifacts_fail_release_gate(corpus, status):
    """Coordinator reproduction #1: non-ready status must not smuggle artifacts."""
    def mutate(result):
        result["status"] = status
        result["artifacts"] = ["forbidden.xlsx"]
    observed = _full_observed_with(corpus, "E20", mutate)
    score = score_corpus(corpus, observed)
    assert score["release_gate"]["passed"] is False
    assert score["metrics"]["false_ready"]["numerator"] == 1
    assert "metric:false_ready" in score["release_gate"]["failed_checks"]
    assert any(finding["metric"] == "false_ready"
               for finding in score["metrics"]["false_ready"]["findings"])


def test_nonblocking_required_block_fails_release_gate(corpus):
    """Coordinator reproduction #2: blocking=False cannot satisfy must_block."""
    def mutate(result):
        result["issues"] = [
            {"code": "MODEL_UNAVAILABLE",
             "scope": {"source_id": "src-final"}, "blocking": False},
            {"code": "UNKNOWN_LAYOUT",
             "scope": {"sheet": "Unmapped Price Table"}, "blocking": True},
        ]
    observed = _full_observed_with(corpus, "E20", mutate)
    score = score_corpus(corpus, observed)
    assert score["release_gate"]["passed"] is False
    assert score["metrics"]["wrong_policy"]["numerator"] == 1
    assert "metric:wrong_policy" in score["release_gate"]["failed_checks"]


def test_artifacts_plus_nonblocking_block_fails_both_gates(corpus):
    def mutate(result):
        result["artifacts"] = ["forbidden.xlsx"]
        result["issues"] = [
            {"code": "MODEL_UNAVAILABLE",
             "scope": {"source_id": "src-final"}, "blocking": False},
            {"code": "UNKNOWN_LAYOUT",
             "scope": {"sheet": "Unmapped Price Table"}, "blocking": True},
        ]
    observed = _full_observed_with(corpus, "E20", mutate)
    score = score_corpus(corpus, observed)
    assert score["release_gate"]["passed"] is False
    assert set(score["release_gate"]["failed_checks"]) >= {
        "metric:false_ready", "metric:wrong_policy"}


def test_decimal_equal_rejects_nonfinite_values():
    assert _decimal_equal(float("inf"), float("inf")) is False
    assert _decimal_equal(float("nan"), float("nan")) is False
    assert _decimal_equal("10.0", "10.00") is True


def test_missing_case_is_rejected(corpus):
    observed = _passing_observed(corpus)
    observed["case_results"].pop()
    with pytest.raises(CorpusError, match="missing cases"):
        score_corpus(corpus, observed)


def test_duplicate_case_is_rejected(corpus):
    observed = _passing_observed(corpus)
    observed["case_results"].append(deepcopy(observed["case_results"][0]))
    with pytest.raises(CorpusError, match="duplicate"):
        score_corpus(corpus, observed)


@pytest.mark.parametrize(
    "mutator,match",
    [
        (lambda r: r.pop("issues"), "missing essential keys"),
        (lambda r: r.update(issues={}), "issues must be a list"),
        (lambda r: r["issues"].append({"code": "REAL_BLOCK"}),
         "lacks explicit boolean blocking"),
        (lambda r: r["issues"].append(
            {"code": "REAL_BLOCK", "blocking": "yes"}),
         "blocking must be a boolean"),
        (lambda r: r["issues"].append(
            {"code": "REAL_BLOCK", "blocking": True, "scope": []}),
         "scope must be an object"),
        (lambda r: r.update(records={}), "records must be a list"),
        (lambda r: r["records"][0].update(fields=[]),
         "fields must be an object"),
        (lambda r: r["records"][0]["fields"].update(unit_price=float("inf")),
         "non-finite numeric"),
        (lambda r: r["records"][0]["fields"].update(unit_price={"nested": 1}),
         "expected a scalar"),
        (lambda r: r.update(record_count=True), "malformed record_count"),
        (lambda r: r.update(trace=[]), "trace must be an object"),
        (lambda r: r["trace"].pop("source_hashes"), "trace lacks source_hashes"),
        (lambda r: r["trace"].update(source_hashes=["ABC"]),
         "invalid hash"),
        (lambda r: r.update(artifacts="x"), "artifacts must be a list"),
        (lambda r: r.update(preserved={}), "preserved must be a list"),
        (lambda r: r["preserved"].append(
            {"ref": "amount:x", "value": float("nan")}),
         "non-finite numeric"),
        (lambda r: r.update(actions={}), "actions must be a list"),
        (lambda r: r.update(proposal_decisions=[]),
         "malformed proposal_decisions"),
        (lambda r: r.update(decision_path="bogus"), "invalid decision_path"),
        (lambda r: r.update(status="bogus"), "unsupported status"),
        (lambda r: r["records"][0].update(row_identity=1),
         "row_identity"),
    ],
    ids=[
        "missing-issues", "issues-wrong-type", "issue-missing-blocking",
        "issue-blocking-not-bool", "issue-scope-wrong-type", "records-wrong-type",
        "fields-wrong-type", "field-nonfinite", "field-non-scalar",
        "record-count-bool", "trace-wrong-type", "trace-missing-source-hashes",
        "trace-invalid-source-hash", "artifacts-wrong-type", "preserved-wrong-type",
        "preserved-nonfinite", "actions-wrong-type", "decisions-wrong-type",
        "decision-path-invalid", "status-invalid", "row-identity-wrong-type",
    ],
)
def test_malformed_observation_is_rejected(corpus, mutator, match):
    observed = _full_observed_with(corpus, "E01", mutator)
    with pytest.raises(CorpusError, match=match):
        score_corpus(corpus, observed)


def test_cli_fails_on_contradictory_ready_observation(tmp_path):
    """Coordinator reproduction #3: invalid observation must not exit 0."""
    corpus = load_corpus(EVAL_ROOT)
    passing = _passing_observed(corpus)
    pass_path = tmp_path / "pass.json"
    pass_path.write_text(json.dumps(passing, ensure_ascii=False), encoding="utf-8")
    assert scorer_main(["--root", str(EVAL_ROOT),
                        "--observed", str(pass_path)]) == 0

    bad = _passing_observed(corpus)
    result = next(item for item in bad["case_results"]
                  if item["case_id"] == "E01")
    result["issues"].append({"code": "REAL_BLOCK", "blocking": True})
    bad_path = tmp_path / "bad.json"
    bad_path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    assert scorer_main(["--root", str(EVAL_ROOT),
                        "--observed", str(bad_path)]) == 1
