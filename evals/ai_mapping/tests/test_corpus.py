"""Tests proving the independent evaluation assets load and score correctly."""
from __future__ import annotations

import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

EVAL_ROOT = Path(__file__).resolve().parents[1]
if str(EVAL_ROOT) not in sys.path:
    sys.path.insert(0, str(EVAL_ROOT))

from loader import (  # noqa: E402
    OBSERVED_NUMERIC_FIELDS,
    CorpusError,
    load_corpus,
    summarize,
)
from scorer import main as scorer_main, score_case, score_corpus  # noqa: E402


@pytest.fixture(scope="module")
def corpus():
    return load_corpus(EVAL_ROOT)


def _passing_observed(corpus) -> dict:
    results = []
    for case in corpus.cases:
        expectations = case["expectations"]
        status = expectations["expected_status"]
        # The selfcheck baseline is derived from the case's declared ground
        # truth inventory, not from any implementation output.  It proves the
        # scorer mechanics only and is never integration evidence.
        records = []
        by_key = {}
        inventory = expectations.get("record_inventory") or {}
        for entry in inventory.get("records") or []:
            key = (entry["record_key"], entry.get("row_identity"))
            by_key[key] = {
                "record_key": entry["record_key"],
                "fields": {},
                "field_sources": {},
            }
            if entry.get("row_identity"):
                by_key[key]["row_identity"] = entry["row_identity"]
            records.append(by_key[key])
        for field in expectations["expected_fields"]:
            key = (field["record_key"], field.get("row_identity"))
            record = by_key.get(key)
            if record is None:
                candidates = [item for (record_key, _), item in by_key.items()
                              if record_key == field["record_key"]]
                if len(candidates) == 1:
                    record = candidates[0]
            if record is None:
                raise AssertionError(
                    f"selfcheck inventory does not cover {field['record_key']}")
            record["fields"][field["field"]] = field["value"]
            if field.get("source_ref"):
                record["field_sources"][field["field"]] = field["source_ref"]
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
            "record_count": len(records),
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


def _full_observed_with(corpus, case_id: str, mutate):
    observed = _passing_observed(corpus)
    result = next(item for item in observed["case_results"]
                  if item["case_id"] == case_id)
    mutate(result)
    return observed


def _score_mutated(corpus, case_id: str, mutate) -> dict:
    return score_corpus(corpus, _full_observed_with(corpus, case_id, mutate))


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


def test_false_ready_is_detected(corpus):
    def mutate(result):
        result["status"] = "ready"
    score = _score_mutated(corpus, "E20", mutate)
    assert score["release_gate"]["passed"] is False
    assert score["metrics"]["false_ready"]["numerator"] == 1


def test_omission_is_detected(corpus):
    def mutate(result):
        result["records"] = [record for record in result["records"]
                             if record.get("row_identity")
                             != "CI-For Dealer (2)!22"]
        result["record_count"] = len(result["records"])
    score = _score_mutated(corpus, "E09", mutate)
    assert score["release_gate"]["passed"] is False
    assert score["metrics"]["omission"]["numerator"] == 1


def test_mixing_is_detected(corpus):
    def mutate(result):
        result["records"].append({
            "record_key": "SYN-P-1102",
            "row_identity": "CI-For Dealer (2)!foreign",
            "fields": {"part_code": "SYN-P-1102", "invoice_no": "SYN-INV-11002"},
        })
        result["record_count"] = len(result["records"])
    score = _score_mutated(corpus, "E11", mutate)
    assert score["release_gate"]["passed"] is False
    assert score["metrics"]["mixing"]["numerator"] == 1


def test_wrong_policy_is_detected(corpus):
    def mutate(result):
        result["issues"] = []
    score = _score_mutated(corpus, "E20", mutate)
    assert score["release_gate"]["passed"] is False
    assert score["metrics"]["wrong_policy"]["numerator"] == 1


