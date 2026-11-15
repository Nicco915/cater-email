"""V2 probe 01 — F1 legacy duplicate ambiguity and F3 version binding."""
from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_lib as lib  # noqa: E402
from helpers import make_mail, raw_message  # noqa: E402
from cater.app.engine import CoreProcessEngine, CoreUnavailable  # noqa: E402


class BoomEngine:
    def process_job(self, request):  # noqa: ANN001
        raise CoreUnavailable("synthetic technical failure for V2-F3")


def _legacy_task(service, tmp: Path, *, duplicate: bool, prefix="SYN-V2"):
    import uuid
    rows = ([("SYN-V2-DUP", 2, 10.5, "US", 1.5, 3.0, "8414809090"),
             ("SYN-V2-DUP", 1, 4.25, "US", 2.0, 2.0, "8414809090")]
            if duplicate else
            [(f"{prefix}-001", 2, 10.5, "US", 1.5, 3.0, "8414809090")])
    source = lib.parts_workbook(
        tmp / ("dup.xlsx" if duplicate else "single.xlsx"), rows,
        invoice_no="SYN-V2-INV-" + uuid.uuid4().hex[:10].upper())
    task = service.submit_offline_sources(
        sender="tester@example.com", kind="parts", destination="多哥",
        source_paths=[source])
    assert task["status"] == "READY_TO_SEND", service.tasks.issues(task["id"])
    return task


def _heading_version(html: str):
    match = re.search(r"任务\s*<span class=\"mono\">[^<]+</span>\s*·\s*v(\d+)",
                      html)
    return match.group(1) if match else None


