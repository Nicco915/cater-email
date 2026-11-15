"""Build/serve the v2 independent browser evidence fixture on loopback 8995.

Synthetic only: real SQLite + real core output + committed fake model provider;
no coordinator/author runtime, credentials, mail or model service.
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_lib as lib  # noqa: E402
from helpers import build_machine_xlsx, make_mail, raw_message  # noqa: E402
from test_mapping_freeze import kit_mail  # noqa: E402
from test_model_jobs import _proposal_payload  # noqa: E402
from cater.core.model.provider import FakeModelProvider  # noqa: E402
from cater.app.engine import CoreProcessEngine, CoreUnavailable  # noqa: E402
from cater.app.batch_destinations import BatchDestinationService  # noqa: E402
from cater.app.batch_offline import BatchOfflineRunner  # noqa: E402
from cater.app.web.security import CSRF_FIELD  # noqa: E402

PORT = 8995


class BoomEngine:
    def process_job(self, request):  # noqa: ANN001
        raise CoreUnavailable("browser fixture technical failure")


class MislabelEngine:
    def process_job(self, request):  # noqa: ANN001
        import hashlib
        output_dir = Path(request["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)
        workbook = openpyxl.load_workbook(
            lib.CHECKOUT / "templates" / "parts_ledger.xlsx")
        sheet = workbook["导入模板"]
        sheet["B6"] = "SYN-LABEL-001"
        sheet["D6"] = 2
        target = output_dir / "出口台账表体.xlsx"
        workbook.save(target)
        workbook.close()
        data = target.read_bytes()
        return {
            "status": "ready", "kind": "parts",
            "records": [{"record_key": "SYN-LABEL-001"}], "issues": [],
            "artifacts": [{
                "path": str(target), "filename": target.name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "size_bytes": len(data), "kind": "parts_ledger",
                "template": "parts_ledger", "template_sha256": "0" * 64}],
            "provenance": [{"record_key": "SYN-LABEL-001",
                            "field": "part_code",
                            "value": "SYN-LABEL-001", "row_index": 0,
                            "source": {"type": "fixed", "detail": "synthetic"}}],
            "business_identity": "SYN-LABEL-001",
            "content_hash": "synthetic", "layout": {},
        }


def same_name_workbook(invoice, mso, serial, amount, label):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Invoice"
    ws.cell(1, 1, f"INVOICE NO.: {invoice}")
    ws.cell(3, 1, "MODEL")
    ws.cell(3, 2, "MSO#")
    ws.cell(3, 3, "SERIAL#")
    ws.cell(4, 1, "TESTMODEL")
    ws.cell(4, 2, mso)
    ws.cell(4, 3, serial)
    ws.cell(6, 1, "TOTAL AMOUNT (IN WORDS): SAY USD ONLY")
    ws.cell(6, 7, amount)
    pl = wb.create_sheet("Packing list")
    pl.cell(2, 1, "DESCRIPTION OF GOODS")
    pl.cell(2, 2, "QTY")
    pl.cell(2, 3, "NET WEIGHT (KGS)")
    pl.cell(2, 4, "GROSS WEIGHT (KGS)")
    pl.cell(3, 1, label)
    pl.cell(3, 3, 100)
    pl.cell(3, 4, 110)
    pl.cell(4, 1, "TOTAL")
    pl.cell(4, 2, 1)
    pl.cell(4, 3, 100)
    pl.cell(4, 4, 110)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def build(runtime: Path) -> dict:
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    base = lib.make_config(runtime)
    config = replace(base, web=replace(base.web, host="127.0.0.1",
                                       port=PORT))
    from cater.app.application import AppService
    from cater.app.mail.simulator import SimulatorMailGateway
    service = AppService(config, engine=CoreProcessEngine(),
                         gateway=SimulatorMailGateway(),
                         model_provider=provider)
    fixture: dict = {"base_url": f"http://127.0.0.1:{PORT}"}
    try:
        service.settings.update({"ai.mode": "assisted"}, actor="v2-browser",
                                reason="v2 browser fixture assisted")

        # Pending proposal for preview page.
        pending = service.batches.import_eml_bytes(
            kit_mail(), filename="preview.eml", actor="v2-browser")
        pending_key = pending["preview"]["candidates"][0]["candidate_id"]
        service.model_jobs.route_candidate(
            batch_id=pending["batch"]["id"], candidate_key=pending_key,
            actor="v2-browser")
        # Confirmed + offline trace batch.
        confirmed = service.batches.import_eml_bytes(
            kit_mail(alt_description=True), filename="e2e.eml",
            actor="v2-browser")
        confirmed_key = confirmed["preview"]["candidates"][0]["candidate_id"]
        service.model_jobs.route_candidate(
            batch_id=confirmed["batch"]["id"], candidate_key=confirmed_key,
            actor="v2-browser")
        service.model_jobs.pump(owner="v2-browser")
        # preview proposal
        proposals = [
            p for p in service.proposal_store.list_proposals(
                batch_id=pending["batch"]["id"], status="pending")
            if str(p.get("candidate_key")) == pending_key]
        preview_proposal = proposals[-1]
        # stage/confirm the second proposal
        proposals2 = [
            p for p in service.proposal_store.list_proposals(
                batch_id=confirmed["batch"]["id"], status="pending")
            if str(p.get("candidate_key")) == confirmed_key]
        proposal2 = proposals2[-1]
        service.mapping_confirm.stage_proposal(
            proposal2["proposal_id"], batch_id=confirmed["batch"]["id"],
            plan_id=confirmed["plan"]["id"], candidate_key=confirmed_key,
            actor="web-admin", reason="v2 browser staging")
        outcome = service.batches.confirm_and_create(
            confirmed["batch"]["id"], plan_id=confirmed["plan"]["id"],
            fingerprint=confirmed["plan"]["source_fingerprint"],
            selected=[confirmed_key], exclusions={}, actor="web-admin",
            staged_proposals={confirmed_key: proposal2["proposal_id"]})
        task_id = outcome["tasks"][0]["task_id"]
        BatchDestinationService(
            service.db, service.references, service.tasks, service.logger
        ).confirm_destinations(
            confirmed["batch"]["id"], plan_id=confirmed["plan"]["id"],
            updates=[{"task_id": task_id, "country": "FRA",
                      "expected_revision": 0}],
            actor="web-admin", reason="v2 browser destination",
            expected_reference_version=service.references.reference_version())
        out_dir = runtime.parent / "offline-e2e"
        runner = BatchOfflineRunner(config)
        try:
            report = runner.run_task(task_id, out_dir, actor="cli-offline",
                                     register_trace=True)
        finally:
            runner.close()
        run_id = report["trace_registration"]["run_id"]
        run = service.offline_trace.get_run(run_id, task_id=task_id, version=1)
        artifact = run["artifacts"][0]
        fixture["e2e"] = {
            "batch_id": confirmed["batch"]["id"],
            "candidate": confirmed_key,
            "plan_id": confirmed["plan"]["id"],
            "proposal_id": proposal2["proposal_id"],
            "task_id": task_id,
            "run_id": run_id,
            "artifact_key": artifact["artifact_key"],
            "trace_cell_url": (f"/tasks/{task_id}/trace?version=1"
                               f"&run_id={run_id}&artifact="
                               f"{artifact['artifact_key']}&cell=B6"),
            "trace_record_url": (f"/tasks/{task_id}/trace?version=1"
                                 f"&run_id={run_id}&record_key=SYN-P001"
                                 "&field=unit_price"),
        }
        fixture["preview"] = {
            "batch_id": pending["batch"]["id"],
            "candidate": pending_key,
            "plan_id": pending["plan"]["id"],
            "proposal_id": preview_proposal["proposal_id"],
            "url": (f"/batches/{pending['batch']['id']}/review"
                    f"?candidate={pending_key}"),
        }

        # Legacy duplicate with legacy row shape (F1).
        dup = service.submit_offline_sources(
            sender="tester@example.com", kind="parts", destination="多哥",
            source_paths=[lib.parts_workbook(runtime.parent / "dup.xlsx", [
                ("SYN-BROWSE-DUP", 2, 10.5, "US", 1.5, 3.0, "8414809090"),
                ("SYN-BROWSE-DUP", 1, 4.25, "US", 2.0, 2.0, "8414809090")],
                invoice_no="SYN-BROWSE-DUP-INV")])
        service.tasks.replace_provenance(
            dup["id"], 1, lib.legacy_provenance_seed(service, dup["id"], 1))
        fixture["duplicate"] = {
            "task_id": dup["id"],
            "url": (f"/tasks/{dup['id']}/trace"
                    "?record_key=SYN-BROWSE-DUP&field=qty"),
        }

        # Version binding v1/v3 (F3).
        versioned = service.submit_offline_sources(
            sender="tester@example.com", kind="parts", destination="多哥",
            source_paths=[lib.parts_workbook(runtime.parent / "version.xlsx", [
                ("SYN-BROWSE-VER", 2, 10.5, "US", 1.5, 3.0, "8414809090")],
                invoice_no="SYN-BROWSE-VER-INV")])
        v1_artifact = service.tasks.artifacts(versioned["id"], 1)[0]
        service.engine = BoomEngine()
        service.reprocess_task(versioned["id"], actor="v2-browser",
                               regenerate_only=True)
        service.engine = CoreProcessEngine()
        correction = make_mail(
            sender="tester@example.com",
            subject=f"Re: [CATER {versioned['id']} v2] 配件发票",
            text=f"任务编号：{versioned['id']}\n"
                 "修正：SYN-BROWSE-VER.qty=7",
            message_id="<v2-browser-version@example.com>")
        service.ingest(raw_message(correction, uid=2))
        current = service.tasks.require(versioned["id"])
        fixture["version"] = {
            "task_id": versioned["id"],
            "v1_artifact": v1_artifact["id"],
            "v3_artifact": service.tasks.artifacts(versioned["id"], 3)[0]["id"],
            "v1_qty2_url": (f"/tasks/{versioned['id']}/trace?version=1"
                            "&record_key=SYN-BROWSE-VER&field=qty"),
            "mismatch_url": (f"/tasks/{versioned['id']}/trace?version=1"
                             f"&artifact_id="
                             f"{service.tasks.artifacts(versioned['id'], 3)[0]['id']}"
                             "&cell=D6"),
            "current_version": int(current["version"]),
        }

        # Machine structured inputs (F4) + reference.
        service.references.create_machine(
            "SEMTEST", english_name="SEMTEST WHEEL LOADER",
            hs_code="8429510000", product_name="装载机",
            declaration="1|0|合成申报要素|无|无|无|无|无|无",
            special_rule_confirmed=True, actor="v2-browser")
        workbook = build_machine_xlsx(runtime.parent / "machine.xlsx")
        headers = ["Regional", "Order", "Dealer Order", "Cust. Purch. Order",
                   "Dealer", "Ship-to Party", "Dealer Name", "Material",
                   "SO Serial Number", "Total Sales Price"]
        rows = [["AMS", "620192963", "9400015379", "FAKE001", "UM16", "UM16",
                 "SOTREQ S.A.", "SEMTEST", "SYN000001A", "50000.00"],
                ["AMS", "0620192964", "9400015381", "FAKE002", "UM16", "UM16",
                 "SOTREQ S.A.", "SEMTEST", "SYN000002B", "50000.00"]]
        text = "\n".join(["\t".join(headers)]
                         + ["\t".join(row) for row in rows])
        machine = service.ingest(raw_message(make_mail(
            text="目的国：法国\n" + text,
            attachments=(("machine.xlsx", workbook.read_bytes()),),
            message_id="<v2-browser-machine@example.com>"), uid=1))
        fixture["machine"] = {
            "task_id": machine.task_id,
            "trace_unit_url": (f"/tasks/{machine.task_id}/trace"
                               "?record_key=FAKE001&field=unit_net_weight"),
            "trace_reference_url": (f"/tasks/{machine.task_id}/trace"
                                    "?record_key=FAKE001&field=hs_code"),
        }

        # Unverified template label (F7).
        unverified_source = runtime.parent / "unverified.xlsx"
        unverified_source.write_bytes(b"synthetic")
        service.engine = MislabelEngine()
        unverified = service.submit_offline_sources(
            sender="tester@example.com", kind="parts", destination="多哥",
            source_paths=[unverified_source])
        service.engine = CoreProcessEngine()
        unverified_artifact = service.tasks.artifacts(unverified["id"])[0]
        fixture["unverified"] = {
            "task_id": unverified["id"],
            "artifact_id": unverified_artifact["id"],
            "url": (f"/tasks/{unverified['id']}/trace"
                    f"?artifact_id={unverified_artifact['id']}&cell=B6"),
        }

        # Same-name candidate-scoped evidence (F6).
        first = same_name_workbook("INV-A", "MSOA1", "S000001", 1000,
                                   "AUDIT-A-ROW")
        second = same_name_workbook("INV-B", "MSOB1", "S000002", 2000,
                                    "AUDIT-B-ROW")
        same = service.batches.import_eml_bytes(make_mail(
            subject="同名附件", text="见附件",
            html=('<html><body><table><tr><td>MSO</td>'
                  '<td>Serial Number</td><td>Total Sales Price</td></tr>'
                  '<tr><td>MSOA1</td><td>S000001</td><td>1000</td></tr>'
                  '<tr><td>MSOB1</td><td>S000002</td><td>2000</td></tr>'
                  '</table></body></html>'),
            attachments=(("invoice.xlsx", first), ("invoice.xlsx", second))),
            filename="same.eml", actor="v2-browser")
        cands = same["preview"]["candidates"]
        fixture["same_name"] = [{
            "batch_id": same["batch"]["id"],
            "candidate": c["candidate_id"],
            "url": (f"/batches/{same['batch']['id']}/review"
                    f"?candidate={c['candidate_id']}"),
        } for c in cands]

        # Cross-ticket 404: the machine artifact queried under the duplicate task.
        machine_artifact = service.tasks.artifacts(
            str(machine.task_id))[0]
        fixture["cross_ticket_url"] = (
            f"/tasks/{fixture['duplicate']['task_id']}/trace"
            f"?artifact_id={machine_artifact['id']}&cell=B6")

        # Rule page.
        from test_mapping_freeze import _rule_template
        from cater.app.registry import current_pins
        service.rule_registry.create_rule(
            rule_key="v2_browser_rule", name="V2 浏览器合成规则",
            mapping_template=_rule_template(),
            applies_to={"kind": "machine", "profile": "parts_invoice_v1"},
            profile_pins=current_pins(["parts_invoice_v1"]),
            test_source={"fixture": "reviews/p4-independent/v2"},
            actor="v2-browser", role="operator", reason="browser rule")
        service.rule_registry.review_rule(
            rule_key="v2_browser_rule", version=1, action="enable",
            actor="reviewer", role="reviewer", reason="browser review")
        fixture["rules_url"] = "/rules"
        fixture["settings_url"] = "/settings"
        fixture["model_jobs_url"] = "/model-jobs"
        fixture["ai_mode"] = service.settings.current().ai_mode
    finally:
        service.close()
    (runtime / "fixture.json").write_text(
        json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")
    return fixture


def serve(runtime: Path) -> None:
    import uvicorn
    from cater.app.application import AppService
    from cater.app.engine import CoreProcessEngine
    from cater.app.mail.simulator import SimulatorMailGateway
    from cater.app.web.app import create_app
    base = lib.make_config(runtime)
    config = replace(base, web=replace(base.web, host="127.0.0.1",
                                       port=PORT))
    service = AppService(config, engine=CoreProcessEngine(),
                         gateway=SimulatorMailGateway(), recover=False)
    app = create_app(service)
    print(json.dumps({"serving": f"http://127.0.0.1:{PORT}"}), flush=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", default="/tmp/p4v2-browser-fixture")
    parser.add_argument("--fresh", action="store_true")
    parser.add_argument("--build-only", action="store_true")
    args = parser.parse_args()
    runtime = Path(args.runtime).resolve()
    if "p4v2-browser" not in runtime.name:
        print("refusing non-audit runtime path", file=sys.stderr)
        return 2
    if args.fresh and runtime.exists():
        import shutil
        shutil.rmtree(runtime)
    runtime.mkdir(parents=True, exist_ok=True)
    if (runtime / "runtime" / "cater.sqlite3").exists():
        fixture = json.loads((runtime / "fixture.json").read_text())
    else:
        fixture = build(runtime)
    print(json.dumps(fixture, ensure_ascii=False, indent=2))
    if not args.build_only:
        serve(runtime)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
