"""V5 probe 07 — real-execution authority, compatibility refusal, replay.

The old registry session/capability/factory surface is gone. This probe tests
the supported run_task path, ordinary-symbol absence, callback refusal before
output, non-register callback compatibility, component same-key truth conflict,
tamper-at-publication and corrupt replay.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_lib as lib  # noqa: E402
from test_mapping_freeze import kit_mail  # noqa: E402
from test_model_jobs import _proposal_payload  # noqa: E402
from cater.app.batch_destinations import BatchDestinationService  # noqa: E402
from cater.app.batch_offline import BatchOfflineRunner  # noqa: E402
from cater.app.engine import CoreProcessEngine  # noqa: E402
from cater.app.errors import ValidationError  # noqa: E402
from cater.app.offline_trace import OfflineTraceError  # noqa: E402
from cater.core.model.provider import FakeModelProvider  # noqa: E402


def prepared_task(service):
    service.settings.update({"ai.mode": "assisted"}, actor="v5-audit",
                            reason="V5 authority setup")
    imported = service.batches.import_eml_bytes(
        kit_mail(), filename="v5-kit.eml", actor="v5-audit")
    batch_id = imported["batch"]["id"]
    plan = imported["plan"]
    key = imported["preview"]["candidates"][0]["candidate_id"]
    service.model_jobs.route_candidate(
        batch_id=batch_id, candidate_key=key, actor="v5-audit")
    service.model_jobs.pump(owner="v5-audit")
    proposal = [p for p in service.proposal_store.list_proposals(
        batch_id=batch_id, status="pending")
        if str(p.get("candidate_key")) == key][-1]
    service.mapping_confirm.stage_proposal(
        proposal["proposal_id"], batch_id=batch_id, plan_id=plan["id"],
        candidate_key=key, actor="v5-audit", reason="V5 authority stage")
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=plan["id"],
        fingerprint=plan["source_fingerprint"], selected=[key],
        exclusions={}, actor="v5-audit",
        staged_proposals={key: proposal["proposal_id"]})
    task_id = outcome["tasks"][0]["task_id"]
    BatchDestinationService(
        service.db, service.references, service.tasks, service.logger
    ).confirm_destinations(
        batch_id, plan_id=plan["id"],
        updates=[{"task_id": task_id, "country": "FRA",
                  "expected_revision": 0}], actor="v5-audit",
        reason="V5 authority destination",
        expected_reference_version=service.references.reference_version())
    return batch_id, plan, key, proposal, task_id


def run_registered(service, config, task_id, out_dir):
    runner = BatchOfflineRunner(config)
    try:
        return runner.run_task(task_id, out_dir, actor="v5-audit",
                               register_trace=True)
    finally:
        runner.close()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="p4v5-auth-"))
    obs: dict = {}
    checks: dict = {}
    service = lib.new_service(
        tmp, provider=FakeModelProvider(
            lambda request: _proposal_payload(request)))
    config = service.config
    try:
        batch_id, plan, key, proposal, task_id = prepared_task(service)
        first = run_registered(service, config, task_id, tmp / "run-first")
        first_id = first["trace_registration"]["run_id"]
        first_run = service.offline_trace.get_run(
            first_id, task_id=task_id, version=1)
        rows = service.db.scalar("SELECT COUNT(*) FROM offline_trace_runs")
        obs["positive"] = {
            "run_id": first_id, "status": first["status"],
            "integrity": first_run["integrity_ok"],
            "state_unchanged": first["state_unchanged"],
        }
        checks["positive_real_registration_verified"] = (
            first_run["integrity_ok"] is True
            and first["state_unchanged"] is True)

        # Old minting symbols must be gone; absence is source/signature
        # evidence, not a business refusal.
        registry = service.offline_trace
        old_names = ("_open_runner_session", "_RunnerExecution",
                     "_validate_capability", "publish", "_completed",
                     "_execution_capability")
        old_present = {}
        for name in old_names:
            old_present[name] = hasattr(registry, name) or hasattr(
                BatchOfflineRunner, name)
        try:
            from cater.app.offline_trace import _RunnerExecution  # noqa: F401
            importable = True
        except ImportError:
            importable = False
        risky = sorted(
            name for name in dir(registry)
            if any(word in name.lower() for word in
                   ("publish", "mint", "capability", "session",
                    "finalize", "write_catalog", "register"))
            and callable(getattr(registry, name)))
        obs["old_surface"] = {
            "old_present": old_present,
            "runner_execution_importable": importable,
            "risky_registry_callables": risky,
        }
        checks["old_minting_surface_removed"] = (
            not any(old_present.values()) and importable is False)

        # Ordinary new symbols cannot write a catalog row when handed rich
        # facts: _truth/_assert_publish_authority/_verify_staging are read-only.
        forged = SimpleNamespace(
            task_id=task_id, task_version=1,
            report={"state_unchanged": True, "snapshot": {}},
            report_bytes=b"{}", normalized={}, output_dir=tmp,
            reference_payload={}, reference_bytes=b"{}",
            reference_version=0, reference_sha="0" * 64,
            destination={}, boundary_before={}, boundary_after={},
            actor="forger", status="ready", artifact_bindings=[],
            provenance=[{"field": "unit_price", "value": "999999"}],
            issues=[], layout={}, truth={}, truth_sha="", run_key="x",
            run_id="offrun_x")
        before = service.db.scalar("SELECT COUNT(*) FROM offline_trace_runs")
        helper_errors = {}
        for name in ("_assert_publish_authority", "_truth"):
            method = getattr(registry, name, None)
            if method is None:
                helper_errors[name] = "absent"
                continue
            try:
                if name == "_assert_publish_authority":
                    method(forged)
                else:
                    method(task_id=task_id, task_version=1, batch_id="",
                           plan_id="", candidate_key="", snapshot_hash="",
                           status="ready", normalized={}, artifacts=[],
                           provenance=[], issues=[], layout={},
                           destination={}, reference_version=0,
                           reference_sha="", report={})
                helper_errors[name] = "returned"
            except Exception as exc:  # noqa: BLE001
                helper_errors[name] = type(exc).__name__
        after = service.db.scalar("SELECT COUNT(*) FROM offline_trace_runs")
        obs["detached_helpers"] = {
            "errors": helper_errors, "rows_before": before,
            "rows_after": after,
        }
        checks["detached_helpers_do_not_publish"] = after == before

        # Injected callback: non-register remains compatible; register refuses
        # before output/callback/catalog.
        callback_calls = []

        def callback(request):
            callback_calls.append(1)
            return CoreProcessEngine().process_job(request)

        compat_runner = BatchOfflineRunner(config, process_job=callback)
        compat_out = tmp / "compat-output"
        try:
            compat = compat_runner.run_task(
                task_id, compat_out, actor="v5-audit", register_trace=False)
        finally:
            compat_runner.close()
        compat_rows = service.db.scalar(
            "SELECT COUNT(*) FROM offline_trace_runs")
        obs["callback_compat"] = {
            "status": compat.get("status"),
            "calls": len(callback_calls),
            "trace_registration": "trace_registration" in compat,
            "rows": compat_rows,
            "output_exists": compat_out.exists(),
        }
        checks["nonregister_injected_callback_compatible"] = (
            compat.get("status") == "ready" and len(callback_calls) == 1
            and "trace_registration" not in compat
            and compat_rows == rows and compat_out.exists())

        refusal_calls = []
        refused_out = tmp / "refused-output"
        refused_runner = BatchOfflineRunner(
            config, process_job=lambda request: refusal_calls.append(1))
        refused_error = None
        try:
            try:
                refused_runner.run_task(
                    task_id, refused_out, actor="v5-audit",
                    register_trace=True)
            except Exception as exc:  # noqa: BLE001
                refused_error = f"{type(exc).__name__}: {exc}"
        finally:
            refused_runner.close()
        rows_after_refusal = service.db.scalar(
            "SELECT COUNT(*) FROM offline_trace_runs")
        obs["register_callback_refusal"] = {
            "error": refused_error, "calls": len(refusal_calls),
            "output_exists": refused_out.exists(),
            "rows": rows_after_refusal,
        }
        checks["register_callback_refused_before_side_effects"] = (
            refused_error is not None and "注入" in refused_error
            and len(refusal_calls) == 0 and not refused_out.exists()
            and rows_after_refusal == rows)

        # Same-key changed truth: force identical report bytes/dir and alter
        # only the actual core provenance; the registrar must refuse.
        fixed = "2026-11-15T00:00:00Z"
        same_out = (tmp / "same-key-output").resolve()
        with patch("cater.app.batch_offline.utc_now", lambda: fixed):
            first_same_runner = BatchOfflineRunner(config)
            try:
                first_same_runner.run_task(
                    task_id, same_out, actor="v5-audit",
                    register_trace=True)
            finally:
                first_same_runner.close()
            rows_same = service.db.scalar(
                "SELECT COUNT(*) FROM offline_trace_runs")
            before_runs = [
                {"id": row["id"], "run_key": row["run_key"]}
                for row in service.db.fetchall(
                    "SELECT id, run_key FROM offline_trace_runs ORDER BY id")]
            original_core = CoreProcessEngine.process_job

            def changed_core(engine_self, request):
                response = original_core(engine_self, request)
                response["provenance"][0]["value"] = "888888"
                return response

            second_runner = BatchOfflineRunner(config)
            second_runner._prepare_output_dir = lambda _raw, _snap: same_out
            same_error = None
            try:
                with patch.object(CoreProcessEngine, "process_job", changed_core):
                    try:
                        second_runner.run_task(
                            task_id, same_out, actor="v5-audit",
                            register_trace=True)
                    except Exception as exc:  # noqa: BLE001
                        same_error = f"{type(exc).__name__}: {exc}"
            finally:
                second_runner.close()
        rows_same_after = service.db.scalar(
            "SELECT COUNT(*) FROM offline_trace_runs")
        after_runs = [
            {"id": row["id"], "run_key": row["run_key"]}
            for row in service.db.fetchall(
                "SELECT id, run_key FROM offline_trace_runs ORDER BY id")]
        obs["same_key_changed_truth"] = {
            "error": same_error, "rows_before": rows_same,
            "rows_after": rows_same_after,
            "before_runs": before_runs, "after_runs": after_runs,
        }
        checks["same_key_changed_truth_refused"] = (
            same_error is not None and "truth" in same_error.lower()
            and rows_same_after == rows_same)

        # Tamper at the publication boundary: report/artifact/reference/
        # boundary/snapshot facts must yield zero new runs and no overwrite.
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
                    ledger.write_bytes(b"tampered-after-validation")
                return path

        class BadReference(BatchOfflineRunner):
            def _write_report(self, out_dir, report):
                path = super()._write_report(out_dir, report)
                self.references.create_machine(
                    "V5-TAMPER", english_name="tamper",
                    hs_code="0000000000", product_name="合成",
                    declaration="0|0|x|无|无|无|无|无|无",
                    special_rule_confirmed=False, actor="v5-audit")
                return path

        class BadBoundary(BatchOfflineRunner):
            def _write_report(self, out_dir, report):
                path = super()._write_report(out_dir, report)
                self.db.execute(
                    "UPDATE tasks SET status='COMPLETED' WHERE id=?",
                    (task_id,))
                return path

        errors = {}
        rows_before_tamper = service.db.scalar(
            "SELECT COUNT(*) FROM offline_trace_runs")
        for label, cls in (("bad_report", BadReport),
                           ("bad_artifact", BadArtifact),
                           ("bad_reference", BadReference),
                           ("bad_boundary", BadBoundary)):
            runner = cls(config)
            try:
                try:
                    runner.run_task(task_id, tmp / f"tamper-{label}",
                                    actor="v5-audit",
                                    register_trace=True)
                    errors[label] = None
                except Exception as exc:  # noqa: BLE001
                    errors[label] = type(exc).__name__
            finally:
                runner.close()
        rows_after_tamper = service.db.scalar(
            "SELECT COUNT(*) FROM offline_trace_runs")
        obs["publication_tamper"] = {
            "errors": errors, "rows_before": rows_before_tamper,
            "rows_after": rows_after_tamper,
        }
        checks["publication_tamper_zero_rows"] = (
            all(errors.values()) and rows_after_tamper == rows_before_tamper)
        service.db.execute("UPDATE tasks SET status='RECEIVED' WHERE id=?",
                           (task_id,))

        # Corrupt retained history is refused on replay.
        run_dir = service.offline_trace._run_dir(first_id)
        artifact = service.offline_trace.artifacts(first_id)[0]
        retained = run_dir / artifact["relative_path"]
        original = retained.read_bytes()
        retained.write_bytes(b"corrupt-after-publication")
        replay_error = None
        replay_result = None
        try:
            replay_result = service.offline_trace.get_run(
                first_id, task_id=task_id, version=1)
        except Exception as exc:  # noqa: BLE001
            replay_error = type(exc).__name__
        retained.write_bytes(original)
        obs["corrupt_replay"] = {
            "error": replay_error,
            "returned": replay_result is not None,
            "integrity_ok": (replay_result or {}).get("integrity_ok"),
            "integrity_error": (replay_result or {}).get("integrity_error"),
        }
        checks["corrupt_replay_refused"] = (
            replay_error is not None
            or (replay_result is not None
                and replay_result.get("integrity_ok") is False))

        # Symlink catalog/run controls remain.
        runtime = Path(config.paths.runtime_dir)
        catalog = runtime / "offline-runs"
        outside = tmp / "outside-v5"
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
        obs["symlink_catalog"] = {"error": root_error}
        checks["symlink_catalog_refused"] = root_error is not None
    finally:
        service.close()

    payload = lib.result(
        "V5-07", "Real-execution authority, callback compatibility and replay",
        "V2-E/rework3",
        expected=(
            "The registry has no session/capability/factory/publish/complete "
            "authority. Only run_task-owned real CoreProcessEngine execution "
            "registers a verified run. Register with an injected callback is "
            "refused before output/callback/catalog; non-register callback "
            "remains compatible. Same-key changed actual truth is refused; "
            "report/artifact/reference/boundary tamper yields zero rows; "
            "corrupt history and symlink escapes are refused."),
        observations=obs, checks=checks, required=list(checks),
        component=True,
        notes=("Same-key changed truth and tamper subclasses are labelled "
               "component negatives using ordinary APIs; the real CLI/run_task "
               "positive is separate. No memory introspection/monkeypatching "
               "is used to forge a positive publication."))
    lib.emit(payload)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
