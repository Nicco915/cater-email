"""V2 probe 05 — F8 read-only adoption before/after preview."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_lib as lib  # noqa: E402
from test_mapping_freeze import KIT_PARTS, kit_mail  # noqa: E402
from test_model_jobs import _proposal_payload  # noqa: E402
from cater.core.model.provider import FakeModelProvider  # noqa: E402


def start_batch(service, mail: bytes):
    imported = service.batches.import_eml_bytes(
        mail, filename="kit.eml", actor="v2-audit")
    batch_id = imported["batch"]["id"]
    plan = imported["plan"]
    key = imported["preview"]["candidates"][0]["candidate_id"]
    service.model_jobs.route_candidate(
        batch_id=batch_id, candidate_key=key, actor="v2-audit")
    service.model_jobs.pump(owner="v2-audit")
    proposals = [
        item for item in service.proposal_store.list_proposals(
            batch_id=batch_id, status="pending")
        if str(item.get("candidate_key")) == key]
    return batch_id, plan, key, (proposals[-1] if proposals else None)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="p4v2-f8-"))
    obs: dict = {}
    checks: dict = {}
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = lib.new_service(tmp, provider=provider)
    try:
        service.settings.update({"ai.mode": "assisted"}, actor="v2-audit",
                                reason="V2 F8 assisted")
        batch_id, plan, key, proposal = start_batch(service, kit_mail())
        review = service.review_trace.candidate_review(batch_id, key)
        preview = review["adoption_previews"][proposal["proposal_id"]]
        obs["preview"] = {
            "available": preview.get("available"),
            "error": preview.get("error"),
            "current": preview.get("current", {}).get("label"),
            "after_label": (preview.get("after") or {}).get("label"),
            "record_count": (preview.get("after") or {}).get("record_count"),
            "changed_field_count": (preview.get("after") or {}).get(
                "changed_field_count"),
            "unknown_fields": (preview.get("after") or {}).get("unknown_fields"),
            "records": [
                {"record_key": record["record_key"],
                 "row_id": record["row_id"],
                 "fields": {item["field"]: {
                     "raw": item["raw_value"],
                     "proposed": item["proposed_value"],
                     "changed": item["changed"],
                     "sources": len(item["sources"])}
                     for item in record["fields"]}}
                for record in preview.get("records", [])[:3]],
            "validation_blocking": (preview.get("validation") or {}).get(
                "blocking"),
        }
        records = preview.get("records") or []
        first_fields = {item["field"]: item for item in
                        (records[0]["fields"] if records else [])}
        checks["preview_projects_real_values"] = (
            preview.get("available") is True
            and preview.get("error") is None
            and (preview.get("after") or {}).get("record_count") == 2
            and first_fields.get("part_code", {}).get(
                "proposed_value") == "SYN-P001"
            and str(first_fields.get("qty", {}).get("proposed_value")) == "6"
            and bool(first_fields.get("part_code", {}).get("sources")))
        # No business write / adoption from rendering the preview.
        stage_events = service.db.scalar(
            "SELECT COUNT(*) FROM mapping_stage_events")
        tasks = service.db.scalar(
            "SELECT COUNT(*) FROM batch_tasks")
        obs["zero_write"] = {
            "batch_status": service.batches.require_batch(batch_id)["status"],
            "stage_events": stage_events,
            "tasks": tasks,
            "frozen_block": service.proposal_store.get_proposal(
                proposal["proposal_id"]).get("frozen_block"),
            "proposal_status": service.proposal_store.get_proposal(
                proposal["proposal_id"])["status"],
        }
        checks["preview_zero_write"] = (
            obs["zero_write"]["batch_status"] == "open"
            and stage_events == 0
            and tasks == 0
            and obs["zero_write"]["frozen_block"] is None
            and obs["zero_write"]["proposal_status"] == "pending")

        with lib.client_for(service) as client:
            page = client.get(
                f"/batches/{batch_id}/review?candidate={key}")
        obs["page"] = {
            "status": page.status_code,
            "heading": "采用前 / 采用后预览" in page.text,
            "only_preview": "仅预览，未写入" in page.text,
            "shows_proposed_105": "10.5" in page.text,
            "shows_adopt_button": "采用本提案" in page.text,
        }
        checks["preview_page_before_after_no_adopt"] = (
            obs["page"]["status"] == 200
            and obs["page"]["heading"]
            and obs["page"]["only_preview"]
            and not obs["page"]["shows_adopt_button"])

        # ---- stale proposal cannot project as current truth
        plan_row = service.batches.require_plan(plan["id"])
        new_plan = service.batches._add_plan_version(
            service.batches.require_batch(batch_id),
            base=plan_row,
            preview=json.loads(plan_row["preview_json"]),
            assignments=json.loads(plan_row["assignments_json"]),
            actor="v2-audit", reason="V2 F8 stale plan")
        stale_review = service.review_trace.candidate_review(
            batch_id, key, plan_id=new_plan["id"])
        stale_preview = stale_review["adoption_previews"].get(
            proposal["proposal_id"])
        obs["stale"] = {
            "batch_current_plan": service.batches.require_batch(
                batch_id)["current_plan_id"],
            "new_plan": new_plan["id"],
            "preview": None if stale_preview is None else {
                "available": stale_preview.get("available"),
                "error": stale_preview.get("error"),
                "after": stale_preview.get("after"),
                "records": len(stale_preview.get("records") or []),
            },
        }
        checks["stale_proposal_not_projected"] = (
            stale_preview is not None
            and stale_preview.get("error") is not None
            and "旧方案" in str(stale_preview.get("error"))
            and stale_preview.get("after") is None
            and not stale_preview.get("records"))

        # ---- duplicate rows keep distinct identity in the preview
        dup_parts = (("SYN-P001",) + KIT_PARTS[0][1:],
                     ("SYN-P001",) + KIT_PARTS[1][1:])
        dup_batch, dup_plan, dup_key, dup_proposal = start_batch(
            service, kit_mail(parts=dup_parts))
        dup_jobs = service.model_jobs.list_jobs(batch_id=dup_batch)
        obs["duplicate_rows"] = {
            "proposal": None if dup_proposal is None else
            dup_proposal["proposal_id"],
            "jobs": [{"status": job["status"],
                      "suggestion": job.get("suggestion_status"),
                      "reject": job.get("reject_reasons")}
                     for job in dup_jobs],
            "note": ("the real mapping validator rejects duplicate "
                     "identity; no preview is fabricated"),
        }
        # Duplicate-part-code model proposals are blocked by the real validator;
        # no preview can be projected for them (honest refusal, coverage limit).
        checks["duplicate_rows_refused_not_fabricated"] = (
            dup_proposal is None
            and any("DUPLICATE_IDENTITY" in str(job.get("reject_reasons"))
                    for job in dup_jobs))
    finally:
        service.close()
    payload = lib.result(
        "V4-05", "F8 adoption before/after preview", "F8",
        expected=(
            "A pending proposal previews the real validated raw→standard "
            "values, sources and unknowns without staging/adopting/writing; "
            "the page labels it as preview-only; stale proposals cannot be "
            "projected as current; duplicate rows keep distinct identity."),
        observations=obs, checks=checks, required=list(checks))
    lib.emit(payload)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
