"""V2 probe 07 — new offline publication surface: authority boundary, manifest
truth, tamper/symlink/replay refusal, and default no-registration control."""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_lib as lib  # noqa: E402
from test_mapping_freeze import kit_mail  # noqa: E402
from test_model_jobs import _proposal_payload  # noqa: E402
from cater.app.batch_destinations import BatchDestinationService  # noqa: E402
from cater.app.batch_offline import BatchOfflineRunner  # noqa: E402
from cater.app.offline_trace import OfflineTraceError, OfflineTraceRegistry  # noqa: E402
from cater.core.model.provider import FakeModelProvider  # noqa: E402


def prepared_task(service, mail=None):
    service.settings.update({"ai.mode": "assisted"}, actor="v2-audit",
                            reason="V2 publication assisted")
    imported = service.batches.import_eml_bytes(
        mail or kit_mail(), filename="kit.eml", actor="v2-audit")
    batch_id = imported["batch"]["id"]
    plan = imported["plan"]
    key = imported["preview"]["candidates"][0]["candidate_id"]
    service.model_jobs.route_candidate(
        batch_id=batch_id, candidate_key=key, actor="v2-audit")
    service.model_jobs.pump(owner="v2-audit")
    proposal = [
        p for p in service.proposal_store.list_proposals(
            batch_id=batch_id, status="pending")
        if str(p.get("candidate_key")) == key][-1]
    service.mapping_confirm.stage_proposal(
        proposal["proposal_id"], batch_id=batch_id, plan_id=plan["id"],
        candidate_key=key, actor="v2-audit", reason="V2 publication staging")
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=plan["id"],
        fingerprint=plan["source_fingerprint"], selected=[key],
        exclusions={}, actor="v2-audit",
        staged_proposals={key: proposal["proposal_id"]})
    task_id = outcome["tasks"][0]["task_id"]
    BatchDestinationService(
        service.db, service.references, service.tasks, service.logger
    ).confirm_destinations(
        batch_id, plan_id=plan["id"],
        updates=[{"task_id": task_id, "country": "FRA",
                  "expected_revision": 0}],
        actor="v2-audit", reason="V2 publication destination",
        expected_reference_version=service.references.reference_version())
    return batch_id, plan, key, proposal, task_id


def run_registered(service, config, task_id, out_dir):
    runner = BatchOfflineRunner(config)
    try:
        return runner.run_task(task_id, out_dir, actor="v2-audit",
                               register_trace=True)
    finally:
        runner.close()


