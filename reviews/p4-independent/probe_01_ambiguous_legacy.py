"""P4-A1 — coordinator concern 2: ambiguous legacy provenance must degrade
honestly, never HTTP 500.

The P4 trace code adds ``field_provenance.row_index``. Historical rows written
before migration 20 have NULL there. When a record key appears twice (the
business explicitly forbids collapsing duplicate part codes into one dict) the
trace must either show both rows with an explicit ambiguity warning or raise a
clear business error. It must not raise an unhandled exception.

This probe first proves the *new* row identity works, then converts the same
real provenance into the pre-P4 legacy row shape (no invented values, no
invented approval; only the new column absent) and queries the trace exactly
as the web UI does.
"""
from __future__ import annotations

import json
import sys
import tempfile
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib  # noqa: E402


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="p4-a1-"))
    service = lib.new_service(tmp)
    observed: dict = {}
    try:
        source = lib.parts_workbook(tmp / "dup.xlsx", [
            ("SYN-AUDIT-DUP", 2, 10.5, "US", 1.5, 3.0, "8414809090"),
            ("SYN-AUDIT-DUP", 1, 4.25, "US", 2.0, 2.0, "8414809090"),
        ])
        task = service.submit_offline_sources(
            sender="tester@example.com", kind="parts", destination="多哥",
            source_paths=[source])
        assert task["status"] == "READY_TO_SEND", service.tasks.issues(task["id"])
        artifact = service.tasks.artifacts(task["id"])[0]
        observed["task"] = {"id": task["id"], "status": task["status"],
                           "artifact": artifact["filename"]}

        # 1. New per-row identity: both duplicate output rows resolve separately.
        first = service.review_trace.trace_cell(
            task["id"], artifact["id"], "D6")
        second = service.review_trace.trace_cell(
            task["id"], artifact["id"], "D7")
        observed["new_rows"] = {
            "record_keys": [first["record_key"], second["record_key"]],
            "row_indexes": [first["chain"]["row_index"],
                            second["chain"]["row_index"]],
            "values": [first["chain"]["output_value"],
                       second["chain"]["output_value"]],
            "ambiguous": [first["chain"]["ambiguous_provenance"],
                          second["chain"]["ambiguous_provenance"]],
            "completeness": [first["completeness"]["status"],
                             second["completeness"]["status"]],
        }
        assert observed["new_rows"]["values"] == [2, 1]
        assert observed["new_rows"]["row_indexes"] == [0, 1]

        # 2. Synthetic legacy-shape seed: same real rows, no row_index.
        legacy_rows = lib.legacy_source_rows(service, task["id"], 1)
        assert any(row["field"] == "qty" for row in legacy_rows)
        service.tasks.replace_provenance(task["id"], 1, legacy_rows)
        stored = service.tasks.provenance(task["id"], 1)
        observed["legacy_seed"] = {
            "rows": len(stored),
            "row_index_values": sorted({row.get("row_index") for row in stored},
                                       key=lambda value: (value is not None, value)),
            "note": "synthetic pre-P4 row shape; values/source refs unchanged",
        }
        assert all(row.get("row_index") is None for row in stored)

        # 3. Direct service call: what the web route calls.
        direct: dict = {}
        try:
            record = service.review_trace.trace_record(
                task["id"], "SYN-AUDIT-DUP")
            direct["result"] = {
                "completeness": record["completeness"]["status"],
                "warnings": record["warnings"],
                "chains": len(record["chains"]),
            }
        except Exception as exc:  # noqa: BLE001 - observation is the deliverable
            direct = {
                "exception": type(exc).__name__,
                "message": str(exc),
                "where": traceback.format_exc().splitlines()[-4:],
            }
        observed["direct_trace_record"] = direct

        # 4. Web flow exactly as an operator would use it.
        with lib.client_for(service, raise_server_exceptions=False) as client:
            for field in ("qty", "unit_price"):
                response = client.get(
                    f"/tasks/{task['id']}/trace"
                    f"?record_key=SYN-AUDIT-DUP&field={field}")
                observed[f"web_record_{field}"] = {
                    "status_code": response.status_code,
                    "body_head": response.text[:120].replace("\n", " "),
                }
            cell_response = client.get(
                f"/tasks/{task['id']}/trace"
                f"?artifact_id={artifact['id']}&cell=D6")
            observed["web_cell_D6"] = {
                "status_code": cell_response.status_code,
                "body_head": cell_response.text[:120].replace("\n", " "),
            }

        # 5. Control: a legacy row with a unique record key must still render
        #    honestly (proves the failure is specifically ambiguity handling,
        #    not "legacy rows are unsupported").
        control = service.submit_offline_sources(
            sender="tester@example.com", kind="parts", destination="多哥",
            source_paths=[lib.parts_workbook(tmp / "single.xlsx", [
                ("SYN-AUDIT-ONE", 2, 10.5, "US", 1.5, 3.0, "8414809090"),
            ], invoice_no="SYN-AUDIT-INV-002")])
        assert control["status"] == "READY_TO_SEND", service.tasks.issues(
            control["id"])
        control_artifact = service.tasks.artifacts(control["id"])[0]
        service.tasks.replace_provenance(
            control["id"], 1, lib.legacy_source_rows(service, control["id"], 1))
        control_trace = service.review_trace.trace_cell(
            control["id"], control_artifact["id"], "B6")
        observed["legacy_unique_control"] = {
            "completeness": control_trace["completeness"]["status"],
            "missing": control_trace["completeness"]["missing"],
            "ambiguous": control_trace["chain"]["ambiguous_provenance"],
        }
    finally:
        service.close()

    fail = (observed["web_record_qty"]["status_code"] == 500
            or observed["web_cell_D6"]["status_code"] == 500
            or "exception" in observed["direct_trace_record"])
    verdict = "FAIL" if fail else "PASS"
    payload = lib.result(
        "P4-A1", 2,
        "Legacy duplicate-row provenance: trace degrades with HTTP 500 "
        "instead of an honest ambiguity warning",
        classification="contract_violation",
        expected=(
            "Historical rows with NULL row_index render both duplicate rows "
            "with an explicit 'cannot uniquely locate' warning (or a clear 4xx "
            "business error); no unhandled exception / HTTP 500."),
        observed=observed,
        verdict=verdict,
        notes=(
            "The new row_index path is correct; the crash is in "
            "ReviewTraceService._completeness, which appends to a local "
            "'warnings' list before it is assigned at line 1012, so any "
            "ambiguous_provenance chain raises UnboundLocalError. The web "
            "route only catches KeyError/CaterError, so this becomes HTTP 500."),
        evidence=["results/P4-A1.json"],
    )
    lib.dump(payload, "P4-A1.json")
    lib.cleanup(tmp)
    return 0 if verdict != "FAIL" else 1


if __name__ == "__main__":
    raise SystemExit(main())
