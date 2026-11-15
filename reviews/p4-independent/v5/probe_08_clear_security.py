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

        # ---- Clear preflight, restoration, and lossless retained recovery
        import hashlib
        import json
        import shutil
        from unittest.mock import patch

        runtime = Path(service.config.paths.runtime_dir)

        service.settings.update({"ai.mode": "assisted"}, actor="v5-audit",
                                reason="V5 clear batch setup")
        calls["count"] = 0
        _, _cplan, _ckey, _cproposal, held_task = prepared_task(service)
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
            return sorted(p for p in Path(
                svc.config.paths.runtime_dir).glob(".clear-quarantine-*")
                if p.is_dir())

        def roots(svc):
            return (Path(svc.config.tasks_dir), Path(svc.config.mail_dir),
                    Path(svc.config.paths.runtime_dir) / "offline-runs")

        def make_legacy(name, count=2):
            svc = lib.new_service(tmp / name)
            for index in range(1, count + 1):
                svc.submit_offline_sources(
                    sender="tester@example.com", kind="parts",
                    destination="多哥",
                    source_paths=[lib.parts_workbook(
                        tmp / f"{name}-{index}.xlsx", [
                            (f"SYN-V5-{name}-{index}", 1, 1, "US", 1, 1,
                             "8414809090")], invoice_no=f"SYN-V5-{name}-{index}")])
            return svc

        def manifest_for(svc):
            dirs = quarantine_dirs(svc)
            if not dirs:
                return None, None
            path = dirs[0] / "recovery-manifest.json"
            if not path.is_file():
                return dirs[0], None
            return dirs[0], json.loads(path.read_text(encoding="utf-8"))

        # 1) Batch dependency preflight before any backup/file/DB mutation.
        main_before = file_snapshot(*roots(service))
        main_counts = db_counts(service)
        main_backups = sorted(p.name for p in Path(
            service.config.backups_dir).glob("cater-*.sqlite3"))
        preview = service.clear_test_data_preview()
        batch_clear_error = None
        try:
            service.clear_test_data(actor="v5-audit", confirm=True)
        except Exception as exc:  # noqa: BLE001
            batch_clear_error = f"{type(exc).__name__}: {exc}"
        obs["clear_batch_preflight"] = {
            "preview_batch_task_count": preview.get("batch_task_count"),
            "preview_blockers": preview.get("blockers"),
            "error": batch_clear_error,
            "files_unchanged": main_before == file_snapshot(*roots(service)),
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
            and main_before == file_snapshot(*roots(service))
            and main_counts == db_counts(service)
            and not quarantine_dirs(service)
            and sorted(p.name for p in Path(
                service.config.backups_dir).glob("cater-*.sqlite3"))
            == main_backups)

        # 2) Supported non-batch success remains successful with a backup.
        baseline = make_legacy("clear-baseline")
        try:
            before_counts = db_counts(baseline)
            cleared = baseline.clear_test_data(actor="v5-audit", confirm=True)
            obs["clear_nonbatch_success"] = {
                "tasks_before": before_counts["tasks"],
                "tasks_after": baseline.db.scalar(
                    "SELECT COUNT(*) FROM tasks"),
                "backup": cleared.get("safety_backup"),
                "quarantine": [str(p) for p in quarantine_dirs(baseline)],
                "task_dirs": len(list(Path(
                    baseline.config.tasks_dir).iterdir()))
                if Path(baseline.config.tasks_dir).is_dir() else 0,
            }
            baseline_ok = (
                before_counts["tasks"] > 0
                and obs["clear_nonbatch_success"]["tasks_after"] == 0
                and obs["clear_nonbatch_success"]["task_dirs"] == 0
                and Path(str(obs["clear_nonbatch_success"]["backup"])).is_file()
                and not obs["clear_nonbatch_success"]["quarantine"])
        finally:
            baseline.close()
        checks["clear_nonbatch_success"] = baseline_ok

        # 3) Real DB constraint failure: restore all originals, no quarantine.
        dbfail = make_legacy("clear-dbfail")
        try:
            dbfail_roots = roots(dbfail)
            dbfail_before = file_snapshot(*dbfail_roots)
            dbfail_counts = db_counts(dbfail)
            dbfail.db.execute(
                "CREATE TRIGGER p4_v5_clear_fail BEFORE DELETE ON tasks "
                "BEGIN SELECT RAISE(ABORT, 'forced v5 clear DB failure'); END")
            dbfail_error = None
            try:
                dbfail.clear_test_data(actor="v5-audit", confirm=True)
            except Exception as exc:  # noqa: BLE001
                dbfail_error = f"{type(exc).__name__}: {exc}"
            finally:
                dbfail.db.execute("DROP TRIGGER p4_v5_clear_fail")
            obs["clear_db_failure_rollback"] = {
                "error": dbfail_error,
                "files_unchanged": dbfail_before == file_snapshot(*dbfail_roots),
                "db_unchanged": dbfail_counts == db_counts(dbfail),
                "quarantine": [str(p) for p in quarantine_dirs(dbfail)],
            }
            checks["clear_db_failure_restores_originals"] = (
                dbfail_error is not None
                and "forced v5 clear DB failure" in dbfail_error
                and "全部" in dbfail_error and "恢复" in dbfail_error
                and obs["clear_db_failure_rollback"]["files_unchanged"]
                and obs["clear_db_failure_rollback"]["db_unchanged"]
                and not obs["clear_db_failure_rollback"]["quarantine"])
        finally:
            dbfail.close()

        # 4) Transient move failure (restore succeeds): all originals restored,
        # no quarantine, no lost bytes.
        transient = make_legacy("clear-transient")
        try:
            t_roots = roots(transient)
            t_before = file_snapshot(*t_roots)
            t_counts = db_counts(transient)
            real_replace = __import__("os").replace
            calls = {"move": 0}

            def fail_second_move(src, dst):
                if ".clear-quarantine-" in str(dst) \
                        and ".clear-quarantine-" not in str(src):
                    calls["move"] += 1
                    if calls["move"] == 2:
                        raise OSError("synthetic transient move failure")
                return real_replace(src, dst)

            t_error = None
            with patch("cater.app.application.os.replace",
                       side_effect=fail_second_move):
                try:
                    transient.clear_test_data(actor="v5-audit", confirm=True)
                except Exception as exc:  # noqa: BLE001
                    t_error = f"{type(exc).__name__}: {exc}"
            obs["clear_transient_restore"] = {
                "error": t_error, "moves": calls["move"],
                "files_unchanged": t_before == file_snapshot(*t_roots),
                "db_unchanged": t_counts == db_counts(transient),
                "quarantine": [str(p) for p in quarantine_dirs(transient)],
            }
            checks["clear_transient_failure_restores_all"] = (
                t_error is not None and "全部" in t_error
                and "恢复" in t_error
                and obs["clear_transient_restore"]["files_unchanged"]
                and obs["clear_transient_restore"]["db_unchanged"]
                and not obs["clear_transient_restore"]["quarantine"])
        finally:
            transient.close()

        # 4b) Later-root partial move (tasks root moved, mail root fails):
        # every moved task file is restored even though the later root failed.
        later = make_legacy("clear-later-root")
        try:
            l_roots = roots(later)
            l_before = file_snapshot(*l_roots)
            l_counts = db_counts(later)
            real_replace = __import__("os").replace

            def fail_first_mail_move(src, dst):
                if ".clear-quarantine-" in str(dst) \
                        and ".clear-quarantine-" not in str(src) \
                        and "mail" in Path(src).parts:
                    raise OSError("synthetic later-root move failure")
                return real_replace(src, dst)

            l_error = None
            with patch("cater.app.application.os.replace",
                       side_effect=fail_first_mail_move):
                try:
                    later.clear_test_data(actor="v5-audit", confirm=True)
                except Exception as exc:  # noqa: BLE001
                    l_error = f"{type(exc).__name__}: {exc}"
            obs["clear_later_root"] = {
                "error": l_error,
                "files_unchanged": l_before == file_snapshot(*l_roots),
                "db_unchanged": l_counts == db_counts(later),
                "quarantine": [str(p) for p in quarantine_dirs(later)],
            }
            checks["clear_later_root_failure_restores_all"] = (
                l_error is not None and "全部" in l_error
                and "恢复" in l_error
                and obs["clear_later_root"]["files_unchanged"]
                and obs["clear_later_root"]["db_unchanged"]
                and not obs["clear_later_root"]["quarantine"])
        finally:
            later.close()

        # 5) Persistent restore failure: retain the whole quarantine, write a
        # complete original→retained/hash manifest, DB unchanged.
        persistent = make_legacy("clear-persistent")
        try:
            p_roots = roots(persistent)
            p_before = file_snapshot(*p_roots)
            p_counts = db_counts(persistent)

            def persistent_failure(_self, moved):
                return 0, ["forced persistent restore failure"], list(moved)

            p_error = None
            persistent.db.execute(
                "CREATE TRIGGER p4_v5_persistent_fail BEFORE DELETE ON tasks "
                "BEGIN SELECT RAISE(ABORT, 'forced persistent DB failure'); END")
            with patch.object(type(persistent), "_restore_quarantine",
                              new=persistent_failure):
                try:
                    persistent.clear_test_data(actor="v5-audit", confirm=True)
                except Exception as exc:  # noqa: BLE001
                    p_error = f"{type(exc).__name__}: {exc}"
                finally:
                    persistent.db.execute(
                        "DROP TRIGGER p4_v5_persistent_fail")
            qdir, manifest = manifest_for(persistent)
            mapped = {}
            if manifest:
                for entry in manifest.get("entries") or []:
                    for item in entry.get("files") or []:
                        mapped[item["original"]] = item
            retained_hashes = {
                item["sha256"] for item in mapped.values()
                if item.get("sha256")}
            obs["clear_persistent_retained"] = {
                "error": p_error,
                "quarantine": str(qdir) if qdir else None,
                "manifest": str(qdir / "recovery-manifest.json")
                if qdir and (qdir / "recovery-manifest.json").is_file() else None,
                "entries": len((manifest or {}).get("entries") or []),
                "mapped_files": len(mapped),
                "originals": len(p_before),
                "db_unchanged": p_counts == db_counts(persistent),
                "original_paths_absent": all(
                    not Path(path).exists() for path in p_before),
                "mapped_hashes_complete": set(p_before.values())
                <= retained_hashes,
                "retained_bytes_present": all(
                    Path(item["retained"]).is_file()
                    and hashlib.sha256(Path(item["retained"]).read_bytes()).hexdigest()
                    == item["sha256"] for item in mapped.values()),
                "extra_retained_files": sorted(
                    str(p) for p in (qdir.rglob("*") if qdir else [])
                    if p.is_file()
                    and p.name != "recovery-manifest.json"
                    and str(Path(p).resolve()) not in {
                        str(Path(item["retained"]).resolve())
                        for item in mapped.values()}),
            }
            checks["clear_persistent_failure_retains_recoverable_bytes"] = (
                p_error is not None and "未恢复" in p_error
                and "恢复清单" in p_error and qdir is not None
                and manifest is not None
                and obs["clear_persistent_retained"]["mapped_files"]
                == obs["clear_persistent_retained"]["originals"]
                and obs["clear_persistent_retained"]["mapped_hashes_complete"]
                and obs["clear_persistent_retained"]["retained_bytes_present"]
                and obs["clear_persistent_retained"]["db_unchanged"]
                and obs["clear_persistent_retained"]["original_paths_absent"]
                and not obs["clear_persistent_retained"]["extra_retained_files"])
        finally:
            persistent.close()

        # 6) Concurrent conflicting source: new bytes must not be overwritten;
        # original bytes stay retained and mapped.
        conflict = make_legacy("clear-conflict")
        try:
            c_roots = roots(conflict)
            c_before = file_snapshot(*c_roots)
            c_counts = db_counts(conflict)
            conflict_bytes = b"CONCURRENT-NEW-BYTES-DO-NOT-OVERWRITE"

            def conflict_failure(_self, moved):
                source, target = moved[0]
                Path(source).parent.mkdir(parents=True, exist_ok=True)
                Path(source).write_bytes(conflict_bytes)
                return 0, ["concurrent source path exists"], list(moved)

            c_error = None
            conflict.db.execute(
                "CREATE TRIGGER p4_v5_conflict_fail BEFORE DELETE ON tasks "
                "BEGIN SELECT RAISE(ABORT, 'forced conflict DB failure'); END")
            with patch.object(type(conflict), "_restore_quarantine",
                              new=conflict_failure):
                try:
                    conflict.clear_test_data(actor="v5-audit", confirm=True)
                except Exception as exc:  # noqa: BLE001
                    c_error = f"{type(exc).__name__}: {exc}"
                finally:
                    conflict.db.execute(
                        "DROP TRIGGER p4_v5_conflict_fail")
            c_qdir, c_manifest = manifest_for(conflict)
            c_mapped = {}
            if c_manifest:
                for entry in c_manifest.get("entries") or []:
                    for item in entry.get("files") or []:
                        c_mapped[item["original"]] = item
            # The conflict source is the first moved top-level task directory;
            # locate it from the manifest entry.
            conflict_source = None
            for entry in (c_manifest or {}).get("entries") or []:
                if entry.get("files"):
                    conflict_source = Path(entry["original"])
                    break
            obs["clear_conflict"] = {
                "error": c_error,
                "manifest": bool(c_qdir and (c_qdir / "recovery-manifest.json").is_file()),
                "conflict_source": str(conflict_source) if conflict_source else None,
                "conflict_bytes_unchanged": bool(
                    conflict_source and conflict_source.is_file()
                    and conflict_source.read_bytes() == conflict_bytes),
                "mapped_files": len(c_mapped),
                "originals": len(c_before),
                "db_unchanged": c_counts == db_counts(conflict),
            }
            checks["clear_conflict_preserves_new_bytes_and_originals"] = (
                c_error is not None and c_qdir is not None
                and obs["clear_conflict"]["manifest"]
                and obs["clear_conflict"]["conflict_bytes_unchanged"]
                and obs["clear_conflict"]["mapped_files"]
                == obs["clear_conflict"]["originals"]
                and obs["clear_conflict"]["db_unchanged"])
        finally:
            conflict.close()

        # 7) Recovery-manifest write failure: preserve raw bytes and report the
        # raw quarantine/error, without a false manifest claim.
        no_manifest = make_legacy("clear-no-manifest")
        try:
            n_roots = roots(no_manifest)
            n_before = file_snapshot(*n_roots)
            n_counts = db_counts(no_manifest)

            def no_restore(_self, moved):
                return 0, ["forced persistent restore failure"], list(moved)

            def manifest_fail(_self, _root, _moved):
                raise OSError("forced recovery-manifest write failure")

            n_error = None
            no_manifest.db.execute(
                "CREATE TRIGGER p4_v5_no_manifest_fail BEFORE DELETE ON tasks "
                "BEGIN SELECT RAISE(ABORT, 'forced no-manifest DB failure'); END")
            with patch.object(type(no_manifest), "_restore_quarantine",
                              new=no_restore), \
                    patch.object(type(no_manifest), "_write_recovery_manifest",
                                 new=manifest_fail):
                try:
                    no_manifest.clear_test_data(
                        actor="v5-audit", confirm=True)
                except Exception as exc:  # noqa: BLE001
                    n_error = f"{type(exc).__name__}: {exc}"
                finally:
                    no_manifest.db.execute(
                        "DROP TRIGGER p4_v5_no_manifest_fail")
            qdirs = quarantine_dirs(no_manifest)
            raw_files = []
            if qdirs:
                raw_files = [p for p in qdirs[0].rglob("*") if p.is_file()]
            obs["clear_manifest_failure"] = {
                "error": n_error,
                "quarantine": str(qdirs[0]) if qdirs else None,
                "raw_files": len(raw_files),
                "db_unchanged": n_counts == db_counts(no_manifest),
                "reports_manifest_failure": bool(
                    n_error and "恢复清单写入失败" in n_error),
                "no_manifest_file": all(
                    p.name != "recovery-manifest.json" for p in raw_files),
            }
            checks["clear_manifest_failure_preserves_raw_recovery"] = (
                n_error is not None and qdirs
                and obs["clear_manifest_failure"]["raw_files"] > 0
                and obs["clear_manifest_failure"]["db_unchanged"]
                and obs["clear_manifest_failure"]["reports_manifest_failure"]
                and obs["clear_manifest_failure"]["no_manifest_file"])
        finally:
            no_manifest.close()

        # 8) Symlinked catalog: refuse without deleting outside bytes.
        symlink_svc = make_legacy("clear-symlink")
        try:
            sym_runtime = Path(symlink_svc.config.paths.runtime_dir)
            outside = tmp / "outside-v5-symlink"
            outside.mkdir()
            (outside / "keep.txt").write_text("outside", encoding="utf-8")
            catalog = sym_runtime / "offline-runs"
            if catalog.exists():
                shutil.rmtree(catalog)
            catalog.symlink_to(outside, target_is_directory=True)
            sym_roots = (Path(symlink_svc.config.tasks_dir),
                         Path(symlink_svc.config.mail_dir))
            sym_before = file_snapshot(*sym_roots)
            sym_counts = db_counts(symlink_svc)
            symlink_error = None
            try:
                symlink_svc.clear_test_data(actor="v5-audit", confirm=True)
            except Exception as exc:  # noqa: BLE001
                symlink_error = f"{type(exc).__name__}: {exc}"
            obs["clear_symlink_refusal"] = {
                "error": symlink_error,
                "outside_preserved": (outside / "keep.txt").is_file(),
                "files_unchanged": sym_before == file_snapshot(*sym_roots),
                "db_unchanged": sym_counts == db_counts(symlink_svc),
                "quarantine": [str(p) for p in quarantine_dirs(symlink_svc)],
            }
            checks["clear_symlink_refused_without_deletion"] = (
                symlink_error is not None and "符号链接" in symlink_error
                and obs["clear_symlink_refusal"]["outside_preserved"]
                and obs["clear_symlink_refusal"]["files_unchanged"]
                and obs["clear_symlink_refusal"]["db_unchanged"]
                and not obs["clear_symlink_refusal"]["quarantine"])
        finally:
            symlink_svc.close()
    finally:
        service.close()

    payload = lib.result(
        "V5-08", "Security/async/rule boundaries and clear-data preflight/rollback",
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
