"""V2 probe 08 — existing security/async/mode/rule boundaries plus the new
clear-test-data handling for offline trace runs."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_lib as lib  # noqa: E402
from probe_07_authority import prepared_task, run_registered  # noqa: E402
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

        # ---- New clear-test-data handling (preflight + reversible DB rollback)
        import hashlib
        import shutil
        from unittest.mock import patch

        runtime = Path(service.config.paths.runtime_dir)

        # Create a confirmed batch task + registered offline run for the
        # immutable-history preflight.
        service.settings.update({"ai.mode": "assisted"}, actor="v4-audit",
                                reason="V4 clear batch setup")
        calls["count"] = 0
        _, _cplan, _ckey, _cproposal, held_task = prepared_task(
            service, kit_mail(alt_description=True))
        run_registered(service, config, held_task, tmp / "clear-batch-run")

        def file_snapshot(*roots):
            files = {}
            for root in roots:
                root = Path(root)
                if not root.is_dir() or root.is_symlink():
                    continue
                for path in root.rglob("*"):
                    if path.is_file() and not path.is_symlink():
                        files[str(path)] = hashlib.sha256(
                            path.read_bytes()).hexdigest()
            return files

        def db_counts(svc):
            return {
                "tasks": svc.db.scalar("SELECT COUNT(*) FROM tasks"),
                "offline_runs": svc.db.scalar(
                    "SELECT COUNT(*) FROM offline_trace_runs"),
                "batch_tasks": svc.db.scalar(
                    "SELECT COUNT(*) FROM batch_tasks"),
                "mail": svc.db.scalar("SELECT COUNT(*) FROM mail_messages"),
            }

        def quarantine_dirs(svc):
            return sorted(p.name for p in Path(
                svc.config.paths.runtime_dir).glob(".clear-quarantine-*"))

        # Main service has a confirmed batch + registered offline run: the
        # preflight must refuse before backup/file/DB changes.
        main_roots = (Path(service.config.tasks_dir),
                      Path(service.config.mail_dir),
                      runtime / "offline-runs")
        main_before = file_snapshot(*main_roots)
        main_counts = db_counts(service)
        main_backups = sorted(p.name for p in Path(
            service.config.backups_dir).glob("cater-*.sqlite3"))
        preview = service.clear_test_data_preview()
        batch_clear_error = None
        try:
            service.clear_test_data(actor="v2-audit", confirm=True)
        except Exception as exc:  # noqa: BLE001
            batch_clear_error = f"{type(exc).__name__}: {exc}"
        main_after = file_snapshot(*main_roots)
        obs["clear_batch_preflight"] = {
            "preview_batch_task_count": preview.get("batch_task_count"),
            "preview_blockers": preview.get("blockers"),
            "error": batch_clear_error,
            "files_unchanged": main_before == main_after,
            "db_unchanged": main_counts == db_counts(service),
            "no_quarantine": not quarantine_dirs(service),
            "no_new_backup": sorted(p.name for p in Path(
                service.config.backups_dir).glob("cater-*.sqlite3"))
            == main_backups,
        }
        checks["clear_batch_dependency_preflight_before_files"] = (
            preview.get("batch_task_count", 0) >= 1
            and any("batch_tasks" in str(item) for item in
                    preview.get("blockers") or [])
            and batch_clear_error is not None
            and "batch_tasks" in batch_clear_error
            and main_before == main_after
            and main_counts == db_counts(service)
            and not quarantine_dirs(service)
            and sorted(p.name for p in Path(
                service.config.backups_dir).glob("cater-*.sqlite3"))
            == main_backups)

        # Supported non-batch clear succeeds with a backup and no quarantine.
        baseline = lib.new_service(tmp / "clear-baseline")
        try:
            baseline.submit_offline_sources(
                sender="tester@example.com", kind="parts", destination="多哥",
                source_paths=[lib.parts_workbook(tmp / "baseline.xlsx", [
                    ("SYN-V4-BASE", 1, 1, "US", 1, 1, "8414809090")],
                    invoice_no="SYN-V4-BASELINE")])
            baseline_counts = db_counts(baseline)
            baseline_cleared = baseline.clear_test_data(
                actor="v2-audit", confirm=True)
            obs["clear_nonbatch_success"] = {
                "tasks_before": baseline_counts["tasks"],
                "tasks_after": baseline.db.scalar(
                    "SELECT COUNT(*) FROM tasks"),
                "backup": baseline_cleared.get("safety_backup"),
                "quarantine": quarantine_dirs(baseline),
                "task_dirs": len(list(Path(baseline.config.tasks_dir).iterdir()))
                if Path(baseline.config.tasks_dir).is_dir() else 0,
            }
            baseline_ok = (
                baseline_counts["tasks"] > 0
                and obs["clear_nonbatch_success"]["tasks_after"] == 0
                and obs["clear_nonbatch_success"]["task_dirs"] == 0
                and Path(str(obs["clear_nonbatch_success"]["backup"])).is_file()
                and not obs["clear_nonbatch_success"]["quarantine"])
        except Exception as exc:  # noqa: BLE001
            obs["clear_nonbatch_success"] = {
                "error": f"{type(exc).__name__}: {exc}"}
            baseline_ok = False
        finally:
            baseline.close()
        checks["clear_nonbatch_success"] = baseline_ok

        # A real DB constraint failure after quarantine must restore every
        # original file hash and leave no quarantine.
        dbfail = lib.new_service(tmp / "clear-dbfail")
        try:
            dbfail.submit_offline_sources(
                sender="tester@example.com", kind="parts", destination="多哥",
                source_paths=[lib.parts_workbook(tmp / "dbfail.xlsx", [
                    ("SYN-V4-DBFAIL", 1, 1, "US", 1, 1, "8414809090")],
                    invoice_no="SYN-V4-DBFAIL")])
            dbfail_roots = (Path(dbfail.config.tasks_dir),
                            Path(dbfail.config.mail_dir),
                            Path(dbfail.config.paths.runtime_dir)
                            / "offline-runs")
            dbfail_before = file_snapshot(*dbfail_roots)
            dbfail_counts = db_counts(dbfail)
            dbfail.db.execute(
                "CREATE TRIGGER p4_v4_clear_fail BEFORE DELETE ON tasks "
                "BEGIN SELECT RAISE(ABORT, 'forced v4 clear DB failure'); END")
            dbfail_error = None
            try:
                dbfail.clear_test_data(actor="v2-audit", confirm=True)
            except Exception as exc:  # noqa: BLE001
                dbfail_error = f"{type(exc).__name__}: {exc}"
            finally:
                dbfail.db.execute("DROP TRIGGER p4_v4_clear_fail")
            obs["clear_db_failure_rollback"] = {
                "error": dbfail_error,
                "files_unchanged": dbfail_before == file_snapshot(*dbfail_roots),
                "db_unchanged": dbfail_counts == db_counts(dbfail),
                "quarantine": quarantine_dirs(dbfail),
            }
            checks["clear_db_failure_restores_originals"] = (
                dbfail_error is not None
                and "forced v4 clear DB failure" in dbfail_error
                and obs["clear_db_failure_rollback"]["files_unchanged"]
                and obs["clear_db_failure_rollback"]["db_unchanged"]
                and not obs["clear_db_failure_rollback"]["quarantine"])
        finally:
            dbfail.close()

        # Partial move failure + a restore failure: originals must survive and
        # every unrestored item must be retained/reported.
        quarantine_svc = lib.new_service(tmp / "clear-quarantine")
        try:
            for index in (1, 2, 3):
                quarantine_svc.submit_offline_sources(
                    sender="tester@example.com", kind="parts",
                    destination="多哥",
                    source_paths=[lib.parts_workbook(
                        tmp / f"q{index}.xlsx", [
                            (f"SYN-V4-Q{index}", 1, 1, "US", 1, 1,
                             "8414809090")], invoice_no=f"SYN-V4-Q{index}")])
            q_roots = (Path(quarantine_svc.config.tasks_dir),
                       Path(quarantine_svc.config.mail_dir),
                       Path(quarantine_svc.config.paths.runtime_dir)
                       / "offline-runs")
            q_before = file_snapshot(*q_roots)
            q_counts = db_counts(quarantine_svc)
            real_replace = __import__("os").replace
            calls = {"move": 0, "restore": 0}

            def fake_replace(src, dst):
                source = Path(src)
                target = Path(dst)
                src_q = ".clear-quarantine-" in str(source)
                dst_q = ".clear-quarantine-" in str(target)
                if dst_q and not src_q:
                    calls["move"] += 1
                    if calls["move"] == 2:
                        raise OSError("synthetic mid-root move failure")
                    return real_replace(src, dst)
                if src_q and not dst_q:
                    calls["restore"] += 1
                    raise OSError("synthetic restore conflict")
                return real_replace(src, dst)

            q_error = None
            with patch("cater.app.application.os.replace",
                       side_effect=fake_replace):
                try:
                    quarantine_svc.clear_test_data(
                        actor="v2-audit", confirm=True)
                except Exception as exc:  # noqa: BLE001
                    q_error = f"{type(exc).__name__}: {exc}"
            q_after = file_snapshot(*q_roots)
            q_dirs = quarantine_dirs(quarantine_svc)
            q_retained_elsewhere = []
            for item in q_dirs:
                root = Path(quarantine_svc.config.paths.runtime_dir) / item
                q_retained_elsewhere.extend(
                    str(p) for p in root.rglob("*") if p.is_file())
            obs["clear_quarantine_failure"] = {
                "error": q_error,
                "calls": calls,
                "files_unchanged": q_before == q_after,
                "db_unchanged": q_counts == db_counts(quarantine_svc),
                "quarantine_dirs": q_dirs,
                "retained_files": q_retained_elsewhere,
                "missing_originals": sorted(set(q_before) - set(q_after)),
            }
            checks["clear_quarantine_restore_failure_preserves_originals"] = (
                q_error is not None
                and q_before == q_after
                and q_counts == db_counts(quarantine_svc)
                and not obs["clear_quarantine_failure"]["missing_originals"]
                and bool(q_dirs or not obs[
                    "clear_quarantine_failure"]["retained_files"]))
        finally:
            quarantine_svc.close()

        # Symlinked catalog is refused without batch tasks and does not delete
        # anything outside the runtime.
        symlink_svc = lib.new_service(tmp / "clear-symlink")
        try:
            symlink_svc.submit_offline_sources(
                sender="tester@example.com", kind="parts", destination="多哥",
                source_paths=[lib.parts_workbook(tmp / "symlink.xlsx", [
                    ("SYN-V4-SYM", 1, 1, "US", 1, 1, "8414809090")],
                    invoice_no="SYN-V4-SYM")])
            sym_runtime = Path(symlink_svc.config.paths.runtime_dir)
            outside = tmp / "outside-v4-symlink"
            outside.mkdir()
            (outside / "keep.txt").write_text("outside", encoding="utf-8")
            catalog = sym_runtime / "offline-runs"
            if catalog.exists():
                shutil.rmtree(catalog)
            catalog.symlink_to(outside, target_is_directory=True)
            sym_root = (Path(symlink_svc.config.tasks_dir),
                        Path(symlink_svc.config.mail_dir))
            sym_before = file_snapshot(*sym_root)
            sym_counts = db_counts(symlink_svc)
            symlink_error = None
            try:
                symlink_svc.clear_test_data(actor="v2-audit", confirm=True)
            except Exception as exc:  # noqa: BLE001
                symlink_error = f"{type(exc).__name__}: {exc}"
            obs["clear_symlink_refusal"] = {
                "error": symlink_error,
                "outside_preserved": (outside / "keep.txt").is_file(),
                "files_unchanged": sym_before == file_snapshot(*sym_root),
                "db_unchanged": sym_counts == db_counts(symlink_svc),
                "quarantine": quarantine_dirs(symlink_svc),
            }
            checks["clear_symlink_refused_without_deletion"] = (
                symlink_error is not None
                and "符号链接" in symlink_error
                and obs["clear_symlink_refusal"]["outside_preserved"]
                and obs["clear_symlink_refusal"]["files_unchanged"]
                and obs["clear_symlink_refusal"]["db_unchanged"]
                and not obs["clear_symlink_refusal"]["quarantine"])
        finally:
            symlink_svc.close()
    finally:
        service.close()

    payload = lib.result(
        "V4-08", "Security/async/rule boundaries and clear-data preflight/rollback",
        "existing-boundaries/V2-F",
        expected=(
            "Pages do not pump; off/shadow refuse with zero writes; CSRF/"
            "Origin/Host and cross-ticket denial hold; model text is escaped; "
            "rule enablement is separate; missing files degrade honestly; "
            "clear-test-data refuses immutable batch dependencies before any "
            "backup/file/DB change; nonbatch clear succeeds with backup; forced "
            "DB failure restores every file/tree/hash and leaves no quarantine; "
            "partial move plus restore failure preserves originals; symlink "
            "refusal deletes nothing."),
        observations=obs, checks=checks, required=list(checks))
    lib.emit(payload)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