def forged_response(run, run_dir, provenance):
    artifact = run["artifacts"][0]
    return {
        "status": "ready", "kind": "parts",
        "records": [{"record_key": "SYN-P001"}],
        "issues": [], "provenance": provenance,
        "artifacts": [{
            "path": str(Path(run_dir) / artifact["relative_path"]),
            "filename": artifact["filename"],
            "sha256": artifact["sha256"],
            "size_bytes": artifact["size_bytes"],
            "template": artifact["template_key"],
            "template_sha256": artifact["template_sha256"],
        }],
        "business_identity": "SYN-KITINV-001",
        "content_hash": "forged-context-hash",
        "layout": {},
    }


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="p4v2-pub-"))
    obs: dict = {}
    checks: dict = {}
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = lib.new_service(tmp, provider=provider)
    config = service.config
    try:
        batch_id, plan, key, proposal, task_id = prepared_task(service)
        first_report = run_registered(
            service, config, task_id, tmp / "run-first")
        first_run_id = first_report["trace_registration"]["run_id"]
        first_run = service.offline_trace.get_run(
            first_run_id, task_id=task_id, version=1)
        run_dir = Path(service.config.paths.runtime_dir) / "offline-runs" / first_run_id
        obs["positive"] = {
            "run_id": first_run_id,
            "status": first_report["status"],
            "integrity": first_run["integrity_ok"],
            "state_unchanged": first_report["state_unchanged"],
        }
        checks["positive_registration_verified"] = (
            first_run["integrity_ok"] is True
            and first_report["state_unchanged"] is True)

        # ---- 1. Public CLI surface has no caller payload import.
        from cater.app.cli import build_parser
        args = build_parser().parse_args([
            "run-batch-offline", "task_x", "--output-dir", "/tmp/x",
            "--register-trace"])
        cli_fields = set(vars(args))
        suspicious = {name for name in cli_fields if any(
            token in name.lower() for token in
            ("report", "response", "provenance", "approval", "snapshot",
             "manifest", "reference"))}
        obs["cli_surface"] = {
            "register_trace": bool(getattr(args, "register_trace", False)),
            "suspicious_fields": sorted(suspicious),
        }
        checks["cli_has_no_generic_import_payload"] = (
            obs["cli_surface"]["register_trace"] and not suspicious)

        # ---- 2. In-process rich payload to _begin_execution.
        # This is a component/defence test: no public CLI path exposes it.
        forged_dir = tmp / "forged-output"
        forged_dir.mkdir()
        artifact = first_run["artifacts"][0]
        target = forged_dir / artifact["relative_path"]
        target.write_bytes((run_dir / artifact["relative_path"]).read_bytes())
        report = json.loads((run_dir / "offline_report.json").read_text(
            encoding="utf-8"))
        report["records"] = 999
        report["content_hash"] = "forged-context-hash"
        forged_report_bytes = json.dumps(
            report, ensure_ascii=False, sort_keys=True).encode("utf-8")
        (forged_dir / "offline_report.json").write_bytes(forged_report_bytes)
        fake_provenance = [{
            "record_key": "SYN-P001", "field": "unit_price",
            "value": "999999",
            "source": {"type": "fixed", "detail": "forged in-process context"},
            "row_index": 0,
        }]
        registry = OfflineTraceRegistry(
            service.db, config, service.batches, service.tasks, service.logger)
        forged_result = None
        forged_error = None
        try:
            token = registry._begin_execution(
                task_id=task_id, task_version=1, report=report,
                report_bytes=forged_report_bytes,
                response=forged_response(first_run, forged_dir,
                                         fake_provenance),
                output_dir=forged_dir,
                reference_payload=service.references.core_references(),
                reference_version=service.references.reference_version(),
                destination=service.offline_trace.destination(task_id),
                boundary_before=service.offline_trace.boundary(task_id),
                boundary_after=service.offline_trace.boundary(task_id),
                actor="in-process-caller")
            forged_result = registry.publish(token)
        except Exception as exc:  # noqa: BLE001
            forged_error = f"{type(exc).__name__}: {exc}"
        obs["forged_context"] = {
            "accepted": forged_result is not None,
            "error": forged_error,
            "run_id": forged_result.get("id") if forged_result else None,
            "catalog_provenance": [
                {"field": row["field"], "value": row["value"]}
                for row in (forged_result.get("provenance") or [])
            ] if forged_result else None,
        }
        checks["in_process_forged_context_rejected"] = (
            forged_result is None
            and "generic" not in str(forged_error or "").lower())

        # ---- 3. Same run_key with different metadata is not silently mixed.
        same_key_result = None
        same_key_error = None
        try:
            token = registry._begin_execution(
                task_id=task_id, task_version=1,
                report=first_report,
                report_bytes=(run_dir / "offline_report.json").read_bytes(),
                response=forged_response(first_run, run_dir, [{
                    "record_key": "SYN-P001", "field": "unit_price",
                    "value": "888888",
                    "source": {"type": "fixed", "detail": "changed metadata"},
                    "row_index": 0}]),
                output_dir=run_dir,
                reference_payload=service.references.core_references(),
                reference_version=service.references.reference_version(),
                destination=service.offline_trace.destination(task_id),
                boundary_before=service.offline_trace.boundary(task_id),
                boundary_after=service.offline_trace.boundary(task_id),
                actor="in-process-caller")
            same_key_result = registry.publish(token)
        except Exception as exc:  # noqa: BLE001
            same_key_error = f"{type(exc).__name__}: {exc}"
        obs["same_key_metadata"] = {
            "returned": same_key_result is not None,
            "error": same_key_error,
            "run_id": same_key_result.get("id") if same_key_result else None,
            "contains_changed_value": any(
                str(row.get("value")) == "888888"
                for row in (same_key_result.get("provenance") or []))
            if same_key_result else None,
        }
        checks["same_key_changed_metadata_explicit"] = (
            same_key_result is None
            or "888888" not in str(
                [row.get("value") for row in
                 (same_key_result or {}).get("provenance") or []]))

        # ---- 4. Changed report / artifact / reference / boundary -> zero rows.
        run_rows = service.db.scalar("SELECT COUNT(*) FROM offline_trace_runs")

        class BadReport(BatchOfflineRunner):
            def _write_report(self, out_dir, report):
                path = super()._write_report(out_dir, report)
                path.write_bytes(b'{"status":"failed"}')
                return path

        bad_report = BadReport(config)
        try:
            try:
                bad_report.run_task(task_id, tmp / "bad-report",
                                    actor="v2-audit", register_trace=True)
                bad_report_error = None
            except Exception as exc:  # noqa: BLE001
                bad_report_error = type(exc).__name__
        finally:
            bad_report.close()

        class BadArtifact(BatchOfflineRunner):
            def _write_report(self, out_dir, report):
                path = super()._write_report(out_dir, report)
                ledger = Path(out_dir) / "出口台账表体.xlsx"
                if ledger.is_file():
                    ledger.write_bytes(b"tampered")
                return path

        bad_artifact = BadArtifact(config)
        try:
            try:
                bad_artifact.run_task(task_id, tmp / "bad-artifact",
                                      actor="v2-audit", register_trace=True)
                bad_artifact_error = None
            except Exception as exc:  # noqa: BLE001
                bad_artifact_error = type(exc).__name__
        finally:
            bad_artifact.close()

        class BadReference(BatchOfflineRunner):
            def _write_report(self, out_dir, report):
                path = super()._write_report(out_dir, report)
                self.references.create_machine(
                    "V2-TAMPER", english_name="tamper", hs_code="0000000000",
                    product_name="合成", declaration="0|0|x|无|无|无|无|无|无",
                    special_rule_confirmed=False, actor="v2-audit")
                return path

        bad_reference = BadReference(config)
        try:
            try:
                bad_reference.run_task(task_id, tmp / "bad-reference",
                                       actor="v2-audit", register_trace=True)
                bad_reference_error = None
            except Exception as exc:  # noqa: BLE001
                bad_reference_error = type(exc).__name__
        finally:
            bad_reference.close()

        class BadBoundary(BatchOfflineRunner):
            def _write_report(self, out_dir, report):
                path = super()._write_report(out_dir, report)
                self.db.execute(
                    "UPDATE tasks SET status='COMPLETED' WHERE id=?", (task_id,))
                return path

        bad_boundary = BadBoundary(config)
        try:
            try:
                bad_boundary.run_task(task_id, tmp / "bad-boundary",
                                      actor="v2-audit", register_trace=True)
                bad_boundary_error = None
            except Exception as exc:  # noqa: BLE001
                bad_boundary_error = type(exc).__name__
        finally:
            bad_boundary.close()
        obs["tamper_runs"] = {
            "bad_report": bad_report_error,
            "bad_artifact": bad_artifact_error,
            "bad_reference": bad_reference_error,
            "bad_boundary": bad_boundary_error,
            "rows_before": run_rows,
            "rows_after": service.db.scalar(
                "SELECT COUNT(*) FROM offline_trace_runs"),
            "task_status_after": service.tasks.require(task_id)["status"],
        }
        checks["changed_inputs_zero_publication"] = (
            all(obs["tamper_runs"][name] for name in
                ("bad_report", "bad_artifact", "bad_reference", "bad_boundary"))
            and obs["tamper_runs"]["rows_after"] == run_rows
            and obs["tamper_runs"]["task_status_after"] == "COMPLETED")
        # Restore the synthetic task state so later trace checks are meaningful.
        service.db.execute("UPDATE tasks SET status='RECEIVED' WHERE id=?",
                           (task_id,))

        # ---- 5. Corrupt existing catalog/bytes is refused, not success.
        row = service.offline_trace.artifacts(first_run_id)[0]
        retained = run_dir / row["relative_path"]
        original_artifact = retained.read_bytes()
        retained.write_bytes(b"tampered-after-publication")
        corrupt_error = None
        try:
            run_check = service.offline_trace.get_run(
                first_run_id, task_id=task_id, version=1)
            if not run_check.get("integrity_ok"):
                corrupt_error = str(run_check.get("integrity_error"))
        except Exception as exc:  # noqa: BLE001
            corrupt_error = f"{type(exc).__name__}: {exc}"
        retained.write_bytes(original_artifact)
        # Tamper a catalog provenance row without changing row count.
        prov = service.db.fetchone(
            "SELECT id, value_json FROM offline_trace_provenance"
            " WHERE run_id=? ORDER BY id LIMIT 1", (first_run_id,))
        service.db.execute(
            "UPDATE offline_trace_provenance SET value_json=? WHERE id=?",
            ('"TAMPERED"', prov["id"]))
        prov_error = None
        try:
            run_check = service.offline_trace.get_run(
                first_run_id, task_id=task_id, version=1)
            if not run_check.get("integrity_ok"):
                prov_error = str(run_check.get("integrity_error"))
        except Exception as exc:  # noqa: BLE001
            prov_error = f"{type(exc).__name__}: {exc}"
        service.db.execute(
            "UPDATE offline_trace_provenance SET value_json=? WHERE id=?",
            (prov["value_json"], prov["id"]))
        obs["corrupt_replay"] = {
            "byte_error": corrupt_error,
            "provenance_error": prov_error,
            "restored_integrity": service.offline_trace.get_run(
                first_run_id, task_id=task_id, version=1)["integrity_ok"],
        }
        checks["corrupt_replay_refused_not_success"] = (
            corrupt_error is not None and prov_error is not None
            and obs["corrupt_replay"]["restored_integrity"] is True)

        # ---- 6. Symlinked catalog/run/report refused.
        runtime = Path(service.config.paths.runtime_dir)
        catalog = runtime / "offline-runs"
        outside = tmp / "outside-catalog"
        outside.mkdir()
        moved = runtime / "offline-runs-moved"
        catalog.rename(moved)
        catalog.symlink_to(outside, target_is_directory=True)
        root_error = None
        try:
            registry._catalog_root()
        except Exception as exc:  # noqa: BLE001
            root_error = f"{type(exc).__name__}: {exc}"
        catalog.unlink()
        moved.rename(catalog)
        # Run directory symlink
        fake_run_id = "offrun_" + "0" * 24
        fake_dir = catalog / fake_run_id
        fake_dir.symlink_to(outside, target_is_directory=True)
        run_error = None
        try:
            registry._run_dir(fake_run_id)
        except Exception as exc:  # noqa: BLE001
            run_error = f"{type(exc).__name__}: {exc}"
        fake_dir.unlink()
        # Report symlink inside a real run
        report_path = run_dir / "offline_report.json"
        report_bytes = report_path.read_bytes()
        report_path.unlink()
        outside_report = tmp / "outside-report.json"
        outside_report.write_bytes(report_bytes)
        report_path.symlink_to(outside_report)
        report_error = None
        try:
            check = service.offline_trace.verify(
                service.offline_trace._decode(dict(
                    service.db.fetchone(
                        "SELECT * FROM offline_trace_runs WHERE id=?",
                        (first_run_id,)))))
        except Exception as exc:  # noqa: BLE001
            check = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        report_error = None if check.get("ok") else check.get("error")
        report_path.unlink()
        report_path.write_bytes(report_bytes)
        obs["symlinks"] = {"catalog": root_error, "run": run_error,
                           "report": report_error}
        checks["symlink_escapes_refused"] = (
            root_error is not None and run_error is not None
            and report_error is not None)
    finally:
        service.close()

    payload = lib.result(
        "V2-07", "Offline publication authority, manifest truth, tamper and "
        "path safety", "F2-publication",
        expected=(
            "Only the runner-validated execution can publish; a caller cannot "
            "mint verified provenance through the private context API; same "
            "run_key with changed metadata is not silently mixed; changed "
            "report/artifact/reference/boundary publishes zero catalog rows; "
            "corrupt replay and symlinked catalog/run/report are refused."),
        observations=obs, checks=checks, required=list(checks),
        component=True,
        notes=("The forged-context and same-key checks use the in-process "
               "registry API as an explicitly labelled defence/component "
               "test; the public CLI has no payload import field."))
    lib.emit(payload)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
