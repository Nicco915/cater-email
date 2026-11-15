"""V4 probe 07 — publication authority, capability replay, tamper and paths."""
from __future__ import annotations

import copy
import hashlib
import json
import secrets
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_lib as lib  # noqa: E402
from test_mapping_freeze import kit_mail  # noqa: E402
from test_model_jobs import _proposal_payload  # noqa: E402
from cater.app.batch_destinations import BatchDestinationService  # noqa: E402
from cater.app.batch_offline import BatchOfflineRunner  # noqa: E402
from cater.app.errors import ValidationError  # noqa: E402
from cater.app.offline_trace import (OfflineTraceError,  # noqa: E402
                                      OfflineTraceRegistry, _RunnerExecution)
from cater.core.model.provider import FakeModelProvider  # noqa: E402


def prepared_task(service, mail=None):
    service.settings.update({"ai.mode": "assisted"}, actor="v4-audit",
                            reason="V4 authority setup")
    imported = service.batches.import_eml_bytes(
        mail or kit_mail(), filename="kit.eml", actor="v4-audit")
    batch_id = imported["batch"]["id"]
    plan = imported["plan"]
    key = imported["preview"]["candidates"][0]["candidate_id"]
    service.model_jobs.route_candidate(
        batch_id=batch_id, candidate_key=key, actor="v4-audit")
    service.model_jobs.pump(owner="v4-audit")
    proposal = [
        p for p in service.proposal_store.list_proposals(
            batch_id=batch_id, status="pending")
        if str(p.get("candidate_key")) == key][-1]
    service.mapping_confirm.stage_proposal(
        proposal["proposal_id"], batch_id=batch_id, plan_id=plan["id"],
        candidate_key=key, actor="v4-audit", reason="V4 authority staging")
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=plan["id"],
        fingerprint=plan["source_fingerprint"], selected=[key],
        exclusions={}, actor="v4-audit",
        staged_proposals={key: proposal["proposal_id"]})
    task_id = outcome["tasks"][0]["task_id"]
    BatchDestinationService(
        service.db, service.references, service.tasks, service.logger
    ).confirm_destinations(
        batch_id, plan_id=plan["id"],
        updates=[{"task_id": task_id, "country": "FRA",
                  "expected_revision": 0}],
        actor="v4-audit", reason="V4 authority destination",
        expected_reference_version=service.references.reference_version())
    return batch_id, plan, key, proposal, task_id


def run_registered(service, config, task_id, out_dir):
    runner = BatchOfflineRunner(config)
    try:
        return runner.run_task(task_id, out_dir, actor="v4-audit",
                               register_trace=True)
    finally:
        runner.close()


