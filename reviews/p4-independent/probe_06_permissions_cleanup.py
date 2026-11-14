"""P4-A6 — independent checks for the remaining acceptance clauses:

* new mutation routes keep the existing CSRF/Origin/Host boundary and write
  nothing on refusal;
* pages never pump the provider; off/shadow cannot silently become assisted;
* cross-task/cross-batch references are denied (404) with zero writes;
* model-authored text is escaped, not executed;
* rule enablement is a separate audited action and does not adopt proposals or
  create tasks;
* documented cleanup/backup degradation is honest (a business error or a
  partial chain, never an unhandled 500), and a missing source file is not
  escalated to "tampered" without evidence.

All synthetic, offline fake provider, isolated runtime. No SQL mutations.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib  # noqa: E402

from helpers import make_mail  # noqa: E402
from test_mapping_freeze import kit_mail  # noqa: E402
from test_model_jobs import _proposal_payload  # noqa: E402
from cater.core.model.provider import FakeModelProvider, ModelProviderError  # noqa: E402
from cater.app.web.security import CSRF_FIELD  # noqa: E402


def _legacy_task(service, tmp: Path, name: str) -> dict:
    task = service.submit_offline_sources(
        sender="tester@example.com", kind="parts", destination="多哥",
        source_paths=[lib.parts_workbook(tmp / f"{name}.xlsx", [
            (f"SYN-{name.upper()}", 2, 10.5, "US", 1.5, 3.0, "8414809090"),
        ], invoice_no=f"SYN-INV-{name.upper()}")])
    assert task["status"] == "READY_TO_SEND", service.tasks.issues(task["id"])
    return task


def main() -> int:
    observed: dict = {}
    checks: dict[str, bool] = {}

    # ------------------------------------------------------------------
    # A6a: provider is never pumped by page rendering; off/shadow explicit.
    # ------------------------------------------------------------------
    tmp = Path(tempfile.mkdtemp(prefix="p4-a6a-"))
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = lib.new_service(tmp, provider=provider)
    try:
        service.settings.update({"ai.mode": "assisted"}, actor="audit",
                                reason="P4 A6 assisted setup")
        imported = service.batches.import_eml_bytes(
            kit_mail(), filename="kit.eml", actor="audit")
        batch_id = imported["batch"]["id"]
        plan = imported["plan"]
        key = imported["preview"]["candidates"][0]["candidate_id"]
        with lib.client_for(service) as client:
            for path in (f"/batches/{batch_id}", f"/batches/{batch_id}/review",
                         "/model-jobs", "/rules",
                         f"/tasks/does-not-exist/trace"):
                client.get(path)
        observed["pages_after_get"] = {
            "provider_calls": len(provider.calls),
            "model_jobs": service.db.scalar("SELECT COUNT(*) FROM model_jobs"),
        }
        checks["pages_do_not_pump"] = (
            observed["pages_after_get"]["provider_calls"] == 0
            and observed["pages_after_get"]["model_jobs"] == 0)

        # analyze then verify pages still do not pump
        with lib.client_for(service) as client:
            token = lib.csrf(client)
            response = client.post(
                f"/batches/{batch_id}/review/analyze",
                data={CSRF_FIELD: token, "candidate": key,
                      "plan_id": str(plan["id"]), "reason": "A6 analyze"},
                follow_redirects=False)
            observed["analyze_status"] = response.status_code
            for path in (f"/batches/{batch_id}/review", "/model-jobs"):
                client.get(path)
        observed["after_analyze"] = {
            "provider_calls": len(provider.calls),
            "jobs": [(row["status"], row.get("suggestion_status"))
                     for row in service.model_jobs.list_jobs(batch_id=batch_id)],
        }
        checks["pages_do_not_pump_after_analyze"] = (
            observed["after_analyze"]["provider_calls"] == 0
            and bool(observed["after_analyze"]["jobs"])
            and all(job[0] == "pending"
                    for job in observed["after_analyze"]["jobs"]))
        service.model_jobs.pump(owner="audit")
        observed["after_pump"] = {
            "provider_calls": len(provider.calls),
            "jobs": [(row["status"], row.get("proposal_id") is not None)
                     for row in service.model_jobs.list_jobs(batch_id=batch_id)],
        }
        proposal = [
            item for item in service.proposal_store.list_proposals(
                batch_id=batch_id, status="pending")
            if str(item.get("candidate_key")) == key
        ][-1]

        # off: analyze refused, zero new jobs/provider calls, no mode change
        service.settings.update({"ai.mode": "off"}, actor="audit",
                                reason="P4 A6 switch off")
        before_jobs = service.db.scalar("SELECT COUNT(*) FROM model_jobs")
        with lib.client_for(service) as client:
            token = lib.csrf(client)
            off = client.post(
                f"/batches/{batch_id}/review/analyze",
                data={CSRF_FIELD: token, "candidate": key,
                      "plan_id": str(plan["id"]), "reason": "A6 off attempt"},
                follow_redirects=False)
            location = unquote(off.headers.get("location") or "")
        observed["off_analyze"] = {
            "status": off.status_code,
            "location": location,
            "jobs_before": before_jobs,
            "jobs_after": service.db.scalar("SELECT COUNT(*) FROM model_jobs"),
            "provider_calls": len(provider.calls),
            "mode": service.settings.current().ai_mode,
        }
        checks["off_refused_zero_calls"] = (
            off.status_code == 303 and "ai.mode=off" in location
            and observed["off_analyze"]["jobs_after"]
            == observed["off_analyze"]["jobs_before"]
            and observed["off_analyze"]["provider_calls"] == 1
            and observed["off_analyze"]["mode"] == "off")

        # shadow: suggestion may exist but per-ticket stage is refused.
        service.settings.update({"ai.mode": "shadow"}, actor="audit",
                                reason="P4 A6 switch shadow")
        before_stage = service.db.scalar(
            "SELECT COUNT(*) FROM mapping_stage_events")
        with lib.client_for(service) as client:
            token = lib.csrf(client)
            shadow = client.post(
                f"/batches/{batch_id}/review/stage",
                data={CSRF_FIELD: token, "candidate": key,
                      "plan_id": str(plan["id"]),
                      "proposal_id": proposal["proposal_id"],
                      "reason": "A6 shadow stage attempt"},
                follow_redirects=False)
            shadow_location = unquote(shadow.headers.get("location") or "")
        observed["shadow_stage"] = {
            "status": shadow.status_code,
            "location": shadow_location,
            "stage_events_before": before_stage,
            "stage_events_after": service.db.scalar(
                "SELECT COUNT(*) FROM mapping_stage_events"),
            "frozen_block": service.proposal_store.get_proposal(
                proposal["proposal_id"]).get("frozen_block") is not None,
            "tasks": service.db.scalar("SELECT COUNT(*) FROM batch_tasks"),
            "mode": service.settings.current().ai_mode,
        }
        checks["shadow_stage_refused"] = (
            shadow.status_code == 303
            and "shadow" in shadow_location.lower()
            and observed["shadow_stage"]["stage_events_after"]
            == observed["shadow_stage"]["stage_events_before"]
            and not observed["shadow_stage"]["frozen_block"]
            and observed["shadow_stage"]["tasks"] == 0)
    finally:
        service.close()

    # ------------------------------------------------------------------
    # A6b: CSRF / Origin / Host / cross-task / escaping.
    # ------------------------------------------------------------------
    tmp_b = Path(tempfile.mkdtemp(prefix="p4-a6b-"))

    def weird(request):
        raise ModelProviderError('<script>alert("audit")</script>')

    provider_b = FakeModelProvider(weird)
    service_b = lib.new_service(tmp_b, provider=provider_b)
    try:
        service_b.settings.update({"ai.mode": "assisted"}, actor="audit",
                                  reason="P4 A6 assisted setup")
        imported = service_b.batches.import_eml_bytes(
            kit_mail(), filename="kit.eml", actor="audit")
        batch_id = imported["batch"]["id"]
        plan = imported["plan"]
        key = imported["preview"]["candidates"][0]["candidate_id"]
        first = _legacy_task(service_b, tmp_b, "one")
        second = _legacy_task(service_b, tmp_b, "two")
        second_artifact = service_b.tasks.artifacts(second["id"])[0]
        with lib.client_for(service_b) as client:
            token = lib.csrf(client)
            missing_csrf = client.post(
                f"/batches/{batch_id}/review/analyze",
                data={"candidate": key, "plan_id": str(plan["id"]),
                      "reason": "no csrf"},
                follow_redirects=False)
            cross_origin = client.post(
                f"/batches/{batch_id}/review/analyze",
                data={CSRF_FIELD: token, "candidate": key,
                      "plan_id": str(plan["id"]), "reason": "cross origin"},
                headers={"Origin": "http://evil.example"},
                follow_redirects=False)
            bad_host = client.get("/rules", headers={"Host": "evil.example"})
            rule_csrf = client.post(
                "/rules/any_rule/1/review",
                data={"action": "enable", "reason": "no csrf"},
                follow_redirects=False)
            cross_artifact = client.get(
                f"/tasks/{first['id']}/trace"
                f"?artifact_id={second_artifact['id']}&cell=B6")
            cross_record = client.get(
                f"/tasks/{first['id']}/trace?record_key=SYN-TWO")
            mixed = client.get(
                f"/tasks/{first['id']}/trace"
                f"?artifact_id={service_b.tasks.artifacts(first['id'])[0]['id']}"
                "&cell=B6&record_key=SYN-ONE")
        observed["security"] = {
            "missing_csrf": missing_csrf.status_code,
            "cross_origin": cross_origin.status_code,
            "bad_host": bad_host.status_code,
            "rule_csrf": rule_csrf.status_code,
            "cross_artifact": cross_artifact.status_code,
            "cross_record": cross_record.status_code,
            "mixed_query": mixed.status_code,
            "model_jobs": service_b.db.scalar("SELECT COUNT(*) FROM model_jobs"),
        }
        checks["security_boundaries"] = (
            missing_csrf.status_code == 403
            and cross_origin.status_code == 403
            and bad_host.status_code == 400
            and rule_csrf.status_code == 403
            and cross_artifact.status_code == 404
            and cross_record.status_code == 404
            and mixed.status_code == 400
            and observed["security"]["model_jobs"] == 0)

        # escaping of a model/provider error on job detail and review page
        with lib.client_for(service_b) as client:
            token = lib.csrf(client)
            client.post(
                f"/batches/{batch_id}/review/analyze",
                data={CSRF_FIELD: token, "candidate": key,
                      "plan_id": str(plan["id"]), "reason": "A6 escape"},
                follow_redirects=False)
        service_b.model_jobs.pump(owner="audit")
        job = service_b.model_jobs.list_jobs(batch_id=batch_id)[0]
        with lib.client_for(service_b) as client:
            detail = client.get(f"/model-jobs/{job['id']}")
            review = client.get(
                f"/batches/{batch_id}/review?candidate={key}")
            job_list = client.get("/model-jobs")
        observed["escaping"] = {
            "job_status": job["status"],
            "detail_status": detail.status_code,
            "escaped": "&lt;script&gt;" in detail.text,
            "raw_script_absent": '<script>alert("audit")</script>' not in detail.text,
            "review_escaped": "&lt;script&gt;" in review.text
            or "<script>alert" not in review.text,
            "list_ok": job_list.status_code == 200,
        }
        checks["model_text_escaped"] = (
            observed["escaping"]["escaped"]
            and observed["escaping"]["raw_script_absent"])

        # rule enablement is separate from proposal adoption/task creation
        # (uses a synthetic template rule through the public registry API).
        from test_mapping_freeze import _rule_template
        from cater.app.registry import current_pins
        service_b.rule_registry.create_rule(
            rule_key="audit_rule_v1", name="A6 独立审核规则",
            mapping_template=_rule_template(),
            applies_to={"kind": "parts", "profile": "parts_invoice_v1"},
            profile_pins=current_pins(["parts_invoice_v1"]),
            test_source={"fixture": "reviews/p4-independent"},
            actor="audit", role="operator",
            reason="A6 independent synthetic rule creation")
        with lib.client_for(service_b) as client:
            token = lib.csrf(client)
            enable = client.post(
                "/rules/audit_rule_v1/1/review",
                data={CSRF_FIELD: token, "action": "enable",
                      "confirm": "1", "reason": "A6 independent rule review"},
                follow_redirects=False)
        rules_page = None
        with lib.client_for(service_b) as client:
            rules_page = client.get("/rules")
        observed["rule_enablement"] = {
            "status": enable.status_code,
            "rule_visible_enabled": "audit_rule_v1" in rules_page.text,
            "proposal_pending": service_b.proposal_store.get_proposal(
                job.get("proposal_id") or "") if job.get("proposal_id") else None,
            "tasks": service_b.db.scalar("SELECT COUNT(*) FROM batch_tasks"),
            "reviews": service_b.db.scalar(
                "SELECT COUNT(*) FROM rule_reviews WHERE rule_key = 'audit_rule_v1'"),
        }
        checks["rule_separate"] = (
            enable.status_code == 303
            and observed["rule_enablement"]["tasks"] == 0
            and observed["rule_enablement"]["reviews"] >= 1)
    finally:
        service_b.close()

    # ------------------------------------------------------------------
    # A6c: documented cleanup degradation is honest, not HTTP 500.
    # ------------------------------------------------------------------
    tmp_c = Path(tempfile.mkdtemp(prefix="p4-a6c-"))
    service_c = lib.new_service(tmp_c)
    try:
        task = _legacy_task(service_c, tmp_c, "cleanup")
        artifact = service_c.tasks.artifacts(task["id"])[0]
        source_input = service_c.tasks.inputs(task["id"], 1)[0]
        # 1) output artifact missing (docs: file missing/partial, not 500)
        Path(artifact["path"]).unlink()
        with lib.client_for(service_c, raise_server_exceptions=False) as client:
            page = client.get(
                f"/tasks/{task['id']}/trace"
                f"?artifact_id={artifact['id']}&cell=B6")
        observed["missing_artifact"] = {
            "status_code": page.status_code,
            "business_error": "产物文件缺失" in page.text,
            "unhandled": page.status_code >= 500,
        }
        checks["missing_artifact_honest"] = (
            page.status_code == 200 and "产物文件缺失" in page.text)

        # 2) source input missing (docs: 'file missing/partial')
        second = _legacy_task(service_c, tmp_c, "source")
        second_artifact = service_c.tasks.artifacts(second["id"])[0]
        second_input = service_c.tasks.inputs(second["id"], 1)[0]
        Path(second_input["path"]).unlink()
        with lib.client_for(service_c, raise_server_exceptions=False) as client:
            source_page = client.get(
                f"/tasks/{second['id']}/trace"
                f"?artifact_id={second_artifact['id']}&cell=B6")
        observed["missing_source"] = {
            "status_code": source_page.status_code,
            "mentions_missing": "来源文件缺失" in source_page.text,
            "mentions_partial": "部分" in source_page.text,
            "mentions_untrusted": "不可信" in source_page.text,
        }
        checks["missing_source_partial_not_tampered"] = (
            source_page.status_code == 200
            and "来源文件缺失" in source_page.text
            and "不可信" not in source_page.text)

        # 3) symlink escape: an artifact/source symlink pointing outside the
        #    runtime root must be refused by path resolution, not followed.
        symlink = _legacy_task(service_c, tmp_c, "symlink")
        symlink_artifact = service_c.tasks.artifacts(symlink["id"])[0]
        outside_artifact = tmp_c / "outside-artifact.xlsx"
        outside_artifact.write_bytes(Path(symlink_artifact["path"]).read_bytes())
        Path(symlink_artifact["path"]).unlink()
        Path(symlink_artifact["path"]).symlink_to(outside_artifact)
        with lib.client_for(service_c, raise_server_exceptions=False) as client:
            symlink_page = client.get(
                f"/tasks/{symlink['id']}/trace"
                f"?artifact_id={symlink_artifact['id']}&cell=B6")
        observed["symlink_artifact"] = {
            "status_code": symlink_page.status_code,
            "refused_out_of_bounds": (
                "越界" in symlink_page.text or "缺失" in symlink_page.text),
            "unhandled": symlink_page.status_code >= 500,
        }
        checks["artifact_symlink_escape_refused"] = (
            symlink_page.status_code == 200
            and "越界" in symlink_page.text)

        symlink_source_task = _legacy_task(service_c, tmp_c, "symsource")
        symlink_source_artifact = service_c.tasks.artifacts(
            symlink_source_task["id"])[0]
        symlink_input = service_c.tasks.inputs(symlink_source_task["id"], 1)[0]
        outside_source = tmp_c / "outside-source.xlsx"
        outside_source.write_bytes(Path(symlink_input["path"]).read_bytes())
        Path(symlink_input["path"]).unlink()
        Path(symlink_input["path"]).symlink_to(outside_source)
        with lib.client_for(service_c, raise_server_exceptions=False) as client:
            symlink_source_page = client.get(
                f"/tasks/{symlink_source_task['id']}/trace"
                f"?artifact_id={symlink_source_artifact['id']}&cell=B6")
        observed["symlink_source"] = {
            "status_code": symlink_source_page.status_code,
            "refused_out_of_bounds": "越界" in symlink_source_page.text,
            "mentions_partial": "部分" in symlink_source_page.text,
        }
        checks["source_symlink_escape_refused"] = (
            symlink_source_page.status_code == 200
            and "越界" in symlink_source_page.text)
    finally:
        service_c.close()

    payload = lib.result(
        "P4-A6", None,
        "Permissions/async-state/escaping/rule-separation/cleanup checks for "
        "the new P4 surfaces",
        classification="pass" if all(checks.values()) else "contract_violation",
        expected=(
            "New P4 routes keep the established CSRF/Origin/Host and "
            "cross-ticket boundaries with zero writes on refusal; pages never "
            "pump the provider; off/shadow are explicit refusals; model text "
            "is escaped; rule enablement is separate; cleanup degrades to an "
            "honest business error/partial chain, never 500."),
        observed={"checks": checks, "details": observed},
        verdict="PASS" if all(checks.values()) else "FAIL",
        notes=(
            "All observations use synthetic data, an isolated runtime and the "
            "committed fake provider; no real mail/model traffic. A6c deletes "
            "synthetic files only to reproduce the documented retention/"
            "cleanup situation."),
        evidence=["results/P4-A6.json"],
    )
    lib.dump(payload, "P4-A6.json")
    lib.cleanup(tmp)
    lib.cleanup(tmp_b)
    lib.cleanup(tmp_c)
    return 0 if payload["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
