"""Small synthetic preview/stage-state fixture for the browser follow-up.

Reuses the existing v5 fixture's synthetic service/config helpers. It only
opens loopback 9000 and never touches the candidate, main runtime or real mail.
"""
from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

V5 = Path(__file__).resolve().parents[1] / "v5"
sys.path.insert(0, str(V5))
import browser_fixture_v5 as base  # noqa: E402
import audit_lib as lib  # noqa: E402
from test_mapping_freeze import kit_mail  # noqa: E402
from test_model_jobs import _proposal_payload  # noqa: E402
from cater.core.model.provider import FakeModelProvider  # noqa: E402
from cater.app.application import AppService  # noqa: E402
from cater.app.engine import CoreProcessEngine  # noqa: E402
from cater.app.mail.simulator import SimulatorMailGateway  # noqa: E402
from cater.app.web.app import create_app  # noqa: E402

PORT = 9000
PORT_BEFORE = 9001


def make_service_before(runtime: Path):
    return AppService(
        replace(lib.make_config(runtime),
                web=replace(lib.make_config(runtime).web, host="127.0.0.1",
                           port=PORT_BEFORE)),
        engine=CoreProcessEngine(), gateway=SimulatorMailGateway(),
        model_provider=FakeModelProvider(
            lambda request: _proposal_payload(request)))


def build_before(runtime: Path) -> dict:
    service = make_service_before(runtime)
    fixture: dict = {"base_url": f"http://127.0.0.1:{PORT_BEFORE}"}
    try:
        service.settings.update({"ai.mode": "assisted"},
                                actor="v5-browser-followup",
                                reason="follow-up preview before state")
        imported = service.batches.import_eml_bytes(
            kit_mail(alt_description=True), filename="preview-before.eml",
            actor="v5-browser-followup")
        batch_id = imported["batch"]["id"]
        plan = imported["plan"]
        key = imported["preview"]["candidates"][0]["candidate_id"]
        service.model_jobs.route_candidate(
            batch_id=batch_id, candidate_key=key,
            actor="v5-browser-followup")
        service.model_jobs.pump(owner="v5-browser-followup")
        proposals = [p for p in service.proposal_store.list_proposals(
            batch_id=batch_id, status="pending")
            if str(p.get("candidate_key")) == key]
        proposal = proposals[-1]
        fixture["before"] = {
            "batch_id": batch_id, "plan_id": plan["id"],
            "candidate": key, "proposal_id": proposal["proposal_id"],
            "url": f"/batches/{batch_id}/review?candidate={key}",
            "tasks": service.db.scalar("SELECT COUNT(*) FROM tasks"),
            "batch_tasks": service.db.scalar(
                "SELECT COUNT(*) FROM batch_tasks"),
            "staged": False,
        }
    finally:
        service.close()
    (runtime / "fixture.json").write_text(
        json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")
    return fixture


def make_service(runtime: Path):
    return AppService(
        replace(lib.make_config(runtime),
                web=replace(lib.make_config(runtime).web, host="127.0.0.1",
                           port=PORT)),
        engine=CoreProcessEngine(), gateway=SimulatorMailGateway(),
        model_provider=FakeModelProvider(
            lambda request: _proposal_payload(request)))


def build(runtime: Path) -> dict:
    service = make_service(runtime)
    fixture: dict = {"base_url": f"http://127.0.0.1:{PORT}"}
    try:
        service.settings.update({"ai.mode": "assisted"},
                                actor="v5-browser-followup",
                                reason="follow-up preview state")
        imported = service.batches.import_eml_bytes(
            kit_mail(alt_description=True), filename="preview-followup.eml",
            actor="v5-browser-followup")
        batch_id = imported["batch"]["id"]
        plan = imported["plan"]
        key = imported["preview"]["candidates"][0]["candidate_id"]
        service.model_jobs.route_candidate(
            batch_id=batch_id, candidate_key=key,
            actor="v5-browser-followup")
        service.model_jobs.pump(owner="v5-browser-followup")
        proposals = [p for p in service.proposal_store.list_proposals(
            batch_id=batch_id, status="pending")
            if str(p.get("candidate_key")) == key]
        proposal = proposals[-1]
        fixture["before"] = {
            "batch_id": batch_id, "plan_id": plan["id"],
            "candidate": key, "proposal_id": proposal["proposal_id"],
            "url": f"/batches/{batch_id}/review?candidate={key}",
            "tasks": service.db.scalar("SELECT COUNT(*) FROM tasks"),
            "batch_tasks": service.db.scalar(
                "SELECT COUNT(*) FROM batch_tasks"),
        }
        service.mapping_confirm.stage_proposal(
            proposal["proposal_id"], batch_id=batch_id, plan_id=plan["id"],
            candidate_key=key, actor="v5-browser-followup",
            reason="stage only; do not adopt")
        fixture["after"] = {
            "url": f"/batches/{batch_id}/review?candidate={key}",
            "tasks": service.db.scalar("SELECT COUNT(*) FROM tasks"),
            "batch_tasks": service.db.scalar(
                "SELECT COUNT(*) FROM batch_tasks"),
            "proposal_id": proposal["proposal_id"],
        }
        fixture["stage_not_adopted"] = (
            fixture["after"]["tasks"] == fixture["before"]["tasks"] == 0
            and fixture["after"]["batch_tasks"] == 0)
    finally:
        service.close()
    (runtime / "fixture.json").write_text(
        json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")
    return fixture


def serve(runtime: Path) -> None:
    import uvicorn
    service = AppService(
        replace(lib.make_config(runtime),
                web=replace(lib.make_config(runtime).web, host="127.0.0.1",
                           port=PORT)),
        engine=CoreProcessEngine(), gateway=SimulatorMailGateway(),
        recover=False)
    app = create_app(service)
    print(json.dumps({"serving": f"http://127.0.0.1:{PORT}"}), flush=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", required=True)
    parser.add_argument("--mode", choices=(
        "build", "serve", "build-before", "serve-before"), required=True)
    args = parser.parse_args()
    runtime = Path(args.runtime).resolve()
    if args.mode == "build":
        print(json.dumps(build(runtime), ensure_ascii=False))
    elif args.mode == "build-before":
        print(json.dumps(build_before(runtime), ensure_ascii=False))
    elif args.mode == "serve-before":
        import uvicorn
        service = make_service_before(runtime)
        app = create_app(service)
        print(json.dumps({"serving": f"http://127.0.0.1:{PORT_BEFORE}"}),
              flush=True)
        uvicorn.run(app, host="127.0.0.1", port=PORT_BEFORE,
                    log_level="warning")
    else:
        serve(runtime)
