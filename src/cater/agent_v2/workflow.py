"""Local single-ticket workflow: generator, blind reviewer, and workbook writer.

P1 drives one synthetic or local XLSX parts ticket through four checkpoints
persisted atomically in ``<root>/<ticket_id>/workflow.json`` (``generate``,
``blind``, ``compare``, ``write``).

P2 extends the same ``run_ticket`` entry point for multi-file parts and machine
tickets (``manifest=...``): a deterministic L1/L2/L3 review policy, full
``evidence`` declaration replay, round-isolated fresh blind reviewer sessions,
at most ``MAX_REVIEW_REPAIRS`` (2) repairs sharing one durable ticket budget,
and template-bound ``adapter.write_and_verify`` publication + manifest re-check.

Budget and isolation follow P0: both roles share a durable per-ticket launch
cap (P1 default 8, P2 default 12), observed-response limit and estimated
DeepSeek micro-USD limit. One launch is reserved under the ticket lock before
every SDK start; waiting, blocked and completed re-entries start nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import nullcontext
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
from typing import Any

from cater.lite.ops import _read_json, _write_json, task_lock

from . import evidence, validator
from .agent import DEFAULT_TIMEOUT_SECONDS, SdkRunError
from .sandbox import Sandbox, _regular_file, _sha256, ensure_real_dir

# DeepSeek Flash peak rates (USD per million tokens), same as P0.
RATES = {
    "input_tokens": "0.30",
    "cache_creation_input_tokens": "0.30",
    "cache_read_input_tokens": "0.006",
    "output_tokens": "1.20",
}
# Shared across generator, reviewer, resume and process restarts (P0 cap).
DEFAULT_LAUNCH_LIMIT = 8
# P2 allows up to 2 repairs (3 rounds x 3 SDK calls) without hitting the P1 cap.
DEFAULT_P2_LAUNCH_LIMIT = 12
MAX_REVIEW_REPAIRS = 2
_REPAIRABLE_GENERATION_ISSUES = frozenset({
    "GENERATION_JSON_INVALID",
    "INVALID_FIELD_ENVELOPE", "MISSING_FIELD", "MISSING_EVIDENCE",
    "EVIDENCE_VALUE_MISMATCH", "EVIDENCE_RAW_MISMATCH", "CELL_EMPTY",
    "INVALID_CELL_COORDINATE", "MISSING_CROSS_SOURCE_EVIDENCE",
    "WEIGHT_GROUP_QTY_MISMATCH", "WEIGHT_RECOMPUTE_MISMATCH",
    "SUMMARY_TOTAL_MISMATCH", "TOTAL_MISMATCH",
    "SCHEMA_INVALID", "INVALID_NUMBER", "INVALID_HS_CODE",
    "INVALID_COVERAGE", "MISSING_COVERAGE", "SHEET_NOT_FOUND",
    "COVERAGE_OUT_OF_RANGE", "CROSS_ROW_MISMATCH", "MISSING_SUMMARY",
    "INVALID_DERIVED_SPEC", "DERIVED_VALUE_MISMATCH",
    "EVIDENCE_SLICE_INVALID", "EVIDENCE_SLICE_OUT_OF_BOUNDS",
    "INVALID_MAIL_ADDRESS", "REFERENCE_VERSION_MISMATCH",
    "REFERENCE_VALUE_MISMATCH", "CONFIRMATION_VALUE_MISMATCH",
})
REVIEW_LEVEL_ORDER = {"L1": 1, "L2": 2, "L3": 3}
DEFAULT_LIMITS = (40, 5_000_000)
MAX_SKILL_CHARS = 6000

Runner = Callable[..., Awaitable[dict[str, Any]]]

_CONTRACT = """Output contract (P1 single XLSX, USD/kg, direct cell values only):
Return ONLY a JSON object with exact top-level keys:
  invoice_no, destination, packages, gross_weight, quantity_total, net_total,
  amount_total, lines
Every summary field is an object {"value": ..., "evidence": {"file_id": "f1",
"sheet": "<sheet name>", "cell": "<A1 address>", "raw": <exact cell value>}}.
"lines" is a non-empty array; each item has exact keys:
  part_code, qty, unit_price, net_weight, coo, hs_code, product_name, spec
and every line field uses the same {"value": ..., "evidence": {...}} wrapper.
All fields of one line must come from the same worksheet row, and distinct
fields/lines must not reuse a cell. part_code and hs_code MUST be JSON strings
copied from text cells, preserving leading zeros (e.g. "000123"). Numeric
fields use decimal strings or JSON numbers. amount_total equals the sum of
qty * unit_price; quantity_total and net_total equal the line sums; no formula
cells or guessed values. Do not wrap the JSON in markdown fences."""

_GENERATOR_TEMPLATE = """You are the CATER P1 parts declaration generator for ticket {ticket_id}.
Inspect /input/shipment.xlsx (file_id "f1", sha256 {source_sha256}) using ONLY
the run_python tool. Identify the current declaration sheet from sheet names,
visibility and content; do not treat hidden archive/prior-copy sheets as the
current declaration. Extract the invoice, destination, packing totals and all
part lines, then recompute the totals in Python before answering.
{knowledge}
{contract}"""

_BLIND_TEMPLATE = """You are the independent CATER P1 parts reviewer (phase 1: blind extraction)
for ticket {ticket_id}. You have NOT been given any generator output.
Independently read /input/shipment.xlsx (file_id "f1", sha256 {source_sha256})
using ONLY the run_python tool. Locate the current declaration sheet, extract
every summary and line field with exact cell evidence, and independently
recompute quantity_total, net_total and amount_total in Python.
{knowledge}
{contract}"""

_COMPARE_TEMPLATE = """Phase 2 for CATER P1 ticket {ticket_id}: the host has frozen your independent
extraction (sha256 {blind_sha256}). The generator's frozen submission
(sha256 {submission_sha256}) is now mounted read-only at /candidate/result.json.
Use run_python to read /candidate/result.json and compare every field and
source coordinate against your own independent extraction from
/input/shipment.xlsx. Check for wrong sheets, missed or duplicate lines,
altered prices, totals or destinations. Do not change your earlier findings
to agree with the candidate. Return ONLY JSON:
{{"verdict": "pass" or "reject", "level": "L1" or "L2" or "L3",
  "reason": "<concise evidence-based reason>", "differences": [...]}}"""

_P2_CONTRACT_COMMON = """Output contract (CATER P2 declaration schema_version 1, USD/kg):
Return ONLY a single JSON object (no markdown fences) with:
  "schema_version": 1, "ticket_id": {ticket_id!r}, "input_revision": <manifest input_revision>,
  "business_type": {business_type!r},
  "invoice_no": {{"value": ..., "evidence": [...]}},
  "destination": {{"value": "<3-letter ISO alpha3>", "name": ..., "evidence": [<confirmation atom>]}},
Destination rule: "destination" MUST cite a valid confirmation atom listed in
business_confirmations of the Ticket context (supplied at intake or answered
by the business). Never cite workbook or mail_html text as destination evidence
and never self-translate a printed port/country name. If no verified
destination confirmation exists in the Ticket context, return ONLY
{{"action": "ask_business", "question": "...", "fields": ["destination"], "reason": "..."}}
(you may mention the port/country printed in the files as a candidate for the
business to confirm).
Every summary, item and machine field (except source_row, summary.rule_id and
summary.machine_count) MUST be an envelope object {{"value": ..., "evidence": [...]}},
never a bare scalar. Every field envelope has "value" and a non-empty "evidence"
list of atoms (copy exact IDs/versions from the Ticket context below):
  workbook exact: {{"kind": "workbook", "file_id": "f1", "sheet": "<sheet>",
                    "cell": "B3", "raw": <exact cell value>, "operation": "exact"}}
  workbook slice: {{"kind": "workbook", "file_id": "f1", "sheet": "<sheet>",
                    "cell": "B3", "raw": <exact full cell text>,
                    "operation": "extract_text", "start": <0-based int>, "end": <exclusive int>}}
  mail_html:      {{"kind": "mail_html", "file_id": "m1", "table_index": <0-based>,
                     "row": <1-based>, "col": <1-based>, "raw": <exact cell text>, "operation": "exact"}}
  confirmation:   {{"kind": "confirmation", "question_id": ..., "message_id": ...,
                     "field": "destination", "input_revision": ...}}
  reference:      {{"kind": "reference", "db_kind": "machine_library", "db_version": ...,
                     "match_key": "<material/model>", "destination_scope": "default|<alpha3>",
                     "field": "model|hs_code|product_name|declaration"}}
  derived:        {{"kind": "derived", "operation": "multiply|divide|add|subtract|sum|round_half_up|allocate_by_weight|normalize_so",
                     "inputs": [{{"name": "...", "value": ..., "unit": "...", "evidence": [<atoms>]}}],
                     "unit": "USD|KG|QTY|IDENTIFIER", "precision": <int>, "rule_version": "<non-empty>"}}
Extraction rules for unfamiliar layouts:
1. Enumerate every worksheet and its sheet_state plus every mail table with
   run_python. Use ONLY visible current declaration sheets and non-quoted mail
   tables (never <blockquote> history). Never cite header rows, merged titles,
   or label cells as a field value: cite the cell holding the actual value,
   including the value cell of an offset label/value pair (e.g. label in A1,
   value in D3).
2. Verify every raw value, 0-based [start, end) slice, and arithmetic total in
   Python before answering. Preserve leading zeros in part_code, hs_code,
   serial_number and order/SO (use derived normalize_so if an SO needs padding).
3. If a required business fact is missing or ambiguous across sources (e.g.
   "刚果" without a verified confirmation), return ONLY
   {{"action": "ask_business", "question": "...", "fields": ["destination"], "reason": "..."}}
   instead of guessing. The "question" text MUST be in Simplified Chinese for
   business operators. Do not wrap JSON in markdown fences.
4. When multiple unlabeled columns hold long text for the same field (e.g.
   declaration elements in O vs auxiliary attributes in P, where only the
   first row has P populated), check non-empty coverage across ALL item rows
   in Python and use the column populated on every item row. Never pick a
   column from just the first item row.
"""

_P2_CONTRACT_PARTS = _P2_CONTRACT_COMMON + """For parts additionally provide:
  "gross_weight": envelope, "packages": envelope,
  "coverage": {{"file_id": ..., "sheet": ..., "first_row": ..., "last_row": ...,
                "key_column": "<column letter>", "excluded_rows": [{{"row": ..., "reason": ...}}]}},
  "items": [{{"source_row": <int>, "part_code": envelope, "qty": envelope, "unit_price": envelope,
              "line_amount": envelope, "net_weight": envelope, "coo": envelope, "hs_code": envelope,
              "product_name": envelope, "spec": envelope}}],
  "summary": {{"source_invoice_total": envelope, "declared_total": envelope,
               "total_qty": envelope, "total_net_weight": envelope, "rule_id": "<rule id>"}}
