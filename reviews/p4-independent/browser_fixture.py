"""Browser evidence fixture for the independent P4 audit.

Builds one isolated synthetic runtime (real SQLite, real core output, committed
fake model provider), then serves the real local-admin app on 127.0.0.1:8993
for the Orca embedded browser. No real mail/model/Feishu traffic; no commercial
fixtures; no coordinator runtime is read.

Usage::

    python reviews/p4-independent/browser_fixture.py --runtime /tmp/p4-browser-fixture

It writes ``fixture.json`` next to the runtime with the ids/URLs the browser
driver uses, then blocks in uvicorn.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib  # noqa: E402

from helpers import make_mail  # noqa: E402
from test_mapping_freeze import _rule_template, kit_mail  # noqa: E402
from test_model_jobs import _proposal_payload  # noqa: E402
from cater.core.model.provider import (FakeModelProvider,  # noqa: E402
                                       ModelProviderError)
from cater.app.registry import current_pins  # noqa: E402

PORT = 8993


def _analyze(service, batch_id: str, plan: dict, key: str) -> None:
    service.model_jobs.route_candidate(
        batch_id=batch_id, candidate_key=key, actor="browser-audit")


def _pending(service, batch_id: str, key: str) -> dict:
    rows = [
        item for item in service.proposal_store.list_proposals(
            batch_id=batch_id, status="pending")
        if str(item.get("candidate_key")) == key
    ]
    assert rows, "expected a pending proposal"
    return rows[-1]


def build(runtime: Path) -> dict:
    calls = {"count": 0}

    def handler(request):
        calls["count"] += 1
        if calls["count"] >= 3:
            raise ModelProviderError(
                '<script>alert("audit-escape")</script> provider error')
        return _proposal_payload(request)

    provider = FakeModelProvider(handler)
    from dataclasses import replace
    config = replace(lib.make_config(runtime),
                     web=replace(lib.make_config(runtime).web,
                                 host="127.0.0.1", port=PORT))
    from cater.app.application import AppService
    from cater.app.engine import CoreProcessEngine
    from cater.app.mail.simulator import SimulatorMailGateway

    service = AppService(config, engine=CoreProcessEngine(),
                         gateway=SimulatorMailGateway(),
                         model_provider=provider)
    fixture: dict = {"base_url": f"http://127.0.0.1:{PORT}"}
    try:
        service.settings.update({"ai.mode": "assisted"}, actor="audit",
                                reason="P4 browser fixture assisted mode")

        # two legacy single-ticket outputs for trace success + cross-ticket 404
        legacy = {}
        for name, code in (("one", "SYN-BROWSER-001"),
                           ("two", "SYN-BROWSER-002")):
            task = service.submit_offline_sources(
                sender="tester@example.com", kind="parts", destination="多哥",
                source_paths=[lib.parts_workbook(runtime / f"{name}.xlsx", [
                    (code, 2, 10.5, "US", 1.5, 3.0, "8414809090"),
                ], invoice_no=f"SYN-BROWSER-INV-{name.upper()}")])
            assert task["status"] == "READY_TO_SEND", service.tasks.issues(
                task["id"])
            artifact = service.tasks.artifacts(task["id"])[0]
            legacy[name] = {"task_id": task["id"], "artifact_id": artifact["id"]}
        fixture["legacy"] = legacy

        # batch A: pending proposal (stage/reject forms visible)
        batch_a = service.batches.import_eml_bytes(
            kit_mail(), filename="kit-a.eml", actor="browser-audit")
        key_a = batch_a["preview"]["candidates"][0]["candidate_id"]
        _analyze(service, batch_a["batch"]["id"], batch_a["plan"], key_a)
        # batch B: staged proposal (staged badge; not adopted)
        batch_b = service.batches.import_eml_bytes(
            kit_mail(alt_description=True), filename="kit-b.eml",
            actor="browser-audit")
        key_b = batch_b["preview"]["candidates"][0]["candidate_id"]
        _analyze(service, batch_b["batch"]["id"], batch_b["plan"], key_b)
        # batch C: provider failure with script-like error text
        batch_c = service.batches.import_eml_bytes(
            kit_mail(alt_description=True, alt_numeric_columns=True),
            filename="kit-c.eml", actor="browser-audit")
        key_c = batch_c["preview"]["candidates"][0]["candidate_id"]
        _analyze(service, batch_c["batch"]["id"], batch_c["plan"], key_c)

        pump = service.model_jobs.pump(owner="browser-audit")
        batches = [
            {"batch_id": batch_a["batch"]["id"], "plan_id": batch_a["plan"]["id"],
             "candidate": key_a},
            {"batch_id": batch_b["batch"]["id"], "plan_id": batch_b["plan"]["id"],
             "candidate": key_b},
            {"batch_id": batch_c["batch"]["id"], "plan_id": batch_c["plan"]["id"],
             "candidate": key_c},
        ]
        # The fake provider's third call is the script-like failure; the queue
        # order is deterministic only by (created_at, id), so derive the roles
        # from the actual job results instead of assuming a batch order.
        errored = None
        with_proposal = []
        for item in batches:
            jobs = service.model_jobs.list_jobs(batch_id=item["batch_id"])
            job = jobs[0] if jobs else None
            proposals = [
                row for row in service.proposal_store.list_proposals(
                    batch_id=item["batch_id"], status="pending")
                if str(row.get("candidate_key")) == item["candidate"]
            ]
            if job is not None and str(job["status"]) != "succeeded":
                errored = {**item, "job_id": job["id"],
                           "job_status": job["status"],
                           "error": job.get("error")}
            elif proposals:
                with_proposal.append({**item,
                                      "proposal_id": proposals[-1]["proposal_id"]})
        assert len(with_proposal) == 2, with_proposal
        pending = with_proposal[0]
        staged_item = with_proposal[1]
        staged = service.mapping_confirm.stage_proposal(
            staged_item["proposal_id"], batch_id=staged_item["batch_id"],
            plan_id=str(staged_item["plan_id"]),
            candidate_key=staged_item["candidate"],
            actor="web-admin", reason="browser fixture: stage preparation")
        fixture["batch_pending"] = pending
        fixture["batch_staged"] = {
            **staged_item,
            "mapping_digest": staged["block"]["mapping_digest"],
        }
        fixture["batch_error"] = errored
        fixture["pump"] = {
            "provider_calls": pump.get("provider_calls"),
            "processed": pump.get("processed"),
            "published": pump.get("published"),
        }

        # rules: one draft (enable form), one enabled (audit history)
        service.rule_registry.create_rule(
            rule_key="browser_rule_draft", name="浏览器合成草稿规则",
            mapping_template=_rule_template(),
            applies_to={"kind": "parts", "profile": "parts_invoice_v1"},
            profile_pins=current_pins(["parts_invoice_v1"]),
            test_source={"fixture": "reviews/p4-independent/browser_fixture.py"},
            actor="browser-audit", role="operator", reason="browser draft rule")
        service.rule_registry.create_rule(
            rule_key="browser_rule_enabled", name="浏览器合成启用规则",
            mapping_template=_rule_template(),
            applies_to={"kind": "machine", "profile": "parts_invoice_v1"},
            profile_pins=current_pins(["parts_invoice_v1"]),
            test_source={"fixture": "reviews/p4-independent/browser_fixture.py"},
            actor="browser-audit", role="operator", reason="browser enabled rule")
        service.rule_registry.review_rule(
            rule_key="browser_rule_enabled", version=1, action="enable",
            actor="reviewer-audit", role="reviewer",
            reason="browser fixture independent review")
        fixture["rules"] = ["browser_rule_draft", "browser_rule_enabled"]
        fixture["ai_mode"] = service.settings.current().ai_mode
        fixture["legacy_trace_url"] = (
            f"/tasks/{legacy['one']['task_id']}/trace"
            f"?artifact_id={legacy['one']['artifact_id']}&cell=B6")
        fixture["cross_ticket_url"] = (
            f"/tasks/{legacy['one']['task_id']}/trace"
            f"?artifact_id={legacy['two']['artifact_id']}&cell=B6")
        fixture["review_url_pending"] = (
            f"/batches/{pending['batch_id']}/review"
            f"?candidate={pending['candidate']}")
        fixture["review_url_staged"] = (
            f"/batches/{staged_item['batch_id']}/review"
            f"?candidate={staged_item['candidate']}")
        fixture["model_jobs_url"] = (
            f"/model-jobs?batch={errored['batch_id']}" if errored else "/model-jobs")
    finally:
        service.close()

    (runtime / "fixture.json").write_text(
        json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")
    return fixture


def serve(runtime: Path, fixture: dict) -> None:
    import uvicorn
    from cater.app.application import AppService
    from cater.app.engine import CoreProcessEngine
    from cater.app.mail.simulator import SimulatorMailGateway
    from cater.app.web.app import create_app

    from dataclasses import replace
    base = lib.make_config(runtime)
    config = replace(base, web=replace(base.web, host="127.0.0.1", port=PORT))
    service = AppService(config, engine=CoreProcessEngine(),
                         gateway=SimulatorMailGateway(), recover=False)
    app = create_app(service)
    print(json.dumps({"serving": f"http://127.0.0.1:{PORT}",
                      "fixture": fixture}, ensure_ascii=False, default=str),
          flush=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", default="/tmp/p4-browser-fixture")
    parser.add_argument("--fresh", action="store_true")
    parser.add_argument("--build-only", action="store_true")
    args = parser.parse_args()
    runtime = Path(args.runtime).resolve()
    if "p4-browser" not in runtime.name:
        print("refusing runtime path that is not an audit fixture", file=sys.stderr)
        return 2
    if args.fresh and runtime.exists():
        shutil.rmtree(runtime)
    runtime.mkdir(parents=True, exist_ok=True)
    if (runtime / "runtime" / "cater.sqlite3").exists():
        fixture = json.loads((runtime / "fixture.json").read_text())
    else:
        fixture = build(runtime)
    print(json.dumps(fixture, ensure_ascii=False, indent=2, default=str))
    if not args.build_only:
        serve(runtime, fixture)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
