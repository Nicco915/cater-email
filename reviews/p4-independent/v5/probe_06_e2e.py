"""V2 probe 06 — F2 supported full flow: web import → fake analysis → preview
→ stage → confirm → CLI destination → CLI offline --register-trace → trace.

No SQL, no manual catalog/registration calls for the positive path.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_lib as lib  # noqa: E402
from test_mapping_freeze import kit_mail  # noqa: E402
from test_model_jobs import _proposal_payload  # noqa: E402
from cater.core.model.provider import FakeModelProvider  # noqa: E402
from cater.app.web.security import CSRF_FIELD  # noqa: E402


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="p4v2-f2-"))
    obs: dict = {}
    checks: dict = {}
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = lib.new_service(tmp, provider=provider)
    config_path = lib.write_config(tmp, service.config.paths.runtime_dir)
    try:
        service.settings.update({"ai.mode": "assisted"}, actor="v2-audit",
                                reason="V2 F2 assisted full flow")
        mail_bytes = kit_mail()
        with lib.client_for(service) as client:
            token = lib.csrf(client)
            imported = client.post(
                "/batches/import", data={CSRF_FIELD: token},
                files={"file": ("kit.eml", mail_bytes, "message/rfc822")},
                follow_redirects=False)
        batches = service.batches.list_batches(limit=10)
        batch = batches[0]
        batch_id = batch["id"]
        detail = service.batches.batch_detail(batch_id)
        plan = detail["plan"]
        candidate = (detail["preview"] or {}).get("candidates")[0]
        key = candidate["candidate_id"]
        obs["import"] = {
            "web_status": imported.status_code,
            "batch_id": batch_id,
            "plan_version": plan["version"],
            "candidate": key,
            "batch_ready": (detail["preview"] or {}).get("batch_ready"),
        }
        assert imported.status_code == 303 and plan

        with lib.client_for(service) as client:
            token = lib.csrf(client)
            analyze = client.post(
                f"/batches/{batch_id}/review/analyze",
                data={CSRF_FIELD: token, "candidate": key,
                      "plan_id": str(plan["id"]),
                      "reason": "V2 F2 full flow analysis"},
                follow_redirects=False)
        pump = service.model_jobs.pump(owner="v2-audit")
        proposals = [
            item for item in service.proposal_store.list_proposals(
                batch_id=batch_id, status="pending")
            if str(item.get("candidate_key")) == key]
        proposal = proposals[-1]
        obs["analysis"] = {
            "status": analyze.status_code,
            "provider_calls": len(provider.calls),
            "pump": {k: pump.get(k) for k in ("provider_calls", "recorded")},
            "proposal": proposal["proposal_id"],
            "proposal_status": proposal["status"],
        }
        with lib.client_for(service) as client:
            preview_page = client.get(
                f"/batches/{batch_id}/review?candidate={key}")
        obs["preview"] = {
            "status": preview_page.status_code,
            "shows_before_after": "采用前 / 采用后预览" in preview_page.text,
            "shows_only_preview": "仅预览，未写入" in preview_page.text,
        }
        stage_events_before = service.db.scalar(
            "SELECT COUNT(*) FROM mapping_stage_events")
        with lib.client_for(service) as client:
            token = lib.csrf(client)
            stage = client.post(
                f"/batches/{batch_id}/review/stage",
                data={CSRF_FIELD: token, "candidate": key,
                      "plan_id": str(plan["id"]),
                      "proposal_id": proposal["proposal_id"],
                      "reason": "V2 F2 per-ticket staging"},
                follow_redirects=False)
            confirm = client.post(
                f"/batches/{batch_id}/confirm",
                data={CSRF_FIELD: token,
                      "plan_id": str(plan["id"]),
                      "fingerprint": str(plan["source_fingerprint"]),
                      "selected": key,
                      f"staged_{key}": proposal["proposal_id"]},
                follow_redirects=False)
        stage_events_after = service.db.scalar(
            "SELECT COUNT(*) FROM mapping_stage_events")
        link = service.db.fetchone(
            "SELECT * FROM batch_tasks WHERE batch_id = ?", (batch_id,))
        task_id = str(link["task_id"])
        task = service.tasks.require(task_id)
        obs["confirm"] = {
            "stage_status": stage.status_code,
            "confirm_status": confirm.status_code,
            "stage_events_added": stage_events_after - stage_events_before,
            "batch_status": service.batches.require_batch(batch_id)["status"],
            "task_id": task_id,
            "task_status": task["status"],
            "task_version": int(task["version"]),
            "hold": bool(service.tasks.batch_hold(task_id)),
            "adopted": service.proposal_store.get_proposal(
                proposal["proposal_id"])["status"],
        }
        checks["public_import_analyze_preview_stage_confirm"] = (
            imported.status_code == 303
            and analyze.status_code == 303
            and obs["analysis"]["proposal_status"] == "pending"
            and obs["preview"]["shows_before_after"]
            and stage.status_code == 303
            and confirm.status_code == 303
            and obs["confirm"]["batch_status"] == "materialized"
            and obs["confirm"]["adopted"] == "adopted"
            and obs["confirm"]["hold"] is True)

        # Destination confirmation through the public CLI.
        dest = lib.run_cli(
            "confirm-batch-destinations", batch_id,
            "--task-id", task_id, "--country", "FRA",
            "--reason", "V2 F2 synthetic destination confirmation",
            "--config", str(config_path), "--json",
            checkout=lib.CHECKOUT, cwd=tmp)
        obs["destination_cli"] = {"exit": dest["exit"],
                                  "stdout_tail": dest["stdout"][-1000:],
                                  "stderr_tail": dest["stderr"][-1000:]}
        checks["cli_destination_confirmed"] = dest["exit"] == 0

        before = lib.state_fingerprint(service, task_id)
        boundary_before = service.offline_trace.boundary(task_id)
        out_dir = tmp / "offline-registered"
        offline = lib.run_cli(
            "run-batch-offline", task_id, "--output-dir", str(out_dir),
            "--config", str(config_path), "--register-trace", "--json",
            checkout=lib.CHECKOUT, cwd=tmp)
        report = lib.parse_json_tail(offline["stdout"]) or {}
        registration = report.get("trace_registration") or {}
        after = lib.state_fingerprint(service, task_id)
        boundary_after = service.offline_trace.boundary(task_id)
        obs["offline_cli"] = {
            "exit": offline["exit"],
            "status": report.get("status"),
            "state_unchanged": report.get("state_unchanged"),
            "registration": registration,
            "stderr_tail": offline["stderr"][-1000:],
        }
        obs["state"] = {
            "before": before, "after": after,
            "boundary_equal": boundary_before == boundary_after,
        }
        checks["offline_register_trace_supported_and_isolated"] = (
            offline["exit"] == 0
            and report.get("status") == "ready"
            and registration.get("label") == "批次离线执行（挂起，未发布）"
            and str(registration.get("run_id", "")).startswith("offrun_")
            and before["digest"] == after["digest"]
            and before["artifacts"] == after["artifacts"] == 0
            and before["outbox"] == after["outbox"] == 0
            and before["mail"] == after["mail"]
            and before["task"]["status"] == after["task"]["status"] == "RECEIVED"
            and before["task"]["version"] == after["task"]["version"] == 1
            and before["hold"] is True and after["hold"] is True
            and boundary_before == boundary_after)

        run_id = registration.get("run_id")
        runs = service.offline_trace.list_runs(task_id, 1)
        run = runs[0]
        artifacts = service.offline_trace.artifacts(run_id)
        run_dir = Path(service.config.paths.runtime_dir) / "offline-runs" / run_id
        ref_file = run_dir / "references.json"
        obs["catalog"] = {
            "run_count": len(runs),
            "run": {k: run.get(k) for k in
                    ("id", "status", "task_version", "batch_id", "plan_id",
                     "candidate_key", "reference_version", "state_unchanged",
                     "report_sha256", "manifest_sha256")},
            "artifacts": [{k: a.get(k) for k in
                           ("artifact_key", "filename", "sha256",
                            "template_key", "template_verified")}
                          for a in artifacts],
            "files": {name: (run_dir / name).is_file()
                      for name in ("manifest.json", "offline_report.json",
                                   "references.json")},
            "reference_matches_file": (
                ref_file.is_file()
                and __import__("hashlib").sha256(
                    ref_file.read_bytes()).hexdigest()
                == run["reference_sha256"]),
            "task_artifacts": len(service.tasks.artifacts(task_id)),
        }
        checks["catalog_and_retained_bytes_bound"] = (
            obs["catalog"]["run_count"] == 1
            and obs["catalog"]["files"]["manifest.json"]
            and obs["catalog"]["files"]["offline_report.json"]
            and obs["catalog"]["files"]["references.json"]
            and obs["catalog"]["reference_matches_file"]
            and obs["catalog"]["task_artifacts"] == 0
            and all(a.get("template_verified") == 1
                    for a in artifacts))

        artifact_key = artifacts[0]["artifact_key"]
        with lib.client_for(service) as client:
            overview = client.get(f"/tasks/{task_id}/trace?version=1")
            cell_page = client.get(
                f"/tasks/{task_id}/trace?version=1&run_id={run_id}"
                f"&artifact={artifact_key}&cell=B6")
            record_page = client.get(
                f"/tasks/{task_id}/trace?version=1&run_id={run_id}"
                "&record_key=SYN-P001&field=unit_price")
            mixed = client.get(
                f"/tasks/{task_id}/trace?version=1&run_id={run_id}"
                f"&artifact_id=1&artifact={artifact_key}&cell=B6")
        obs["ui"] = {
            "overview_status": overview.status_code,
            "overview_label": "批次离线执行（挂起，未发布）" in overview.text,
            "cell_status": cell_page.status_code,
            "cell_label": "批次离线执行（挂起，未发布）" in cell_page.text,
            "cell_unreleased": "不是已发布/已采用输出" in cell_page.text,
            "cell_has_offline_download": 'href="/artifacts/' in cell_page.text,
            "record_status": record_page.status_code,
            "record_label": "批次离线执行（挂起，未发布）" in record_page.text,
            "mixed_status": mixed.status_code,
        }
        checks["ui_labels_offline_unreleased_no_download"] = (
            obs["ui"]["overview_status"] == 200
            and obs["ui"]["cell_status"] == 200
            and obs["ui"]["cell_label"]
            and obs["ui"]["cell_unreleased"]
            and not obs["ui"]["cell_has_offline_download"]
            and obs["ui"]["record_status"] == 200
            and obs["ui"]["mixed_status"] == 400)

        trace = service.review_trace.trace_cell(
            task_id, None, "B6", version=1,
            offline_run_id=run_id, artifact_key=artifact_key)
        record = service.review_trace.trace_record(
            task_id, "SYN-P001", "unit_price", version=1,
            offline_run_id=run_id)
        obs["trace"] = {
            "cell": {
                "record_key": trace["record_key"],
                "output": trace["output_value"],
                "matches": trace["chain"]["matches_output"],
                "completeness": trace["completeness"]["status"],
                "publication_status": trace["publication_status"],
                "mapping_origin": (trace["mapping"] or {}).get("origin_kind"),
                "proposal": (trace["mapping"] or {}).get("proposal_id"),
                "snapshot_ok": trace["snapshot"]["ok"],
                "template_verified": trace["template"]["verified"],
                "checks_present": bool(
                    trace["checks"].get("mapping_confirmation")),
                "approvals": {
                    "confirmed_by": (trace["approvals"].get("batch") or {}).get(
                        "confirmed_by"),
                    "proposal_decisions": trace["approvals"].get(
                        "proposal_decisions"),
                    "stage_events": len(trace["approvals"].get(
                        "stage_events") or []),
                },
            },
            "record": {
                "chains": [{"field": c["field"],
                            "cell": c["output_cell"],
                            "matches": c["matches_output"]}
                           for c in record["chains"]],
                "completeness": record["completeness"]["status"],
            },
        }
        checks["artifact_and_record_trace_complete_chain"] = (
            obs["trace"]["cell"]["record_key"] == "SYN-P001"
            and obs["trace"]["cell"]["matches"] is True
            and obs["trace"]["cell"]["completeness"] == "complete"
            and obs["trace"]["cell"]["publication_status"]
            == "offline_unreleased"
            and obs["trace"]["cell"]["mapping_origin"] == "proposal"
            and obs["trace"]["cell"]["proposal"] == proposal["proposal_id"]
            and obs["trace"]["cell"]["snapshot_ok"] is True
            and obs["trace"]["cell"]["template_verified"] is True
            and obs["trace"]["cell"]["checks_present"]
            and obs["trace"]["cell"]["approvals"]["confirmed_by"] == "web-admin"
            and any(item.get("status") == "adopted"
                    for item in obs["trace"]["cell"]["approvals"][
                        "proposal_decisions"])
            and obs["trace"]["record"]["chains"]
            and all(c["matches"] is True for c in obs["trace"]["record"]["chains"]))

        # Default CLI control: no flag, no new catalog row / directory.
        runs_before = len(service.offline_trace.list_runs(task_id, 1))
        catalog_dirs_before = sorted(
            p.name for p in (Path(service.config.paths.runtime_dir)
                             / "offline-runs").iterdir())
        plain = lib.run_cli(
            "run-batch-offline", task_id,
            "--output-dir", str(tmp / "offline-default"),
            "--config", str(config_path), "--json",
            checkout=lib.CHECKOUT, cwd=tmp)
        plain_report = lib.parse_json_tail(plain["stdout"]) or {}
        runs_after = len(service.offline_trace.list_runs(task_id, 1))
        catalog_dirs_after = sorted(
            p.name for p in (Path(service.config.paths.runtime_dir)
                             / "offline-runs").iterdir())
        obs["default_control"] = {
            "exit": plain["exit"],
            "status": plain_report.get("status"),
            "has_registration": "trace_registration" in plain_report,
            "runs_before": runs_before, "runs_after": runs_after,
            "dirs_unchanged": catalog_dirs_before == catalog_dirs_after,
        }
        checks["default_cli_no_registration"] = (
            plain["exit"] == 0
            and plain_report.get("status") == "ready"
            and not obs["default_control"]["has_registration"]
            and runs_after == runs_before == 1
            and obs["default_control"]["dirs_unchanged"])
    finally:
        service.close()

    payload = lib.result(
        "V5-06", "F2 supported web+CLI full flow and offline trace registration",
        "F2",
        expected=(
            "A kit candidate goes through web import, fake analysis, real "
            "before/after preview, server staging and the only adoption "
            "transaction; public CLI destination confirmation and "
            "run-batch-offline --register-trace produce an explicitly "
            "UNRELEASED catalog whose artifact and record trace the frozen "
            "proposal/checks/approval/snapshot/template/reference while task "
            "status/version/hold/task_artifacts/outbox/mail stay unchanged; "
            "the default offline command registers nothing."),
        observations=obs, checks=checks, required=list(checks))
    lib.emit(payload)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