def forge_data(service, run, run_dir, tmp: Path):
    artifact = run["artifacts"][0]
    forged_dir = tmp / "forged-output"
    forged_dir.mkdir(exist_ok=True)
    (forged_dir / artifact["relative_path"]).write_bytes(
        (run_dir / artifact["relative_path"]).read_bytes())
    report = json.loads((run_dir / "offline_report.json").read_text(
        encoding="utf-8"))
    report["records"] = 999
    report["content_hash"] = "forged-context"
    report["finished_at"] = "2099-01-01T00:00:00Z"
    report_bytes = json.dumps(report, ensure_ascii=False,
                              sort_keys=True).encode("utf-8")
    (forged_dir / "offline_report.json").write_bytes(report_bytes)
    response = {
        "status": "ready", "kind": "parts",
        "records": [{"record_key": "SYN-P001"}], "issues": [],
        "provenance": [{
            "record_key": "SYN-P001", "field": "unit_price",
            "value": "999999",
            "source": {"type": "fixed", "detail": "forged context"},
            "row_index": 0}],
        "artifacts": [{
            "path": str(forged_dir / artifact["relative_path"]),
            "filename": artifact["filename"],
            "sha256": artifact["sha256"],
            "size_bytes": artifact["size_bytes"],
            "template": artifact["template_key"],
            "template_sha256": artifact["template_sha256"],
        }],
        "business_identity": "SYN-KITINV-001",
        "content_hash": "forged-context", "layout": {},
    }
    return forged_dir, report, report_bytes, response


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="p4v4-auth-"))
    obs: dict = {}
    checks: dict = {}
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = lib.new_service(tmp, provider=provider)
    config = service.config
    try:
        batch_id, plan, key, proposal, task_id = prepared_task(service)
        first = run_registered(service, config, task_id, tmp / "run-first")
        first_id = first["trace_registration"]["run_id"]
        first_run = service.offline_trace.get_run(
            first_id, task_id=task_id, version=1)
        run_dir = (Path(service.config.paths.runtime_dir)
                   / "offline-runs" / first_id)
        obs["positive"] = {
            "run_id": first_id, "status": first["status"],
            "integrity": first_run["integrity_ok"],
            "state_unchanged": first["state_unchanged"],
        }
        checks["positive_cli_registration_verified"] = (
            first_run["integrity_ok"] is True
            and first["state_unchanged"] is True)

        # Same run_key with changed normalized provenance/checks/layout must
        # be refused, never silently reuse the old success.
        same_key_error = None
        same_key_result = None
        before_rows = service.db.scalar(
            "SELECT COUNT(*) FROM offline_trace_runs")
        same_report_bytes = (run_dir / "offline_report.json").read_bytes()
        same_report = json.loads(same_report_bytes.decode("utf-8"))
        same_artifact = first_run["artifacts"][0]
        changed_response = {
            "status": "ready", "kind": "parts",
            "records": [{"record_key": "SYN-P001"}], "issues": [],
            "provenance": [{
                "record_key": "SYN-P001", "field": "unit_price",
                "value": "888888",
                "source": {"type": "fixed", "detail": "changed same-key truth"},
                "row_index": 0}],
            "artifacts": [{
                "path": str(run_dir / same_artifact["relative_path"]),
                "filename": same_artifact["filename"],
                "sha256": same_artifact["sha256"],
                "size_bytes": same_artifact["size_bytes"],
                "template": same_artifact["template_key"],
                "template_sha256": same_artifact["template_sha256"],
            }],
            "business_identity": "SYN-KITINV-001",
            "content_hash": same_report.get("content_hash"), "layout": {},
        }
        try:
            capability = _RunnerExecution(
                session=service.offline_trace._open_runner_session(),
                token=secrets.token_hex(32), task_id=task_id,
                task_version=1, report=same_report,
                report_bytes=same_report_bytes, normalized=changed_response,
                output_dir=run_dir,
                reference_payload=service.references.core_references(),
                reference_version=service.references.reference_version(),
                destination=service.offline_trace.destination(task_id),
                boundary_before=service.offline_trace.boundary(task_id),
                boundary_after=service.offline_trace.boundary(task_id),
                actor="same-key-forger")
            same_key_result = service.offline_trace.publish(capability)
        except Exception as exc:  # noqa: BLE001
            same_key_error = f"{type(exc).__name__}: {exc}"
        after_rows = service.db.scalar(
            "SELECT COUNT(*) FROM offline_trace_runs")
        obs["same_key_changed_truth"] = {
            "accepted": same_key_result is not None,
            "error": same_key_error,
            "run_id": same_key_result.get("id") if same_key_result else None,
            "contains_changed_value": any(
                str(row.get("value")) == "888888"
                for row in (same_key_result or {}).get("provenance") or []),
            "rows_before": before_rows, "rows_after": after_rows,
        }
        checks["same_key_changed_truth_rejected"] = (
            same_key_result is None and after_rows == before_rows
            and same_key_error is not None)

        # Public CLI has no caller rich payload; object/non-capability rejected.
        from cater.app.cli import build_parser
        args = build_parser().parse_args([
            "run-batch-offline", "task_x", "--output-dir", "/tmp/x",
            "--register-trace"])
        fields = set(vars(args))
        suspicious = {name for name in fields if any(
            word in name.lower() for word in
            ("report", "response", "provenance", "approval", "manifest"))}
        object_errors = []
        for action in (lambda: service.offline_trace.publish(object()),
                       lambda: service.offline_trace._validate_capability(
                           object())):
            try:
                action()
                object_errors.append("accepted")
            except Exception as exc:  # noqa: BLE001
                object_errors.append(type(exc).__name__)
        obs["public_surface"] = {
            "register_trace": bool(getattr(args, "register_trace", False)),
            "suspicious_fields": sorted(suspicious),
            "has_begin_execution": hasattr(
                service.offline_trace, "_begin_execution"),
            "object_publish": object_errors[0],
            "object_validate": object_errors[1],
        }
        checks["no_public_payload_minting"] = (
            obs["public_surface"]["register_trace"]
            and not suspicious
            and not obs["public_surface"]["has_begin_execution"]
            and obs["public_surface"]["object_publish"] != "accepted"
            and obs["public_surface"]["object_validate"] != "accepted")

        # New ordinary path lead 1: freely opened session + importable dataclass
        # with forged but self-consistent response/provenance.
        forged_dir, report, report_bytes, response = forge_data(
            service, first_run, run_dir, tmp)
        registry = service.offline_trace
        before_rows = service.db.scalar(
            "SELECT COUNT(*) FROM offline_trace_runs")
        forged_error = None
        forged_result = None
        try:
            session = registry._open_runner_session()
            capability = _RunnerExecution(
                session=session, token=secrets.token_hex(32),
                task_id=task_id, task_version=1, report=report,
                report_bytes=report_bytes, normalized=response,
                output_dir=forged_dir,
                reference_payload=service.references.core_references(),
                reference_version=service.references.reference_version(),
                destination=registry.destination(task_id),
                boundary_before=registry.boundary(task_id),
                boundary_after=registry.boundary(task_id), actor="forger")
            forged_result = registry.publish(capability)
        except Exception as exc:  # noqa: BLE001
            forged_error = f"{type(exc).__name__}: {exc}"
        after_rows = service.db.scalar(
            "SELECT COUNT(*) FROM offline_trace_runs")
        obs["session_dataclass_forgery"] = {
            "accepted": forged_result is not None,
            "error": forged_error,
            "run_id": forged_result.get("id") if forged_result else None,
            "rows_before": before_rows, "rows_after": after_rows,
            "provenance": [
                (row.get("field"), row.get("value"))
                for row in (forged_result or {}).get("provenance") or []],
        }
        checks["session_dataclass_forgery_rejected"] = (
            forged_result is None and after_rows == before_rows)

        # Runner convenience factory without actual core execution.
        factory_result = None
        factory_error = None
        try:
            runner = BatchOfflineRunner(config)
            try:
                registry2 = runner.trace_registry
                runner._trace_session = registry2._open_runner_session()
                capability = runner._execution_capability(
                    task_id=task_id, task_version=1, report=report,
                    report_bytes=report_bytes, normalized=response,
                    output_dir=forged_dir,
                    reference_payload=service.references.core_references(),
                    reference_version=service.references.reference_version(),
                    destination=registry2.destination(task_id),
                    boundary_before=registry2.boundary(task_id),
                    boundary_after=registry2.boundary(task_id),
                    actor="factory-forger")
                factory_result = registry2.publish(capability)
            finally:
                runner.close()
        except Exception as exc:  # noqa: BLE001
            factory_error = f"{type(exc).__name__}: {exc}"
        obs["runner_factory_forgery"] = {
            "accepted": factory_result is not None,
            "error": factory_error,
            "run_id": factory_result.get("id") if factory_result else None,
        }
        checks["runner_factory_forgery_rejected"] = factory_result is None

        # Same-token altered capability must not return an old success.
        class RecordingRunner(BatchOfflineRunner):
            captured = None

            def _execution_capability(self, **actual):
                capability = super()._execution_capability(**actual)
                self.captured = capability
                return capability

        same_token_error = None
        same_token_result = None
        replay_runner = RecordingRunner(config)
        try:
            replay_report = replay_runner.run_task(
                task_id, tmp / "run-replay", actor="v4-audit",
                register_trace=True)
            capability = replay_runner.captured
            assert capability is not None
            # Mutate the already-completed capability in ordinary dataclass
            # fields; its token was consumed by the successful publication.
            capability.task_id = "task_other"
            if isinstance(capability.normalized, dict):
                capability.normalized["provenance"][0]["value"] = "777777"
            capability.report["status"] = "failed"
            try:
                same_token_result = replay_runner.trace_registry.publish(
                    capability)
            except Exception as exc:  # noqa: BLE001
                same_token_error = f"{type(exc).__name__}: {exc}"
            obs["same_token_replay"] = {
                "accepted": same_token_result is not None,
                "error": same_token_error,
                "returned_run": (same_token_result or {}).get("id"),
                "returned_task": (same_token_result or {}).get("task_id"),
                "expected_run": replay_report["trace_registration"]["run_id"],
            }
        finally:
            replay_runner.close()
        checks["same_token_altered_rejected"] = same_token_result is None

        # Changed report/artifact/reference/boundary -> zero publication.
        rows = service.db.scalar("SELECT COUNT(*) FROM offline_trace_runs")

        class BadReport(BatchOfflineRunner):
            def _write_report(self, out_dir, report):
                path = super()._write_report(out_dir, report)
                path.write_bytes(b'{"status":"failed"}')
                return path

        class BadArtifact(BatchOfflineRunner):
            def _write_report(self, out_dir, report):
                path = super()._write_report(out_dir, report)
                ledger = Path(out_dir) / "出口台账表体.xlsx"
                if ledger.is_file():
                    ledger.write_bytes(b"tampered")
                return path

        class BadReference(BatchOfflineRunner):
            def _write_report(self, out_dir, report):
                path = super()._write_report(out_dir, report)
                self.references.create_machine(
                    "V4-TAMPER", english_name="tamper", hs_code="0000000000",
                    product_name="合成", declaration="0|0|x|无|无|无|无|无|无",
                    special_rule_confirmed=False, actor="v4-audit")
                return path

        class BadBoundary(BatchOfflineRunner):
            def _write_report(self, out_dir, report):
                path = super()._write_report(out_dir, report)
                self.db.execute(
                    "UPDATE tasks SET status='COMPLETED' WHERE id=?",
                    (task_id,))
                return path

        errors = {}
        for label, cls in (("bad_report", BadReport),
                           ("bad_artifact", BadArtifact),
                           ("bad_reference", BadReference),
                           ("bad_boundary", BadBoundary)):
            runner = cls(config)
            try:
                try:
                    runner.run_task(task_id, tmp / label, actor="v4-audit",
                                    register_trace=True)
                    errors[label] = None
                except Exception as exc:  # noqa: BLE001
                    errors[label] = type(exc).__name__
            finally:
                runner.close()
        after_rows = service.db.scalar("SELECT COUNT(*) FROM offline_trace_runs")
        obs["tamper_publication"] = {
            "errors": errors, "rows_before": rows, "rows_after": after_rows,
            "task_status": service.tasks.require(task_id)["status"],
        }
        checks["changed_inputs_zero_publication"] = (
            all(errors.values()) and after_rows == rows)
        # Restore task for later replay checks.
        service.db.execute("UPDATE tasks SET status='RECEIVED' WHERE id=?",
                           (task_id,))

        # Corrupt replay after publication is refused.
        row = service.offline_trace.artifacts(first_id)[0]
        retained = run_dir / row["relative_path"]
        original = retained.read_bytes()
        retained.write_bytes(b"tampered-after-publication")
        integrity_error = None
        try:
            check = service.offline_trace.get_run(
                first_id, task_id=task_id, version=1)
            if not check.get("integrity_ok"):
                integrity_error = str(check.get("integrity_error"))
        except Exception as exc:  # noqa: BLE001
            integrity_error = f"{type(exc).__name__}: {exc}"
        retained.write_bytes(original)
        prov = service.db.fetchone(
            "SELECT id, value_json FROM offline_trace_provenance"
            " WHERE run_id=? ORDER BY id LIMIT 1", (first_id,))
        service.db.execute(
            "UPDATE offline_trace_provenance SET value_json=? WHERE id=?",
            ('"TAMPERED"', prov["id"]))
        prov_error = None
        try:
            check = service.offline_trace.get_run(
                first_id, task_id=task_id, version=1)
            if not check.get("integrity_ok"):
                prov_error = str(check.get("integrity_error"))
        except Exception as exc:  # noqa: BLE001
            prov_error = f"{type(exc).__name__}: {exc}"
        service.db.execute(
            "UPDATE offline_trace_provenance SET value_json=? WHERE id=?",
            (prov["value_json"], prov["id"]))
        checks["corrupt_replay_refused"] = (
            integrity_error is not None and prov_error is not None)

        # Symlinked catalog/run/report refused.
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
            root_error = type(exc).__name__
        catalog.unlink()
        moved.rename(catalog)
        fake_run = "offrun_" + "0" * 24
        fake_dir = catalog / fake_run
        fake_dir.symlink_to(outside, target_is_directory=True)
        run_error = None
        try:
            registry._run_dir(fake_run)
        except Exception as exc:  # noqa: BLE001
            run_error = type(exc).__name__
        fake_dir.unlink()
        report_path = run_dir / "offline_report.json"
        report_bytes_file = report_path.read_bytes()
        report_path.unlink()
        outside_report = tmp / "outside-report.json"
        outside_report.write_bytes(report_bytes_file)
        report_path.symlink_to(outside_report)
        report_error = None
        try:
            check = service.offline_trace.verify(
                service.offline_trace._decode(dict(
                    service.db.fetchone(
                        "SELECT * FROM offline_trace_runs WHERE id=?",
                        (first_id,)))))
            if not check.get("ok"):
                report_error = check.get("error")
        except Exception as exc:  # noqa: BLE001
            report_error = type(exc).__name__
        report_path.unlink()
        report_path.write_bytes(report_bytes_file)
        obs["symlinks"] = {"catalog": root_error, "run": run_error,
                           "report": report_error}
        checks["symlink_escapes_refused"] = (
            root_error is not None and run_error is not None
            and report_error is not None)
    finally:
        service.close()

    payload = lib.result(
        "V4-07", "New publication authority and capability replay", "F2/V2-E",
        expected=(
            "Real CLI registration works; no public rich-payload minting. An "
            "ordinary opened session plus importable _RunnerExecution with a "
            "forged self-consistent response/provenance999999, and the runner "
            "convenience factory without actual core execution, are rejected "
            "with zero new catalog rows. An already-completed capability "
            "with altered task/truth is rejected rather than returning an old "
            "success. Changed report/artifact/reference/boundary publishes "
            "zero rows; corrupt replay/symlink paths are refused."),
        observations=obs, checks=checks, required=list(checks),
        component=True,
        notes=("Forgery uses ordinary imports/method calls, no memory "
               "introspection/monkeypatching. It is a negative authority "
               "component test, separate from the public E2E positive."))
    lib.emit(payload)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