def test_trace_gap_is_detected(corpus):
    def mutate(result):
        result["trace"]["refs"] = [
            ref for ref in result["trace"]["refs"]
            if not ref.startswith("check:PARTS_WEIGHT_QTY_X_UNIT")
        ]
    score = _score_mutated(corpus, "E01", mutate)
    assert score["release_gate"]["passed"] is False
    assert score["metrics"]["trace_gap"]["numerator"] == 1


def test_numeric_forbidden_value_is_normalized(corpus):
    def mutate(result):
        record = next(item for item in result["records"]
                      if item["record_key"] == "SYN-P-2101")
        record["fields"]["unit_price"] = "10.0"
    score = _score_mutated(corpus, "E21", mutate)
    assert score["release_gate"]["passed"] is False
    assert score["metrics"]["wrong_policy"]["numerator"] == 1


def test_missing_field_source_binding_is_trace_gap(corpus):
    def mutate(result):
        record = next(item for item in result["records"]
                      if item["record_key"] == "SYN-P-101")
        record["field_sources"].pop("unit_price")
    score = _score_mutated(corpus, "E01", mutate)
    assert score["release_gate"]["passed"] is False
    assert score["metrics"]["trace_gap"]["numerator"] == 1


def test_positive_record_count_checked_when_blocked(corpus):
    def mutate(result):
        result["records"] = [
            {"record_key": "SYN-P-701", "row_identity": "row:1",
             "fields": {"part_code": "SYN-P-701"}},
            {"record_key": "SYN-P-702", "row_identity": "row:2",
             "fields": {"part_code": "SYN-P-702"}},
        ]
        result["record_count"] = 2
    score = _score_mutated(corpus, "E07", mutate)
    assert score["release_gate"]["passed"] is False
    assert score["metrics"]["false_ready"]["numerator"] == 1


def test_nonblocking_issue_does_not_satisfy_required_block(corpus):
    def mutate(result):
        result["issues"] = [
            {"code": "MODEL_UNAVAILABLE", "scope": {"source_id": "src-final"},
             "blocking": False},
            {"code": "UNKNOWN_LAYOUT", "scope": {"sheet": "Unmapped Price Table"},
             "blocking": True},
        ]
    score = _score_mutated(corpus, "E20", mutate)
    assert score["release_gate"]["passed"] is False
    assert score["metrics"]["wrong_policy"]["numerator"] == 1


def test_missing_decision_path_is_rejected(corpus):
    def mutate(result):
        result.pop("decision_path", None)
    observed = _full_observed_with(corpus, "E01", mutate)
    with pytest.raises(CorpusError, match="missing essential keys"):
        score_corpus(corpus, observed)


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
         "numeric field must be a scalar"),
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


def _run_scorer_cli(tmp_path, observed: dict) -> subprocess.CompletedProcess:
    path = tmp_path / "observed.json"
    path.write_text(json.dumps(observed, ensure_ascii=False), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(EVAL_ROOT / "scorer.py"),
         "--observed", str(path)],
        capture_output=True, text=True, timeout=30, check=False)


def test_every_ready_case_declares_a_complete_inventory(corpus):
    for case in corpus.cases:
        expectations = case["expectations"]
        if expectations["expected_status"] != "ready":
            assert "record_inventory" not in expectations, case["case_id"]
            continue
        inventory = expectations["record_inventory"]
        assert inventory["mode"] == "complete", case["case_id"]
        records = inventory["records"]
        assert records, case["case_id"]
        identities = [(item["record_key"], item["row_identity"])
                      for item in records]
        assert all(row_identity for _, row_identity in identities)
        assert len(identities) == len(set(identities)), case["case_id"]


