"""P4-A4 — coordinator concern 1: can the *supported* stage → confirm →
offline execution path produce the output used by the P4.3 trace today?

Flow (all offline/fake/synthetic):
  1. import a synthetic two-part kit mail as a batch;
  2. explicit web analyze (fake provider) → pump → server proposal;
  3. explicit web per-ticket staging (preparation only);
  4. explicit web batch confirm with the staged proposal (only adoption path);
  5. public CLI ``confirm-batch-destinations`` and ``run-batch-offline``;
  6. read the P4 trace pages/DB.

No execution_hold is released, no SQL is used for approval/provenance, and no
output is registered by hand: the probe observes exactly what the supported
path leaves behind.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib  # noqa: E402

from test_mapping_freeze import kit_mail  # noqa: E402
from test_model_jobs import _proposal_payload  # noqa: E402
from cater.core.model.provider import FakeModelProvider  # noqa: E402
from cater.app.web.security import CSRF_FIELD  # noqa: E402

PYTHON = sys.executable


def run_cli(*args: str, env_home: Path) -> dict:
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(env_home),
        "PYTHONPATH": str(lib.SRC),
        "CATER_ENV_FILE": str(env_home / "no-dotenv.env"),
    }
    completed = subprocess.run(
        [PYTHON, "-m", "cater.app.cli", *args],
        capture_output=True, text=True, env=env, cwd=str(env_home),
        timeout=180,
    )
    return {
        "argv": list(args),
        "exit": completed.returncode,
        "stdout": completed.stdout[-8000:],
        "stderr": completed.stderr[-4000:],
    }


def write_config(tmp: Path) -> Path:
    config = tmp / "config.toml"
    config.write_text(
        "[runtime]\n"
        f'dir = "{tmp / "runtime"}"\n\n'
        "[allowlist]\n"
        'mode = "test"\n'
        'test = ["tester@example.com"]\n'
        "production = []\n\n"
        "[sending]\n"
        "dry_run = true\n"
        "enabled = false\n",
        encoding="utf-8",
    )
    return config


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="p4-a4-"))
    config_path = write_config(tmp)
    observed: dict = {}
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = lib.new_service(tmp, provider=provider)
    task_id = None
    try:
        service.settings.update({"ai.mode": "assisted"}, actor="audit",
                                reason="P4 A4 synthetic assisted run")
        imported = service.batches.import_eml_bytes(
            kit_mail(), filename="kit.eml", actor="audit")
        batch_id = imported["batch"]["id"]
        plan = imported["plan"]
        key = imported["preview"]["candidates"][0]["candidate_id"]
        observed["batch"] = {
            "batch_id": batch_id, "plan_id": plan["id"],
            "plan_version": plan.get("version"),
            "fingerprint": plan["source_fingerprint"],
            "candidate": key,
            "preview_ready": imported["preview"].get("batch_ready"),
        }
        assert imported["preview"].get("batch_ready") is True

        with lib.client_for(service) as client:
            token = lib.csrf(client)
            analyze = client.post(
                f"/batches/{batch_id}/review/analyze",
                data={CSRF_FIELD: token, "candidate": key,
                      "plan_id": str(plan["id"]),
                      "reason": "P4 A4 explicit analysis"},
                follow_redirects=False)
            observed["analyze_post"] = analyze.status_code
            assert analyze.status_code == 303
        pump = service.model_jobs.pump(owner="audit")
        observed["pump"] = {
            "provider_calls": pump.get("provider_calls"),
            "recorded": pump.get("recorded"),
            "jobs": [(job["status"], job.get("suggestion_status"))
                     for job in service.model_jobs.list_jobs(batch_id=batch_id)],
        }
        proposal = [
            item for item in service.proposal_store.list_proposals(
                batch_id=batch_id, status="pending")
            if str(item.get("candidate_key")) == key
        ][-1]
        observed["proposal"] = {
            "proposal_id": proposal["proposal_id"],
            "status": proposal["status"],
            "staged": isinstance(proposal.get("frozen_block"), dict),
        }

        with lib.client_for(service) as client:
            token = lib.csrf(client)
            stage = client.post(
                f"/batches/{batch_id}/review/stage",
                data={CSRF_FIELD: token, "candidate": key,
                      "plan_id": str(plan["id"]),
                      "proposal_id": proposal["proposal_id"],
                      "reason": "P4 A4 explicit per-ticket staging"},
                follow_redirects=False)
            observed["stage_post"] = stage.status_code
            assert stage.status_code == 303
            confirm = client.post(
                f"/batches/{batch_id}/confirm",
                data={CSRF_FIELD: token,
                      "plan_id": str(plan["id"]),
                      "fingerprint": str(plan["source_fingerprint"]),
                      "selected": key,
                      f"staged_{key}": proposal["proposal_id"]},
                follow_redirects=False)
            observed["confirm_post"] = confirm.status_code
            assert confirm.status_code == 303
        batch = service.batches.require_batch(batch_id)
        tasks = service.db.fetchall(
            "SELECT task_id, execution_hold, candidate_key FROM batch_tasks"
            " WHERE batch_id = ?", (batch_id,))
        task_id = str(tasks[0]["task_id"])
        task = service.tasks.require(task_id)
        observed["confirmed_task"] = {
            "task_id": task_id, "status": task["status"],
            "version": task["version"],
            "execution_hold": int(tasks[0]["execution_hold"]),
            "artifacts": service.tasks.artifacts(task_id),
            "provenance_rows": len(service.tasks.provenance(task_id)),
            "batch_status": batch["status"],
            "outbox_rows": service.db.scalar(
                "SELECT COUNT(*) FROM outbox WHERE task_id = ?", (task_id,)),
        }
        observed["snapshot_ok"] = service.batches.verify_batch_task_snapshot(
            task_id)["ok"]
    finally:
        service.close()

    # ---- supported public CLI execution outside the in-process service ----
    out_dir = tmp / "offline-out"
    observed["dest_cli"] = run_cli(
        "confirm-batch-destinations", observed["batch"]["batch_id"],
        "--task-id", task_id, "--country", "FRA",
        "--reason", "P4 A4 synthetic destination confirmation",
        "--config", str(config_path), "--json", env_home=tmp)
    observed["offline_cli"] = run_cli(
        "run-batch-offline", task_id, "--output-dir", str(out_dir),
        "--config", str(config_path), "--json", env_home=tmp)
    report = None
    candidates = [out_dir / "offline_report.json",
                  *sorted(out_dir.glob("*/offline_report.json"))]
    for candidate in candidates:
        if candidate.is_file():
            report = json.loads(candidate.read_text(encoding="utf-8"))
            observed["report_path"] = str(candidate)
            break
    if report is None:
        observed["report_glob"] = [str(item)
                                   for item in sorted(tmp.rglob("offline_report.json"))]

    # ---- what the P4 trace sees after the supported execution ----
    service2 = lib.new_service(tmp)
    try:
        if report is not None:
            observed["offline_report"] = {
                "status": report.get("status"),
                "kind": report.get("kind"),
                "records": report.get("records"),
                "artifacts": report.get("artifacts"),
                "error": report.get("error"),
                "task_state_before": report.get("task_state_before"),
                "task_state_after": report.get("task_state_after"),
                "has_provenance": "provenance" in report,
                "has_template_metadata": any(
                    "template" in str(item) for item in
                    (report.get("artifacts") or [])),
            }
        task = service2.tasks.require(task_id)
        observed["after_supported_execution"] = {
            "task_status": task["status"],
            "task_version": task["version"],
            "execution_hold": bool(service2.tasks.batch_hold(task_id)),
            "registered_artifacts": service2.tasks.artifacts(task_id),
            "provenance_rows": len(service2.tasks.provenance(task_id)),
            "outbox_rows": service2.db.scalar(
                "SELECT COUNT(*) FROM outbox WHERE task_id = ?", (task_id,)),
            "delivered_at": task.get("delivered_at"),
        }
        overview = service2.review_trace.task_overview(task_id)
        observed["trace_overview"] = {
            "version": overview["version"],
            "artifacts": [item["filename"] for item in overview["artifacts"]],
            "mapping_origin": (overview.get("mapping") or {}).get("origin_kind"),
            "snapshot_ok": overview["snapshot"].get("ok"),
            "provenance_count": overview["provenance_count"],
        }
        with lib.client_for(service2) as client:
            page = client.get(f"/tasks/{task_id}/trace")
            observed["trace_page"] = {
                "status_code": page.status_code,
                "shows_no_artifact": "当前版本没有已登记输出产物" in page.text,
                "mentions_offline_report": "offline_report" in page.text,
            }
            record = client.get(
                f"/tasks/{task_id}/trace?record_key=SYN-P001")
            observed["trace_record_after_offline"] = {
                "status_code": record.status_code,
                "body_head": record.text[:160].replace("\n", " "),
            }
            jobs = client.get(f"/model-jobs?batch={observed['batch']['batch_id']}")
            observed["model_jobs_page"] = {"status_code": jobs.status_code,
                                           "has_job": "document_understanding" in jobs.text}
            review = client.get(
                f"/batches/{observed['batch']['batch_id']}/review"
                f"?candidate={observed['batch']['candidate']}")
            observed["review_page"] = {
                "status_code": review.status_code,
                "shows_proposal": observed["proposal"]["proposal_id"] in review.text,
                "shows_hold_note": "挂起" in review.text or "hold" in review.text,
            }
    finally:
        service2.close()

    # The audit contract: the supported chain produced a ready artifact in the
    # isolated offline report but the trace has nothing to follow.
    gap = bool(
        (observed.get("offline_report") or {}).get("status") == "ready"
        and observed["after_supported_execution"]["registered_artifacts"] == []
        and observed["trace_overview"]["artifacts"] == []
        and observed["trace_record_after_offline"]["status_code"] == 404
    )
    payload = lib.result(
        "P4-A4", 1,
        "Supported stage→confirm→offline execution leaves no registered "
        "artifact/provenance, so the P4.3 trace chain cannot be reached",
        classification="acceptance_gap",
        expected=(
            "P4.3 must be demonstrable from the supported flow: after explicit "
            "staging + confirm + the supported offline execution, a real "
            "output artifact can be traced to the frozen mapping/proposal, "
            "checks, approval/snapshot and template. A hand-registered test "
            "fixture is a component test, not this acceptance."),
        observed=observed,
        verdict="BLOCKED" if gap else "INCONCLUSIVE",
        notes=(
            "docs/review-and-trace.md §7 states the limitation: confirmed "
            "batch children keep execution_hold=1 and run-batch-offline writes "
            "only an isolated offline_report.json; it does not populate "
            "task_artifacts or field_provenance. The report itself drops the "
            "core response's provenance and template key/hash. The only "
            "passing full-chain test (tests/app/test_p4_review_trace.py::"
            "test_full_chain_with_confirmed_mapping_and_real_output) registers "
            "the artifact and provenance itself, which the test docstring "
            "labels a fixture. P4.3's artifact→mapping chain is therefore not "
            "reachable on the supported path today; this is a P4 acceptance "
            "gap, not a trace-code bug."),
        evidence=["results/P4-A4.json"],
    )
    lib.dump(payload, "P4-A4.json")
    lib.cleanup(tmp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
