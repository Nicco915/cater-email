"""Build/serve the v4 independent browser evidence fixtures (loopback only).

Synthetic SQLite/core outputs and fake model provider. No coordinator/runtime,
credentials, commercial mail or network.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_lib as lib  # noqa: E402
from helpers import build_machine_xlsx, make_mail, raw_message  # noqa: E402
from test_mapping_freeze import kit_mail  # noqa: E402
from test_model_jobs import _proposal_payload  # noqa: E402
from cater.core.model.provider import FakeModelProvider  # noqa: E402
from cater.app.engine import CoreProcessEngine  # noqa: E402
from cater.app.batch_destinations import BatchDestinationService  # noqa: E402
from cater.app.batch_offline import BatchOfflineRunner  # noqa: E402
from cater.app.application import AppService  # noqa: E402
from cater.app.mail.simulator import SimulatorMailGateway  # noqa: E402
from cater.app.web.app import create_app  # noqa: E402

PORT_MAIN = 8996
PORT_ROLLBACK = 8997
PORT_RETAINED = 8998


def make_config(runtime: Path, port: int):
    base = lib.make_config(runtime)
    return replace(base, web=replace(base.web, host="127.0.0.1", port=port))


def make_service(runtime: Path, port: int):
    return AppService(
        make_config(runtime, port), engine=CoreProcessEngine(),
        gateway=SimulatorMailGateway(),
        model_provider=FakeModelProvider(
            lambda request: _proposal_payload(request)))


def confirm(service, mail, label):
    service.settings.update({"ai.mode": "assisted"}, actor="v5-browser",
                            reason="v4 browser assisted")
    imported = service.batches.import_eml_bytes(
        mail, filename=f"{label}.eml", actor="v5-browser")
    batch_id = imported["batch"]["id"]
    plan = imported["plan"]
    key = imported["preview"]["candidates"][0]["candidate_id"]
    service.model_jobs.route_candidate(
        batch_id=batch_id, candidate_key=key, actor="v5-browser")
    service.model_jobs.pump(owner="v5-browser")
    proposal = [p for p in service.proposal_store.list_proposals(
        batch_id=batch_id, status="pending")
        if str(p.get("candidate_key")) == key][-1]
    service.mapping_confirm.stage_proposal(
        proposal["proposal_id"], batch_id=batch_id, plan_id=plan["id"],
        candidate_key=key, actor="v5-browser", reason="v4 browser stage")
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=plan["id"],
        fingerprint=plan["source_fingerprint"], selected=[key],
        exclusions={}, actor="v5-browser",
        staged_proposals={key: proposal["proposal_id"]})
    task_id = outcome["tasks"][0]["task_id"]
    BatchDestinationService(
        service.db, service.references, service.tasks, service.logger
    ).confirm_destinations(
        batch_id, plan_id=plan["id"],
        updates=[{"task_id": task_id, "country": "FRA",
                  "expected_revision": 0}], actor="v5-browser",
        reason="v4 browser destination",
        expected_reference_version=service.references.reference_version())
    return batch_id, plan, key, task_id


def build_main(runtime: Path) -> dict:
    service = make_service(runtime, PORT_MAIN)
    fixture: dict = {"base_url": f"http://127.0.0.1:{PORT_MAIN}"}
    try:
        batch_id, plan, key, task_id = confirm(
            service, kit_mail(alt_description=True), "e2e")
        out = runtime.parent / "offline-v4-e2e"
        runner = BatchOfflineRunner(make_config(runtime, PORT_MAIN))
        try:
            report = runner.run_task(task_id, out, actor="cli-offline",
                                     register_trace=True)
        finally:
            runner.close()
        run_id = report["trace_registration"]["run_id"]
        run = service.offline_trace.get_run(run_id, task_id=task_id, version=1)
        artifact = run["artifacts"][0]
        fixture["e2e"] = {
            "batch_id": batch_id, "task_id": task_id, "run_id": run_id,
            "artifact_key": artifact["artifact_key"],
            "record_url": (f"/tasks/{task_id}/trace?version=1&run_id={run_id}"
                           "&record_key=SYN-P001&field=unit_price"),
            "cell_url": (f"/tasks/{task_id}/trace?version=1&run_id={run_id}"
                         f"&artifact={artifact['artifact_key']}&cell=B6"),
        }

        # Machine structured inputs: one clean, one wrong-unit, one missing
        # retained mail. Both trace query modes are captured.
        service.references.create_machine(
            "SEMTEST", english_name="SEMTEST WHEEL LOADER",
            hs_code="8429510000", product_name="装载机",
            declaration="1|0|合成申报要素|无|无|无|无|无|无",
            special_rule_confirmed=True, actor="v5-browser")
        headers = ["Regional", "Order", "Dealer Order", "Cust. Purch. Order",
                   "Dealer", "Ship-to Party", "Dealer Name", "Material",
                   "SO Serial Number", "Total Sales Price"]
        rows = [["AMS", "620192963", "9400015379", "FAKE001", "UM16", "UM16",
                 "SOTREQ S.A.", "SEMTEST", "SYN000001A", "50000.00"],
                ["AMS", "0620192964", "9400015381", "FAKE002", "UM16", "UM16",
                 "SOTREQ S.A.", "SEMTEST", "SYN000002B", "50000.00"]]
        text = "\n".join(["\t".join(headers)]
                          + ["\t".join(row) for row in rows])

        def make_machine(message_id, filename, uid):
            workbook = build_machine_xlsx(runtime.parent / filename)
            return service.ingest(raw_message(make_mail(
                text="目的国：法国\n" + text,
                attachments=(("machine.xlsx", workbook.read_bytes()),),
                message_id=message_id), uid=uid))

        good = make_machine("<v5-browser-good@example.com>",
                            "machine-good.xlsx", 1)
        wrong = make_machine("<v5-browser-wrong@example.com>",
                             "machine-wrong.xlsx", 2)
        fixture["machine_good"] = {
            "task_id": good.task_id,
            "record_url": (f"/tasks/{good.task_id}/trace"
                           "?record_key=FAKE001&field=unit_net_weight"),
            "cell_url": (f"/tasks/{good.task_id}/trace"
                         f"?artifact_id={service.tasks.artifacts(good.task_id)[0]['id']}"
                         "&cell=N6"),
            "so_url": (f"/tasks/{good.task_id}/trace"
                       "?record_key=FAKE001&field=so"),
        }
        fixture["machine_wrong"] = {
            "task_id": wrong.task_id,
            "record_url": (f"/tasks/{wrong.task_id}/trace"
                           "?record_key=FAKE001&field=unit_net_weight"),
            "cell_url": (f"/tasks/{wrong.task_id}/trace"
                         f"?artifact_id={service.tasks.artifacts(wrong.task_id)[0]['id']}"
                         "&cell=N6"),
        }
        rows_prov = service.tasks.provenance(wrong.task_id, 1)
        for row in rows_prov:
            if row.get("field") == "unit_net_weight":
                sr = row.get("source_ref") or {}
                for item in sr.get("inputs") or []:
                    if item.get("name") == "net_weight_total":
                        item["unit"] = "WRONG_UNIT"
                row["source_ref"] = sr
        service.tasks.replace_provenance(wrong.task_id, 1, rows_prov)
        raw_mail = service.db.fetchone(
            "SELECT raw_path FROM mail_messages WHERE task_id = ?",
            (good.task_id,))
        mail_path = Path(raw_mail["raw_path"])
        mail_path.unlink()
        fixture["machine_missing_mail"] = {
            "so_url": fixture["machine_good"]["so_url"]}

        # Historical template drift: current safe template copy changes, not
        # the execution-bound artifact hash.
        drift = service.submit_offline_sources(
            sender="tester@example.com", kind="parts", destination="多哥",
            source_paths=[lib.parts_workbook(runtime.parent / "drift-v4.xlsx", [
                ("SYN-V4-DRIFT", 2, 10.5, "US", 1.5, 3.0, "8414809090")],
                invoice_no="SYN-V4-DRIFT")])
        drift_artifact = service.tasks.artifacts(drift["id"])[0]
        safe = runtime.parent / "templates-v4-safe"
        safe.mkdir(exist_ok=True)
        for name in ("parts_ledger.xlsx", "machine_materials.xlsx",
                     "machine_comm.xlsx"):
            import shutil
            shutil.copyfile(lib.CHECKOUT / "templates" / name, safe / name)
        os.environ["CATER_TEMPLATE_DIR"] = str(safe)
        import openpyxl
        wb = openpyxl.load_workbook(safe / "parts_ledger.xlsx")
        wb["导入模板"]["A1"] = "V4 CURRENT TEMPLATE DRIFT"
        wb.save(safe / "parts_ledger.xlsx")
        wb.close()
        fixture["template_drift"] = {
            "task_id": drift["id"], "artifact_id": drift_artifact["id"],
            "url": (f"/tasks/{drift['id']}/trace"
                    f"?artifact_id={drift_artifact['id']}&cell=B6"),
        }

        # Real artifact-byte tamper -> untrusted.
        tamper = service.submit_offline_sources(
            sender="tester@example.com", kind="parts", destination="多哥",
            source_paths=[lib.parts_workbook(runtime.parent / "tamper-v4.xlsx", [
                ("SYN-V4-TAMPER", 2, 10.5, "US", 1.5, 3.0, "8414809090")],
                invoice_no="SYN-V4-TAMPER")])
        tamper_artifact = service.tasks.artifacts(tamper["id"])[0]
        wb = openpyxl.load_workbook(tamper_artifact["path"])
        wb["导入模板"]["B6"] = "TAMPERED-VALUE"
        wb.save(tamper_artifact["path"])
        wb.close()
        fixture["artifact_tamper"] = {
            "task_id": tamper["id"], "artifact_id": tamper_artifact["id"],
            "url": (f"/tasks/{tamper['id']}/trace"
                    f"?artifact_id={tamper_artifact['id']}&cell=B6"),
        }

        fixture["health_url"] = "/health"
        fixture["batch_id"] = batch_id
        wrong_art = service.tasks.artifacts(wrong.task_id)[0]
        fixture["cross_ticket_url"] = (
            f"/tasks/{task_id}/trace?artifact_id={wrong_art['id']}&cell=B6")
    finally:
        service.close()
    (runtime / "fixture.json").write_text(
        json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")
    return fixture


def build_rollback(runtime: Path) -> dict:
    service = make_service(runtime, PORT_ROLLBACK)
    fixture: dict = {"base_url": f"http://127.0.0.1:{PORT_ROLLBACK}"}
    try:
        task = service.submit_offline_sources(
            sender="tester@example.com", kind="parts", destination="多哥",
            source_paths=[lib.parts_workbook(runtime.parent / "rollback-v4.xlsx", [
                ("SYN-V4-ROLLBACK", 1, 1, "US", 1, 1, "8414809090")],
                invoice_no="SYN-V4-ROLLBACK")])
        service.db.execute(
            "CREATE TRIGGER p4_v4_browser_clear_fail BEFORE DELETE ON tasks "
            "BEGIN SELECT RAISE(ABORT, 'forced v4 browser clear failure'); END")
        fixture["task_id"] = task["id"]
        fixture["health_url"] = "/health"
        fixture["trigger"] = "p4_v4_browser_clear_fail"
    finally:
        service.close()
    (runtime / "fixture.json").write_text(
        json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")
    return fixture


class RetainedRecoveryService(AppService):
    """Synthetic persistent restore failure for the actual clear UI path.

    This is a failure-injection service, not a mocked result: clear_test_data
    actually moves files, writes the recovery manifest, hits a DB trigger and
    receives a persistent restore failure; the HTTP page renders that actual
    ValidationError.
    """

    def _restore_quarantine(self, moved):
        return 0, ["forced persistent restore failure"], list(moved)


def build_retained(runtime: Path) -> dict:
    service = make_service(runtime, PORT_RETAINED)
    fixture: dict = {"base_url": f"http://127.0.0.1:{PORT_RETAINED}"}
    try:
        task = service.submit_offline_sources(
            sender="tester@example.com", kind="parts", destination="多哥",
            source_paths=[lib.parts_workbook(runtime.parent / "retained-v5.xlsx", [
                ("SYN-V5-RETAINED", 1, 1, "US", 1, 1, "8414809090")],
                invoice_no="SYN-V5-RETAINED")])
        service.db.execute(
            "CREATE TRIGGER p4_v5_retained_fail BEFORE DELETE ON tasks "
            "BEGIN SELECT RAISE(ABORT, 'forced v5 retained DB failure'); END")
        fixture["task_id"] = task["id"]
        fixture["health_url"] = "/health"
        fixture["trigger"] = "p4_v5_retained_fail"
    finally:
        service.close()
    (runtime / "fixture.json").write_text(
        json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")
    return fixture


def build_off(runtime: Path) -> dict:
    service = make_service(runtime, 8999)
    fixture: dict = {"base_url": "http://127.0.0.1:8999"}
    try:
        service.settings.update({"ai.mode": "off"}, actor="v5-browser",
                                reason="V5 off browser state")
        imported = service.batches.import_eml_bytes(
            kit_mail(alt_description=True), filename="off-v5.eml",
            actor="v5-browser")
        key = imported["preview"]["candidates"][0]["candidate_id"]
        fixture["off_batch_url"] = (
            f"/batches/{imported['batch']['id']}/review?candidate={key}")
        fixture["settings_url"] = "/settings"
        fixture["model_jobs_url"] = "/model-jobs"
        fixture["ai_mode"] = service.settings.current().ai_mode
    finally:
        service.close()
    (runtime / "fixture.json").write_text(
        json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")
    return fixture


def serve(runtime: Path, port: int) -> None:
    import uvicorn
    service = AppService(make_config(runtime, port),
                         engine=CoreProcessEngine(),
                         gateway=SimulatorMailGateway(), recover=False)
    app = create_app(service)
    print(json.dumps({"serving": f"http://127.0.0.1:{port}"}), flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", required=True)
    parser.add_argument("--mode", choices=(
        "build-main", "build-rollback", "build-retained", "build-off",
        "serve-main", "serve-rollback", "serve-retained", "serve-off"),
                        required=True)
    args = parser.parse_args()
    runtime = Path(args.runtime).resolve()
    if args.mode == "build-main":
        print(json.dumps(build_main(runtime), ensure_ascii=False))
    elif args.mode == "build-rollback":
        print(json.dumps(build_rollback(runtime), ensure_ascii=False))
    elif args.mode == "build-retained":
        print(json.dumps(build_retained(runtime), ensure_ascii=False))
    elif args.mode == "build-off":
        print(json.dumps(build_off(runtime), ensure_ascii=False))
    elif args.mode == "serve-main":
        serve(runtime, PORT_MAIN)
    elif args.mode == "serve-rollback":
        serve(runtime, PORT_ROLLBACK)
    elif args.mode == "serve-retained":
        service = RetainedRecoveryService(
            make_config(runtime, PORT_RETAINED), engine=CoreProcessEngine(),
            gateway=SimulatorMailGateway(), recover=False)
        app = create_app(service)
        print(json.dumps({"serving": f"http://127.0.0.1:{PORT_RETAINED}"}),
              flush=True)
        import uvicorn
        uvicorn.run(app, host="127.0.0.1", port=PORT_RETAINED,
                    log_level="warning")
    else:
        serve(runtime, 8999)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