All item cells must come from the same worksheet row. List blank spacer rows
inside the covered range in coverage.excluded_rows (or start first_row at the
first data row). Recompute line_amount = qty * unit_price and every summary
total in Python. For a recorded line_amount, cite its value cell directly;
if absent, derive it with multiply using qty and unit_price source cells,
unit USD, precision 2 and rule_version "line_amount_v1".
For summary totals use one sum atom each: declared_total uses rule_version
"declared_total_v1" (USD, precision 2), total_qty uses "total_qty_v1" (QTY,
precision 5), and total_net_weight uses "total_net_v1" (KG, precision 5).
Use each item's exact existing evidence for the corresponding sum input.
"""

_P2_CONTRACT_MACHINE = _P2_CONTRACT_COMMON + """For machine additionally provide:
  "machines": [{{"mso": envelope, "model": envelope, "serial_number": envelope, "pin": envelope,
                 "engine": envelope, "dealer_code": envelope, "dealer_order": envelope, "order": envelope,
                 "total_sales_price": envelope, "net_weight": envelope, "hs_code": envelope,
                 "product_name": envelope, "declaration": envelope}}],
  "weight_groups": [{{"msos": [envelope, ...], "qty": envelope,
                      "net_weight": envelope, "gross_weight": envelope}}],
  "summary": {{"machine_count": <int>, "total_sales_price": envelope,
               "total_net_weight": envelope}}
Cross-check the workbook and active mail table when both exist. Use the same
source precedence in generation and independent review:
- serial_number MUST cite both the workbook serial cell and the active mail
  table serial cell when both files exist.
- mso, pin, engine, dealer_code, dealer_order, order and total_sales_price
  each cite only the workbook data cell if present, otherwise the active
  mail data cell. Do not add duplicate corroborating atoms when sources agree.
  If sources disagree substantively, request business confirmation.
- model, hs_code, product_name and declaration cite only the machine_library
  reference atom matching the destination scope (destination-specific row
  wins over default). Use workbook and mail data to identify the lookup key,
  without including those duplicate data cells in the field evidence list.
For each weight group: msos cite the MSO cells, qty cites the quantity cell
(e.g. "2 UNITS" exact match), and net_weight / gross_weight cite the group
weight cells. An MSO identifies a machine and a count such as "2 UNITS" is a
quantity, never a weight. When the group quantity cell contains text, preserve
the full text as both the group qty value and the raw exact evidence.
Each machine's net_weight uses one derived divide atom with rule_version
"weight_split_v1", unit KG and precision 5. Name the inputs dividend and divisor,
in that order. The dividend is the group net weight, and the divisor is the
numeric count from the group quantity cell. For a textual quantity use a
workbook extract_text atom for the numeric substring only (e.g. [0,1) of
"2 UNITS"), keeping the full text in raw.
Use a derived sum for total_sales_price with rule_version "machine_price_v1"
(USD, precision 4) and total_net_weight with "machine_net_v1" (KG, precision 5).
Use each machine field's exact existing evidence for its sum input.
"""

_P2_GENERATOR_TEMPLATE = """You are the CATER P2 {business_type} declaration generator for ticket {ticket_id}.
Read-only source files (use ONLY the run_python tool to inspect and compute):
{mount_listing}
Ticket context (host-verified IDs, revisions, confirmations and reference metadata):
{ticket_context}
Minimum independent review level: {min_review_level}
Required review checks: {required_checks}
{repair_feedback}
{knowledge}
{contract}"""

_P2_BLIND_TEMPLATE = """You are the independent CATER P2 {business_type} reviewer (phase 1: blind extraction)
for ticket {ticket_id}. You have NOT been given any generator output.
Independently read the read-only source files using ONLY the run_python tool:
{mount_listing}
Ticket context (host-verified IDs, revisions, confirmations and reference metadata):
{ticket_context}
Minimum review level: {min_review_level}
Required review checks: {required_checks}
Identify the current active declaration sheet/table (ignore hidden archive sheets
and quoted historical mail tables), extract every summary and detail field with
exact source evidence, and independently recompute totals in Python.
{knowledge}
{contract}"""

_P2_COMPARE_TEMPLATE = """Phase 2 for CATER P2 ticket {ticket_id} ({business_type}): the host has frozen your
independent extraction (sha256 {blind_sha256}). The generator's frozen submission
(sha256 {submission_sha256}) is mounted read-only at /candidate/result.json.
Use run_python to read /candidate/result.json and compare every key fact and
source coordinate against your own independent extraction from the read-only
sources. Check for wrong sheets, missed/duplicate rows, altered prices, weights,
serials or destinations. Do NOT change your earlier findings to agree.
Use "pass" only when all key facts and source coordinates match, and then
return an empty "differences": [] list. Put supporting observations in
"independent_evidence_summary". If you found a correctable discrepancy,
return "repair" with the specific differences and repair instructions.
Minimum review level: {min_review_level}
Required review checks: {required_checks}
Return ONLY JSON:
{{"verdict": "pass" | "repair" | "waiting_business" | "tech_blocked",
  "level": "L1" | "L2" | "L3",
  "reason": "<concise evidence-based conclusion>",
  "differences": [...],
  "checks_completed": [<every required check you completed>],
  "independent_evidence_summary": {{"summary": "..."}},
  "coverage_scope": "<what you independently covered>",
  "upgrade_reason": "<required if level > {min_review_level}>",
  "repair_instructions": "<required if verdict == repair>"}}"""

_P3_PRESCAN_NOTE = """
Prescan protocol (CATER P3): keep prescan lightweight (at most 1-3 tool calls).
First check business_confirmations in the Ticket context against required
business facts (especially destination).
- If a required confirmation is missing or ambiguous (e.g. an ambiguous country
  name such as "刚果" without an ISO alpha-3 code), do NOT extract the full
  workbook rows or assemble the declaration JSON. Return ONLY within 1-2 tool
  turns:
  {"action": "ask_business", "question": "<merged concise question>",
   "fields": ["destination", ...], "reason": "<why business input is needed>"}
  The "question" text MUST be written in Simplified Chinese for business
  operators (never English). For a single destination question, you may add
  "destination_candidate" containing a country name or ISO alpha-3 code for
  the operator to confirm.
- If all required business facts are already confirmed, return ONLY
  {"action": "ready_to_generate", "summary": "<brief prescan findings>"}
  within 1-3 tool turns to yield the queue slot before the full generation
  pass. Leave full row-by-row extraction and JSON assembly to the formal
  generation pass; never spend many turns building the full declaration here.
