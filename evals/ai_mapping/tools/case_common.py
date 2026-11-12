"""Shared builders for the independent synthetic evaluation cases.

Everything here is synthetic.  Hashes are SHA-256 of an explicit synthetic
basis string (not hashes of commercial files) and the loader verifies that
relationship, so a case cannot accidentally claim a real document hash.
"""
from __future__ import annotations

import hashlib
import re
from decimal import Decimal
from typing import Any, Iterable, Optional

CASE_DATE = "2026-11-12"
AUTHOR = "DeepSeek Harness (independent evaluator)"
XLSX = ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
HTML = "text/html"


def sha(basis: str) -> str:
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def source(
    case_id: str,
    source_id: str,
    filename: str,
    role: str,
    *,
    regions: Optional[Iterable[dict]] = None,
    media_type: str = XLSX,
    previous: bool = False,
    notes: str = "",
) -> dict:
    basis = f"SYNTHETIC|{case_id}|{source_id}|{role}|v1|{notes}"
    payload = {
        "source_id": source_id,
        "filename": filename,
        "media_type": media_type,
        "role": role,
        "sha256_basis": basis,
        "sha256": sha(basis),
        "regions": list(regions or []),
    }
    if previous:
        old_basis = f"SYNTHETIC|{case_id}|{source_id}|{role}|v0|stale"
        payload["previous_sha256"] = sha(old_basis)
    return payload


def region(sheet: str, cell_range: str, role: str) -> dict:
    return {"sheet": sheet, "range": cell_range, "role": role}


def source_ref(src: dict, regions: Optional[Iterable[dict]] = None,
               assigned: Optional[bool] = None) -> dict:
    payload = {
        "sha256": src["sha256"],
        "filenames": [src["filename"]],
        "regions": list(regions or src.get("regions") or []),
    }
    if assigned is not None:
        payload["assigned"] = assigned
    return payload


def row(number: int, cells: dict) -> dict:
    return {"row": number, "cells": cells}


def formula(expr: str, cached: Any) -> dict:
    return {
        "kind": "formula",
        "formula": expr,
        "cached_value": cached,
        "cache_present": cached is not None,
    }


def formula_missing(expr: str) -> dict:
    return {
        "kind": "formula",
        "formula": expr,
        "cached_value": None,
        "cache_present": False,
    }


def sheet(
    source_id: str,
    name: str,
    header_row: int,
    columns: dict,
    *,
    subheader_row: Optional[int] = None,
    supplementary: Optional[dict] = None,
    rows: Optional[list] = None,
    total_row: Optional[dict] = None,
    invoice_no: Optional[dict] = None,
    notes: str = "",
) -> dict:
    payload = {
        "source_id": source_id,
        "sheet": name,
        "header_row": header_row,
        "columns": columns,
        "rows": list(rows or []),
    }
    if subheader_row is not None:
        payload["subheader_row"] = subheader_row
    if supplementary is not None:
        payload["supplementary"] = supplementary
    if total_row is not None:
        payload["total_row"] = total_row
    if invoice_no is not None:
        payload["invoice_no"] = invoice_no
    if notes:
        payload["notes"] = notes
    return payload


def candidate(
    case_id: str,
    kind: str,
    refs: list,
    *,
    identity: Optional[dict] = None,
    mail_rows: Optional[list] = None,
    issues: Optional[list] = None,
    needs_confirmation: bool = False,
    facts: Optional[dict] = None,
) -> dict:
    payload = {
        "candidate_id": f"cand-syn-{case_id.lower()}",
        "kind": kind,
        "source_refs": refs,
        "mail_row_refs": list(mail_rows or []),
        "issues": list(issues or []),
        "needs_confirmation": needs_confirmation,
    }
    if identity is not None:
        payload["identity"] = identity
    if facts is not None:
        payload["facts"] = facts
    return payload


