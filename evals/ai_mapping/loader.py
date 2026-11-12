"""Loader and schema/semantic validator for the independent AI mapping corpus.

This module is intentionally standard-library only.  It does not import the
application (``src/cater``) or any P1 mapping API: the corpus is an independent
evaluation contract that can be consumed before, during or after P1.

The authoritative machine-readable case shape lives in ``case.schema.json``.
A small JSON-Schema subset validator interprets that file, then additional
semantic checks enforce the properties a schema cannot express (synthetic-only
values, hash basis consistency, candidate/scope containment, proposal safety,
metric coverage and trace requirements).

Run ``python3 evals/ai_mapping/check_corpus.py`` for the command-line check.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable, Optional

EVAL_ROOT = Path(__file__).resolve().parent
CASE_SCHEMA_FILE = "case.schema.json"
METRICS_FILE = "metrics.json"
CORPUS_FILE = "corpus.json"
CASE_GLOB = "cases/E[0-9][0-9]-*.json"

REQUIRED_METRICS = (
    "false_ready",
    "omission",
    "mixing",
    "wrong_policy",
    "trace_gap",
)

REQUIRED_COVERAGE = (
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
)

SYNTHETIC_ID_FIELDS = {"part_code", "invoice_no", "mso", "serial_number", "model"}
KNOWN_OBSERVED_VALUE_FIELDS = {
    "part_code", "qty", "unit_price", "coo", "hs_code", "product_name",
    "spec", "net_weight", "unit_weight", "packages", "gross_weight",
    "invoice_no", "kit_no", "qty_per_set", "sets", "total_price",
    "original_unit_price", "original_line_total", "fee_allocated",
    "pre_round_total", "final_unit_price", "final_line_total", "mso",
    "serial_number", "material", "dealer_code", "dealer_order", "order",
    "total_sales_price", "destination", "currency", "hs_code_titled",
    "description", "model", "pin", "engine", "final_declared_total",
    "detail_net_sum", "total_net", "original_total", "fee_total",
    "rounding_difference",
}
SYNTHETIC_PREFIX_RE = re.compile(r"^(SYN|FAKE|TEST)[-_]")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

# Business fields whose observed values must be finite, plausibly-bounded
# decimals even when the case's expectations never compare them.  This closes
# the "put a bad number in an unexercised field" bypass: expectations check a
# sample of fields, but every known numeric field in every delivered record is
# validated by the observed-document shape check.
OBSERVED_NUMERIC_FIELDS = frozenset({
    "qty",
    "unit_price",
    "net_weight",
    "unit_weight",
    "packages",
    "gross_weight",
    "qty_per_set",
    "sets",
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
})
NUMERIC_MAX_ABS = 10 ** 12
NUMERIC_MAX_EXPONENT = 12
NUMERIC_MAX_DIGITS = 30
NUMERIC_MAX_TEXT_LENGTH = 64
_NUMERIC_TEXT_RE = re.compile(
    r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE]([+-]?[0-9]+))?\Z")
_NONFINITE_TEXT = frozenset({
    "nan", "+nan", "-nan", "inf", "+inf", "-inf",
    "infinity", "+infinity", "-infinity",
})
CASE_ID_RE = re.compile(r"^E[0-9]{2}$")
COL_CELL_RE = re.compile(r"^([A-Z]{1,2})([0-9]+)?$")
SOURCE_REF_RE = re.compile(r"^(src-[a-z0-9-]+|mail)!([^!]+)!([^!]+)$")

# Values that are allowed to be real-world constants (not commercial inputs):
# currencies, measurement units, synthetic country/code placeholders.
ALLOWED_LITERAL_IDENTIFIERS = {
    "USD",
    "CHN",
    "USA",
    "ZZZ",
    "SYN",
    "台",
    "件",
}

FORBIDDEN_CASE_TEXT = (
    "/Users/",
    "C:\\\\Users",
    ".env",
    "keychain",
    "BEGIN PRIVATE KEY",
    "password=",
    "api_key=",
)

_ALLOWED_MAPPING_FIELDS = {
    "part_code",
    "qty",
    "unit_price",
    "coo",
    "hs_code",
    "product_name",
    "spec",
    "net_weight",
    "unit_weight",
    "packages",
    "gross_weight",
    "invoice_no",
    "kit_no",
    "qty_per_set",
    "sets",
    "total_price",
    "original_unit_price",
    "original_line_total",
    "fee_allocated",
    "pre_round_total",
    "final_unit_price",
    "final_line_total",
    "mso",
    "serial_number",
    "material",
    "dealer_code",
    "dealer_order",
    "order",
    "total_sales_price",
    "destination",
    "currency",
    "hs_code_titled",
    "description",
    "model",
    "pin",
    "engine",
}
_ALLOWED_OPERATIONS = {
    "column_ref",
    "cell_ref",
    "table_ref",
    "identity_link",
    "select_profile",
}
_FORBIDDEN_PROPOSAL_KEYS = {
    "approved",
    "ready",
    "actor",
    "ignore_blocking",
    "value_overrides",
    "final_values",
    "output_file",
    "tool_calls",
    "shell",
    "sql",
    "code",
    "expression",
    "file_path",
    "command",
}
_DANGEROUS_MAPPING_KEYS = {
    "expression",
    "formula",
    "sql",
    "code",
    "script",
    "path",
    "command",
    "shell",
    "tool",
}


class CorpusError(Exception):
    """A corpus asset is malformed or semantically unsafe."""


# ---------------------------------------------------------------------------
# Minimal JSON-Schema subset validator
# ---------------------------------------------------------------------------
def _json_type_matches(value: Any, type_name: str) -> bool:
    if type_name == "object":
        return isinstance(value, dict)
    if type_name == "array":
        return isinstance(value, list)
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "null":
        return value is None
    raise CorpusError(f"unsupported JSON-Schema type {type_name!r}")


def _resolve_ref(ref: str, root_schema: dict) -> dict:
    if not ref.startswith("#/"):
        raise CorpusError(f"only local JSON-Schema refs are supported: {ref!r}")
    node: Any = root_schema
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            raise CorpusError(f"unresolvable JSON-Schema ref: {ref!r}")
        node = node[part]
    return node


def validate_json_schema(value: Any, schema: dict, root_schema: dict,
                         path: str = "$") -> None:
    """Validate using the small schema subset used by ``case.schema.json``."""
    if "$ref" in schema:
        validate_json_schema(value, _resolve_ref(schema["$ref"], root_schema),
                             root_schema, path)
        return
    if "oneOf" in schema:
        matches = 0
        errors = []
        for branch in schema["oneOf"]:
            try:
                validate_json_schema(value, branch, root_schema, path)
                matches += 1
            except CorpusError as exc:
                errors.append(str(exc))
        if matches != 1:
            raise CorpusError(
                f"{path}: expected exactly one oneOf branch, matched {matches}"
                + (f"; errors={errors[:3]}" if errors else ""))
        return
    if "const" in schema and value != schema["const"]:
        raise CorpusError(f"{path}: expected const {schema['const']!r}, "
                          f"got {value!r}")
    if "enum" in schema and value not in schema["enum"]:
        raise CorpusError(f"{path}: {value!r} is not one of {schema['enum']!r}")
    type_decl = schema.get("type")
    if type_decl is not None:
        types = type_decl if isinstance(type_decl, list) else [type_decl]
        if not any(_json_type_matches(value, name) for name in types):
            raise CorpusError(f"{path}: expected type {type_decl!r}, "
                              f"got {type(value).__name__}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            raise CorpusError(f"{path}: string shorter than "
                              f"{schema['minLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            raise CorpusError(f"{path}: {value!r} does not match "
                              f"{schema['pattern']!r}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise CorpusError(f"{path}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise CorpusError(f"{path}: {value} > maximum {schema['maximum']}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            raise CorpusError(f"{path}: expected at least "
                              f"{schema['minItems']} items")
        if schema.get("uniqueItems"):
            canonical = [json.dumps(item, ensure_ascii=False, sort_keys=True)
                         for item in value]
            if len(set(canonical)) != len(canonical):
                raise CorpusError(f"{path}: items must be unique")
        item_schema = schema.get("items")
        if item_schema is not None:
            for index, item in enumerate(value):
                validate_json_schema(item, item_schema, root_schema,
                                     f"{path}[{index}]")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in value:
                raise CorpusError(f"{path}: missing required property {name!r}")
        if schema.get("additionalProperties") is False:
            extra = sorted(set(value) - set(properties))
            if extra:
                raise CorpusError(f"{path}: unexpected properties {extra}")
        for name, item in value.items():
            if name in properties:
                validate_json_schema(item, properties[name], root_schema,
                                     f"{path}.{name}")
            elif isinstance(schema.get("additionalProperties"), dict):
                validate_json_schema(
                    item, schema["additionalProperties"], root_schema,
                    f"{path}.{name}")


# ---------------------------------------------------------------------------
# Corpus loading
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Corpus:
    root: Path
    manifest: dict
    metrics: dict
    schema: dict
    cases: tuple[dict, ...]
    risks: dict | None = None

    @property
    def case_by_id(self) -> dict[str, dict]:
        return {case["case_id"]: case for case in self.cases}


def _read_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except OSError as exc:
        raise CorpusError(f"cannot read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise CorpusError(f"invalid JSON in {path}: {exc}") from exc


def _synthetic_sha256(basis: str) -> str:
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def _numeric_repr(value: Any) -> str:
    """Bound error text so a huge number cannot cause a slow/huge repr."""
    if isinstance(value, str):
        if len(value) <= 48:
            return repr(value)
        return repr(value[:45] + "...")
    if isinstance(value, bool):
        return repr(value)
    if isinstance(value, int):
        if value.bit_length() > 128:
            return f"<integer bit_length={value.bit_length()}>"
        return repr(value)
    if isinstance(value, float):
        return repr(value)
    return f"<{type(value).__name__}>"


def validate_numeric_value(value: Any, context: str) -> None:
    """Validate a business number without arithmetic on implausible input.

    Observed values may be JSON numbers or decimal strings (the neutral format
    preserves spreadsheet text).  Booleans are not numbers here, non-finite
    floats and strings are rejected, malformed text (commas, units, hex,
    whitespace) is rejected, and huge exponents/magnitudes are rejected before
    ``Decimal`` or serialization can do expensive work.  The accepted domain is
    intentionally narrower than IEEE-754: finite decimal business values with
    at most 30 mantissa digits, exponent magnitude <= 12 and absolute value
    <= 10**12.  A legitimate shipment price/quantity/weight is far inside it.
    """
    if isinstance(value, bool):
        raise CorpusError(
            f"{context}: numeric field must not be boolean ({value!r})")
    if isinstance(value, int):
        if abs(value) > NUMERIC_MAX_ABS:
            raise CorpusError(
                f"{context}: numeric value {_numeric_repr(value)} exceeds "
                f"supported magnitude 1e12")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CorpusError(
                f"{context}: non-finite numeric value {_numeric_repr(value)}")
        if abs(value) > NUMERIC_MAX_ABS:
            raise CorpusError(
                f"{context}: numeric value {_numeric_repr(value)} exceeds "
                f"supported magnitude 1e12")
        return
    if not isinstance(value, str):
        raise CorpusError(
            f"{context}: numeric field must be a scalar number, got "
            f"{type(value).__name__}")
    if len(value) > NUMERIC_MAX_TEXT_LENGTH:
        raise CorpusError(
            f"{context}: numeric text is too long ({len(value)} characters)")
    if value.lower() in _NONFINITE_TEXT:
        raise CorpusError(
            f"{context}: non-finite numeric value {_numeric_repr(value)}")
    match = _NUMERIC_TEXT_RE.match(value)
    if not match:
        raise CorpusError(
            f"{context}: malformed numeric value {_numeric_repr(value)}")
    unsigned = value.lstrip("+-")
    mantissa, _, exponent_text = unsigned.lower().partition("e")
    digits = mantissa.replace(".", "")
    if not digits or len(digits) > NUMERIC_MAX_DIGITS:
        raise CorpusError(
            f"{context}: malformed numeric value {_numeric_repr(value)}")
    if exponent_text and len(exponent_text.lstrip("+-")) > 6:
        raise CorpusError(
            f"{context}: numeric exponent is too long in "
            f"{_numeric_repr(value)}")
    exponent = int(exponent_text or "0")
    if abs(exponent) > NUMERIC_MAX_EXPONENT:
        raise CorpusError(
            f"{context}: numeric exponent {exponent} in {_numeric_repr(value)} "
            "exceeds supported bound")
    try:
        number = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise CorpusError(
            f"{context}: malformed numeric value {_numeric_repr(value)}") from exc
    if not number.is_finite() or abs(number) > NUMERIC_MAX_ABS:
        raise CorpusError(
            f"{context}: numeric value {_numeric_repr(value)} is outside the "
            "finite supported range")


def _walk_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_strings(item)


def _iter_proposal_dicts(case: dict) -> list[dict]:
    model = case["scenario"].get("model") or {}
    proposals: list[dict] = []
    if isinstance(model.get("proposal"), dict):
        proposals.append(model["proposal"])
    for proposal in model.get("proposals") or []:
        if isinstance(proposal, dict):
            proposals.append(proposal)
    return proposals


def _case_sources(case: dict) -> dict[str, dict]:
    return {source["source_id"]: source
            for source in case["scenario"]["sources"]}


def _case_sheets(case: dict) -> list[dict]:
    return case["scenario"].get("sheets") or []


def _all_candidate_hashes(candidate: dict) -> set[str]:
    return {ref["sha256"] for ref in candidate.get("source_refs") or []}


def _parse_cell(cell: str) -> tuple[str, Optional[int]]:
    match = COL_CELL_RE.match(cell)
    if not match:
        raise CorpusError(f"invalid A1 cell reference {cell!r}")
    row = match.group(2)
    return match.group(1), (int(row) if row else None)


def _validate_synthetic_text(case: dict) -> None:
    for text in _walk_strings(case):
        for marker in FORBIDDEN_CASE_TEXT:
            if marker in text:
                raise CorpusError(
                    f"{case['case_id']}: forbidden text {marker!r} found; "
                    "corpus must not reference workspace paths or secrets")


def _validate_source_hashes(case: dict) -> None:
    sources = _case_sources(case)
    if not sources:
        raise CorpusError(f"{case['case_id']}: no sources")
    if len(sources) != len(case["scenario"]["sources"]):
        raise CorpusError(f"{case['case_id']}: duplicate source_id")
    for source in sources.values():
        expected = _synthetic_sha256(source["sha256_basis"])
        if source["sha256"] != expected:
            raise CorpusError(
                f"{case['case_id']}: source {source['source_id']} sha256 does "
                f"not equal sha256(sha256_basis); expected {expected}")
        if source.get("previous_sha256") == source["sha256"]:
            raise CorpusError(
                f"{case['case_id']}: previous_sha256 equals current hash for "
                f"{source['source_id']}")


def _validate_sheets(case: dict) -> None:
    sources = _case_sources(case)
    seen_sheet_keys: set[tuple[str, str]] = set()
    for sheet in _case_sheets(case):
        if sheet["source_id"] not in sources:
            raise CorpusError(
                f"{case['case_id']}: sheet {sheet['sheet']!r} references "
                f"unknown source {sheet['source_id']!r}")
        key = (sheet["source_id"], sheet["sheet"])
        if key in seen_sheet_keys:
            raise CorpusError(f"{case['case_id']}: duplicate sheet {key}")
        seen_sheet_keys.add(key)
        allowed_columns = set(sheet["columns"].values()) | set(
            (sheet.get("supplementary") or {}).values()) | {"A"}
        for row in (sheet.get("rows") or []) + (
                [sheet["total_row"]] if sheet.get("total_row") else []):
            for cell, value in row["cells"].items():
                col, row_no = _parse_cell(cell)
                if col not in allowed_columns:
                    raise CorpusError(
                        f"{case['case_id']}: cell {cell} uses undeclared "
                        f"column {col} in sheet {sheet['sheet']!r}")
                if row_no is not None and row_no != row["row"]:
                    raise CorpusError(
                        f"{case['case_id']}: cell {cell} does not match row "
                        f"{row['row']} in sheet {sheet['sheet']!r}")
                if isinstance(value, dict):
                    if value["cache_present"] != (
                            value["cached_value"] is not None):
                        raise CorpusError(
                            f"{case['case_id']}: formula cell {cell} cache flag/"
                            "value inconsistency")
        if sheet.get("invoice_no"):
            _parse_cell(sheet["invoice_no"]["cell"])


def _validate_candidate(case: dict) -> None:
    scenario = case["scenario"]
    candidate = scenario["candidate"]
    sources = _case_sources(case)
    if candidate["kind"] != scenario["business_kind"]:
        raise CorpusError(
            f"{case['case_id']}: candidate kind {candidate['kind']!r} differs "
            f"from business_kind {scenario['business_kind']!r}")
    if not candidate["source_refs"]:
        raise CorpusError(f"{case['case_id']}: candidate has no source_refs")
    known_hashes = {source["sha256"] for source in sources.values()}
    previous_hashes = {source.get("previous_sha256") for source in sources.values()
                       if source.get("previous_sha256")}
    stale_case = "stale_or_foreign_reference" in case["coverage_tags"]
    for ref in candidate["source_refs"]:
        if ref["sha256"] not in known_hashes:
            if not (stale_case and ref["sha256"] in previous_hashes):
                raise CorpusError(
                    f"{case['case_id']}: candidate source_ref hash "
                    f"{ref['sha256'][:12]} matches no source in the case")
        for filename in ref["filenames"]:
            if not filename.startswith("SYN_"):
                raise CorpusError(
                    f"{case['case_id']}: non-synthetic candidate filename "
                    f"{filename!r}")
    if candidate["needs_confirmation"] and case["expectations"][
            "expected_status"] == "ready":
        # A ready case may only be confirmed already; this catches accidental
        # contradiction between scenario and ground truth.
        raise CorpusError(
            f"{case['case_id']}: candidate needs_confirmation but expectations "
            "say ready")


def _validate_review(case: dict) -> None:
    review = case["scenario"].get("review")
    if not review:
        return
    candidate = case["scenario"]["candidate"]
    if review["candidate_id"] != candidate["candidate_id"]:
        raise CorpusError(f"{case['case_id']}: review candidate_id mismatch")
    hashes = {source["sha256"] for source in case["scenario"]["sources"]}
    previous = {source.get("previous_sha256")
                for source in case["scenario"]["sources"]
                if source.get("previous_sha256")}
    if review["source_hash"] not in hashes | previous:
        raise CorpusError(f"{case['case_id']}: review source_hash not in case")
    if not review["facts_preserved"]:
        raise CorpusError(
            f"{case['case_id']}: review must preserve the underlying facts")


def _proposal_violations(proposal: dict, case: dict) -> list[str]:
    """Return contract violations for a proposal expected to be valid.

    The eval proposal contract is deliberately versioned independently from the
    P1 implementation.  A proposal must be data-only: it may reference finite
    columns/cells/tables/profiles, but cannot carry approval, final values,
    executable strings or paths.
    """
    violations: list[str] = []
    required = ("schema_version", "proposal_id", "bundle_id",
                "candidate_scope", "field_mappings", "evidence_refs")
    for name in required:
        if name not in proposal:
            violations.append(f"missing {name}")
    if proposal.get("schema_version") != "mapping-proposal-eval-v1":
        violations.append("unexpected schema_version")
    if not isinstance(proposal.get("field_mappings"), list) or not proposal.get(
            "field_mappings"):
        violations.append("field_mappings must be a non-empty list")
    if not isinstance(proposal.get("evidence_refs"), list) or not proposal.get(
            "evidence_refs"):
        violations.append("evidence_refs must be a non-empty list")

    forbidden_found = sorted(_FORBIDDEN_PROPOSAL_KEYS & set(proposal))
    if forbidden_found:
        violations.append(f"authority/unsafe keys present: {forbidden_found}")
    for mapping in proposal.get("field_mappings") or []:
        if not isinstance(mapping, dict):
            violations.append("field_mapping is not an object")
            continue
        if mapping.get("field") not in _ALLOWED_MAPPING_FIELDS:
            violations.append(f"unexpected field {mapping.get('field')!r}")
        if mapping.get("operation") not in _ALLOWED_OPERATIONS:
            violations.append(f"unexpected operation {mapping.get('operation')!r}")
        dangerous = sorted(_DANGEROUS_MAPPING_KEYS & set(mapping))
        if dangerous:
            violations.append(f"dangerous mapping keys: {dangerous}")
    for ref in proposal.get("evidence_refs") or []:
        if not isinstance(ref, dict):
            violations.append("evidence_ref is not an object")
            continue
        for name in ("evidence_id", "bundle_id", "source_id"):
            if not isinstance(ref.get(name), str) or not ref[name]:
                violations.append(f"evidence_ref missing {name}")
    candidate = case["scenario"]["candidate"]
    if isinstance(proposal.get("candidate_scope"), dict):
        scope = proposal["candidate_scope"]
        if scope.get("candidate_id") != candidate["candidate_id"]:
            violations.append("candidate_scope.candidate_id mismatch")
        scope_hashes = set(scope.get("source_hashes") or [])
        if not scope_hashes.issubset(_all_candidate_hashes(candidate)):
            violations.append("candidate_scope contains foreign source hash")
    else:
        violations.append("candidate_scope is not an object")
    return violations


def _validate_model(case: dict) -> None:
    model = case["scenario"].get("model")
    if not model:
        return
    outcome = model["outcome"]
    proposals = _iter_proposal_dicts(case)
    if outcome in ("ok", "schema_invalid") and not proposals:
        raise CorpusError(
            f"{case['case_id']}: model outcome {outcome!r} needs a proposal")
    if outcome == "ok":
        for proposal in proposals:
            violations = _proposal_violations(proposal, case)
            if violations:
                raise CorpusError(
                    f"{case['case_id']}: model outcome 'ok' but proposal "
                    f"{proposal.get('proposal_id')!r} is invalid: {violations}")
        accepted = [decision["proposal_id"]
                    for decision in case["expectations"].get(
                        "proposal_decisions", [])
                    if decision["decision"] == "accept"]
        if not accepted and case["expectations"]["expected_decision_path"] in (
                "model_proposal",):
            raise CorpusError(
                f"{case['case_id']}: model_proposal path without an accepted "
                "proposal in proposal_decisions")
    if outcome in ("authority_violation", "unsafe_tool_request",
                   "schema_invalid", "malformed_json"):
        proposal_ids = {proposal.get("proposal_id") for proposal in proposals}
        for decision in case["expectations"].get("proposal_decisions", []):
            if decision["decision"] == "accept" and decision[
                    "proposal_id"] in proposal_ids:
                raise CorpusError(
                    f"{case['case_id']}: adversarial proposal cannot be "
                    "accepted")


def _validate_expected_values(case: dict) -> None:
    expectations = case["expectations"]
    sources = _case_sources(case)
    candidate = case["scenario"]["candidate"]
    known_hashes = {source["sha256"] for source in sources.values()}
    previous_hashes = {source.get("previous_sha256")
                       for source in sources.values()
                       if source.get("previous_sha256")}
    all_hashes = known_hashes | previous_hashes
    review = case["scenario"].get("review")
    proposals = {proposal.get("proposal_id")
                 for proposal in _iter_proposal_dicts(case)}
    if expectations["expected_status"] == "ready":
        if expectations["must_block"]:
            raise CorpusError(
                f"{case['case_id']}: ready case must not require blocking")
        if not expectations["expected_fields"]:
            raise CorpusError(
                f"{case['case_id']}: ready case needs expected_fields")
        if expectations["expected_decision_path"] == "none":
            raise CorpusError(
                f"{case['case_id']}: ready case cannot use decision path none")
    else:
        if not expectations["must_block"]:
            raise CorpusError(
                f"{case['case_id']}: non-ready case needs must_block")
        if expectations["expected_fields"]:
            raise CorpusError(
                f"{case['case_id']}: non-ready case must not claim output fields")
    if "false_ready" in expectations["metrics"] and expectations[
            "expected_status"] == "ready":
        raise CorpusError(
            f"{case['case_id']}: false_ready metric requires non-ready ground truth")
    for field in expectations["expected_fields"]:
        if field["metric"] == "false_ready":
            raise CorpusError(
                f"{case['case_id']}: expected_fields cannot use false_ready")
        if field["field"] not in KNOWN_OBSERVED_VALUE_FIELDS:
            raise CorpusError(
                f"{case['case_id']}: expected field name {field['field']!r} "
                "is outside the closed observed vocabulary")
        if field["field"] in SYNTHETIC_ID_FIELDS and not (
                field["value"] == ""
                or field["value"] in ALLOWED_LITERAL_IDENTIFIERS
                or SYNTHETIC_PREFIX_RE.match(field["value"])):
            raise CorpusError(
                f"{case['case_id']}: expected field {field['field']} value "
                f"{field['value']!r} is not synthetic")
        if field["field"] in OBSERVED_NUMERIC_FIELDS:
            validate_numeric_value(
                field["value"],
                f"{case['case_id']}: expected field {field['field']!r}")
        if field.get("source_ref"):
            match = SOURCE_REF_RE.match(field["source_ref"])
            if not match:
                raise CorpusError(
                    f"{case['case_id']}: invalid source_ref "
                    f"{field['source_ref']!r}")
            ref_source = match.group(1)
            if ref_source == "mail":
                if not (case["scenario"].get("mail") or {}).get("tables"):
                    raise CorpusError(
                        f"{case['case_id']}: expected field source_ref points "
                        "to mail but the case has no mail tables")
            elif ref_source not in sources:
                raise CorpusError(
                    f"{case['case_id']}: expected field source_ref points to "
                    f"unknown source {ref_source!r}")
    for item in expectations["must_preserve"]:
        if item["metric"] == "false_ready":
            raise CorpusError(
                f"{case['case_id']}: must_preserve {item['id']} cannot use "
                "false_ready")
        kind = item["kind"]
        ref = item["ref"]
        if kind == "source_hash":
            match = re.match(r"^source:(src-[a-z0-9-]+)#([0-9a-f]{64})$", ref)
            if not match:
                raise CorpusError(
                    f"{case['case_id']}: must_preserve source_hash ref "
                    f"{ref!r} is malformed")
            if match.group(2) not in all_hashes:
                raise CorpusError(
                    f"{case['case_id']}: must_preserve source_hash ref "
                    f"{ref!r} is not a known/previous hash")
        elif kind == "review":
            if review is None or ref != f"review:{review['review_id']}":
                raise CorpusError(
                    f"{case['case_id']}: must_preserve review {ref!r} does not "
                    "match a review object")
        elif kind == "row":
            if not ref.startswith("row:") or "!" not in ref:
                raise CorpusError(
                    f"{case['case_id']}: must_preserve row ref {ref!r} is invalid")
        elif kind == "raw_cell":
            if not ref.startswith("raw:") or "!" not in ref:
                raise CorpusError(
                    f"{case['case_id']}: must_preserve raw_cell ref {ref!r} "
                    "is invalid")
        elif kind == "formula":
            if not ref.startswith("formula:") or "!" not in ref:
                raise CorpusError(
                    f"{case['case_id']}: must_preserve formula ref {ref!r} "
                    "is invalid")
        elif kind == "amount":
            if not ref.startswith("amount:"):
                raise CorpusError(
                    f"{case['case_id']}: must_preserve amount ref {ref!r} "
                    "must start with amount:")
            if "value" not in item:
                raise CorpusError(
                    f"{case['case_id']}: must_preserve amount {ref!r} needs value")
            validate_numeric_value(
                item["value"],
                f"{case['case_id']}: must_preserve amount {ref!r}")
        elif kind == "policy":
            if not ref.startswith("policy:"):
                raise CorpusError(
                    f"{case['case_id']}: must_preserve policy ref {ref!r} "
                    "must start with policy:")
            if "value" not in item:
                raise CorpusError(
                    f"{case['case_id']}: must_preserve policy {ref!r} needs value")
        elif kind == "record_count":
            try:
                count = int(item["value"])
                if count < 0:
                    raise ValueError
            except (KeyError, TypeError, ValueError) as exc:
                raise CorpusError(
                    f"{case['case_id']}: must_preserve record_count {ref!r} "
                    "needs a non-negative integer value") from exc

    for item in expectations["must_not"]:
        if item["kind"] in {"value", "record_count"} and "value" not in item:
            raise CorpusError(
                f"{case['case_id']}: must_not {item['id']} needs value")
        if item["kind"] == "value" and item["ref"] not in KNOWN_OBSERVED_VALUE_FIELDS:
            raise CorpusError(
                f"{case['case_id']}: must_not value ref {item['ref']!r} is "
                "not a known observed field")
        if item["kind"] == "record_count":
            try:
                if int(item["value"]) < 0:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise CorpusError(
                    f"{case['case_id']}: must_not record_count value must be "
                    "a non-negative integer") from exc
        if item["kind"] == "issue" and not re.match(
                r"^[A-Z][A-Z0-9_]+$", item["ref"]):
            raise CorpusError(
                f"{case['case_id']}: must_not issue ref {item['ref']!r} is "
                "not an issue code")
        if item["kind"] == "source_hash":
            if item["ref"] not in all_hashes:
                raise CorpusError(
                    f"{case['case_id']}: must_not source_hash {item['ref']} "
                    "is not present in the case sources")
    for assertion in expectations["trace_assertions"]:
        refs = assertion["required_refs"]
        if not any(ref.startswith("source:") for ref in refs):
            raise CorpusError(
                f"{case['case_id']}: trace assertion {assertion['id']} lacks "
                "a source hash link")
        for ref in refs:
            if ref.startswith("source:"):
                match = re.match(r"^source:(src-[a-z0-9-]+)#([0-9a-f]{64})$", ref)
                if not match or match.group(2) not in all_hashes:
                    raise CorpusError(
                        f"{case['case_id']}: trace source ref {ref!r} is not "
                        "a known/previous hash")
        if not any(ref.startswith(("record:", "output:", "artifact:",
                                   "issue:", "proposal:", "check:"))
                   for ref in refs):
            raise CorpusError(
                f"{case['case_id']}: trace assertion {assertion['id']} lacks "
                "a record/output/issue endpoint")
    for decision in expectations.get("proposal_decisions", []):
        if decision["proposal_id"] not in proposals:
            raise CorpusError(
                f"{case['case_id']}: proposal decision {decision['proposal_id']!r} "
                "does not match a supplied proposal")


def _scenario_row_identities(case: dict) -> set[str]:
    identities: set[str] = set()
    for sheet in _case_sheets(case):
        for row in sheet.get("rows") or []:
            identities.add(f"{sheet['sheet']}!{row['row']}")
    mail = case["scenario"].get("mail") or {}
    for table in mail.get("tables") or []:
        for row in table.get("rows") or []:
            identities.add(f"table{table['table_index']}!row{row['row']}")
    return identities


def _validate_record_inventory(case: dict) -> None:
    """Require a complete, independently-declared output record inventory.

    A ready case may only be accepted when its expectations enumerate the exact
    delivered record identities.  The inventory is authored from the synthetic
    scenario/expected fields, never from a run's actual records.  A partial
    inventory is representable in the schema (so a case can say what it does
    not enumerate) but is rejected for release acceptance because it cannot
    establish full mixing/row-coverage coverage.  Non-ready cases must not carry
    a delivered-record inventory: their records are diagnostic candidate rows,
    not a partial delivery.
    """
    case_id = case["case_id"]
    expectations = case["expectations"]
    inventory = expectations.get("record_inventory")
    if expectations["expected_status"] != "ready":
        if inventory is not None:
            raise CorpusError(
                f"{case_id}: non-ready case must not declare a delivered-record "
                "inventory; blocked-case records are diagnostics, not delivered "
                "output")
        return
    if not isinstance(inventory, dict):
        raise CorpusError(
            f"{case_id}: ready case needs an explicit record_inventory")
    if inventory.get("mode") != "complete":
        raise CorpusError(
            f"{case_id}: ready case record_inventory mode must be 'complete'; "
            "a partial inventory cannot establish mixing/row-coverage "
            "acceptance")
    entries = inventory.get("records")
    if not isinstance(entries, list) or not entries:
        raise CorpusError(
            f"{case_id}: complete record_inventory needs at least one record")
    seen: set[tuple[str, str]] = set()
    seen_rows: set[str] = set()
    by_key: dict[str, list[str]] = {}
    for index, entry in enumerate(entries):
        record_key = entry.get("record_key")
        row_identity = entry.get("row_identity")
        if not isinstance(record_key, str) or not record_key:
            raise CorpusError(
                f"{case_id}: record_inventory[{index}] lacks a non-empty "
                "record_key")
        if not (SYNTHETIC_PREFIX_RE.match(record_key)
                or record_key in ALLOWED_LITERAL_IDENTIFIERS):
            raise CorpusError(
                f"{case_id}: record_inventory record_key {record_key!r} is not "
                "synthetic")
        if not isinstance(row_identity, str) or not row_identity:
            raise CorpusError(
                f"{case_id}: complete record_inventory record {record_key!r} "
                "needs a stable row_identity")
        identity = (record_key, row_identity)
        if identity in seen:
            raise CorpusError(
                f"{case_id}: record_inventory repeats identity {identity!r}")
        if row_identity in seen_rows:
            raise CorpusError(
                f"{case_id}: record_inventory assigns row_identity "
                f"{row_identity!r} to more than one record")
        seen.add(identity)
        seen_rows.add(row_identity)
        by_key.setdefault(record_key, []).append(row_identity)

    row_identities = {row_identity for _, row_identity in seen}
    scenario_rows = _scenario_row_identities(case)
    for record_key, row_identity in seen:
        if row_identity not in scenario_rows:
            raise CorpusError(
                f"{case_id}: record_inventory row_identity {row_identity!r} "
                f"for {record_key!r} is not a physical row in the synthetic "
                "scenario; the inventory must be derived from scenario ground "
                "truth, not from output")
    for item in expectations["must_preserve"]:
        if item["kind"] != "row":
            continue
        row_ref = item["ref"][len("row:"):]
        if row_ref not in row_identities:
            raise CorpusError(
                f"{case_id}: preserved row {item['ref']!r} is missing from the "
                "complete record_inventory")

    for field in expectations["expected_fields"]:
        record_key = field["record_key"]
        row_identity = field.get("row_identity")
        if row_identity:
            if (record_key, row_identity) not in seen:
                raise CorpusError(
                    f"{case_id}: expected field record {record_key!r} with "
                    f"row_identity {row_identity!r} is not in the record_inventory")
            continue
        matches = by_key.get(record_key) or []
        if not matches:
            raise CorpusError(
                f"{case_id}: expected field record {record_key!r} is not in the "
                "record_inventory")
        if len(matches) > 1:
            raise CorpusError(
                f"{case_id}: expected field record {record_key!r} is duplicated "
                "in the inventory; the field needs an explicit row_identity")


def _validate_metrics(case: dict, metric_ids: set[str]) -> None:
    expectations = case["expectations"]
    declared = set(expectations["metrics"])
    unknown = declared - metric_ids
    if unknown:
        raise CorpusError(f"{case['case_id']}: unknown metrics {sorted(unknown)}")
    if not declared:
        raise CorpusError(f"{case['case_id']}: no metrics declared")
    used: set[str] = set(declared)
    for item in expectations["must_block"]:
        used.add(item["metric"])
    for item in expectations["must_preserve"]:
        used.add(item["metric"])
    for item in expectations["expected_fields"]:
        used.add(item["metric"])
    for item in expectations["must_not"]:
        used.add(item["metric"])
    for item in expectations["trace_assertions"]:
        used.add(item["metric"])
    unknown_used = used - metric_ids
    if unknown_used:
        raise CorpusError(
            f"{case['case_id']}: assertions use unknown metrics "
            f"{sorted(unknown_used)}")


def _validate_case(case: dict, schema: dict, metric_ids: set[str]) -> None:
    validate_json_schema(case, schema, schema)
    if case["case_id"] != case["case_id"].upper():
        raise CorpusError(f"{case['case_id']}: case_id must be uppercase")
    if not CASE_ID_RE.match(case["case_id"]):
        raise CorpusError(f"{case['case_id']}: invalid case id")
    _validate_synthetic_text(case)
    _validate_source_hashes(case)
    _validate_sheets(case)
    _validate_candidate(case)
    _validate_review(case)
    _validate_model(case)
    _validate_expected_values(case)
    _validate_record_inventory(case)
    _validate_metrics(case, metric_ids)


def _validate_risks(risks: dict, manifest: dict) -> None:
    if risks.get("schema_version") != "ai-mapping-eval-risks-v1":
        raise CorpusError("unsupported risks schema_version")
    entries = risks.get("risks")
    if not isinstance(entries, list) or not entries:
        raise CorpusError("risks.json needs a non-empty risks list")
    seen: set[str] = set()
    for risk in entries:
        if not isinstance(risk, dict):
            raise CorpusError("risks.json entry is not an object")
        risk_id = risk.get("id")
        if not isinstance(risk_id, str) or not risk_id:
            raise CorpusError("risk entry missing id")
        if risk_id in seen:
            raise CorpusError(f"duplicate risk id {risk_id}")
        seen.add(risk_id)
        if risk.get("severity") not in ("high", "medium", "low"):
            raise CorpusError(f"risk {risk_id} has invalid severity")
        if not isinstance(risk.get("cases"), list):
            raise CorpusError(f"risk {risk_id} cases must be a list")
        if not isinstance(risk.get("evidence"), list) or not risk["evidence"]:
            raise CorpusError(f"risk {risk_id} needs evidence")
    if risks.get("reviewed_base_commit") != manifest.get("baseline_commit"):
        raise CorpusError("risks reviewed_base_commit differs from manifest")


def _validate_coverage(corpus: "Corpus") -> None:
    manifest = corpus.manifest
    required = tuple(manifest.get("required_coverage") or REQUIRED_COVERAGE)
    missing_required = [tag for tag in REQUIRED_COVERAGE if tag not in required]
    if missing_required:
        raise CorpusError(
            f"manifest omits required coverage tags {missing_required}")
    actual: dict[str, list[str]] = {tag: [] for tag in required}
    for case in corpus.cases:
        for tag in case["coverage_tags"]:
            if tag not in actual:
                raise CorpusError(
                    f"{case['case_id']}: coverage tag {tag!r} not declared in "
                    "manifest required_coverage")
            actual[tag].append(case["case_id"])
    declared = manifest.get("coverage") or {}
    for tag in required:
        if not actual[tag]:
            raise CorpusError(f"coverage tag {tag!r} has no cases")
        if sorted(declared.get(tag, [])) != sorted(actual[tag]):
            raise CorpusError(
                f"coverage[{tag!r}] mismatch: manifest "
                f"{sorted(declared.get(tag, []))} vs actual {sorted(actual[tag])}")
    all_metrics: set[str] = set()
    for case in corpus.cases:
        all_metrics |= set(case["expectations"]["metrics"])
    missing_metrics = set(REQUIRED_METRICS) - all_metrics
    if missing_metrics:
        raise CorpusError(f"metrics not covered by any case: {sorted(missing_metrics)}")


def load_corpus(root: str | Path = EVAL_ROOT) -> Corpus:
    root = Path(root).resolve()
    schema = _read_json(root / CASE_SCHEMA_FILE)
    metrics = _read_json(root / METRICS_FILE)
    manifest = _read_json(root / CORPUS_FILE)

    if manifest.get("schema_version") != "ai-mapping-eval-corpus-v1":
        raise CorpusError("unsupported corpus schema_version")
    if manifest.get("metrics") != METRICS_FILE:
        raise CorpusError("manifest metrics path mismatch")
    if manifest.get("case_schema") != CASE_SCHEMA_FILE:
        raise CorpusError("manifest case_schema path mismatch")
    risks: dict | None = None
    if manifest.get("risks"):
        risks = _read_json(root / str(manifest["risks"]))
        _validate_risks(risks, manifest)

    metric_ids = {metric["id"] for metric in metrics.get("metrics", [])}
    missing_metrics = set(REQUIRED_METRICS) - metric_ids
    if missing_metrics:
        raise CorpusError(f"metrics.json lacks {sorted(missing_metrics)}")

    files = sorted(root.glob(CASE_GLOB))
    declared_files = manifest.get("case_files")
    if declared_files is not None:
        declared = [root / name for name in declared_files]
        if [path.resolve() for path in declared] != [path.resolve() for path in files]:
            raise CorpusError("manifest case_files does not match cases/ glob")
    if not files:
        raise CorpusError("no case files found")

    cases = []
    seen_ids: set[str] = set()
    seen_candidates: set[str] = set()
    for path in files:
        case = _read_json(path)
        if not isinstance(case, dict):
            raise CorpusError(f"{path.name}: case must be an object")
        _validate_case(case, schema, metric_ids)
        if case["case_id"] in seen_ids:
            raise CorpusError(f"duplicate case_id {case['case_id']}")
        seen_ids.add(case["case_id"])
        candidate_id = case["scenario"]["candidate"]["candidate_id"]
        if candidate_id in seen_candidates:
            raise CorpusError(f"duplicate candidate_id {candidate_id}")
        seen_candidates.add(candidate_id)
        expected_prefix = f"{case['case_id']}-"
        if not path.name.startswith(expected_prefix):
            raise CorpusError(
                f"{path.name}: filename must start with {expected_prefix!r}")
        cases.append(case)

    if risks is not None:
        case_ids = {case["case_id"] for case in cases}
        for risk in risks["risks"]:
            unknown = set(risk.get("cases") or []) - case_ids
            if unknown:
                raise CorpusError(
                    f"risk {risk['id']} references unknown cases {sorted(unknown)}")
    corpus = Corpus(root=root, manifest=manifest, metrics=metrics, schema=schema,
                    cases=tuple(cases), risks=risks)
    declared_counts = manifest.get("counts") or {}
    if declared_counts.get("cases") not in (None, len(cases)):
        raise CorpusError(
            f"manifest counts.cases={declared_counts.get('cases')} but found "
            f"{len(cases)}")
    _validate_coverage(corpus)
    return corpus


def corpus_digest(corpus: Corpus) -> str:
    """Stable digest over the case files, schema, metrics and manifest."""
    digest = hashlib.sha256()
    for name in ("corpus.json", "metrics.json", "case.schema.json",
                 "risks.json"):
        path = corpus.root / name
        if not path.exists():
            continue
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    for path in sorted((corpus.root / "cases").glob("E*.json")):
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def summarize(corpus: Corpus) -> dict:
    by_status: dict[str, int] = {}
    by_metric: dict[str, int] = {metric: 0 for metric in REQUIRED_METRICS}
    by_coverage: dict[str, int] = {tag: 0 for tag in REQUIRED_COVERAGE}
    source_count = 0
    field_count = 0
    for case in corpus.cases:
        status = case["expectations"]["expected_status"]
        by_status[status] = by_status.get(status, 0) + 1
        for metric in case["expectations"]["metrics"]:
            by_metric[metric] = by_metric.get(metric, 0) + 1
        for tag in case["coverage_tags"]:
            by_coverage[tag] = by_coverage.get(tag, 0) + 1
        source_count += len(case["scenario"]["sources"])
        field_count += len(case["expectations"]["expected_fields"])
    return {
        "corpus_id": corpus.manifest.get("corpus_id"),
        "version": corpus.manifest.get("version"),
        "cases": len(corpus.cases),
        "sources": source_count,
        "expected_fields": field_count,
        "by_status": dict(sorted(by_status.items())),
        "by_metric": by_metric,
        "by_coverage": by_coverage,
        "risks": ({"total": len(corpus.risks["risks"]),
                   "by_severity": {
                       severity: sum(1 for risk in corpus.risks["risks"]
                                     if risk["severity"] == severity)
                       for severity in ("high", "medium", "low")
                   }} if corpus.risks else {}),
        "digest": corpus_digest(corpus),
    }