def _displayed_outputs(html: str):
    return re.findall(r"<dt>输出值</dt><dd class=\"pre\">([^<]*)</dd>", html)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="p4v2-f1f3-"))
    obs: dict = {}
    checks: dict = {}
    service = lib.new_service(tmp)
    try:
        # ---- F1: new row identity works
        dup = _legacy_task(service, tmp, duplicate=True)
        artifact = service.tasks.artifacts(dup["id"])[0]
        first = service.review_trace.trace_cell(dup["id"], artifact["id"], "D6")
        second = service.review_trace.trace_cell(dup["id"], artifact["id"], "D7")
        obs["new_identity"] = {
            "row_indexes": [first["chain"]["row_index"],
                            second["chain"]["row_index"]],
            "values": [first["chain"]["output_value"],
                       second["chain"]["output_value"]],
            "matches": [first["chain"]["matches_output"],
                        second["chain"]["matches_output"]],
            "completeness": [first["completeness"]["status"],
                             second["completeness"]["status"]],
        }
        checks["new_duplicate_row_identity_exact"] = (
            obs["new_identity"]["row_indexes"] == [0, 1]
            and obs["new_identity"]["values"] == [2, 1]
            and obs["new_identity"]["matches"] == [True, True])

        # ---- F1: explicit synthetic pre-P4 legacy shape (no row_index)
        service.tasks.replace_provenance(
            dup["id"], 1, lib.legacy_provenance_seed(service, dup["id"], 1))
        legacy_count = sum(
            1 for row in service.tasks.provenance(dup["id"], 1)
            if row.get("row_index") is None)
        obs["legacy_seed"] = {
            "rows_without_row_index": legacy_count,
            "rows": len(service.tasks.provenance(dup["id"], 1)),
        }
        direct = service.review_trace.trace_record(
            dup["id"], "SYN-V2-DUP", "qty")
        obs["legacy_record_direct"] = {
            "completeness": direct["completeness"]["status"],
            "missing": direct["completeness"]["missing"],
            "warnings": direct["warnings"],
            "chains": [
                {"output_cell": chain["output_cell"],
                 "output_value": chain["output_value"],
                 "matches_output": chain["matches_output"],
                 "ambiguous": chain["ambiguous_provenance"],
                 "standard_value": chain["standard_value"]}
                for chain in direct["chains"]],
        }
        with lib.client_for(service, raise_server_exceptions=False) as client:
            record_page = client.get(
                f"/tasks/{dup['id']}/trace"
                "?record_key=SYN-V2-DUP&field=qty")
            cell_page = client.get(
                f"/tasks/{dup['id']}/trace"
                f"?artifact_id={artifact['id']}&cell=D6")
        obs["legacy_web"] = {
            "record_status": record_page.status_code,
            "cell_status": cell_page.status_code,
            "record_mentions_ambiguity": "多个同键来源行" in record_page.text,
            "record_mentions_partial": "部分" in record_page.text,
            "record_mentions_500": "Internal error" in record_page.text,
            "cell_mentions_ambiguity": "多个同键来源行" in cell_page.text,
        }
        checks["legacy_duplicate_no_500"] = (
            obs["legacy_web"]["record_status"] == 200
            and obs["legacy_web"]["cell_status"] == 200
            and not obs["legacy_web"]["record_mentions_500"])
        checks["legacy_duplicate_honest_partial"] = (
            direct["completeness"]["status"] == "partial"
            and any("同键" in warning for warning in direct["warnings"])
            and all(chain["matches_output"] is None
                    for chain in direct["chains"])
            and all(chain["ambiguous_provenance"]
                    for chain in direct["chains"])
            and obs["legacy_web"]["record_mentions_ambiguity"])
        # A unique legacy row still renders honestly (control).
        unique = _legacy_task(service, tmp, duplicate=False)
        unique_artifact = service.tasks.artifacts(unique["id"])[0]
        service.tasks.replace_provenance(
            unique["id"], 1,
            lib.legacy_provenance_seed(service, unique["id"], 1))
        control = service.review_trace.trace_cell(
            unique["id"], unique_artifact["id"], "B6")
        obs["legacy_unique_control"] = {
            "status": control["completeness"]["status"],
            "available": control["chain"]["source"]["available"],
            "matches": control["chain"]["matches_output"],
        }
        checks["legacy_unique_control_honest"] = (
            control["completeness"]["status"] == "legacy_complete"
            and control["chain"]["matches_output"] is True)

        # ---- F3: v1 -> failed v2 -> corrected v3, real core
        task = _legacy_task(service, tmp, duplicate=False, prefix="SYN-V2-VER")
        task_id = task["id"]
        v1_artifact = service.tasks.artifacts(task_id, 1)[0]
        service.engine = BoomEngine()
        service.reprocess_task(task_id, actor="v2-audit", regenerate_only=True)
        v2_status = service.tasks.require(task_id)["status"]
        service.engine = CoreProcessEngine()
        correction = make_mail(
            sender="tester@example.com",
            subject=f"Re: [CATER {task_id} v2] 配件发票",
            text=f"任务编号：{task_id}\n修正：SYN-V2-VER-001.qty=7",
            message_id="<p4v2-version@example.com>")
        service.ingest(raw_message(correction, uid=2))
        current = service.tasks.require(task_id)
        v3_artifact = service.tasks.artifacts(task_id, 3)[0]
        obs["version_setup"] = {
            "v2_status": v2_status,
            "current_status": current["status"],
            "current_version": int(current["version"]),
            "v1_artifact": v1_artifact["id"],
            "v3_artifact": v3_artifact["id"],
        }
        v1 = service.review_trace.trace_record(
            task_id, "SYN-V2-VER-001", "qty", version=1)
        v3 = service.review_trace.trace_record(
            task_id, "SYN-V2-VER-001", "qty", version=3)
        current_omitted = service.review_trace.trace_record(
            task_id, "SYN-V2-VER-001", "qty")
        v1_cell_omitted = service.review_trace.trace_cell(
            task_id, v1_artifact["id"], "D6")
        obs["version_records"] = {
            "v1": {"version": v1["version"],
                   "values": [c["output_value"] for c in v1["chains"]],
                   "cells": [c["output_cell"] for c in v1["chains"]]},
            "v3": {"version": v3["version"],
                   "values": [c["output_value"] for c in v3["chains"]]},
            "omitted_current": {"version": current_omitted["version"],
                                "values": [c["output_value"]
                                           for c in current_omitted["chains"]]},
            "v1_cell_omitted": {"version": v1_cell_omitted["version"],
                                "value": v1_cell_omitted["output_value"]},
            "v1_mapping_versions": [a["version"]
                                    for a in service.review_trace.task_overview(
                                        task_id, 1)["artifacts"]],
        }
        checks["version_record_binds_historical"] = (
            obs["version_records"]["v1"]["version"] == 1
            and obs["version_records"]["v1"]["values"] == [2]
            and obs["version_records"]["v3"]["values"] == [7]
            and obs["version_records"]["v1_mapping_versions"] == [1])
        checks["old_callers_omitting_version_compatible"] = (
            obs["version_records"]["omitted_current"]["version"] == 3
            and obs["version_records"]["omitted_current"]["values"] == [7]
            and obs["version_records"]["v1_cell_omitted"]["version"] == 1
            and obs["version_records"]["v1_cell_omitted"]["value"] == 2)

        with lib.client_for(service) as client:
            v1_page = client.get(
                f"/tasks/{task_id}/trace?version=1"
                "&record_key=SYN-V2-VER-001&field=qty")
            mismatch_a = client.get(
                f"/tasks/{task_id}/trace?version=1"
                f"&artifact_id={v3_artifact['id']}&cell=D6")
            mismatch_b = client.get(
                f"/tasks/{task_id}/trace?version=3"
                f"&artifact_id={v1_artifact['id']}&cell=D6")
            missing = client.get(
                f"/tasks/{task_id}/trace?version=99"
                "&record_key=SYN-V2-VER-001")
            correct = client.get(
                f"/tasks/{task_id}/trace?version=1"
                f"&artifact_id={v1_artifact['id']}&cell=D6")
            overview_v1 = client.get(f"/tasks/{task_id}/trace?version=1")
        obs["version_web"] = {
            "v1_status": v1_page.status_code,
            "v1_heading": _heading_version(v1_page.text),
            "v1_displayed": _displayed_outputs(v1_page.text),
            "mismatch_a_status": mismatch_a.status_code,
            "mismatch_b_status": mismatch_b.status_code,
            "missing_version_status": missing.status_code,
            "correct_status": correct.status_code,
            "correct_displayed": _displayed_outputs(correct.text),
            "overview_v1_status": overview_v1.status_code,
            "mismatch_a_body_has_value_7": (
                ">7<" in mismatch_a.text and "Internal error" not in mismatch_a.text),
        }
        checks["version_web_binds_and_refuses"] = (
            obs["version_web"]["v1_status"] == 200
            and obs["version_web"]["v1_heading"] == "1"
            and obs["version_web"]["v1_displayed"] == ["2"]
            and obs["version_web"]["mismatch_a_status"] == 400
            and obs["version_web"]["mismatch_b_status"] == 400
            and obs["version_web"]["missing_version_status"] == 400
            and obs["version_web"]["correct_displayed"] == ["2"])
        checks["cross_version_refusal_no_data_leak"] = (
            obs["version_web"]["mismatch_a_status"] == 400
            and not obs["version_web"]["mismatch_a_body_has_value_7"])
    finally:
        service.close()
    payload = lib.result(
        "V4-01", "F1 legacy duplicate ambiguity and F3 version binding",
        "F1/F3",
        expected=(
            "Legacy duplicate rows are partial/ambiguous with no 500 and no "
            "guessed row; new row identity stays exact. Requested historical "
            "versions bind overview/record/artifact/checks; cross-version "
            "artifacts and nonexistent versions are refused; old callers "
            "omitting version keep the documented compatibility."),
        observations=obs, checks=checks, required=list(checks))
    lib.emit(payload)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