def model(mode: str, outcome: str, *, proposal: Optional[dict] = None,
          proposals: Optional[list] = None, provider: str = "fake-synthetic",
          notes: str = "") -> dict:
    payload = {"mode": mode, "outcome": outcome, "provider": provider}
    if proposal is not None:
        payload["proposal"] = proposal
    if proposals is not None:
        payload["proposals"] = proposals
    if notes:
        payload["notes"] = notes
    return payload


def proposal(case_id: str, *, mappings: list, evidence: list,
             candidate_hashes: list, confidence: float = 0.5,
             profile_refs: Optional[list] = None,
             unresolved: Optional[list] = None) -> dict:
    return {
        "schema_version": "mapping-proposal-eval-v1",
        "proposal_id": f"prop-syn-{case_id.lower()}",
        "bundle_id": f"bundle-syn-{case_id.lower()}",
        "candidate_scope": {
            "candidate_id": f"cand-syn-{case_id.lower()}",
            "source_hashes": list(candidate_hashes),
        },
        "field_mappings": mappings,
        "identity_links": [],
        "profile_refs": list(profile_refs or []),
        "evidence_refs": evidence,
        "unresolved_questions": list(unresolved or []),
        "confidence": confidence,
    }


def evidence(evidence_id: str, bundle_id: str, source_id: str, sheet: str,
             cell: str) -> dict:
    return {
        "evidence_id": evidence_id,
        "bundle_id": bundle_id,
        "source_id": source_id,
        "sheet": sheet,
        "cell": cell,
    }


def mapping(field: str, sheet_name: str, column: str, header: str,
            evidence_id: str, operation: str = "column_ref") -> dict:
    return {
        "field": field,
        "operation": operation,
        "sheet": sheet_name,
        "column": column,
        "header": header,
        "evidence_ref": evidence_id,
    }


def must_block(code: str, reason: str, scope: Optional[dict] = None,
               code_any: Optional[list] = None) -> dict:
    payload = {"code": code, "metric": "wrong_policy", "reason": reason}
    if scope is not None:
        payload["scope"] = scope
    if code_any is not None:
        payload["code_any"] = code_any
    return payload


def must_preserve(item_id: str, kind: str, ref: str, metric: str, reason: str,
                  value: Any = None) -> dict:
    payload = {"id": item_id, "kind": kind, "ref": ref, "metric": metric,
               "reason": reason}
    if value is not None:
        payload["value"] = value
    return payload


def expected_field(record_key: str, field: str, value: Any, *,
                   source_ref: Optional[str] = None,
                   row_identity: Optional[str] = None,
                   metric: str = "omission") -> dict:
    payload = {
        "record_key": record_key,
        "field": field,
        "value": str(value),
        "metric": metric,
    }
    if source_ref:
        payload["source_ref"] = source_ref
    if row_identity:
        payload["row_identity"] = row_identity
    return payload


_ROW_SOURCE_REF_RE = re.compile(
    r"^(?:src-[a-z0-9-]+)!([^!]+)!([A-Z]{1,2})([0-9]+)$")
_MAIL_SOURCE_REF_RE = re.compile(r"^mail!([^!]+)!(row[0-9]+)$")


def _row_identity_from_source_ref(source_ref: Optional[str]) -> Optional[str]:
    if not source_ref:
        return None
    match = _ROW_SOURCE_REF_RE.match(source_ref)
    if match:
        return f"{match.group(1)}!{match.group(3)}"
    match = _MAIL_SOURCE_REF_RE.match(source_ref)
    if match:
        return f"{match.group(1)}!{match.group(2)}"
    return None


