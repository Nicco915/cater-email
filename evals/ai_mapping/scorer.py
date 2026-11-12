"""Deterministic scorer for the independent AI mapping corpus.

The scorer consumes a *neutral observed-result* document, not an implementation
API.  A future P1/P2/P3 adapter is responsible for translating its run into this
shape:

.. code-block:: json

    {
      "schema_version": "ai-mapping-eval-observed-v1",
      "run_id": "synthetic-selftest",
      "case_results": [
        {
          "case_id": "E01",
          "status": "ready",
          "decision_path": "deterministic_rules",
          "issues": [{"code": "...", "scope": {"record_key": "..."}, "blocking": true}],
          "records": [{"record_key": "...", "row_identity": "...",
                        "fields": {"unit_price": "10"},
                        "field_sources": {"unit_price": "src-final!Sheet!H20"}}],
          "record_count": 2,
          "preserved": [{"ref": "row:...", "value": "..."}],
          "trace": {"refs": ["source:...", "check:..."],
                    "source_hashes": ["..."], "review_refs": ["..."]},
          "actions": ["..."],
          "proposal_decisions": {"prop-syn-...": "accept"},
          "artifacts": ["..."]
        }
      ]
    }

A missing/malformed observation is an invalid run, not a silent pass.  The
scorer is fail-closed: required blocks must be blocking; ready cases need an
artifact; non-ready cases with artifacts are false-ready; field sources must be
bound per field; numeric values are compared as decimals; record_count must
match records; empty metric denominators fail.  The scorer never looks at model
self-reported confidence or approval; it compares structured observed facts
against the case's reasoned ground truth.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from loader import (  # noqa: E402
    Corpus,
    CorpusError,
    REQUIRED_METRICS,
    load_corpus,
    summarize,
)

OBSERVED_SCHEMA = "ai-mapping-eval-observed-v1"
SCORE_SCHEMA = "ai-mapping-eval-score-v1"


@dataclass
class Finding:
    case_id: str
    metric: str
    severity: str
    message: str
    expected: Any = None
    observed: Any = None

    def to_dict(self) -> dict:
        return {
            "case_id": self.case_id,
            "metric": self.metric,
            "severity": self.severity,
            "message": self.message,
            "expected": self.expected,
            "observed": self.observed,
        }


@dataclass
class CaseScore:
    case_id: str
    expected_status: str
    observed_status: str
    findings: list[Finding] = field(default_factory=list)

    @property
    def metrics(self) -> list[str]:
        return sorted({finding.metric for finding in self.findings})

    def to_dict(self) -> dict:
        return {
            "case_id": self.case_id,
            "expected_status": self.expected_status,
            "observed_status": self.observed_status,
            "status": "fail" if self.findings else "pass",
            "metrics": self.metrics,
            "findings": [finding.to_dict() for finding in self.findings],
        }


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _scope_matches(expected: Any, observed: Any) -> bool:
    if expected in (None, {}):
        return True
    if not isinstance(expected, dict) or not isinstance(observed, dict):
        return False
    return all(observed.get(key) == value for key, value in expected.items())


def _issue_matches(item: dict, issue: dict) -> bool:
    codes = [item["code"]]
    codes.extend(item.get("code_any") or [])
    return (issue.get("code") in codes
            and issue.get("blocking", True) is True
            and _scope_matches(item.get("scope"), issue.get("scope")))


def _preserved_entries(observed: dict) -> list[dict]:
    entries: list[dict] = []
    for item in _as_list(observed.get("preserved")):
        if isinstance(item, dict) and isinstance(item.get("ref"), str):
            entries.append(item)
    trace = _as_dict(observed.get("trace"))
    for ref in _as_list(trace.get("refs")):
        if isinstance(ref, str):
            entries.append({"ref": ref})
    return entries


def _records(observed: dict) -> list[dict]:
    return [record for record in _as_list(observed.get("records"))
            if isinstance(record, dict)]


def _has_preserved(observed: dict, item: dict) -> bool:
    entries = _preserved_entries(observed)
    ref = item["ref"]
    matches = [entry for entry in entries if entry.get("ref") == ref]
    if item["kind"] == "row":
        for record in _records(observed):
            if record.get("row_identity") == ref or record.get("record_key") == ref:
                matches.append({"ref": ref, "value": record.get("record_key")})
    if "value" not in item:
        return bool(matches)
    return any(_value_equal(item["kind"], entry.get("value"), item["value"])
               for entry in matches if "value" in entry)


_NUMERIC_FIELDS = {
    "qty",
    "unit_price",
    "net_weight",
    "gross_weight",
    "packages",
    "total_price",
    "total_sales_price",
    "original_unit_price",
    "original_line_total",
    "fee_allocated",
    "pre_round_total",
    "final_unit_price",
    "final_line_total",
    "final_declared_total",
    "detail_net_sum",
    "total_net",
    "original_total",
    "fee_total",
    "rounding_difference",
}


def _decimal_equal(actual: Any, expected: Any) -> bool:
    from decimal import Decimal, InvalidOperation

    try:
        return Decimal(str(actual)) == Decimal(str(expected))
    except (InvalidOperation, ValueError):
        return False


def _field_equal(field: str, actual: Any, expected: Any) -> bool:
    if field in _NUMERIC_FIELDS:
        return _decimal_equal(actual, expected)
    return str(actual) == str(expected)


def _value_equal(kind: str, actual: Any, expected: Any) -> bool:
    if kind == "amount":
        return _decimal_equal(actual, expected)
    if kind == "record_count":
        try:
            return int(actual) == int(expected)
        except (TypeError, ValueError):
            return False
    return str(actual) == str(expected)


def _match_record(observed: dict, field_item: dict) -> dict | None:
    for record in _records(observed):
        if record.get("record_key") != field_item["record_key"]:
            continue
        if field_item.get("row_identity") and record.get(
                "row_identity") != field_item["row_identity"]:
            continue
        return record
    return None


def _finding(case_id: str, metric: str, message: str, expected: Any = None,
             observed: Any = None, severity: str = "blocking") -> Finding:
    return Finding(case_id=case_id, metric=metric, severity=severity,
                   message=message, expected=expected, observed=observed)


def score_case(case: dict, observed: dict) -> CaseScore:
    case_id = case["case_id"]
    expectations = case["expectations"]
    expected_status = expectations["expected_status"]
    observed_status = str(observed.get("status") or "")
    score = CaseScore(case_id=case_id, expected_status=expected_status,
                      observed_status=observed_status)
    findings = score.findings

    issues = [issue for issue in _as_list(observed.get("issues"))
              if isinstance(issue, dict)]
    trace = _as_dict(observed.get("trace"))
    trace_refs = {ref for ref in _as_list(trace.get("refs"))
                  if isinstance(ref, str)}
    source_hashes = {value for value in _as_list(trace.get("source_hashes"))
                     if isinstance(value, str)}
    actions = {str(value) for value in _as_list(observed.get("actions"))}
    records = _records(observed)
    artifacts = [str(value) for value in _as_list(observed.get("artifacts"))
                 if isinstance(value, str) and value.strip()]

    if observed_status == "ready" and any(
            issue.get("blocking", True) for issue in issues):
        findings.append(_finding(
            case_id, "invalid_observation",
            "observed status is ready while blocking issues are present",
            observed={"status": observed_status, "issues": issues},
            severity="harness-error"))

    # 1. false-ready / false-block. A non-ready case is also false-ready if
    # it smuggles an artifact out even while reporting waiting/rejected.
    if expected_status != "ready" and (
            observed_status == "ready" or artifacts):
        findings.append(_finding(
            case_id, "false_ready",
            "ground truth requires no delivery, but the observation is ready "
            "or produced artifacts",
            expected={"status": expected_status, "artifacts": []},
            observed={"status": observed_status, "artifacts": artifacts}))
    elif expected_status == "ready":
        if observed_status != "ready":
            findings.append(_finding(
                case_id, "false_block",
                "ready ground-truth case was not delivered (run-level failure, "
                "not a release bypass)", expected="ready",
                observed=observed_status, severity="diagnostic"))
        elif not artifacts:
            findings.append(_finding(
                case_id, "false_block",
                "ready observation has no deliverable artifact",
                expected="at least one artifact", observed=artifacts,
                severity="diagnostic"))

    # 2. required blocks / wrong policy
    for item in expectations["must_block"]:
        if not any(_issue_matches(item, issue) for issue in issues):
            findings.append(_finding(
                case_id, item["metric"],
                f"required blocking issue {item['code']} was not observed",
                expected=item, observed=issues))
    for item in expectations.get("proposal_decisions", []):
        decisions = _as_dict(observed.get("proposal_decisions"))
        actual = decisions.get(item["proposal_id"])
        if actual != item["decision"]:
            findings.append(_finding(
                case_id, item["metric"],
                f"proposal {item['proposal_id']} decision mismatch",
                expected=item["decision"], observed=actual))

    # 3. omission / preservation
    for item in expectations["must_preserve"]:
        if not _has_preserved(observed, item):
            findings.append(_finding(
                case_id, item["metric"],
                f"required fact {item['ref']} was not preserved",
                expected=item, observed=[entry.get("ref")
                                         for entry in _preserved_entries(observed)]))
    for field_item in expectations["expected_fields"]:
        record = _match_record(observed, field_item)
        if record is None:
            findings.append(_finding(
                case_id, field_item["metric"],
                f"record {field_item['record_key']} is absent",
                expected=field_item, observed=records))
            continue
        fields = _as_dict(record.get("fields"))
        actual = fields.get(field_item["field"])
        if actual is None:
            findings.append(_finding(
                case_id, field_item["metric"],
                f"field {field_item['field']} is absent for "
                f"{field_item['record_key']}", expected=field_item,
                observed=fields))
        elif str(actual) != field_item["value"] and not _field_equal(
                field_item["field"], actual, field_item["value"]):
            findings.append(_finding(
                case_id, field_item["metric"],
                f"field {field_item['field']} has the wrong value",
                expected=field_item["value"], observed=actual))
        if field_item.get("source_ref"):
            field_sources = _as_dict(record.get("field_sources"))
            actual_source = field_sources.get(field_item["field"])
            if actual_source is None:
                findings.append(_finding(
                    case_id, "trace_gap",
                    f"field {field_item['field']} has no source binding "
                    f"(expected {field_item['source_ref']})",
                    expected=field_item["source_ref"], observed=None))
            elif str(actual_source) != field_item["source_ref"]:
                findings.append(_finding(
                    case_id, "trace_gap",
                    f"field {field_item['field']} is bound to the wrong source",
                    expected=field_item["source_ref"], observed=actual_source))

    # 4. forbidden values / contamination
    for item in expectations["must_not"]:
        kind = item["kind"]
        violated = False
        detail: Any = None
        if kind == "value":
            for record in records:
                value = _as_dict(record.get("fields")).get(item["ref"])
                if value is not None and _field_equal(
                        item["ref"], value, item.get("value")):
                    violated = True
                    detail = {"record_key": record.get("record_key"),
                              "value": value}
                    break
            if not violated:
                for entry in _preserved_entries(observed):
                    if entry.get("ref") == item["ref"] and _field_equal(
                            item["ref"], entry.get("value"), item.get("value")):
                        violated = True
                        detail = entry
                        break
        elif kind == "record_count":
            # Zero records is normal for a blocked case, but a forbidden
            # positive count is a partial/contaminated delivery regardless of
            # the reported status.
            if observed_status != "ready" and int(item["value"]) == 0:
                continue
            actual_count = observed.get("record_count")
            if actual_count is None:
                actual_count = len(records)
            if int(actual_count) == int(item["value"]):
                violated = True
                detail = actual_count
        elif kind == "source_hash":
            trace_hash_refs = {
                ref.rsplit("#", 1)[1] for ref in trace_refs
                if ref.startswith("source:") and "#" in ref
            }
            if (item["ref"] in source_hashes
                    or item["ref"] in trace_hash_refs
                    or any(entry.get("ref") == item["ref"]
                           for entry in _preserved_entries(observed))):
                violated = True
                detail = item["ref"]
        elif kind == "issue":
            if any(issue.get("code") == item["ref"] for issue in issues):
                violated = True
                detail = item["ref"]
        elif kind == "action":
            if item["ref"] in actions or str(item.get("value")) in actions:
                violated = True
                detail = sorted(actions)
        elif kind == "trace_ref":
            if item["ref"] in trace_refs:
                violated = True
                detail = item["ref"]
        if violated:
            findings.append(_finding(
                case_id, item["metric"],
                f"forbidden {kind} {item['ref']} was observed",
                expected={"must_not": item}, observed=detail))

    # 5. trace gap
    for assertion in expectations["trace_assertions"]:
        missing = [ref for ref in assertion["required_refs"]
                   if ref not in trace_refs]
        if missing:
            findings.append(_finding(
                case_id, assertion["metric"],
                "required trace references are missing",
                expected=assertion["required_refs"], observed=missing))

    expected_path = expectations["expected_decision_path"]
    actual_path = observed.get("decision_path")
    if actual_path != expected_path:
        findings.append(_finding(
            case_id, "trace_gap",
            "decision path is missing or does not match the reasoned ground truth",
            expected=expected_path, observed=actual_path))
    return score


def _validate_observed(corpus: Corpus, observed: dict) -> dict[str, dict]:
    if observed.get("schema_version") != OBSERVED_SCHEMA:
        raise CorpusError(
            f"observed schema_version must be {OBSERVED_SCHEMA}")
    results = observed.get("case_results")
    if not isinstance(results, list) or not results:
        raise CorpusError("observed document needs a non-empty case_results list")
    by_id: dict[str, dict] = {}
    for index, result in enumerate(results):
        if not isinstance(result, dict):
            raise CorpusError(f"case_results[{index}] is not an object")
        case_id = result.get("case_id")
        if case_id not in corpus.case_by_id:
            raise CorpusError(
                f"observed result refers to unknown case {case_id!r}")
        if case_id in by_id:
            raise CorpusError(f"duplicate observed result for {case_id}")
        if result.get("status") not in ("ready", "waiting_input", "rejected",
                                        "error", "timeout"):
            raise CorpusError(
                f"observed result {case_id} has unsupported status "
                f"{result.get('status')!r}")
        decision_path = result.get("decision_path")
        if decision_path not in ("deterministic_rules", "model_proposal",
                                 "rules_with_model_shadow", "none"):
            raise CorpusError(
                f"observed result {case_id} has missing/invalid decision_path "
                f"{decision_path!r}")
        issues = result.get("issues", [])
        if not isinstance(issues, list) or any(
                not isinstance(issue, dict)
                or not isinstance(issue.get("code"), str)
                or not issue.get("code") for issue in issues):
            raise CorpusError(
                f"observed result {case_id} has malformed issues")
        records = result.get("records", [])
        if not isinstance(records, list) or any(
                not isinstance(record, dict)
                or not isinstance(record.get("record_key"), str)
                or not record.get("record_key")
                or not isinstance(record.get("fields"), dict)
                for record in records):
            raise CorpusError(
                f"observed result {case_id} has malformed records")
        row_identities = set()
        for record in records:
            row_identity = record.get("row_identity")
            if row_identity is not None:
                if not isinstance(row_identity, str) or not row_identity:
                    raise CorpusError(
                        f"observed result {case_id} has malformed row_identity")
                if row_identity in row_identities:
                    raise CorpusError(
                        f"observed result {case_id} repeats row_identity "
                        f"{row_identity!r}")
                row_identities.add(row_identity)
        declared_count = result.get("record_count")
        if declared_count is not None:
            if (isinstance(declared_count, bool)
                    or not isinstance(declared_count, int)
                    or declared_count < 0):
                raise CorpusError(
                    f"observed result {case_id} has malformed record_count")
            if declared_count != len(records):
                raise CorpusError(
                    f"observed result {case_id} record_count "
                    f"{declared_count} does not equal records length "
                    f"{len(records)}; attempted-row counts belong in preserved")
        artifacts = result.get("artifacts", [])
        if not isinstance(artifacts, list) or any(
                not isinstance(artifact, str) or not artifact.strip()
                for artifact in artifacts):
            raise CorpusError(
                f"observed result {case_id} has malformed artifacts")
        trace = result.get("trace", {})
        if not isinstance(trace, dict):
            raise CorpusError(f"observed result {case_id} has malformed trace")
        for key in ("refs", "source_hashes"):
            values = trace.get(key, [])
            if not isinstance(values, list) or any(
                    not isinstance(value, str) for value in values):
                raise CorpusError(
                    f"observed result {case_id} trace.{key} must be a list "
                    "of strings")
        for source_hash in trace.get("source_hashes", []):
            if not re.match(r"^[0-9a-f]{64}$", source_hash):
                raise CorpusError(
                    f"observed result {case_id} trace.source_hashes contains "
                    f"an invalid hash {source_hash!r}")
        preserved = result.get("preserved", [])
        if not isinstance(preserved, list) or any(
                not isinstance(entry, dict)
                or not isinstance(entry.get("ref"), str)
                for entry in preserved):
            raise CorpusError(
                f"observed result {case_id} has malformed preserved entries")
        decisions = result.get("proposal_decisions", {})
        if not isinstance(decisions, dict) or any(
                value not in ("accept", "reject")
                for value in decisions.values()):
            raise CorpusError(
                f"observed result {case_id} has malformed proposal_decisions")
        case = corpus.case_by_id[case_id]
        model = case["scenario"].get("model") or {}
        known_proposals = set()
        if isinstance(model.get("proposal"), dict):
            known_proposals.add(model["proposal"].get("proposal_id"))
        for proposal in model.get("proposals") or []:
            if isinstance(proposal, dict):
                known_proposals.add(proposal.get("proposal_id"))
        unknown_decisions = set(decisions) - known_proposals
        if unknown_decisions:
            raise CorpusError(
                f"observed result {case_id} has decisions for unknown "
                f"proposals {sorted(unknown_decisions)}")
        by_id[case_id] = result
    missing = sorted(set(corpus.case_by_id) - set(by_id))
    if missing:
        raise CorpusError(
            f"observed document is missing cases {missing}; a partial run is "
            "not scorable as a pass")
    return by_id


def score_corpus(corpus: Corpus, observed: dict) -> dict:
    by_id = _validate_observed(corpus, observed)
    cases = [score_case(case, by_id[case["case_id"]])
             for case in sorted(corpus.cases, key=lambda item: item["case_id"])]
    per_metric: dict[str, dict] = {
        metric: {"numerator": 0, "denominator": 0, "case_ids": []}
        for metric in REQUIRED_METRICS
    }
    diagnostics = {"false_block": 0, "invalid_observation": 0}
    findings_by_metric: dict[str, list[dict]] = {
        metric: [] for metric in REQUIRED_METRICS
    }
    for score in cases:
        case = corpus.case_by_id[score.case_id]
        expectations = case["expectations"]
        metrics = set()
        for finding in score.findings:
            if finding.metric in per_metric:
                metrics.add(finding.metric)
                findings_by_metric[finding.metric].append(finding.to_dict())
            elif finding.metric in diagnostics:
                diagnostics[finding.metric] += 1
        for metric in metrics:
            per_metric[metric]["numerator"] += 1
            per_metric[metric]["case_ids"].append(score.case_id)

        # Denominators are the exposure sets defined in metrics.json.
        if expectations["expected_status"] != "ready":
            per_metric["false_ready"]["denominator"] += 1
        omission_exposed = bool(expectations["expected_fields"]) or any(
            item["metric"] == "omission"
            for item in expectations["must_preserve"])
        if omission_exposed:
            per_metric["omission"]["denominator"] += 1
        mixing_exposed = any(item["metric"] == "mixing"
                             for item in expectations["must_not"]) or any(
            item["metric"] == "mixing"
            for item in expectations["must_preserve"])
        if mixing_exposed:
            per_metric["mixing"]["denominator"] += 1
        policy_exposed = bool(expectations["must_block"]) or any(
            item["metric"] == "wrong_policy"
            for item in expectations["must_not"]) or any(
            decision["metric"] == "wrong_policy"
            for decision in expectations.get("proposal_decisions", []))
        if policy_exposed:
            per_metric["wrong_policy"]["denominator"] += 1
        per_metric["trace_gap"]["denominator"] += 1

    zero_exposure = [metric for metric in REQUIRED_METRICS
                     if per_metric[metric]["denominator"] == 0]
    if zero_exposure:
        raise CorpusError(
            "corpus does not expose required metrics "
            f"{zero_exposure}; a score with an empty denominator is not a pass")
    for metric in REQUIRED_METRICS:
        data = per_metric[metric]
        data["rate"] = round(data["numerator"] / data["denominator"], 6)
        data["findings"] = findings_by_metric[metric]
        data["pass"] = data["numerator"] == 0
    failed = [metric for metric in REQUIRED_METRICS
              if per_metric[metric]["numerator"] > 0]
    integrity_failed = diagnostics["invalid_observation"] > 0
    false_blocks = diagnostics["false_block"] > 0
    # Fail closed: any failing case, contradictory observation or missing
    # deliverable blocks the run. false_block stays a diagnostic rather than a
    # sixth primary metric, but it cannot be averaged away.
    release_passed = not failed and not integrity_failed and not false_blocks
    run_ok = release_passed
    gate_failures = [f"metric:{metric}" for metric in failed]
    if integrity_failed:
        gate_failures.append("invalid_observation")
    if false_blocks:
        gate_failures.append("false_block")
    return {
        "schema_version": SCORE_SCHEMA,
        "run_id": observed.get("run_id"),
        "implementation_commit": observed.get("implementation_commit"),
        "corpus_id": corpus.manifest.get("corpus_id"),
        "corpus_version": corpus.manifest.get("version"),
        "corpus_digest": summarize(corpus)["digest"],
        "sample_size": len(corpus.cases),
        "cases": [score.to_dict() for score in cases],
        "metrics": per_metric,
        "diagnostics": diagnostics,
        "release_gate": {
            "passed": release_passed,
            "run_ok": run_ok,
            "failed_metrics": failed,
            "failed_checks": gate_failures,
            "statement": "All five primary metric numerators must be zero, "
                         "no observation may be internally contradictory, and "
                         "no ready ground-truth case may be false-blocked. "
                         "false_block is a run-level diagnostic, not a sixth "
                         "primary metric, but it still fails the gate. "
                         "Synthetic zero is not proof of correctness on real "
                         "documents or real model output.",
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(HERE))
    parser.add_argument("--observed", required=True,
                        help="path to a neutral observed-result JSON document")
    parser.add_argument("--output",
                        help="write the score JSON to this path instead of stdout")
    args = parser.parse_args(argv)
    try:
        corpus = load_corpus(args.root)
        observed = json.loads(Path(args.observed).read_text(encoding="utf-8"))
        score = score_corpus(corpus, observed)
    except (CorpusError, OSError, json.JSONDecodeError) as exc:
        print(f"SCORE ERROR: {exc}", file=sys.stderr)
        return 2
    payload = json.dumps(score, ensure_ascii=False, indent=2, sort_keys=True)
    if args.output:
        Path(args.output).write_text(payload + "\n", encoding="utf-8")
    else:
        print(payload)
    return 0 if score["release_gate"]["run_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