When resuming after a business reply, a verified answer from the business is
included below and in the host confirmations; use it as confirmation evidence
instead of re-asking the same question."""

_BUSINESS_REPLY_HEADER = """
Host-verified business reply (from Feishu question journal):
{answer}
"""

_L2_TRIGGERS = (
    "new_layout", "new_tool", "fee_allocation", "abnormal_conversion", "spot_check_anomaly",
)
_L3_TRIGGERS = (
    "key_fact_conflict", "suspected_fabrication", "repeated_failure", "unknown_business_rule",
)


def required_checks_for_level(business_type: str, level: str) -> list[str]:
    """Deterministic required review checks for ``(business_type, level)``."""
    if business_type not in ("parts", "machine"):
        raise ValueError(f"unsupported business_type: {business_type!r}")
    if level not in REVIEW_LEVEL_ORDER:
        raise ValueError(f"unsupported review level: {level!r}")
    checks = ["invoice_no", "destination", "totals", "qty_weights_packages"]
    if business_type == "parts":
        checks.append("coverage_and_spot_check")
    else:
        checks.append("serial_mapping_and_weight_groups")
    if REVIEW_LEVEL_ORDER[level] >= 2:
        checks.extend(["independent_recalculation", "cross_sheet_or_cross_source_check"])
    if REVIEW_LEVEL_ORDER[level] >= 3:
        checks.extend(["independent_full_reextraction", "line_by_line_diff"])
    return checks


def compute_review_policy(
    business_type: str,
    risk_signals: Mapping[str, Any] | None = None,
    *,
    declaration: Mapping[str, Any] | None = None,
    repair_round: int = 0,
) -> dict[str, Any]:
    """Compute the minimum review level and mandatory checks for one ticket.

    Unknown or omitted layout/rule maturity starts at ``L2``. Explicitly known
    maturity (``known_layout is True and known_rules is True``) may start at
    ``L1`` unless an L2/L3 risk trigger or Care Kit rule applies.
    """
    if business_type not in ("parts", "machine"):
        raise ValueError(f"unsupported business_type: {business_type!r}")
    signals = dict(risk_signals or {})
    known_maturity = signals.get("known_layout") is True and signals.get("known_rules") is True
    min_level = "L1" if known_maturity else "L2"
    triggers: list[str] = []
    if not known_maturity:
        triggers.append("unknown_maturity")
    for name in _L2_TRIGGERS:
        if signals.get(name) is True:
            triggers.append(name)
            if REVIEW_LEVEL_ORDER[min_level] < 2:
                min_level = "L2"
    summary = (declaration or {}).get("summary") or {}
    rule_id = summary.get("rule_id") if isinstance(summary, Mapping) else None
    if rule_id == evidence.CARE_KIT_RULE_ID:
        triggers.append(f"rule:{rule_id}")
        if REVIEW_LEVEL_ORDER[min_level] < 2:
            min_level = "L2"
    l3_hit = False
    for name in _L3_TRIGGERS:
        if signals.get(name) is True:
            triggers.append(name)
            l3_hit = True
    if l3_hit:
        min_level = "L3"
    return {
        "business_type": business_type,
        "min_level": min_level,
        "required_checks": required_checks_for_level(business_type, min_level),
        "triggers": triggers,
        "known_maturity": known_maturity,
        "repair_round": int(repair_round),
    }


def _p2_mount_map(manifest: Sequence[Mapping[str, Any]]) -> dict[str, Path]:
    try:
        from .sandbox import sandbox_mount_map
    except ImportError:
        sandbox_mount_map = None
    if sandbox_mount_map is not None:
        return dict(sandbox_mount_map(manifest))
    return {
        f"{entry['file_id']}_{Path(entry.get('filename') or Path(entry['path']).name).name}": Path(entry["path"])
        for entry in manifest
    }


def _format_mount_listing(manifest: Sequence[Mapping[str, Any]], mount_map: Mapping[str, Path]) -> str:
    by_path = {Path(entry["path"]): entry for entry in manifest}
    lines = []
    for key, path in mount_map.items():
        entry = by_path.get(Path(path), {})
        lines.append(
            f"  /input/{key}: file_id={entry.get('file_id')!r}, "
            f"kind={entry.get('kind')!r}, input_revision={entry.get('input_revision')!r}, "
            f"sha256={str(entry.get('sha256') or '').lower()}"
        )
    return "\n".join(lines)


def _format_p2_ticket_context(
    ticket_id: str,
    manifest: Sequence[Mapping[str, Any]],
    references: Mapping[str, Any],
    confirmations: Mapping[str, Mapping[str, Any]],
    approved_rules: Iterable[str],
) -> str:
    """Expose non-secret ticket IDs/versions so atoms cite exact host metadata."""
    machines = list(references.get("machines") or [])
    context = {
        "ticket_id": ticket_id,
        "input_revision": _manifest_input_revision(manifest),
        "approved_rules": list(approved_rules),
        "business_confirmations": [
            {
                key: record.get(key)
                for key in ("question_id", "message_id", "field", "raw",
                            "resolved_value", "resolved_name", "input_revision", "status")
            }
            for record in confirmations.values()
            if isinstance(record, Mapping)
        ],
        "reference_db_version": references.get("db_version"),
        "machine_reference_rows": machines[:40],
        "machine_reference_total": len(machines),
        "machine_aliases": dict(references.get("machine_aliases") or {}),
    }
    return json.dumps(context, ensure_ascii=False, indent=2)


def _validation_failure_signature(issues: Sequence[Mapping[str, Any]], submission: Any) -> str:
    return _canonical_digest({
        "kind": "validation",
        "issues": sorted(
            f"{issue.get('code')}@{issue.get('field_path')}" for issue in issues
        ),
        "submission": submission,
    })


def _validation_repair_decision(
    state: Mapping[str, Any],
    issues: Sequence[Mapping[str, Any]],
    submission: Any,
    round_no: int,
) -> str:
    """Return ``repair``, ``repeated_failure`` or ``block`` within the shared cap."""
    if not issues or round_no >= MAX_REVIEW_REPAIRS:
        return "block"
    if not all(issue.get("code") in _REPAIRABLE_GENERATION_ISSUES for issue in issues):
        return "block"
    if _validation_failure_signature(issues, submission) in state.get("failure_signatures", ()):
        return "repeated_failure"
    return "repair"


def _record_validation_repair(
    state: dict[str, Any],
    issues: Sequence[Mapping[str, Any]],
    submission: Any,
    *,
    origin: str,
) -> None:
    state["failure_signatures"].append(_validation_failure_signature(issues, submission))
    state["repair_count"] += 1
    state["repair_feedback"] = {
        "round": state["repair_count"],
        "origin": origin,
        "validation_issues": list(issues),
        "repair_instructions": (
            "Reopen the cited source cells/tables with run_python and compare "
            "expected vs actual for every listed issue. Correct only your field "
            "envelopes, cell coordinates, units and derived calculations; never "
            "invent facts, alter unit prices or quantities to force totals, or "
            "change source data. If a business fact is genuinely missing, "
            "ambiguous, or the source invoice total genuinely disagrees with "
            "the line sum, return an ask_business action instead."
        ),
    }
    state["validation_issues"] = list(issues)


def _format_repair_feedback(feedback: Mapping[str, Any] | None) -> str:
    if not feedback:
        return "Repair round: none (initial generation)."
    origin = (
        str(feedback["origin"]) if feedback.get("origin")
        else "the validator's" if "validation_issues" in feedback
        else "the independent reviewer's"
    )
    return (
        f"Repair round {feedback.get('round')}: address {origin} "
        "previous findings below without altering source facts:\n"
        + json.dumps(dict(feedback), ensure_ascii=False, indent=2)
    )


def _extract_json(text: str) -> dict[str, Any]:
    """Extract a single JSON object from runner text, tolerating code fences."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("runner returned empty text")
    cleaned = text.strip()
    if cleaned.startswith("```") and cleaned.endswith("```"):
        cleaned = cleaned.partition("\n")[2]
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3].strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("runner text did not contain a JSON object") from None
        try:
            parsed = json.loads(cleaned[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"runner JSON is invalid: {exc.msg}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("runner JSON must be an object")
    return parsed


def _canonical_bytes(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _canonical_digest(payload: Mapping[str, Any]) -> str:
    import hashlib

    return hashlib.sha256(_canonical_bytes(payload)).hexdigest()


def _validate_source(source: str | Path) -> Path:
    path = _regular_file(Path(source), "source")
    if path.suffix.lower() != ".xlsx":
        raise ValueError("source must be a local XLSX file")
    return path


def _settle_usage(state: dict[str, Any], result: dict[str, Any], resume: str | None) -> None:
    session_id = result.get("session_id")
    usage = result.get("usage")
    responses = result.get("observed_responses")
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError("SDK result is missing session_id")
    if resume and session_id != resume:
        raise ValueError("SDK returned a different session than requested")
    if not isinstance(usage, dict) or type(responses) is not int or responses < 1:
        raise ValueError("SDK usage is incomplete")
    for key in RATES:
        value = usage.get(key, 0)
        if type(value) is not int or value < 0:
            raise ValueError("SDK usage is incomplete")
    if not usage.get("output_tokens"):
        raise ValueError("SDK usage is incomplete")
    cost = sum(Decimal(rate) * usage.get(key, 0) for key, rate in RATES.items())
    state["responses"] += responses
    state["estimated_microusd"] += int(cost.to_integral_value(rounding=ROUND_CEILING))


def _item_field(item: Any, name: str, default: Any = "") -> Any:
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def _search_knowledge(
    knowledge_repo: Any, knowledge_revision: str | None, role: str, query: str
) -> tuple[list[dict[str, str]], str | None]:
    if knowledge_repo is None:
        return [], knowledge_revision
    from . import knowledge

    items = knowledge.search_skills(knowledge_repo, knowledge_revision, role, query=query)
    snippets: list[dict[str, str]] = []
    resolved_revision = knowledge_revision
    for item in items:
        name = str(_item_field(item, "name", "") or "")
        summary = str(_item_field(item, "summary", "") or "")
        content = str(_item_field(item, "content", "") or "")[:MAX_SKILL_CHARS]
        revision = str(_item_field(item, "revision", "") or "") or knowledge_revision
        resolved_revision = resolved_revision or revision
        if name:
            snippets.append({
                "name": name,
                "summary": summary,
                "content": content,
                "revision": str(revision or ""),
            })
    return snippets, resolved_revision


def _format_knowledge(snippets: list[dict[str, str]]) -> str:
    if not snippets:
        return "Approved skills: none."
    blocks = ["Approved skills (reference only; current workbook evidence takes precedence):"]
    for item in snippets:
        blocks.append(
            f"### {item['name']} (revision {item['revision']})\n"
            f"{item['summary']}\n{item['content']}".rstrip()
        )
    return "\n\n".join(blocks)


def _block(state_file: Path, state: dict[str, Any], reason: str, detail: str) -> dict[str, Any]:
    state["stage"] = "blocked"
    state["blocked"] = {"reason": reason, "detail": detail, "step": state.get("step")}
    _write_json(state_file, state)
    return _status(state)


def _waiting_business(state_file: Path, state: dict[str, Any], detail: str) -> dict[str, Any]:
    state["stage"] = "waiting_business"
    waiting = state.get("waiting") or {}
    waiting.setdefault("role", "generator")
    waiting.setdefault("step", state.get("step"))
    waiting.setdefault("reason", "waiting_business")
    waiting["detail"] = detail
    if state.get("version") == 2:
        waiting.setdefault("input_revision", _manifest_input_revision(state.get("manifest") or ()))
        waiting.setdefault("manifest_digest", state.get("manifest_digest", ""))
    state["waiting"] = waiting
    _write_json(state_file, state)
    return _status(state)


def _manifest_input_revision(manifest: Sequence[Mapping[str, Any]]) -> Any:
    revisions = {
        entry.get("input_revision") for entry in manifest
        if isinstance(entry, Mapping) and entry.get("input_revision") is not None
    }
    if len(revisions) == 1:
        return next(iter(revisions))
    return sorted(revisions, key=str) if revisions else 1


def _generator_wait_payload(
    parsed: Mapping[str, Any],
    *,
    step: str,
    state: Mapping[str, Any],
) -> dict[str, Any]:
    """Structured ``waiting`` payload for a generator ``ask_business`` action."""
    question = str(parsed.get("question") or parsed.get("reason") or "").strip()
    if not question:
        raise ValueError("ask_business requires a non-empty question")
    fields = parsed.get("fields")
    if fields is None:
        fields = ["destination"]
    if (not isinstance(fields, list)
            or any(not isinstance(item, str) or not item.strip() for item in fields)):
        raise ValueError("ask_business fields must be a list of field names")
    candidate = parsed.get("destination_candidate")
    if candidate is not None:
        from cater.core.references import CountryIndex

        if (fields != ["destination"] or not isinstance(candidate, str)
                or not CountryIndex().resolve(candidate.strip())):
            raise ValueError("destination_candidate requires one destination and a resolvable country")
        candidate = candidate.strip()
    return {
        "role": "generator",
        "step": step,
        "question": question,
        "fields": list(dict.fromkeys(item.strip() for item in fields)),
        "destination_candidate": candidate,
        "reason": str(parsed.get("reason") or "waiting_business").strip(),
        "input_revision": _manifest_input_revision(state.get("manifest") or ()),
        "manifest_digest": state.get("manifest_digest", ""),
    }


def _merge_confirmations(
    existing: Mapping[str, Any] | None,
    incoming: Mapping[str, Any] | None,
    *,
    manifest_digest: str,
) -> dict[str, dict]:
    """Merge confirmations bound to ``manifest_digest`` (new wins on conflict)."""
    merged: dict[str, dict] = {}
    for source in (existing or {}), (incoming or {}):
        for key, value in source.items():
            if not isinstance(value, Mapping):
                continue
            bound = value.get("manifest_digest")
            if bound and manifest_digest and str(bound) != manifest_digest:
                continue
            merged[str(key)] = dict(value)
    return merged


def _append_business_reply(prompt: str, state: Mapping[str, Any]) -> str:
    answer = state.get("pending_answer")
    confirmations = state.get("confirmations")
    if not answer and not confirmations:
        return prompt
    return prompt + _BUSINESS_REPLY_HEADER.format(
        answer=json.dumps(_jsonable({
            "latest_reply": answer, "verified_confirmations": confirmations,
        }), ensure_ascii=False, indent=2)
    )


def _status(state: dict[str, Any]) -> dict[str, Any]:
    stage = state["stage"]
    status = (
        "complete" if stage == "complete"
        else "prescanned" if stage in ("prescanned", "generated")
        else "waiting_business" if stage == "waiting_business"
        else "blocked"
    )
    submission = state.get("submission") or {}
    invoice = submission.get("invoice_no") if isinstance(submission, Mapping) else None
    business_identity = invoice.get("value") if isinstance(invoice, Mapping) else None
    review = state.get("review") or {}
    policy = state.get("policy") or {}
    review_level = review.get("level") or policy.get("min_level")
    payload: dict[str, Any] = {
        "status": status,
        "ticket_id": state["ticket_id"],
        "stage": stage,
        "sdk_launches": state["sdk_launches"],
        "observed_responses": state["responses"],
        "estimated_microusd": state["estimated_microusd"],
        "digests": dict(state["digests"]),
        "business_identity": business_identity,
        "review_level": review_level,
        "usage": {
            "sdk_launches": state["sdk_launches"],
            "responses": state["responses"],
            "estimated_microusd": state["estimated_microusd"],
        },
        "prescanned": bool(state.get("prescanned", False)),
    }
    if state.get("version") == 2:
        payload["repair_count"] = state.get("repair_count", 0)
        payload["review_history"] = list(state.get("review_history") or [])
        payload["policy"] = state.get("policy")
        if state.get("review") is not None:
            payload["review"] = state["review"]
        if state.get("sessions"):
            payload["sessions"] = dict(state["sessions"])
        if state.get("validation_issues"):
            payload["validation_issues"] = state["validation_issues"]
    if stage == "complete":
        payload["output"] = state["output"]
        payload["review"] = state.get("review")
        payload["sessions"] = dict(state["sessions"])
        if state.get("version") == 2:
            payload["outputs"] = dict(state.get("outputs") or {})
            payload["delivery_manifest"] = state.get("delivery_manifest")
            payload["readback_reports"] = state.get("readback_reports")
            payload["template_digests"] = state.get("template_digests")
    elif stage == "waiting_business":
        waiting = state.get("waiting") or {}
        payload["reason"] = "waiting_business"
        payload["detail"] = waiting.get("detail") or waiting.get("reason", "")
        payload["step"] = waiting.get("step") or state.get("step")
        payload["waiting"] = dict(waiting)
        payload["review"] = state.get("review")
        payload["sessions"] = dict(state["sessions"])
    elif stage == "prescanned":
        payload["step"] = state.get("step", "generate")
        payload["sessions"] = dict(state["sessions"])
    else:
        blocked = state.get("blocked") or {}
        payload["reason"] = blocked.get("reason", "blocked")
        payload["detail"] = blocked.get("detail", "")
        payload["step"] = blocked.get("step") or state.get("step")
    return payload


def _blocked_result(state: dict[str, Any], reason: str, detail: str) -> dict[str, Any]:
    payload = _status(state)
    for field in ("output", "outputs", "review", "sessions", "delivery_manifest",
                  "readback_reports", "template_digests"):
        payload.pop(field, None)
    payload.update(status="blocked", stage="blocked", reason=reason, detail=detail,
                   step=state["step"])
    return payload


def _initial_state(
    ticket_id: str,
    source: Path,
    source_sha256: str,
    knowledge_revision: str | None,
    template_sha256: str,
    *,
    limits: tuple[int, int] | None = None,
    launch_limit: int | None = None,
) -> dict[str, Any]:
    return {
        "version": 1,
        "ticket_id": ticket_id,
        "source": str(source),
        "source_sha256": source_sha256,
        "knowledge_revision": knowledge_revision,
        "stage": "received",
        "step": "generate",
        "limits": list(limits if limits is not None else DEFAULT_LIMITS),
        "launch_limit": launch_limit if launch_limit is not None else DEFAULT_LAUNCH_LIMIT,
        "sdk_launches": 0,
        "responses": 0,
        "estimated_microusd": 0,
        "sessions": {},
        "pending": None,
        "submission": None,
        "blind": None,
        "review": None,
        "output": None,
        "digests": {
            "input_sha256": source_sha256,
            "template_sha256": template_sha256,
        },
        "skills": {},
        "blocked": None,
    }


def _run_sdk_step(
    *,
    directory: Path,
    state_file: Path,
    state: dict[str, Any],
    runner: Runner,
    api_key: str | None,
    timeout_seconds: float,
    step: str,
    role: str,
    prompt: str,
    resume: str | None,
    source: Path | None = None,
    candidate: Path | None = None,
    workspace_name: str | None = None,
    mount_map: Mapping[str, Path] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Reserve budget and run one sandboxed SDK step under the ticket lock."""
    limits = state["limits"]
    if state["responses"] >= limits[0]:
        return None, _block(state_file, state, "response_budget", "Observed response budget exhausted")
    if state["estimated_microusd"] >= limits[1]:
        return None, _block(state_file, state, "cost_budget", "Estimated cost budget exhausted")
    if state["sdk_launches"] >= state["launch_limit"]:
        return None, _block(
            state_file, state, "launch_cap",
            f"SDK launch cap of {state['launch_limit']} reached",
        )

    isolated_name = workspace_name or role
    cwd = ensure_real_dir(directory / "sdk" / isolated_name)
    workspace = ensure_real_dir(directory / "workspace" / isolated_name)
    if mount_map is not None:
        sandbox = Sandbox(None, workspace, candidate, sources=dict(mount_map))
    else:
        sandbox = Sandbox(source, workspace, candidate)
    state["step"] = step
    state["sdk_launches"] += 1
    state["pending"] = {"step": step, "role": role, "resume": resume}
    _write_json(state_file, state)
    try:
        result = asyncio.run(
            runner(
                cwd,
                prompt,
                resume=resume,
                run_python=sandbox.run,
                api_key=api_key,
                timeout_seconds=timeout_seconds,
            )
        )
    except SdkRunError as exc:
        partial = exc.result or {}
        state["pending"].update({
            "error": str(exc),
            "stop_reason": exc.reason or "sdk_error",
            "observed_responses": partial.get("observed_responses"),
            "usage": partial.get("usage"),
        })
        return None, _block(state_file, state, exc.reason or "sdk_error", str(exc))

    try:
        _settle_usage(state, result, resume)
    except ValueError as exc:
        state["pending"].update({"error": str(exc), "stop_reason": "invalid_usage"})
        return None, _block(state_file, state, "invalid_result", str(exc))
    state["sessions"][role] = result["session_id"]
    state["pending"] = None
    _write_json(state_file, state)
    return result, None


def run_ticket(
    root: str | Path,
    ticket_id: str,
    source: str | Path | None = None,
    *,
    runner: Runner | None = None,
    knowledge_repo: Any = None,
    knowledge_revision: str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    manifest: Sequence[Mapping[str, Any]] | None = None,
    business_type: str | None = None,
    references: Mapping[str, Any] | None = None,
    confirmations: Mapping[str, dict] | None = None,
    approved_rules: Iterable[str] | None = None,
    risk_signals: Mapping[str, Any] | None = None,
    limits: tuple[int, int] | None = None,
    launch_limit: int | None = None,
    ticket_dir: Path | None = None,
    hold_lock: bool = True,
    stop_after_prescan: bool = False,
    resume_answer: Mapping[str, Any] | None = None,
    resume_confirmations: Mapping[str, dict] | None = None,
    changes_facts: bool = False,
) -> dict[str, Any]:
    """Run one local parts/machine ticket end to end without real delivery.

    When all P2 keyword arguments (``manifest``, ``business_type``,
    ``references``, ``confirmations``, ``approved_rules``, ``risk_signals``)
    are ``None`` and ``source`` is given, the original P1 single-XLSX parts
    flow runs unchanged. Otherwise the P2 multi-source declaration workflow
    runs with L1/L2/L3 dynamic review and up to ``MAX_REVIEW_REPAIRS`` repairs.

    P3 options (defaults preserve P1/P2 behavior):
    - ``ticket_dir``: explicit ticket directory (e.g. ``mail-*/subtasks/t1``);
      defaults to ``Path(root).absolute() / ticket_id``.
    - ``hold_lock``: when ``False``, the caller already holds the parent task
      lock and no nested ``.locks/`` entry is created.
    - ``stop_after_prescan``: run one generator prescan step and yield the slot
      (``status="prescanned"``) or park on an early business question.
    - ``resume_answer`` / ``resume_confirmations`` / ``changes_facts``: resume a
      ``waiting_business`` ticket with a landed business reply.

    Returns ``{"status": "complete", ...}``, ``{"status": "prescanned", ...}``
    (P3 prescan), ``{"status": "waiting_business", ...}`` (P2+), or
    ``{"status": "blocked", ...}``. Re-entering a complete, waiting, or blocked
    ticket without new input starts zero SDK runs.
    """
    if runner is None:
        from .agent import run as runner
        if not os.environ.get("DEEPSEEK_API_KEY", "").strip():
            raise ValueError("DEEPSEEK_API_KEY is required for the default SDK runner")
    if not callable(runner):
        raise ValueError("runner must be an async callable or None")
    if (knowledge_repo is None) != (knowledge_revision is None):
        raise ValueError("knowledge_repo and knowledge_revision must be supplied together")

    directory = Path(ticket_dir) if ticket_dir is not None else Path(root).absolute() / ticket_id
    p2_active = source is None or any(
        value is not None
        for value in (manifest, business_type, references, confirmations, approved_rules, risk_signals)
    )
    if not p2_active and source is not None:
        existing = _read_json(directory / "workflow.json", None)
        if not (isinstance(existing, Mapping) and existing.get("version") == 2):
            if resume_answer is not None or stop_after_prescan:
                raise ValueError("P3 prescan/resume requires the P2 manifest workflow")
            return _run_p1_ticket(
                root, ticket_id, source, runner=runner,
                knowledge_repo=knowledge_repo, knowledge_revision=knowledge_revision,
                timeout_seconds=timeout_seconds, limits=limits, launch_limit=launch_limit,
                ticket_dir=directory, hold_lock=hold_lock,
            )
    return _run_p2_ticket(
        root, ticket_id, source, runner=runner,
        knowledge_repo=knowledge_repo, knowledge_revision=knowledge_revision,
        timeout_seconds=timeout_seconds, manifest=manifest,
        business_type=business_type, references=references,
        confirmations=confirmations, approved_rules=approved_rules,
        risk_signals=risk_signals, limits=limits, launch_limit=launch_limit,
        ticket_dir=directory, hold_lock=hold_lock,
        stop_after_prescan=stop_after_prescan, resume_answer=resume_answer,
        resume_confirmations=resume_confirmations, changes_facts=changes_facts,
    )


def _run_p1_ticket(
    root: str | Path,
    ticket_id: str,
    source: str | Path,
    *,
    runner: Runner,
    knowledge_repo: Any = None,
    knowledge_revision: str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    limits: tuple[int, int] | None = None,
    launch_limit: int | None = None,
    ticket_dir: Path | None = None,
    hold_lock: bool = True,
) -> dict[str, Any]:
    """Original P1 single-XLSX parts flow."""
    root_path = Path(root).absolute()
    source_path = _validate_source(source)
    source_sha256 = _sha256(source_path)
    api_key = os.environ.get("DEEPSEEK_API_KEY")

    lock_context = task_lock(root_path, ticket_id) if hold_lock else nullcontext()
    with lock_context:
        from . import adapter

        directory = ensure_real_dir(ticket_dir if ticket_dir is not None else root_path / ticket_id)
        state_file = directory / "workflow.json"
        state = _read_json(state_file, None)
        template_sha256 = adapter.parts_template_sha256()
        if state is not None:
            # A ticket is permanently bound to its original source digest,
            # cumulative budget, pending reservation and approved skill version.
            if state.get("source_sha256") != source_sha256:
                return _blocked_result(
                    state, "source_changed",
                    "ticket is bound to a different source workbook digest",
                )
            if state.get("knowledge_revision") != knowledge_revision:
                return _blocked_result(
                    state, "knowledge_changed",
                    "ticket is bound to a different knowledge revision",
                )
            if state["digests"].get("template_sha256") != template_sha256:
                return _blocked_result(
                    state, "template_changed",
                    "parts ledger template differs from the ticket's bound digest",
                )
        else:
            state = _initial_state(
                ticket_id, source_path, source_sha256, knowledge_revision, template_sha256,
                limits=limits, launch_limit=launch_limit,
            )
            _write_json(state_file, state)

        if state["stage"] == "complete":
            published = Path(state["output"])
            if (not published.is_file() or published.is_symlink()
                    or _sha256(published) != state["digests"].get("artifact_sha256")):
                return _block(
                    state_file, state, "artifact_changed",
                    "published workbook is missing or differs from the reviewed digest",
                )
            return _status(state)
        if state["stage"] == "blocked":
            return _status(state)
        if state["pending"] is not None:
            pending = state["pending"]
            reason = pending.get("stop_reason") or "unreconciled_run"
            detail = pending.get("error") or "previous SDK run did not settle"
            return _block(state_file, state, reason, detail)
        for key in ("submission", "blind"):
            if state[key] is not None and _canonical_digest(state[key]) != state["digests"].get(f"{key}_sha256"):
                return _block(
                    state_file, state, "checkpoint_mismatch",
                    f"frozen {key} no longer matches its recorded digest",
                )

        generator_skills, knowledge_revision = _search_knowledge(
            knowledge_repo, knowledge_revision, "generator",
            "parts declaration workbook evidence",
        )
        reviewer_skills, knowledge_revision = _search_knowledge(
            knowledge_repo, knowledge_revision, "reviewer",
            "parts independent blind review comparison",
        )
        state["knowledge_revision"] = knowledge_revision
        state["skills"] = {
            "generator": [{"name": s["name"], "revision": s["revision"]} for s in generator_skills],
            "reviewer": [{"name": s["name"], "revision": s["revision"]} for s in reviewer_skills],
        }
        _write_json(state_file, state)

        # 1. Generate and programmatically validate the submission.
        if state["submission"] is None:
            prompt = _GENERATOR_TEMPLATE.format(
                ticket_id=ticket_id,
                source_sha256=source_sha256,
                knowledge=_format_knowledge(generator_skills),
                contract=_CONTRACT,
            )
            result, stopped = _run_sdk_step(
                directory=directory, state_file=state_file, state=state,
                runner=runner, api_key=api_key, timeout_seconds=timeout_seconds,
                step="generate", role="generator", prompt=prompt, resume=None,
                source=source_path,
            )
            if stopped is not None:
                return stopped
            try:
                submission = _extract_json(result["text"])
                verified = validator.validate_parts(source_path, submission)
                if verified.source_sha256 != source_sha256:
                    raise ValueError("source changed during generation")
            except ValueError as exc:
                return _block(state_file, state, "validation_failed", str(exc))
            state["submission"] = json.loads(_canonical_bytes(submission))
            state["digests"]["submission_sha256"] = _canonical_digest(submission)
            state["stage"] = "generated"
            state["step"] = "blind"
            _write_json(state_file, state)

        verified = validator.validate_parts(source_path, state["submission"])
        if verified.source_sha256 != source_sha256:
            return _block(state_file, state, "source_changed", "source changed after generation")

        # 2. Independent blind review in a fresh session; candidate is absent.
        if state["blind"] is None:
            prompt = _BLIND_TEMPLATE.format(
                ticket_id=ticket_id,
                source_sha256=source_sha256,
                knowledge=_format_knowledge(reviewer_skills),
                contract=_CONTRACT,
            )
            result, stopped = _run_sdk_step(
                directory=directory, state_file=state_file, state=state,
                runner=runner, api_key=api_key, timeout_seconds=timeout_seconds,
                step="blind", role="reviewer", prompt=prompt, resume=None,
                source=source_path, candidate=None,
            )
            if stopped is not None:
                return stopped
            if result["session_id"] == state["sessions"].get("generator"):
                return _block(
                    state_file, state, "session_collision",
                    "reviewer and generator must use distinct top-level SDK sessions",
                )
            try:
                blind = _extract_json(result["text"])
                validator.validate_parts(source_path, blind)
            except ValueError as exc:
                return _block(state_file, state, "validation_failed", str(exc))
            state["blind"] = json.loads(_canonical_bytes(blind))
            state["digests"]["blind_sha256"] = _canonical_digest(blind)
            state["stage"] = "blind_frozen"
            state["step"] = "compare"
            _write_json(state_file, state)

        # 3. Resume the same reviewer session with the frozen candidate mounted.
        if state["review"] is None:
            candidate = directory / "candidates" / "submission.json"
            ensure_real_dir(candidate.parent)
            temporary = candidate.with_suffix(".json.tmp")
            temporary.write_bytes(_canonical_bytes(state["submission"]))
            temporary.replace(candidate)
            prompt = _COMPARE_TEMPLATE.format(
                ticket_id=ticket_id,
                blind_sha256=state["digests"]["blind_sha256"],
                submission_sha256=state["digests"]["submission_sha256"],
            )
            result, stopped = _run_sdk_step(
                directory=directory, state_file=state_file, state=state,
                runner=runner, api_key=api_key, timeout_seconds=timeout_seconds,
                step="compare", role="reviewer", prompt=prompt,
                resume=state["sessions"]["reviewer"],
                source=source_path, candidate=candidate,
            )
            if stopped is not None:
                return stopped
            try:
                verdict = _extract_json(result["text"])
            except ValueError as exc:
                return _block(state_file, state, "invalid_result", str(exc))
            decision = str(verdict.get("verdict", "")).strip().lower()
            if decision != "pass":
                detail = str(verdict.get("reason") or "independent reviewer rejected submission")
                return _block(state_file, state, "review_rejected", detail)
            level = verdict.get("level")
            reason = verdict.get("reason")
            differences = verdict.get("differences")
            if (level not in ("L1", "L2", "L3")
                    or not isinstance(reason, str) or not reason.strip()
                    or differences != []):
                return _block(
                    state_file, state, "invalid_review",
                    "pass requires level L1/L2/L3, a non-empty reason and empty differences",
                )
            try:
                validator.compare_parts(verified, state["blind"])
            except ValueError as exc:
                return _block(state_file, state, "comparison_mismatch", str(exc))
            state["review"] = {
                "verdict": "pass",
                "level": level,
                "reason": reason.strip(),
                "response_sha256": _canonical_digest(verdict),
            }
            state["stage"] = "approved"
            state["step"] = "write"
            _write_json(state_file, state)

        # 4. Publish the verified workbook only after independent review.
        if adapter.parts_template_sha256() != state["digests"]["template_sha256"]:
            return _block(
                state_file, state, "template_changed",
                "parts ledger template changed before workbook publication",
            )
        try:
            published = Path(adapter.write_parts(verified, directory / "output"))
        except (ValueError, OSError) as exc:
            return _block(state_file, state, "write_failed", str(exc))
        if not published.is_file() or published.is_symlink():
            return _block(state_file, state, "write_failed", "writer returned an invalid artifact")
        state["output"] = str(published)
        state["digests"]["artifact_sha256"] = _sha256(published)
        state["stage"] = "complete"
        state["step"] = "done"
        state["blocked"] = None
        _write_json(state_file, state)
        return _status(state)


def _initial_p2_state(
    ticket_id: str,
    business_type: str,
    manifest_entries: Sequence[Mapping[str, Any]],
    m_digest: str,
    references: dict,
    confirmations: dict,
    approved_rules: tuple[str, ...],
    risk_signals: dict,
    knowledge_revision: str | None,
    template_digests: dict,
    policy: dict,
    limits: tuple[int, int],
    launch_limit: int,
) -> dict[str, Any]:
    return {
        "version": 2,
        "ticket_id": ticket_id,
        "business_type": business_type,
        "manifest": [dict(entry) for entry in manifest_entries],
        "manifest_digest": m_digest,
        "references": references,
        "confirmations": confirmations,
        "approved_rules": list(approved_rules),
        "risk_signals": risk_signals,
        "knowledge_revision": knowledge_revision,
        "stage": "received",
        "step": "generate",
        "limits": list(limits),
        "launch_limit": launch_limit,
        "sdk_launches": 0,
        "responses": 0,
        "estimated_microusd": 0,
        "sessions": {},
        "used_reviewer_sessions": [],
        "pending": None,
        "submission": None,
        "blind": None,
        "review": None,
        "repair_count": 0,
        "max_review_repairs": MAX_REVIEW_REPAIRS,
        "repair_feedback": None,
        "review_history": [],
        "failure_signatures": [],
        "validation_issues": [],
        "policy": policy,
        "output": None,
        "outputs": {},
        "delivery_manifest": None,
        "readback_reports": None,
        "template_digests": dict(template_digests),
        "digests": {
            "manifest_digest": m_digest,
            "template_digests": dict(template_digests),
        },
        "skills": {},
        "blocked": None,
        "waiting": None,
        "prescanned": False,
        "business_regeneration_count": 0,
        "revision_history": [],
        "pending_answer": None,
    }


def _failure_signature(differences: list[Any], declaration_digest: str) -> str:
    normalized = sorted(
        json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
        for item in differences
    )
    return _canonical_digest({
        "differences": normalized,
        "declaration_digest": declaration_digest,
    })


def _jsonable(value: Any) -> Any:
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        return _jsonable(to_dict())
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _run_p2_ticket(
    root: str | Path,
    ticket_id: str,
    source: str | Path | None,
    *,
    runner: Runner,
    knowledge_repo: Any,
    knowledge_revision: str | None,
    timeout_seconds: float,
    manifest: Sequence[Mapping[str, Any]] | None,
    business_type: str | None,
    references: Mapping[str, Any] | None,
    confirmations: Mapping[str, dict] | None,
    approved_rules: Iterable[str] | None,
    risk_signals: Mapping[str, Any] | None,
    limits: tuple[int, int] | None,
    launch_limit: int | None,
    ticket_dir: Path | None = None,
    hold_lock: bool = True,
    stop_after_prescan: bool = False,
    resume_answer: Mapping[str, Any] | None = None,
    resume_confirmations: Mapping[str, dict] | None = None,
    changes_facts: bool = False,
) -> dict[str, Any]:
    """P2/P3 multi-source declaration workflow with L1/L2/L3 review and repair loop."""
    from . import adapter, template_readback

    root_path = Path(root).absolute()
    directory = Path(ticket_dir) if ticket_dir is not None else root_path / ticket_id
    if manifest is None or business_type is None:
        saved = _read_json(directory / "workflow.json", None)
        if isinstance(saved, Mapping) and saved.get("version") == 2:
            if manifest is None:
                manifest = saved.get("manifest")
            if business_type is None:
                business_type = saved.get("business_type")
            if references is None:
                references = saved.get("references")
            if confirmations is None:
                confirmations = saved.get("confirmations")
            if approved_rules is None:
                approved_rules = saved.get("approved_rules")
            if risk_signals is None:
                risk_signals = saved.get("risk_signals")

    if business_type is None and source is not None and manifest is None:
        business_type = "parts"
    if business_type not in ("parts", "machine"):
        raise ValueError("business_type must be 'parts' or 'machine' in P2 mode")
    if manifest is None:
        if source is None:
            raise ValueError("manifest or source is required in P2 mode")
        source_path = _validate_source(source)
        manifest = [{
            "file_id": "f1",
            "path": str(source_path),
            "filename": source_path.name,
            "kind": "workbook",
            "sha256": _sha256(source_path),
            "ticket_id": ticket_id,
            "input_revision": 1,
        }]

    manifest_entries = tuple(dict(entry) for entry in manifest)
    m_digest = validator.manifest_digest(manifest_entries)
    for entry in manifest_entries:
        if str(entry.get("ticket_id") or "") != ticket_id:
            raise ValueError(f"manifest file {entry.get('file_id')!r} belongs to a different ticket")
    refs = dict(references or {})
    confs = _merge_confirmations(None, confirmations, manifest_digest=m_digest)
    rules = tuple(sorted(str(rule) for rule in (approved_rules or ())))
    signals = dict(risk_signals or {})
    mount_map = _p2_mount_map(manifest_entries)
    template_digests = dict(adapter.template_digests(business_type))
    policy = compute_review_policy(business_type, signals)
    effective_limits = limits if limits is not None else DEFAULT_LIMITS
    effective_launch_limit = launch_limit if launch_limit is not None else DEFAULT_P2_LAUNCH_LIMIT
    api_key = os.environ.get("DEEPSEEK_API_KEY")

    lock_context = task_lock(root_path, ticket_id) if hold_lock else nullcontext()
    with lock_context:
        directory = ensure_real_dir(directory)
        state_file = directory / "workflow.json"
        state = _read_json(state_file, None)
        if state is not None and state.get("version") != 2:
            raise ValueError("ticket was initialized with the P1 workflow")
        if state is not None:
            if state.get("manifest_digest") != m_digest:
                return _blocked_result(
                    state, "source_changed",
                    "ticket is bound to a different source manifest digest",
                )
            if state.get("knowledge_revision") != knowledge_revision:
                return _blocked_result(
                    state, "knowledge_changed",
                    "ticket is bound to a different knowledge revision",
                )
            if state.get("template_digests") != template_digests:
                return _blocked_result(
                    state, "template_changed",
                    "templates differ from the ticket's bound digests",
                )
            # Same-evidence restart: reuse confirmations already persisted on
            # the ticket and merge any newly supplied ones for this digest.
            confs = _merge_confirmations(state.get("confirmations"), confs, manifest_digest=m_digest)
        else:
            state = _initial_p2_state(
                ticket_id, business_type, manifest_entries, m_digest, refs, confs,
                rules, signals, knowledge_revision, template_digests, policy,
                effective_limits, effective_launch_limit,
            )
            _write_json(state_file, state)
        if confs != state.get("confirmations"):
            state["confirmations"] = confs
            _write_json(state_file, state)

        if state["stage"] == "complete":
            return _verify_p2_complete(state_file, state, m_digest, template_digests)
        if state["stage"] == "waiting_business" and resume_answer is not None:
            state = _apply_business_resume(
                state,
                answer_payload=resume_answer,
                confirmations=resume_confirmations,
                changes_facts=changes_facts,
            )
            _write_json(state_file, state)
            # Refresh local confirmations so validator and prompt context see
            # answers supplied for the first time on this resume.
            confs = _merge_confirmations(state.get("confirmations"), confs, manifest_digest=m_digest)
        elif state["stage"] in ("blocked", "waiting_business"):
            return _status(state)
        if state["pending"] is not None:
            pending = state["pending"]
            reason = pending.get("stop_reason") or "unreconciled_run"
            detail = pending.get("error") or "previous SDK run did not settle"
            return _block(state_file, state, reason, detail)
        for key in ("submission", "blind"):
            if state[key] is not None and _canonical_digest(state[key]) != state["digests"].get(f"{key}_sha256"):
                return _block(
                    state_file, state, "checkpoint_mismatch",
                    f"frozen {key} no longer matches its recorded digest",
                )

        generator_skills, knowledge_revision = _search_knowledge(
            knowledge_repo, knowledge_revision, "generator",
            f"{business_type} declaration workbook evidence",
        )
        reviewer_skills, knowledge_revision = _search_knowledge(
            knowledge_repo, knowledge_revision, "reviewer",
            f"{business_type} independent blind review comparison",
        )
        state["knowledge_revision"] = knowledge_revision
        state["skills"] = {
            "generator": [{"name": s["name"], "revision": s["revision"]} for s in generator_skills],
            "reviewer": [{"name": s["name"], "revision": s["revision"]} for s in reviewer_skills],
        }
        _write_json(state_file, state)

        mount_listing = _format_mount_listing(manifest_entries, mount_map)
        ticket_context = _format_p2_ticket_context(
            ticket_id, manifest_entries, refs, confs, rules
        )
        while True:
            round_no = state["repair_count"]
            if state["submission"] is None:
                policy = compute_review_policy(business_type, signals, repair_round=round_no)
                state["policy"] = policy
                _write_json(state_file, state)
                is_prescan = (
                    stop_after_prescan
                    and state["stage"] == "received"
                    and not state.get("prescanned", False)
                )
                step_name = "prescan" if is_prescan else "generate"
                prompt = _P2_GENERATOR_TEMPLATE.format(
                    ticket_id=ticket_id,
                    business_type=business_type,
                    mount_listing=mount_listing,
                    ticket_context=ticket_context,
                    min_review_level=policy["min_level"],
                    required_checks=", ".join(policy["required_checks"]),
                    repair_feedback=_format_repair_feedback(state.get("repair_feedback")),
                    knowledge=_format_knowledge(generator_skills),
                    contract=(_P2_CONTRACT_PARTS if business_type == "parts" else _P2_CONTRACT_MACHINE).format(
                        ticket_id=ticket_id, business_type=business_type
                    ),
                )
                if is_prescan:
                    prompt += _P3_PRESCAN_NOTE
                else:
                    prompt += (
                        '\nGenerate the declaration JSON now. If a business fact is missing or '
                        'ambiguous, return {"action":"ask_business","question":"...","fields":["..."],'
                        '"reason":"..."} (the "question" text MUST be in Simplified Chinese). '
                        'Use any verified business replies below.'
                    )
                prompt = _append_business_reply(prompt, state)
                result, stopped = _run_sdk_step(
                    directory=directory, state_file=state_file, state=state,
                    runner=runner, api_key=api_key, timeout_seconds=timeout_seconds,
                    step=step_name, role="generator", prompt=prompt,
                    resume=state["sessions"].get("generator"),
                    source=None, candidate=None,
                    workspace_name="generator", mount_map=mount_map,
                )
                if stopped is not None:
                    return stopped
                submission: dict[str, Any] | None = None
                try:
                    parsed = _extract_json(result["text"])
                    action = str(parsed.get("action") or "").strip().lower()
                    if action == "ask_business":
                        try:
                            waiting = _generator_wait_payload(parsed, step=step_name, state=state)
                        except ValueError as exc:
                            return _block(state_file, state, "invalid_result", str(exc))
                        state["waiting"] = waiting
                        state["step"] = step_name
                        return _waiting_business(state_file, state, waiting["question"])
                    if action == "ready_to_generate" and is_prescan:
                        state["prescanned"] = True
                        state["pending_answer"] = None
                        state["stage"] = "prescanned"
                        state["step"] = "generate"
                        state["blocked"] = None
                        _write_json(state_file, state)
                        return _status(state)
                    if action in ("ask_business", "ready_to_generate"):
                        return _block(
                            state_file, state, "invalid_result",
                            f"unexpected generator action {action!r} at step {step_name}",
                        )
                    submission = parsed
                    verified = validator.validate_declaration_package(
                        submission, manifest_entries, references=refs,
                        confirmations=confs, approved_rules=rules,
                    )
                    if verified.manifest_digest != m_digest:
                        return _block(
                            state_file, state, "source_changed",
                            "source manifest changed during generation",
                        )
                except validator.DeclarationValidationError as exc:
                    issues = [issue.to_dict() for issue in exc.report.blocking_issues]
                    decision = _validation_repair_decision(state, issues, submission, round_no)
                    if decision == "repair":
                        _record_validation_repair(
                            state, issues, submission, origin="the validator's"
                        )
                        state["digests"].pop("declaration_digest", None)
                        if is_prescan:
                            # Yield the slot after a flawed full-declaration shortcut;
                            # the next tick runs full generation with validator feedback.
                            state["prescanned"] = True
                            state["stage"] = "prescanned"
                            state["step"] = "generate"
                            _write_json(state_file, state)
                            return _status(state)
                        _write_json(state_file, state)
                        continue
                    state["validation_issues"] = issues
                    if decision == "repeated_failure":
                        return _block(
                            state_file, state, "repeated_failure",
                            "identical generation validation failure repeated: " + str(exc),
                        )
                    return _block(state_file, state, "validation_failed", str(exc))
                except ValueError as exc:
                    if submission is not None:
                        return _block(state_file, state, "validation_failed", str(exc))
                    issues = [{
                        "code": "GENERATION_JSON_INVALID", "severity": "blocking",
                        "field_path": "declaration", "message": str(exc),
                        "expected": None, "actual": None, "correctable": True,
                    }]
                    decision = _validation_repair_decision(state, issues, None, round_no)
                    if decision == "repair":
                        _record_validation_repair(
                            state, issues, None, origin="the validator's"
                        )
                        if is_prescan:
                            state["prescanned"] = True
                            state["stage"] = "prescanned"
                            state["step"] = "generate"
                            _write_json(state_file, state)
                            return _status(state)
                        _write_json(state_file, state)
                        continue
                    if decision == "repeated_failure":
                        return _block(state_file, state, "repeated_failure", str(exc))
                    return _block(state_file, state, "validation_failed", str(exc))
                state["prescanned"] = True
                state["pending_answer"] = None
                state["validation_issues"] = []
                state["repair_feedback"] = None
                state["submission"] = json.loads(_canonical_bytes(submission))
                state["digests"]["submission_sha256"] = _canonical_digest(submission)
                state["digests"]["declaration_digest"] = verified.declaration_digest
                state["stage"] = "generated"
                state["step"] = "blind"
                _write_json(state_file, state)
                if is_prescan:
                    return _status(state)

            try:
                verified = validator.validate_declaration_package(
                    state["submission"], manifest_entries, references=refs,
                    confirmations=confs, approved_rules=rules,
                )
            except ValueError as exc:
                return _block(state_file, state, "source_changed", str(exc))
            policy = compute_review_policy(
                business_type, signals, declaration=verified.declaration, repair_round=round_no
            )
            state["policy"] = policy
            if adapter.template_digests(business_type) != template_digests:
                return _block(state_file, state, "template_changed", "templates changed during ticket")

            # Blind phase: fresh blank reviewer session in a round-isolated directory.
            reviewer_role = f"reviewer_r{round_no}"
            if state["blind"] is None:
                prompt = _P2_BLIND_TEMPLATE.format(
                    ticket_id=ticket_id,
                    business_type=business_type,
                    mount_listing=mount_listing,
                    ticket_context=ticket_context,
                    min_review_level=policy["min_level"],
                    required_checks=", ".join(policy["required_checks"]),
                    knowledge=_format_knowledge(reviewer_skills),
                    contract=(_P2_CONTRACT_PARTS if business_type == "parts" else _P2_CONTRACT_MACHINE).format(
                        ticket_id=ticket_id, business_type=business_type
                    ),
                )
                feedback = state.get("repair_feedback") or {}
                if feedback.get("origin") == "the blind reviewer's validator":
                    fields = ", ".join(
                        f"{issue['code']} at {issue['field_path']}"
                        for issue in feedback["validation_issues"]
                    )
                    prompt += (
                        "\nOn this independent attempt, check the JSON contract and "
                        f"replay evidence for these fields before responding: {fields}."
                    )
                result, stopped = _run_sdk_step(
                    directory=directory, state_file=state_file, state=state,
                    runner=runner, api_key=api_key, timeout_seconds=timeout_seconds,
                    step="blind", role="reviewer", workspace_name=reviewer_role,
                    prompt=prompt, resume=None, source=None, candidate=None,
                    mount_map=mount_map,
                )
                if stopped is not None:
                    return stopped
                session_id = result["session_id"]
                forbidden = set(state["used_reviewer_sessions"])
                if state["sessions"].get("generator"):
                    forbidden.add(state["sessions"]["generator"])
                if session_id in forbidden:
                    return _block(
                        state_file, state, "session_collision",
                        "reviewer must start a fresh blank session distinct from the "
                        "generator and all prior review rounds",
                    )
                state["used_reviewer_sessions"].append(session_id)
                state["sessions"][reviewer_role] = session_id
                blind: dict[str, Any] | None = None
                try:
                    blind = _extract_json(result["text"])
                    validator.validate_declaration_package(
                        blind, manifest_entries, references=refs,
                        confirmations=confs, approved_rules=rules,
                    )
                except validator.DeclarationValidationError as exc:
                    issues = [issue.to_dict() for issue in exc.report.blocking_issues]
                    decision = _validation_repair_decision(state, issues, blind, round_no)
                    if decision == "repair":
                        _record_validation_repair(
                            state, issues, blind, origin="the blind reviewer's validator"
                        )
                        # The generated package passed validation. Retry only the
                        # independent blind step in a fresh reviewer session.
                        _write_json(state_file, state)
                        continue
                    state["validation_issues"] = issues
                    if decision == "repeated_failure":
                        return _block(
                            state_file, state, "repeated_failure",
                            "identical blind validation failure repeated: " + str(exc),
                        )
                    return _block(state_file, state, "validation_failed", str(exc))
                except ValueError as exc:
                    if blind is not None:
                        return _block(state_file, state, "validation_failed", str(exc))
                    issues = [{
                        "code": "GENERATION_JSON_INVALID", "severity": "blocking",
                        "field_path": "declaration", "message": str(exc),
                        "expected": None, "actual": None, "correctable": True,
                    }]
                    decision = _validation_repair_decision(state, issues, None, round_no)
                    if decision == "repair":
                        _record_validation_repair(
                            state, issues, None, origin="the blind reviewer's validator"
                        )
                        # The generated package passed validation. Retry only the
                        # independent blind step in a fresh reviewer session.
                        _write_json(state_file, state)
                        continue
                    if decision == "repeated_failure":
                        return _block(state_file, state, "repeated_failure", str(exc))
                    return _block(state_file, state, "validation_failed", str(exc))
                state["blind"] = json.loads(_canonical_bytes(blind))
                state["digests"]["blind_sha256"] = _canonical_digest(blind)
                state["stage"] = "blind_frozen"
                state["step"] = "compare"
                _write_json(state_file, state)

            # Compare phase: resume ONLY this round's reviewer session.
            if state["review"] is None:
                candidate = directory / "candidates" / f"submission_r{round_no}.json"
                ensure_real_dir(candidate.parent)
                temporary = candidate.with_suffix(".json.tmp")
                temporary.write_bytes(_canonical_bytes(state["submission"]))
                temporary.replace(candidate)
                prompt = _P2_COMPARE_TEMPLATE.format(
                    ticket_id=ticket_id,
                    business_type=business_type,
                    blind_sha256=state["digests"]["blind_sha256"],
                    submission_sha256=state["digests"]["submission_sha256"],
                    min_review_level=policy["min_level"],
                    required_checks=", ".join(policy["required_checks"]),
                )
                prompt = _append_business_reply(prompt, state)
                result, stopped = _run_sdk_step(
                    directory=directory, state_file=state_file, state=state,
                    runner=runner, api_key=api_key, timeout_seconds=timeout_seconds,
                    step="compare", role="reviewer", workspace_name=reviewer_role,
                    prompt=prompt, resume=state["sessions"][reviewer_role],
                    source=None, candidate=candidate, mount_map=mount_map,
                )
                if stopped is not None:
                    return stopped
                try:
                    verdict = _extract_json(result["text"])
                except ValueError as exc:
                    return _block(state_file, state, "invalid_result", str(exc))
                state["pending_answer"] = None
                action, stopped = _handle_p2_verdict(
                    state_file=state_file, state=state, verified=verified,
                    verdict=verdict, policy=policy,
                )
                if stopped is not None:
                    return stopped
                if action == "repair":
                    continue
                if action == "publish":
                    return _publish_p2_outputs(state_file, state, verified, directory, template_digests)
                return _status(state)

        # Unreachable: the loop exits via a terminal status or publication.


def _handle_p2_verdict(
    *,
    state_file: Path,
    state: dict[str, Any],
    verified: validator.VerifiedDeclaration,
    verdict: dict[str, Any],
    policy: dict[str, Any],
) -> tuple[str, dict[str, Any] | None]:
    decision = str(verdict.get("verdict") or "").strip().lower()
    if decision == "ask_business":
        decision = "waiting_business"
    if decision not in ("pass", "repair", "waiting_business", "tech_blocked", "reject"):
        return "stop", _block(state_file, state, "invalid_review", f"unsupported verdict {decision!r}")

    level = verdict.get("level")
    reason = verdict.get("reason")
    if level not in REVIEW_LEVEL_ORDER or not isinstance(reason, str) or not reason.strip():
        return "stop", _block(
            state_file, state, "invalid_review",
            "verdict requires level L1/L2/L3 and a non-empty reason",
        )
    min_level = policy["min_level"]
    if REVIEW_LEVEL_ORDER[level] < REVIEW_LEVEL_ORDER[min_level]:
        return "stop", _block(
            state_file, state, "review_level_too_low",
            f"reviewer returned {level}, below mandatory minimum {min_level}",
        )

    effective_checks = required_checks_for_level(verified.business_type, level)
    completed = verdict.get("checks_completed")
    missing = [
        check for check in effective_checks
        if not isinstance(completed, list) or check not in completed
    ]
    differences = verdict.get("differences")
    if differences is None:
        differences = []
    if not isinstance(differences, list):
        return "stop", _block(state_file, state, "invalid_review", "differences must be a list")

    upgraded = REVIEW_LEVEL_ORDER[level] > REVIEW_LEVEL_ORDER[min_level]
    upgrade_reason = verdict.get("upgrade_reason")
    if upgraded and (not isinstance(upgrade_reason, str) or not upgrade_reason.strip()):
        upgrade_reason = reason.strip()
    review_record: dict[str, Any] = {
        "round": state["repair_count"],
        "verdict": decision,
        "level": level,
        "min_level": min_level,
        "required_checks": effective_checks,
        "checks_completed": list(completed) if isinstance(completed, list) else [],
        "reason": reason.strip(),
        "differences": differences,
        "upgraded": upgraded,
        "upgraded_from": min_level if upgraded else None,
        "upgrade_reason": upgrade_reason.strip() if upgraded else None,
        "response_sha256": _canonical_digest(verdict),
    }

    if decision == "pass":
        if missing:
            return "stop", _block(
                state_file, state, "incomplete_review_checks",
                f"pass is missing required checks for {level}: {', '.join(missing)}",
            )
        if differences:
            return "stop", _block(
                state_file, state, "invalid_review", "pass requires empty differences"
            )
        evidence_summary = verdict.get("independent_evidence_summary")
        coverage_scope = verdict.get("coverage_scope")
        if not isinstance(evidence_summary, dict) or not evidence_summary:
            return "stop", _block(
                state_file, state, "invalid_review",
                "pass requires a non-empty independent_evidence_summary object",
            )
        if not isinstance(coverage_scope, str) or not coverage_scope.strip():
            return "stop", _block(
                state_file, state, "invalid_review",
                "pass requires a non-empty coverage_scope string",
            )
        try:
            comparison = validator.compare_declaration_blind_review(verified, state["blind"])
        except ValueError as exc:
            return "stop", _block(state_file, state, "comparison_mismatch", str(exc))
        review_record.update(
            verdict="pass",
            independent_evidence_summary=_jsonable(evidence_summary),
            coverage_scope=coverage_scope.strip(),
            blind_comparison=comparison,
        )
        state["review"] = review_record
        state["review_history"].append(review_record)
        state["stage"] = "approved"
        state["step"] = "write"
        _write_json(state_file, state)
        return "publish", None

    if decision == "waiting_business":
        state["review"] = review_record
        state["review_history"].append(review_record)
        question = str(verdict.get("question") or reason.strip()).strip()
        fields = verdict.get("fields")
        if fields is None:
            joined = f"{question} {' '.join(str(d) for d in differences)}".casefold()
            fields = [name for name in ("destination", "invoice_no", "invoice_total",
                                        "gross_weight", "packages")
                      if name in joined or (name == "destination" and "目的国" in joined)]
        state["waiting"] = {
            "role": f"reviewer_r{state['repair_count']}",
            "step": "compare",
            "question": question,
            "fields": list(fields) if isinstance(fields, list) else [],
            "reason": reason.strip(),
            "input_revision": verified.input_revision,
            "manifest_digest": state["manifest_digest"],
        }
        state["step"] = "compare"
        return "stop", _waiting_business(state_file, state, reason.strip())

    if decision in ("tech_blocked", "reject"):
        state["review"] = review_record
        state["review_history"].append(review_record)
        code = "tech_blocked" if decision == "tech_blocked" else "review_rejected"
        return "stop", _block(state_file, state, code, reason.strip())

    # decision == "repair"
    instructions = verdict.get("repair_instructions")
    if instructions is not None and not isinstance(instructions, (str, list, dict)):
        return "stop", _block(
            state_file, state, "invalid_review",
            "repair_instructions must be text or structured JSON",
        )
    review_record["repair_instructions"] = instructions
    signature = _failure_signature(differences, verified.declaration_digest)
    if signature in state["failure_signatures"]:
        state["review"] = review_record
        state["review_history"].append(review_record)
        return "stop", _block(
            state_file, state, "repeated_failure",
            "identical review failure repeated with no new evidence",
        )
    if state["repair_count"] >= MAX_REVIEW_REPAIRS:
        state["review"] = review_record
        state["review_history"].append(review_record)
        return "stop", _block(
            state_file, state, "max_repairs_exceeded",
            f"review repair limit of {MAX_REVIEW_REPAIRS} reached; never starting a third repair",
        )

    state["failure_signatures"].append(signature)
    state["review_history"].append(review_record)
    state["repair_count"] += 1
    state["repair_feedback"] = {
        "round": state["repair_count"],
        "differences": differences,
        "repair_instructions": instructions,
        "reason": reason.strip(),
    }
    state["submission"] = None
    state["blind"] = None
    state["review"] = None
    state["digests"].pop("submission_sha256", None)
    state["digests"].pop("blind_sha256", None)
    state["digests"].pop("declaration_digest", None)
    state["stage"] = "received"
    state["step"] = "generate"
    _write_json(state_file, state)
    return "repair", None


def _apply_business_resume(
    state: dict[str, Any],
    *,
    answer_payload: Mapping[str, Any],
    confirmations: Mapping[str, dict] | None,
    changes_facts: bool,
) -> dict[str, Any]:
    """Transition a ``waiting_business`` ticket back to its resumable stage."""
    if state.get("stage") != "waiting_business":
        raise ValueError("ticket is not in waiting_business")
    if not isinstance(answer_payload, Mapping) or not answer_payload:
        raise ValueError("answer_payload must be a non-empty mapping")
    waiting = dict(state.get("waiting") or {})
    role = str(waiting.get("role") or "generator")
    m_digest = str(state.get("manifest_digest") or "")
    if confirmations:
        state["confirmations"] = _merge_confirmations(
            state.get("confirmations"), confirmations, manifest_digest=m_digest,
        )
    state["pending_answer"] = json.loads(_canonical_bytes(dict(answer_payload)))
    state["waiting"] = None
    state["blocked"] = None

    if role == "generator" or state.get("blind") is None:
        step = str(waiting.get("step") or state.get("step") or "generate")
        state["submission"] = None
        if step == "prescan" and not state.get("prescanned"):
            state["stage"] = "received"
            state["step"] = "prescan"
        else:
            state["stage"] = "prescanned"
            state["step"] = "generate"
        return state

    # Reviewer wait: optionally regenerate facts, otherwise resume compare.
    if changes_facts:
        state["business_regeneration_count"] = int(state.get("business_regeneration_count", 0)) + 1
        state["submission"] = None
        state["blind"] = None
        state["review"] = None
        state["repair_count"] = 0
        state["repair_feedback"] = None
        state["failure_signatures"] = []
        state["output"] = None
        state["outputs"] = {}
        state["delivery_manifest"] = None
        state["readback_reports"] = None
        state["prescanned"] = True
        for key in ("submission_sha256", "blind_sha256", "declaration_digest", "review_digest"):
            state["digests"].pop(key, None)
        state["stage"] = "prescanned"
        state["step"] = "generate"
    else:
        state["review"] = None
        state["stage"] = "blind_frozen"
        state["step"] = "compare"
    return state


def resume_business_wait(
    root: str | Path,
    ticket_id: str,
    *,
    answer_payload: Mapping[str, Any],
    confirmations: Mapping[str, dict] | None = None,
    changes_facts: bool = False,
    ticket_dir: Path | None = None,
    hold_lock: bool = True,
) -> dict[str, Any]:
    """Apply a landed business reply to a ``waiting_business`` ticket (zero SDK).

    Keeps ``sessions["generator"]`` for targeted resume and never resets the
    cumulative SDK launch/response/cost budget.
    """
    root_path = Path(root).absolute()
    directory = Path(ticket_dir) if ticket_dir is not None else root_path / ticket_id
    state_file = directory / "workflow.json"
    lock_context = task_lock(root_path, ticket_id) if hold_lock else nullcontext()
    with lock_context:
        state = _read_json(state_file, None)
        if not isinstance(state, dict):
            raise ValueError(f"ticket {ticket_id!r} has no workflow.json")
        state = _apply_business_resume(
            state, answer_payload=answer_payload,
            confirmations=confirmations, changes_facts=changes_facts,
        )
        _write_json(state_file, state)
        (directory / "blocked.json").unlink(missing_ok=True)
        payload = _status(state)
        if state["stage"] == "received":
            payload["status"] = "resumed"
        return payload


def invalidate_ticket_revision(
    root: str | Path,
    ticket_id: str,
    new_manifest: Sequence[Mapping[str, Any]],
    *,
    reason: str,
    new_confirmations: Mapping[str, dict] | None = None,
    preserve_questions: bool = False,
    limits: tuple[int, int] | None = None,
    ticket_dir: Path | None = None,
    hold_lock: bool = True,
) -> dict[str, Any]:
    """Invalidate stale outputs/review after a supplement or correction (A6).

    Already-delivered tickets are refused (``ValueError``) and must be handled
    manually. Cumulative SDK usage is never reset.
    """
    from . import qa

    root_path = Path(root).absolute()
    directory = Path(ticket_dir) if ticket_dir is not None else root_path / ticket_id
    entries = tuple(dict(entry) for entry in new_manifest)
    if not entries:
        raise ValueError("new_manifest must contain at least one source file")
    for entry in entries:
        if str(entry.get("ticket_id") or "") != ticket_id:
            raise ValueError(f"manifest file {entry.get('file_id')!r} belongs to a different ticket")
    new_digest = validator.manifest_digest(entries)
    new_revision = _manifest_input_revision(entries)

    lock_context = task_lock(root_path, ticket_id) if hold_lock else nullcontext()
    with lock_context:
        state_file = directory / "workflow.json"
        state = _read_json(state_file, None)
        if not isinstance(state, dict):
            raise ValueError(f"ticket {ticket_id!r} has no workflow.json")
        receipt_files = [directory / "delivery.json", directory / "output" / "delivery.json"]
        if directory.parent.name == "subtasks":
            receipt_files.append(directory.parent.parent / "delivery.json")
        for receipt_file in receipt_files:
            receipt = _read_json(receipt_file, None)
            if isinstance(receipt, Mapping) and (receipt.get("mail") or receipt.get("feishu")):
                raise ValueError(f"ticket {ticket_id!r} is already delivered and cannot be reopened")
        if state.get("delivered") is True:
            raise ValueError(f"ticket {ticket_id!r} is already delivered and cannot be reopened")

        old_outputs = dict(state.get("outputs") or {})
        if state.get("output") and state["output"] not in old_outputs.values():
            old_outputs["primary"] = state["output"]
        history = list(state.get("revision_history") or [])
        history.append({
            "old_manifest_digest": state.get("manifest_digest"),
            "old_declaration_digest": state["digests"].get("declaration_digest"),
            "old_review_digest": state["digests"].get("review_digest"),
            "old_outputs": old_outputs,
            "reason": str(reason),
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
        state["revision_history"] = history

        # Move stale published workbooks aside out of output/ so they can never
        # be picked up for delivery while remaining auditable.
        output_dir = directory / "output"
        if output_dir.is_dir() and old_outputs:
            aside = output_dir / "superseded" / f"rev-{len(history)}"
            for raw_path in dict.fromkeys(old_outputs.values()):
                candidate = Path(raw_path)
                if candidate.is_symlink():
                    continue
                try:
                    resolved = candidate.resolve()
                    if (resolved.is_file()
                            and resolved.is_relative_to(output_dir.resolve())):
                        ensure_real_dir(aside)
                        shutil.move(str(resolved), str(aside / resolved.name))
                except OSError:
                    continue

        state["submission"] = None
        state["blind"] = None
        state["review"] = None
        state["output"] = None
        state["outputs"] = {}
        state["delivery_manifest"] = None
        state["readback_reports"] = None
        state["repair_count"] = 0
        state["repair_feedback"] = None
        state["failure_signatures"] = []
        state["waiting"] = None
        state["blocked"] = None
        state["pending"] = None
        state["pending_answer"] = None
        state["prescanned"] = False
        state["sessions"] = {}
        for key in ("submission_sha256", "blind_sha256", "declaration_digest",
                    "review_digest", "artifact_digests", "artifact_sha256"):
            state["digests"].pop(key, None)
        state["manifest"] = [dict(entry) for entry in entries]
        state["manifest_digest"] = new_digest
        state["digests"]["manifest_digest"] = new_digest
        state["confirmations"] = _merge_confirmations(
            state.get("confirmations"), new_confirmations, manifest_digest=new_digest,
        )
        state["stage"] = "received"
        state["step"] = "generate"
        if limits is not None:
            if (len(limits) != 2 or any(type(v) is not int or v < 0 for v in limits)):
                raise ValueError("limits must be a pair of non-negative integers")
            state["limits"] = [limits[0], limits[1]]

        if not preserve_questions:
            qa.invalidate_open_questions(directory, reason=str(reason), new_input_revision=new_revision)
        for marker in ("done.json", "blocked.json", "processing.json"):
            (directory / marker).unlink(missing_ok=True)
        _write_json(state_file, state)
        return _status(state)


def _publish_p2_outputs(
    state_file: Path,
    state: dict[str, Any],
    verified: validator.VerifiedDeclaration,
    directory: Path,
    template_digests: dict,
) -> dict[str, Any]:
    from . import adapter

    if adapter.template_digests(verified.business_type) != template_digests:
        return _block(
            state_file, state, "template_changed",
            "templates changed before workbook publication",
        )
    review_digest = _canonical_digest(state["review"])
    try:
        written = adapter.write_and_verify(
            verified, directory / "output", review_digest=review_digest
        )
    except (ValueError, OSError) as exc:
        return _block(state_file, state, "write_failed", str(exc))

    outputs = {str(key): str(path) for key, path in dict(written["outputs"]).items()}
    primary = Path(str(written["primary_output"]))
    written_templates = dict(written["template_digests"])
    if written_templates != template_digests:
        return _block(
            state_file, state, "template_changed",
            "published template digests differ from the ticket's bound digests",
        )
    for path in (*outputs.values(), str(primary)):
        candidate = Path(path)
        if not candidate.is_file() or candidate.is_symlink():
            return _block(
                state_file, state, "write_failed",
                f"writer returned an invalid artifact: {candidate}",
            )

    state["outputs"] = outputs
    state["output"] = str(primary)
    state["delivery_manifest"] = _jsonable(written["delivery_manifest"])
    state["readback_reports"] = _jsonable(written["readback_reports"])
    state["template_digests"] = written_templates
    state["digests"]["declaration_digest"] = verified.declaration_digest
    state["digests"]["review_digest"] = review_digest
    state["digests"]["template_digests"] = written_templates
    state["digests"]["artifact_digests"] = {
        spec_key: _sha256(Path(path)) for spec_key, path in outputs.items()
    }
    state["stage"] = "complete"
    state["step"] = "done"
    state["blocked"] = None
    _write_json(state_file, state)
    return _status(state)


def _verify_p2_complete(
    state_file: Path,
    state: dict[str, Any],
    m_digest: str,
    template_digests: dict,
) -> dict[str, Any]:
    from . import adapter, template_readback

    if m_digest != state["digests"].get("manifest_digest"):
        return _block(state_file, state, "source_changed", "manifest digest changed")
    if adapter.template_digests(state["business_type"]) != template_digests:
        return _block(
            state_file, state, "template_changed",
            "templates differ from the ticket's bound digests",
        )
    if state["digests"].get("template_digests") != template_digests:
        return _block(
            state_file, state, "template_changed",
            "recorded template digests differ from the ticket's bound digests",
        )
    issues = template_readback.verify_delivery_manifest(
        state["delivery_manifest"],
        expected_declaration_digest=state["digests"]["declaration_digest"],
        expected_review_digest=state["digests"]["review_digest"],
    )
    if issues:
        detail = "; ".join(f"{issue.code}: {issue.message}" for issue in issues)
        return _block(state_file, state, "artifact_changed", detail)
    return _status(state)


def create_synthetic_parts_workbook(path: Path) -> Path:
    """Write a synthetic P1 parts workbook with a hidden stale sheet (CLI init)."""
    from openpyxl import Workbook

    from .sandbox import ensure_real_dir

    path = Path(path)
    ensure_real_dir(path.parent)
    workbook = Workbook()
    current = workbook.active
    current.title = "Current"
    archived = workbook.create_sheet("Prior copy")
    archived.sheet_state = "hidden"
    summary = {
        "invoice_no": ("B1", "SYN-P1-001"),
        "destination": ("B2", "Canada"),
        "packages": ("B3", 2),
        "gross_weight": ("B4", 8),
        "quantity_total": ("B5", 5),
        "net_total": ("B6", 6.25),
        "amount_total": ("B7", 34.25),
    }
    columns = ("part_code", "qty", "unit_price", "net_weight", "coo",
               "hs_code", "product_name", "spec")
    rows = (
        ("000123", 2, 13, 4, "CN", "0012345678", "合成配件甲", "1|钢"),
        ("000456", 3, 2.75, 2.25, "US", "0087654321", "合成配件乙", "1|铜"),
    )
    for sheet, amount in ((current, 34.25), (archived, 99.99)):
        for index, (field, (address, value)) in enumerate(summary.items(), 1):
            sheet[f"A{index}"] = field
            sheet[address] = amount if field == "amount_total" and sheet is archived else value
        for column, header in zip("ABCDEFGH", columns):
            sheet[f"{column}8"] = header
        for row_index, row in enumerate(rows, 9):
            for column, value in zip("ABCDEFGH", row):
                sheet[f"{column}{row_index}"] = value
    try:
        with path.open("xb") as target:
            workbook.save(target)
    finally:
        workbook.close()
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Local synthetic run root")
    parser.add_argument("ticket_id", help="Ticket directory name under root")
    parser.add_argument("source", type=Path, nargs="?", help="Local .xlsx source workbook")
    parser.add_argument("--knowledge-repo", type=Path)
    parser.add_argument("--knowledge-revision")
    parser.add_argument(
        "--init-synthetic", action="store_true",
        help="Create a synthetic parts workbook at SOURCE (or ROOT/TICKET/source/shipment.xlsx) before running",
    )
    args = parser.parse_args()
    if (args.ticket_id in ("", ".", "..") or "/" in args.ticket_id or "\\" in args.ticket_id
            or Path(args.ticket_id).name != args.ticket_id):
        parser.error("ticket_id must be a single directory name")
    if args.init_synthetic:
        target = args.source or args.root / args.ticket_id / "source" / "shipment.xlsx"
        args.source = create_synthetic_parts_workbook(target)
    if args.source is None:
        parser.error("source is required unless --init-synthetic is given")
    if (args.knowledge_repo is None) != (args.knowledge_revision is None):
        parser.error("--knowledge-repo and --knowledge-revision must be supplied together")
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    if not api_key or not api_key.strip():
        parser.error("DEEPSEEK_API_KEY is required")
    result = run_ticket(
        args.root, args.ticket_id, args.source,
        knowledge_repo=args.knowledge_repo,
        knowledge_revision=args.knowledge_revision,
    )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