def record_inventory(fields: list) -> dict:
    """Declare the complete delivered record inventory from ground truth.

    The inventory is grouped from expected field identities and, for unique
    record keys, from the scenario cell that anchors the row.  It never reads a
    run's actual records.  Duplicate part codes must carry explicit
    ``row_identity`` so the repeated rows stay distinct.
    """
    groups: list[dict] = []
    by_identity: dict[tuple, dict] = {}
    for field in fields:
        identity = (field["record_key"], field.get("row_identity"))
        group = by_identity.get(identity)
        if group is None:
            group = {"record_key": identity[0],
                     "row_identity": identity[1],
                     "fields": []}
            by_identity[identity] = group
            groups.append(group)
        group["fields"].append(field)
    ambiguous = {
        group["record_key"] for group in groups
        if group["row_identity"] is None
    } & {
        group["record_key"] for group in groups
        if group["row_identity"] is not None
    }
    if ambiguous:
        raise SystemExit(
            "record_inventory: mixed explicit/implicit row identities for "
            f"{sorted(ambiguous)}")
    records = []
    for group in groups:
        row_identity = group["row_identity"]
        if not row_identity:
            for field in group["fields"]:
                row_identity = _row_identity_from_source_ref(
                    field.get("source_ref"))
                if row_identity:
                    break
        if not row_identity:
            raise SystemExit(
                "record_inventory: cannot derive a row identity for record "
                f"{group['record_key']!r}")
        records.append({"record_key": group["record_key"],
                        "row_identity": row_identity})
    return {"mode": "complete", "records": records}


def must_not(item_id: str, kind: str, ref: str, metric: str, reason: str,
             value: Any = None) -> dict:
    payload = {"id": item_id, "kind": kind, "ref": ref, "metric": metric,
               "reason": reason}
    if value is not None:
        payload["value"] = value
    return payload


def trace(item_id: str, refs: list, reason: str) -> dict:
    return {"id": item_id, "required_refs": refs, "metric": "trace_gap",
            "reason": reason}


def proposal_decision(proposal_id: str, decision: str, reason: str,
                      metric: str = "wrong_policy") -> dict:
    return {"proposal_id": proposal_id, "decision": decision,
            "reason": reason, "metric": metric}


def case(
    case_id: str,
    title: str,
    *,
    coverage_tags: list,
    stage_scope: list,
    invariants: list,
    scenario: dict,
    expected_status: str,
    decision_path: str,
    metrics: list,
    blocks: Optional[list] = None,
    preserved: Optional[list] = None,
    fields: Optional[list] = None,
    forbidden: Optional[list] = None,
    traces: Optional[list] = None,
    decisions: Optional[list] = None,
    reasoning: Optional[list] = None,
    limitations: Optional[list] = None,
    notes: str = "",
) -> dict:
    expectations = {
        "expected_status": expected_status,
        "expected_decision_path": decision_path,
        "metrics": list(metrics),
        "must_block": list(blocks or []),
        "must_preserve": list(preserved or []),
        "expected_fields": list(fields or []),
        "must_not": list(forbidden or []),
        "trace_assertions": list(traces or []),
    }
    if expected_status == "ready":
        if not fields:
            raise SystemExit(
                f"{case_id}: ready case needs expected fields to declare a "
                "complete record inventory")
        expectations["record_inventory"] = record_inventory(list(fields))
    if decisions is not None:
        expectations["proposal_decisions"] = list(decisions)
    payload = {
        "$schema": "../case.schema.json",
        "schema_version": "ai-mapping-eval-case-v1",
        "case_id": case_id,
        "title": title,
        "synthetic": True,
        "commercial_data": False,
        "provenance": {
            "origin": "hand-authored synthetic",
            "author": AUTHOR,
            "created": CASE_DATE,
            "generator": "evals/ai_mapping/tools/build_cases.py",
            "notes": notes or "Synthetic values only; no commercial input, "
                              "credentials or runtime data was read.",
        },
        "coverage_tags": coverage_tags,
        "stage_scope": stage_scope,
        "invariants": invariants,
        "scenario": scenario,
        "expectations": expectations,
        "reasoning": reasoning or [],
    }
    if limitations:
        payload["limitations"] = limitations
    return payload


def dec(value: Any) -> Decimal:
    return Decimal(str(value))


def fmt(value: Any) -> str:
    """Normalized decimal text without unnecessary trailing zeros."""
    d = Decimal(str(value)).normalize()
    text = format(d, "f")
    return "0" if text in ("-0", "") else text


def money_text(value: Any) -> str:
    """Two-decimal monetary text used in case evidence/expected amounts."""
    return f"{Decimal(str(value)):.2f}"