def test_extra_foreign_record_fails_complete_inventory(corpus):
    """Coordinator reproduction: consistent record_count must not hide extras."""
    def mutate(result):
        result["records"].append({
            "record_key": "FOREIGN",
            "row_identity": "foreign-row",
            "fields": {"qty": 1},
        })
        result["record_count"] = len(result["records"])

    score = _score_mutated(corpus, "E01", mutate)
    assert score["release_gate"]["passed"] is False
    assert "metric:mixing" in score["release_gate"]["failed_checks"]
    assert score["metrics"]["mixing"]["numerator"] == 1
    assert score["metrics"]["omission"]["numerator"] == 0
    e01 = next(item for item in score["cases"] if item["case_id"] == "E01")
    assert any("FOREIGN" in finding["message"] for finding in e01["findings"])


def test_extra_foreign_record_cli_exits_one(tmp_path, corpus):
    observed = _passing_observed(corpus)
    result = next(item for item in observed["case_results"]
                  if item["case_id"] == "E01")
    result["records"].append({"record_key": "FOREIGN",
                              "row_identity": "foreign-row",
                              "fields": {"qty": 1}})
    result["record_count"] = len(result["records"])
    completed = _run_scorer_cli(tmp_path, observed)
    assert completed.returncode == 1, completed.stderr
    score = json.loads(completed.stdout)
    assert score["release_gate"]["passed"] is False
    assert "metric:mixing" in score["release_gate"]["failed_checks"]


def test_unexpected_duplicate_identity_is_mixing(corpus):
    def mutate(result):
        result["records"].append({
            "record_key": "SYN-P-101",
            "row_identity": "foreign-row",
            "fields": {"qty": 1},
        })
        result["record_count"] = len(result["records"])

    score = _score_mutated(corpus, "E01", mutate)
    assert score["release_gate"]["passed"] is False
    assert score["metrics"]["mixing"]["numerator"] == 1


def test_unique_record_key_accepts_omitted_row_identity(corpus):
    """A unique record_key is a stable identity; row_identity stays optional."""
    def mutate(result):
        for record in result["records"]:
            record.pop("row_identity", None)

    score = _score_mutated(corpus, "E01", mutate)
    assert score["release_gate"]["passed"] is True, score["metrics"]


def test_duplicate_record_key_requires_row_identity(corpus):
    def mutate(result):
        for record in result["records"]:
            record.pop("row_identity", None)

    score = _score_mutated(corpus, "E09", mutate)
    assert score["release_gate"]["passed"] is False
    assert score["metrics"]["omission"]["numerator"] == 1
    assert score["metrics"]["mixing"]["numerator"] == 1


def test_missing_inventory_record_is_omission(corpus):
    def mutate(result):
        result["records"] = [record for record in result["records"]
                             if record["record_key"] != "SYN-P-102"]
        result["record_count"] = len(result["records"])

    score = _score_mutated(corpus, "E01", mutate)
    assert score["release_gate"]["passed"] is False
    assert score["metrics"]["omission"]["numerator"] == 1
    assert any("missing" in finding["message"]
               for finding in score["metrics"]["omission"]["findings"])


def test_record_inventory_is_order_insensitive(corpus):
    def mutate(result):
        result["records"].reverse()
        result["record_count"] = len(result["records"])

    score = _score_mutated(corpus, "E01", mutate)
    assert score["release_gate"]["passed"] is True, score["metrics"]


def test_partial_or_missing_inventory_cannot_be_scored(corpus):
    case = deepcopy(next(item for item in corpus.cases
                         if item["case_id"] == "E01"))
    observed = next(item for item in _passing_observed(corpus)["case_results"]
                    if item["case_id"] == "E01")
    case["expectations"]["record_inventory"]["mode"] = "partial"
    with pytest.raises(CorpusError, match="partial"):
        score_case(case, observed)
    case["expectations"].pop("record_inventory")
    with pytest.raises(CorpusError, match="no record_inventory"):
        score_case(case, observed)


