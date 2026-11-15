"""V2 probe 08 — existing security/async/mode/rule boundaries plus the new
clear-test-data handling for offline trace runs."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_lib as lib  # noqa: E402
from probe_07_publication import prepared_task, run_registered  # noqa: E402
from test_mapping_freeze import kit_mail  # noqa: E402
from test_model_jobs import _proposal_payload  # noqa: E402
from cater.core.model.provider import FakeModelProvider, ModelProviderError  # noqa: E402
from cater.app.web.security import CSRF_FIELD  # noqa: E402


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="p4v2-sec-"))
    obs: dict = {}
    checks: dict = {}
    calls = {"count": 0}

    def handler(request):
        calls["count"] += 1
        if calls["count"] >= 2:
            raise ModelProviderError(
                '<script>alert("v2-audit")</script> provider error')
        return _proposal_payload(request)

    provider = FakeModelProvider(handler)
    service = lib.new_service(tmp, provider=provider)
    config = service.config
    try:
        service.settings.update({"ai.mode": "assisted"}, actor="v2-audit",
                                reason="V2 security assisted")
        imported = service.batches.import_eml_bytes(
            kit_mail(), filename="kit-a.eml", actor="v2-audit")
        batch_id = imported["batch"]["id"]
        plan = imported["plan"]
        key = imported["preview"]["candidates"][0]["candidate_id"]
        with lib.client_for(service) as client:
            for path in (f"/batches/{batch_id}", f"/batches/{batch_id}/review",
                         "/model-jobs", "/rules", "/settings"):
                client.get(path)
        obs["no_pump"] = {"provider_calls": len(provider.calls),
                          "model_jobs": service.db.scalar(
                              "SELECT COUNT(*) FROM model_jobs")}
        with lib.client_for(service) as client:
            token = lib.csrf(client)
            client.post(f"/batches/{batch_id}/review/analyze",
                        data={CSRF_FIELD: token, "candidate": key,
                              "plan_id": str(plan["id"]),
                              "reason": "V2 security analyze"},
                        follow_redirects=False)
        service.model_jobs.pump(owner="v2-audit")
        proposal = [
            p for p in service.proposal_store.list_proposals(
                batch_id=batch_id, status="pending")
            if str(p.get("candidate_key")) == key][-1]
        obs["proposal"] = proposal["proposal_id"]
        checks["pages_do_not_pump"] = (
            obs["no_pump"]["provider_calls"] == 0
            and obs["no_pump"]["model_jobs"] == 0)

        # Off mode: submit refused before provider/job creation.
        service.settings.update({"ai.mode": "off"}, actor="v2-audit",
                                reason="V2 off")
        before_jobs = service.db.scalar("SELECT COUNT(*) FROM model_jobs")
        with lib.client_for(service) as client:
            token = lib.csrf(client)
            off = client.post(
                f"/batches/{batch_id}/review/analyze",
                data={CSRF_FIELD: token, "candidate": key,
                      "plan_id": str(plan["id"]), "reason": "V2 off attempt"},
                follow_redirects=False)
            off_location = unquote(off.headers.get("location") or "")
        obs["off"] = {
            "status": off.status_code,
            "location_off": "ai.mode=off" in off_location,
            "jobs_before": before_jobs,
            "jobs_after": service.db.scalar("SELECT COUNT(*) FROM model_jobs"),
            "provider_calls": len(provider.calls),
            "mode": service.settings.current().ai_mode,
        }
        checks["off_refused_zero_side_effects"] = (
            obs["off"]["status"] == 303 and obs["off"]["location_off"]
            and obs["off"]["jobs_after"] == obs["off"]["jobs_before"]
            and obs["off"]["provider_calls"] == 1
            and obs["off"]["mode"] == "off")

        # Shadow: staging refused with zero stage events/tasks.
        service.settings.update({"ai.mode": "shadow"}, actor="v2-audit",
                                reason="V2 shadow")
        before_stage = service.db.scalar(
            "SELECT COUNT(*) FROM mapping_stage_events")
        with lib.client_for(service) as client:
            token = lib.csrf(client)
            shadow = client.post(
                f"/batches/{batch_id}/review/stage",
                data={CSRF_FIELD: token, "candidate": key,
                      "plan_id": str(plan["id"]),
                      "proposal_id": proposal["proposal_id"],
                      "reason": "V2 shadow stage"},
                follow_redirects=False)
            shadow_location = unquote(shadow.headers.get("location") or "")
        obs["shadow"] = {
            "status": shadow.status_code,
            "shadow_refused": "shadow" in shadow_location.lower(),
            "stage_events_before": before_stage,
            "stage_events_after": service.db.scalar(
                "SELECT COUNT(*) FROM mapping_stage_events"),
            "frozen_block": service.proposal_store.get_proposal(
                proposal["proposal_id"]).get("frozen_block") is not None,
            "tasks": service.db.scalar("SELECT COUNT(*) FROM batch_tasks"),
        }
        checks["shadow_stage_refused_zero_side_effects"] = (
            obs["shadow"]["status"] == 303 and obs["shadow"]["shadow_refused"]
            and obs["shadow"]["stage_events_after"]
            == obs["shadow"]["stage_events_before"]
            and not obs["shadow"]["frozen_block"]
            and obs["shadow"]["tasks"] == 0)

        # CSRF/Origin/Host, cross-task and escaping.
        legacy = []
        for code in ("SYN-V2-SEC-1", "SYN-V2-SEC-2"):
            task = service.submit_offline_sources(
                sender="tester@example.com", kind="parts", destination="多哥",
                source_paths=[lib.parts_workbook(
                    tmp / f"{code}.xlsx", [(code, 2, 10.5, "US", 1.5, 3.0,
                                            "8414809090")],
                    invoice_no="INV-" + code)])
            legacy.append(task)
        other_artifact = service.tasks.artifacts(legacy[1]["id"])[0]
        with lib.client_for(service) as client:
            token = lib.csrf(client)
            missing_csrf = client.post(
                f"/batches/{batch_id}/review/analyze",
                data={"candidate": key, "plan_id": str(plan["id"]),
                      "reason": "no csrf"}, follow_redirects=False)
            cross_origin = client.post(
                f"/batches/{batch_id}/review/analyze",
                data={CSRF_FIELD: token, "candidate": key,
                      "plan_id": str(plan["id"]), "reason": "cross"},
                headers={"Origin": "http://evil.example"},
                follow_redirects=False)
            bad_host = client.get("/rules", headers={"Host": "evil.example"})
            rule_csrf = client.post(
                "/rules/any/1/review", data={"action": "enable"},
                follow_redirects=False)
            cross_artifact = client.get(
                f"/tasks/{legacy[0]['id']}/trace"
                f"?artifact_id={other_artifact['id']}&cell=B6")
            cross_record = client.get(
                f"/tasks/{legacy[0]['id']}/trace?record_key=SYN-V2-SEC-2")
            mixed = client.get(
                f"/tasks/{legacy[0]['id']}/trace"
                f"?artifact_id={service.tasks.artifacts(legacy[0]['id'])[0]['id']}"
                "&cell=B6&record_key=SYN-V2-SEC-1")
        obs["security"] = {
            "missing_csrf": missing_csrf.status_code,
            "cross_origin": cross_origin.status_code,
            "bad_host": bad_host.status_code,
            "rule_csrf": rule_csrf.status_code,
            "cross_artifact": cross_artifact.status_code,
            "cross_record": cross_record.status_code,
            "mixed": mixed.status_code,
        }
        checks["csrf_origin_host_cross_ticket"] = (
            missing_csrf.status_code == 403 and cross_origin.status_code == 403
            and bad_host.status_code == 400 and rule_csrf.status_code == 403
            and cross_artifact.status_code == 404
            and cross_record.status_code == 404 and mixed.status_code == 400)

        # Model text escaping on the job that used the script-like error.
        second = service.batches.import_eml_bytes(
            kit_mail(alt_description=True), filename="kit-b.eml",
            actor="v2-audit")
        second_key = second["preview"]["candidates"][0]["candidate_id"]
        with lib.client_for(service) as client:
            token = lib.csrf(client)
            client.post(
                f"/batches/{second['batch']['id']}/review/analyze",
                data={CSRF_FIELD: token, "candidate": second_key,
                      "plan_id": str(second["plan"]["id"]),
                      "reason": "V2 escape"},
                follow_redirects=False)
        service.model_jobs.pump(owner="v2-audit")
        error_job = service.model_jobs.list_jobs(
            batch_id=second["batch"]["id"])[0]
        with lib.client_for(service) as client:
            detail = client.get(f"/model-jobs/{error_job['id']}")
            review = client.get(
                f"/batches/{second['batch']['id']}/review"
                f"?candidate={second_key}")
        obs["escaping"] = {
            "job_status": error_job["status"],
            "detail_status": detail.status_code,
            "escaped": "&lt;script&gt;" in detail.text,
            "raw_absent": '<script>alert("v2-audit")</script>' not in detail.text,
            "review_ok": review.status_code == 200,
        }
        checks["model_text_escaped"] = (
            obs["escaping"]["escaped"] and obs["escaping"]["raw_absent"])

        # Rule enablement remains a separate audited action and creates no tasks.
        from test_mapping_freeze import _rule_template
        from cater.app.registry import current_pins
        service.rule_registry.create_rule(
            rule_key="v2_security_rule", name="V2 独立规则",
            mapping_template=_rule_template(),
            applies_to={"kind": "machine", "profile": "parts_invoice_v1"},
            profile_pins=current_pins(["parts_invoice_v1"]),
            test_source={"fixture": "reviews/p4-independent/v2"},
            actor="v2-audit", role="operator", reason="V2 rule creation")
        with lib.client_for(service) as client:
            token = lib.csrf(client)
            enable = client.post(
                "/rules/v2_security_rule/1/review",
                data={CSRF_FIELD: token, "action": "enable", "confirm": "1",
                      "reason": "V2 independent rule review"},
                follow_redirects=False)
        obs["rule"] = {
            "status": enable.status_code,
            "reviews": service.db.scalar(
                "SELECT COUNT(*) FROM rule_reviews WHERE rule_key = 'v2_security_rule'"),
            "tasks": service.db.scalar("SELECT COUNT(*) FROM batch_tasks"),
        }
        checks["rule_enablement_separate"] = (
            enable.status_code == 303 and obs["rule"]["reviews"] >= 1
            and obs["rule"]["tasks"] == 0)

        # Retention degradation: a missing artifact is an honest error, not 500.
        artifact = service.tasks.artifacts(legacy[0]["id"])[0]
        Path(artifact["path"]).unlink()
        with lib.client_for(service, raise_server_exceptions=False) as client:
            missing_page = client.get(
                f"/tasks/{legacy[0]['id']}/trace"
                f"?artifact_id={artifact['id']}&cell=B6")
        obs["retention"] = {
            "status": missing_page.status_code,
            "business_error": "产物文件缺失" in missing_page.text,
            "unhandled": missing_page.status_code >= 500,
        }
        checks["missing_artifact_honest"] = (
            missing_page.status_code == 200
            and "产物文件缺失" in missing_page.text)

        # New clear-test-data handling: inventory offline runs and refuse a
        # symlinked catalog root before deleting anything.
        service.settings.update({"ai.mode": "assisted"}, actor="v2-audit",
                                reason="V2 clear setup assisted")
        calls["count"] = 0
        _, _plan, _key, _proposal, held_task = prepared_task(
            service, kit_mail(alt_description=True))
        report = run_registered(service, config, held_task, tmp / "clear-run")
        run_id = report["trace_registration"]["run_id"]
        runtime = Path(service.config.paths.runtime_dir)
        catalog = runtime / "offline-runs"
        outside = tmp / "outside-runs"
        outside.mkdir()
        (outside / "keep.txt").write_text("outside", encoding="utf-8")
        moved = runtime / "offline-runs-moved"
        catalog.rename(moved)
        catalog.symlink_to(outside, target_is_directory=True)
        symlink_clear_error = None
        try:
            service.clear_test_data(actor="v2-audit", confirm=True)
        except Exception as exc:  # noqa: BLE001
            symlink_clear_error = f"{type(exc).__name__}: {exc}"
        symlink_preserved = (outside / "keep.txt").is_file()
        catalog.unlink()
        moved.rename(catalog)
        confirm_error = None
        try:
            service.clear_test_data(actor="v2-audit", confirm=False)
        except Exception as exc:  # noqa: BLE001
            confirm_error = f"{type(exc).__name__}: {exc}"
        clear_error = None
        cleared = None
        try:
            cleared = service.clear_test_data(actor="v2-audit", confirm=True)
        except Exception as exc:  # noqa: BLE001
            clear_error = f"{type(exc).__name__}: {exc}"
        obs["clear"] = {
            "symlink_error": symlink_clear_error,
            "symlink_preserved": symlink_preserved,
            "confirm_error": confirm_error,
            "clear_error": clear_error,
            "backup": (cleared or {}).get("safety_backup"),
            "offline_rows_after": service.db.scalar(
                "SELECT COUNT(*) FROM offline_trace_runs"),
            "task_rows_after": service.db.scalar(
                "SELECT COUNT(*) FROM tasks"),
            "task_dirs_after": len(list(
                Path(service.config.tasks_dir).iterdir()))
            if Path(service.config.tasks_dir).is_dir() else 0,
            "offline_dirs_after": sorted(
                p.name for p in catalog.iterdir()) if catalog.is_dir() else [],
            "offline_paths_removed": (cleared or {}).get(
                "offline_paths_removed"),
            "run_was_present": run_id.startswith("offrun_"),
        }
        # Baseline: a runtime without batch tasks clears successfully.
        baseline = lib.new_service(tmp / "baseline-clear")
        try:
            baseline.submit_offline_sources(
                sender="tester@example.com", kind="parts", destination="多哥",
                source_paths=[lib.parts_workbook(tmp / "baseline.xlsx", [
                    ("SYN-V2-BASE", 1, 1, "US", 1, 1, "8414809090")],
                    invoice_no="SYN-V2-BASELINE")])
            baseline_cleared = baseline.clear_test_data(
                actor="v2-audit", confirm=True)
            obs["clear_baseline"] = {
                "tasks_after": baseline.db.scalar(
                    "SELECT COUNT(*) FROM tasks"),
                "backup": baseline_cleared.get("safety_backup"),
            }
            baseline_ok = (obs["clear_baseline"]["tasks_after"] == 0
                           and Path(str(obs["clear_baseline"]["backup"])).is_file())
        except Exception as exc:  # noqa: BLE001
            obs["clear_baseline"] = {"error": f"{type(exc).__name__}: {exc}"}
            baseline_ok = False
        finally:
            baseline.close()
        checks["clear_test_data_guard_refuses_symlink_and_unconfirmed"] = (
            symlink_clear_error is not None and symlink_preserved
            and confirm_error is not None)
        checks["clear_test_data_offline_rows_files_consistent"] = (
            clear_error is None
            and obs["clear"]["offline_rows_after"] == 0
            and obs["clear"]["task_rows_after"] == 0
            and obs["clear"]["task_dirs_after"] == 0
            and obs["clear"]["offline_dirs_after"] == []
            and int(obs["clear"]["offline_paths_removed"] or 0) >= 1
            and Path(str(obs["clear"]["backup"])).is_file())
        checks["clear_baseline_without_batch_tasks"] = baseline_ok
    finally:
        service.close()

    payload = lib.result(
        "V2-08", "Security/async/mode/rule boundaries and clear-data handling",
        "existing-boundaries",
        expected=(
            "Pages do not pump; off/shadow refuse with zero writes; CSRF/"
            "Origin/Host and cross-ticket denial hold; model text is escaped; "
            "rule enablement is separate; missing files degrade honestly; "
            "clear-test-data refuses symlinked offline-runs and a missing "
            "confirmation, then removes offline rows/files with a backup."),
        observations=obs, checks=checks, required=list(checks))
    lib.emit(payload)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