@pytest.mark.parametrize("field", sorted(OBSERVED_NUMERIC_FIELDS))
def test_nonfinite_text_rejected_for_every_numeric_field(corpus, field):
    def mutate(result):
        result["records"][0]["fields"][field] = "NaN"

    observed = _full_observed_with(corpus, "E01", mutate)
    with pytest.raises(CorpusError, match="non-finite numeric"):
        score_corpus(corpus, observed)


@pytest.mark.parametrize(
    "value",
    ["NaN", "Infinity", "-Infinity", "1e999", "1E+1000000",
     "1e999999999999999999999", "1,000", "0x10", " 10.00 ", "10.00\n", "",
     True, False, [1], {"nested": 1}, None, 10 ** 100, float("inf"),
     float("nan"), 1e300],
    ids=["nan-text", "infinity-text", "neg-infinity-text", "huge-exponent",
         "huge-exponent-plus", "exponent-overflow", "comma", "hex",
         "whitespace", "trailing-newline", "empty", "true", "false", "list",
         "dict", "null", "huge-int", "inf-float", "nan-float", "huge-float"],
)
def test_malformed_numeric_values_are_rejected(corpus, value):
    def mutate(result):
        result["records"][0]["fields"]["unit_weight"] = value

    observed = _full_observed_with(corpus, "E01", mutate)
    with pytest.raises(CorpusError):
        score_corpus(corpus, observed)


def test_huge_integer_numeric_error_is_bounded(corpus):
    def mutate(result):
        result["records"][0]["fields"]["unit_weight"] = 10 ** 5000

    observed = _full_observed_with(corpus, "E01", mutate)
    with pytest.raises(CorpusError, match="bit_length"):
        score_corpus(corpus, observed)


def test_valid_unassessed_numeric_field_still_passes(corpus):
    def mutate(result):
        result["records"][0]["fields"]["unit_weight"] = "10.00"

    score = _score_mutated(corpus, "E01", mutate)
    assert score["release_gate"]["passed"] is True, score["metrics"]


def test_unknown_observed_field_is_rejected(corpus):
    def mutate(result):
        result["records"][0]["fields"]["unit_weight_renamed"] = "NaN"

    observed = _full_observed_with(corpus, "E01", mutate)
    with pytest.raises(CorpusError, match="unknown observed field"):
        score_corpus(corpus, observed)


def test_nonfinite_numeric_text_cli_exits_two(tmp_path, corpus):
    observed = _passing_observed(corpus)
    result = next(item for item in observed["case_results"]
                  if item["case_id"] == "E01")
    result["records"][0]["fields"]["unit_weight"] = "NaN"
    completed = _run_scorer_cli(tmp_path, observed)
    assert completed.returncode == 2, completed.stdout
    assert "SCORE ERROR" in completed.stderr
    assert "non-finite numeric" in completed.stderr


def test_huge_exponent_cli_rejects_without_hanging(tmp_path, corpus):
    observed = _passing_observed(corpus)
    result = next(item for item in observed["case_results"]
                  if item["case_id"] == "E01")
    result["records"][0]["fields"]["unit_weight"] = "1e999999999999999999999"
    completed = _run_scorer_cli(tmp_path, observed)
    assert completed.returncode == 2, completed.stdout
    assert "exponent" in completed.stderr


def test_exact_duplicate_with_row_identity_is_invalid(corpus):
    def mutate(result):
        result["records"].append(deepcopy(result["records"][0]))
        result["record_count"] = len(result["records"])

    observed = _full_observed_with(corpus, "E01", mutate)
    with pytest.raises(CorpusError, match="row_identity"):
        score_corpus(corpus, observed)


def test_exact_duplicate_without_row_identity_is_mixing(corpus):
    def mutate(result):
        for record in result["records"]:
            record.pop("row_identity", None)
        result["records"].append(deepcopy(result["records"][0]))
        result["record_count"] = len(result["records"])

    score = _score_mutated(corpus, "E01", mutate)
    assert score["release_gate"]["passed"] is False
    assert score["metrics"]["mixing"]["numerator"] == 1
