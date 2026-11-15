"""P4 rework 1 — regression tests for coordinator/audit findings.

Covers F1 (legacy duplicate ambiguity no 500), F2 (explicit offline-run trace
registration; default untouched), F3 (version-bound trace), F4/F9 (structured
calculation/reference/mail/merged evidence), F5 (multi-output record trace),
F6 (candidate-scoped same-name evidence), F7 (template label verification),
F8 (read-only adoption preview) and F10 (v-prefixed reference snapshot).
"""
from __future__ import annotations

import hashlib
import io
import json
import re
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

from cater.app.application import AppService
from cater.app.batch_destinations import BatchDestinationService
from cater.app.batch_offline import BatchOfflineRunner
from cater.app.engine import CoreProcessEngine, CoreUnavailable
from cater.app.mail.simulator import SimulatorMailGateway
from cater.app.offline_trace import OfflineTraceError
from cater.app.web.app import create_app
from cater.app.web.security import COOKIE_NAME, CSRF_FIELD
from cater.core.model.provider import FakeModelProvider

from batchkit import mail_table_html
from helpers import build_machine_xlsx, make_mail, raw_message
from test_mapping_freeze import DESTINATION, kit_mail
from test_model_jobs import _proposal_payload
from test_p4_review_trace import (_batch, _client, _csrf, _legacy_service,
                                  _proposal_for)

BASE_URL = "http://127.0.0.1:8765"


def _set_mode(service: AppService, mode: str) -> None:
    service.settings.update({"ai.mode": mode}, actor="tester",
                            reason=f"P4 rework 切到 {mode}")


def _start_assisted_batch(service: AppService):
    _set_mode(service, "assisted")
    batch_id, plan, key = _batch(service)
    service.model_jobs.route_candidate(
        batch_id=batch_id, candidate_key=key, actor="tester")
    service.model_jobs.pump(owner="worker")
    return batch_id, plan, key, _proposal_for(service, batch_id, key)


def _heading_version(html: str) -> str | None:
    match = re.search(r"任务\s*<span class=\"mono\">[^<]+</span>\s*·\s*v(\d+)",
                      html)
    return match.group(1) if match else None


def _displayed_output(html: str) -> list[str]:
    return re.findall(
        r"<dt>输出值</dt><dd class=\"pre\">([^<]*)</dd>", html)


# ---------------------------------------------------------------------------
# F1 — legacy duplicate rows without row_index degrade honestly, never 500
# ---------------------------------------------------------------------------
def test_legacy_duplicate_provenance_is_ambiguous_not_500(tmp_path):
    service, task = _legacy_service(tmp_path, duplicate=True)
    try:
        legacy_rows = []
        for item in service.tasks.provenance(task["id"], 1):
            legacy_rows.append({
                "record_key": item.get("record_key"),
                "field": item.get("field"),
                "value": item.get("value"),
                "source_kind": item.get("source_kind"),
                "source_ref": item.get("source_ref"),
                "mail_id": item.get("mail_id"),
            })
        service.tasks.replace_provenance(task["id"], 1, legacy_rows)
        assert all(item.get("row_index") is None
                   for item in service.tasks.provenance(task["id"], 1))
        with _client(service) as client:
            page = client.get(
                f"/tasks/{task['id']}/trace"
                "?record_key=SYN-P4-DUP&field=qty")
            assert page.status_code == 200
            assert "多个同键来源行" in page.text
            assert "部分" in page.text
        direct = service.review_trace.trace_record(
            task["id"], "SYN-P4-DUP", "qty")
        assert direct["completeness"]["status"] == "partial"
        assert any("同键" in warning for warning in direct["warnings"])
    finally:
        service.close()


# ---------------------------------------------------------------------------
# F3 — historical version binding (no latest-version fallback)
# ---------------------------------------------------------------------------
class _BoomEngine:
    def process_job(self, request):  # noqa: ANN001
        raise CoreUnavailable("synthetic technical failure for version test")


def test_trace_version_is_bound_to_record_and_artifact(tmp_path):
    service, task = _legacy_service(tmp_path)
    try:
        task_id = task["id"]
        v1_artifact = service.tasks.artifacts(task_id, 1)[0]
        service.engine = _BoomEngine()
        service.reprocess_task(task_id, actor="tester", regenerate_only=True)
        assert service.tasks.require(task_id)["version"] == 2
        service.engine = CoreProcessEngine()
        correction = make_mail(
            sender="tester@example.com",
            subject=f"Re: [CATER {task_id} v2] 配件发票",
            text=f"任务编号：{task_id}\n修正：SYN-P4-001.qty=7",
            message_id="<p4-rework-version@example.com>")
        service.ingest(raw_message(correction, uid=2))
        current = service.tasks.require(task_id)
        assert current["status"] == "READY_TO_SEND"
        assert int(current["version"]) == 3
        v3_artifact = service.tasks.artifacts(task_id, 3)[0]

        v1 = service.review_trace.trace_record(
            task_id, "SYN-P4-001", "qty", version=1)
        v3 = service.review_trace.trace_record(
            task_id, "SYN-P4-001", "qty", version=3)
        assert v1["version"] == 1
        assert v3["version"] == 3
        assert v1["chains"][0]["output_value"] == 2
        assert v3["chains"][0]["output_value"] == 7

        with _client(service) as client:
            page = client.get(
                f"/tasks/{task_id}/trace?version=1"
                "&record_key=SYN-P4-001&field=qty")
            assert page.status_code == 200
            assert _heading_version(page.text) == "1"
            assert _displayed_output(page.text) == ["2"]

            mismatch = client.get(
                f"/tasks/{task_id}/trace?version=1"
                f"&artifact_id={v3_artifact['id']}&cell=D6")
            assert mismatch.status_code == 400
            mismatch2 = client.get(
                f"/tasks/{task_id}/trace?version=3"
                f"&artifact_id={v1_artifact['id']}&cell=D6")
            assert mismatch2.status_code == 400
            correct = client.get(
                f"/tasks/{task_id}/trace?version=1"
                f"&artifact_id={v1_artifact['id']}&cell=D6")
            assert correct.status_code == 200
            assert _displayed_output(correct.text) == ["2"]
    finally:
        service.close()


# ---------------------------------------------------------------------------
# F4/F5/F9/F10 — structured inputs, multi-output record trace, reference+mail
# ---------------------------------------------------------------------------
def _machine_structured_service(tmp_path):
    service = AppService(
        _machine_config(tmp_path), engine=CoreProcessEngine(),
        gateway=SimulatorMailGateway())
    service.references.create_machine(
        "SEMTEST", english_name="SEMTEST WHEEL LOADER",
        hs_code="8429510000", product_name="装载机",
        declaration="1|0|合成申报要素|无|无|无|无|无|无",
        special_rule_confirmed=True, actor="tester")
    workbook = build_machine_xlsx(tmp_path / "machine.xlsx")
    headers = ["Regional", "Order", "Dealer Order", "Cust. Purch. Order",
               "Dealer", "Ship-to Party", "Dealer Name", "Material",
               "SO Serial Number", "Total Sales Price"]
    rows = [
        ["AMS", "620192963", "9400015379", "FAKE001", "UM16", "UM16",
         "SOTREQ S.A.", "SEMTEST", "SYN000001A", "50000.00"],
        ["AMS", "0620192964", "9400015381", "FAKE002", "UM16", "UM16",
         "SOTREQ S.A.", "SEMTEST", "SYN000002B", "50000.00"],
    ]
    text = "\n".join(["\t".join(headers)]
                     + ["\t".join(row) for row in rows])
    mail = make_mail(
        text="目的国：法国\n" + text,
        attachments=(("machine.xlsx", workbook.read_bytes()),),
        message_id="<p4-rework-machine@example.com>")
    result = service.ingest(raw_message(mail, uid=1))
    task = service.tasks.require(str(result.task_id))
    assert task["status"] == "READY_TO_SEND", service.tasks.issues(task["id"])
    return service, task


def _machine_config(tmp_path: Path):
    from helpers import make_config

    return make_config(tmp_path,
                       test_addresses=("tester@example.com",
                                       "tester2@example.com"))


def test_machine_structured_inputs_and_multi_output_trace(tmp_path):
    service, task = _machine_structured_service(tmp_path)
    try:
        unit = service.review_trace.trace_record(
            task["id"], "FAKE001", "unit_net_weight")
        assert len(unit["chains"]) == 1
        chain = unit["chains"][0]
        assert chain["output_cell"] == "N6"
        assert chain["matches_output"] is True
        source = chain["source"]
        assert source["available"] is True
        assert source["operation"]["rule"] == "per_unit_net_weight"
        assert [item["name"] for item in source["inputs"]] == [
            "net_weight_total", "qty"]
        assert [item["value"] for item in source["inputs"]] == ["24000", "2"]
        assert [item["cell"]["raw"] for item in source["inputs"]] == [24000, 2]
        assert source["inputs"][0]["file"]["hash_verified"] is True
        assert unit["completeness"]["status"] == "legacy_complete"
        assert "不可信" not in unit["completeness"]["label"]

        so = service.review_trace.trace_record(
            task["id"], "FAKE001", "so")
        assert len(so["chains"]) == 1
        so_source = so["chains"][0]["source"]
        assert so_source["operation"]["before"] == "620192963"
        assert so_source["operation"]["after"] == "0620192963"
        assert so_source["mail"]["fields"]["order"] == "620192963"
        assert so_source["mail"]["raw_sha256"]

        hs = service.review_trace.trace_record(
            task["id"], "FAKE001", "hs_code")
        assert len(hs["chains"]) == 1
        reference = hs["chains"][0]["source"]["reference"]
        assert reference["available"] is True
        assert reference["row_index"] == 0
        assert reference["model"] == "SEMTEST"
        assert reference["value"] == "8429510000"
        assert reference["value_matches"] is True
        # v-prefixed immutable reference snapshot is the one actually written.
        assert hs["chains"][0]["source"]["reference"]["sha256"]

        material = service.review_trace.trace_record(
            task["id"], "FAKE001", "material")
        material_source = material["chains"][0]["source"]
        if material_source["kind"] == "merged":
            assert material_source["available"] is True
            assert len(material_source["merged"]) >= 2
            assert all(item["available"] for item in material_source["merged"])
        # All-field record query must not compare a field against an output
        # workbook that simply has no such column.
        all_fields = service.review_trace.trace_record(
            task["id"], "FAKE001")
        assert any(chain["source"]["mail"] for chain in all_fields["chains"])
        assert all(chain["matches_output"] is not False
                   for chain in all_fields["chains"])
        assert all_fields["completeness"]["status"] == "legacy_complete"
    finally:
        service.close()


# ---------------------------------------------------------------------------
# F6 — same-name attachments stay candidate-scoped
# ---------------------------------------------------------------------------
def _candidate_workbook(invoice: str, mso: str, serial: str, amount: float,
                        label: str) -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Invoice"
    sheet.cell(1, 1, f"INVOICE NO.: {invoice}")
    sheet.cell(3, 1, "MODEL")
    sheet.cell(3, 2, "MSO#")
    sheet.cell(3, 3, "SERIAL#")
    sheet.cell(4, 1, "TESTMODEL")
    sheet.cell(4, 2, mso)
    sheet.cell(4, 3, serial)
    sheet.cell(6, 1, "TOTAL AMOUNT (IN WORDS): SAY USD ONLY")
    sheet.cell(6, 7, amount)
    packing = workbook.create_sheet("Packing list")
    packing.cell(2, 1, "DESCRIPTION OF GOODS")
    packing.cell(2, 2, "QTY")
    packing.cell(2, 3, "NET WEIGHT (KGS)")
    packing.cell(2, 4, "GROSS WEIGHT (KGS)")
    packing.cell(3, 1, label)
    packing.cell(3, 3, 100)
    packing.cell(3, 4, 110)
    packing.cell(4, 1, "TOTAL")
    packing.cell(4, 2, 1)
    packing.cell(4, 3, 100)
    packing.cell(4, 4, 110)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_same_name_attachments_are_candidate_scoped(service):
    first = _candidate_workbook("INV-A", "MSOA1", "S000001", 1000,
                                "AUDIT-A-ROW")
    second = _candidate_workbook("INV-B", "MSOB1", "S000002", 2000,
                                 "AUDIT-B-ROW")
    mail = make_mail(
        subject="同名附件",
        text="见附件",
        html=mail_table_html([("MSOA1", "S000001", 1000),
                              ("MSOB1", "S000002", 2000)]),
        attachments=(("invoice.xlsx", first), ("invoice.xlsx", second)))
    imported = service.batches.import_eml_bytes(
        mail, filename="same-name.eml", actor="tester")
    batch_id = imported["batch"]["id"]
    labels = {hashlib.sha256(first).hexdigest(): "AUDIT-A-ROW",
              hashlib.sha256(second).hexdigest(): "AUDIT-B-ROW"}
    for candidate in imported["preview"]["candidates"]:
        own_sha = str((candidate.get("source_refs") or [{}])[0].get("sha256"))
        review = service.review_trace.candidate_review(
            batch_id, candidate["candidate_id"])
        assert review["issue_evidence"]
        for evidence in review["issue_evidence"]:
            file_info = evidence.get("file") or {}
            assert file_info.get("sha256") == own_sha
            assert evidence.get("cell", {}).get("raw") == labels[own_sha]


# ---------------------------------------------------------------------------
# F7 — template labels are verified, not trusted blindly
# ---------------------------------------------------------------------------
class _MislabelEngine:
    def __init__(self, template_key: str, template_sha: str,
                 mutate_header: bool = False) -> None:
        self.template_key = template_key
        self.template_sha = template_sha
        self.mutate_header = mutate_header

    def process_job(self, request):  # noqa: ANN001
        output_dir = Path(request["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)
        workbook = openpyxl.load_workbook(
            Path(__file__).resolve().parents[2] / "templates" /
            "parts_ledger.xlsx")
        sheet = workbook["导入模板"]
        if self.mutate_header:
            sheet["A1"] = "TAMPERED HEADER"
        sheet["B6"] = "SYN-LABEL-001"
        sheet["D6"] = 2
        target = output_dir / "出口台账表体.xlsx"
        workbook.save(target)
        workbook.close()
        data = target.read_bytes()
        return {
            "status": "ready", "kind": "parts",
            "records": [{"record_key": "SYN-LABEL-001"}],
            "issues": [],
            "artifacts": [{
                "path": str(target), "filename": target.name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "size_bytes": len(data), "kind": "parts_ledger",
                "template": self.template_key,
                "template_sha256": self.template_sha,
            }],
            "provenance": [{
                "record_key": "SYN-LABEL-001", "field": "part_code",
                "value": "SYN-LABEL-001", "row_index": 0,
                "source": {"type": "fixed", "detail": "synthetic"},
            }],
            "business_identity": "SYN-LABEL-001",
            "content_hash": "synthetic-label",
            "layout": {},
        }


def test_template_label_is_unverified_not_displayed_as_contract(
        service_factory, config, tmp_path):
    repo = Path(__file__).resolve().parents[2]
    bogus = "0" * 64
    parts_sha = hashlib.sha256(
        (repo / "templates" / "parts_ledger.xlsx").read_bytes()).hexdigest()
    wrong_sha = hashlib.sha256(
        (repo / "templates" / "machine_comm.xlsx").read_bytes()).hexdigest()
    for index, (label, template_key, template_sha,
                mutate_header) in enumerate((
            ("bogus", "parts_ledger", bogus, False),
            ("wrong", "machine_comm", wrong_sha, False),
            ("structure", "parts_ledger", parts_sha, True))):
        service = service_factory(
            config, engine=_MislabelEngine(
                template_key, template_sha, mutate_header))
        source = tmp_path / f"label-{index}.xlsx"
        source.write_bytes(b"synthetic")
        task = service.submit_offline_sources(
            sender="tester@example.com", kind="parts", destination="多哥",
            source_paths=[source])
        artifact = service.tasks.artifacts(task["id"])[0]
        assert artifact.get("template_verified") == 0
        info = service.review_trace._template_info(artifact)
        assert info["available"] is False
        assert info["hash_match"] is None
        with _client(service) as client:
            page = client.get(f"/tasks/{task['id']}/trace")
            assert page.status_code == 200
            assert "当前模板字节已变化" not in page.text
            cell = client.get(
                f"/tasks/{task['id']}/trace"
                f"?artifact_id={artifact['id']}&cell=B6")
            assert cell.status_code == 200
            assert ("无法识别该产物的固定模板契约" in cell.text
                    or "模板标签未通过服务端校验" in cell.text)


# ---------------------------------------------------------------------------
# F8 — read-only adoption before/after preview
# ---------------------------------------------------------------------------
def test_review_adoption_preview_uses_real_mapping_executor(
        service_factory, config):
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = service_factory(config, model_provider=provider)
    _set_mode(service, "assisted")
    batch_id, plan, key = _batch(service)
    service.model_jobs.route_candidate(
        batch_id=batch_id, candidate_key=key, actor="tester")
    service.model_jobs.pump(owner="worker")
    proposal = _proposal_for(service, batch_id, key)
    review = service.review_trace.candidate_review(batch_id, key)
    preview = review["adoption_previews"][proposal["proposal_id"]]
    assert preview["available"] is True
    assert preview["after"]["record_count"] == 2
    assert preview["records"]
    fields = {item["field"]: item
              for item in preview["records"][0]["fields"]}
    assert fields["part_code"]["raw_value"] == "SYN-P001"
    assert fields["part_code"]["proposed_value"] == "SYN-P001"
    assert fields["part_code"]["sources"]
    with _client(service) as client:
        page = client.get(f"/batches/{batch_id}/review?candidate={key}")
        assert page.status_code == 200
        assert "采用前 / 采用后预览" in page.text
        assert "采用后预览" in page.text
        assert "仅预览，未写入" in page.text
    # preview must never adopt/stage
    assert service.proposal_store.get_proposal(
        proposal["proposal_id"])["frozen_block"] is None
    assert service.batches.require_batch(batch_id)["status"] == "open"


# ---------------------------------------------------------------------------
# F2 — explicit offline-run trace registration (unreleased, separate catalog)
# ---------------------------------------------------------------------------
def test_offline_run_registration_and_trace(service_factory, config, tmp_path):
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = service_factory(config, model_provider=provider)
    _set_mode(service, "assisted")
    batch_id, plan, key = _batch(service)
    service.model_jobs.route_candidate(
        batch_id=batch_id, candidate_key=key, actor="tester")
    service.model_jobs.pump(owner="worker")
    proposal = _proposal_for(service, batch_id, key)
    service.mapping_confirm.stage_proposal(
        proposal["proposal_id"], batch_id=batch_id, plan_id=plan["id"],
        candidate_key=key, actor="tester", reason="offline trace test")
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=plan["id"],
        fingerprint=plan["source_fingerprint"], selected=[key],
        exclusions={}, actor="tester",
        staged_proposals={key: proposal["proposal_id"]})
    task_id = outcome["tasks"][0]["task_id"]
    BatchDestinationService(
        service.db, service.references, service.tasks, service.logger
    ).confirm_destinations(
        batch_id, plan_id=plan["id"],
        updates=[{"task_id": task_id, "country": "FRA",
                  "expected_revision": 0}],
        actor="tester", reason="offline trace destination",
        expected_reference_version=service.references.reference_version())

    before = service.offline_trace.boundary(task_id)
    runner = BatchOfflineRunner(config)
    try:
        report = runner.run_task(
            task_id, tmp_path / "offline-run-1", actor="tester",
            register_trace=True)
    finally:
        runner.close()
    assert report["status"] == "ready"
    registration = report["trace_registration"]
    assert registration["label"] == "批次离线执行（挂起，未发布）"
    assert registration["run_id"].startswith("offrun_")
    after = service.offline_trace.boundary(task_id)
    assert before == after
    assert service.tasks.artifacts(task_id) == []
    assert service.db.scalar(
        "SELECT COUNT(*) FROM outbox WHERE task_id = ?", (task_id,)) == 0
    assert service.batches.require_batch(batch_id)["status"] == "materialized"

    overview = service.review_trace.task_overview(task_id)
    assert overview["offline_runs"]
    run = overview["offline_runs"][0]
    assert run["publication_status"] == "offline_unreleased"
    assert run["artifacts"]
    artifact = run["artifacts"][0]
    assert artifact["template"]["verified"] is True
    assert run["integrity_ok"] is None  # list does not pre-claim verification

    trace = service.review_trace.trace_cell(
        task_id, None, "B6", version=1,
        offline_run_id=run["id"], artifact_key=artifact["key"])
    assert trace["publication_status"] == "offline_unreleased"
    assert trace["offline_run"]["id"] == run["id"]
    assert trace["mapping"]["proposal_id"] == proposal["proposal_id"]
    assert trace["snapshot"]["ok"] is True
    assert trace["record_key"] == "SYN-P001"
    assert trace["chain"]["matches_output"] is True
    assert trace["completeness"]["status"] == "complete"
    assert trace["template"]["verified"] is True

    # Record fallback without an explicit run uses the latest registered run.
    record = service.review_trace.trace_record(
        task_id, "SYN-P001", "unit_price", version=1)
    assert record["offline_run"]["id"] == run["id"]
    assert record["chains"][0]["output_cell"] == "H6"
    assert record["chains"][0]["matches_output"] is True

    with _client(service) as client:
        page = client.get(
            f"/tasks/{task_id}/trace?version=1&run_id={run['id']}"
            f"&artifact={artifact['key']}&cell=B6")
        assert page.status_code == 200
        assert "批次离线执行（挂起，未发布）" in page.text
        assert "未发布" in page.text
        overview_page = client.get(f"/tasks/{task_id}/trace")
        assert overview_page.status_code == 200
        assert "批次离线执行（挂起，未发布）" in overview_page.text

    # Default run-batch-offline behavior remains untouched: no new run rows.
    runner = BatchOfflineRunner(config)
    try:
        plain = runner.run_task(
            task_id, tmp_path / "offline-run-2", actor="tester")
    finally:
        runner.close()
    assert "trace_registration" not in plain
    assert len(service.offline_trace.list_runs(task_id, 1)) == 1

    # A failed run is still registered honestly (no artifacts). Replaying the
    # server-owned execution token is idempotent and does not duplicate rows.
    class _RecordingRunner(BatchOfflineRunner):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.capabilities = []

        def _execution_capability(self, **kwargs):
            cap = super()._execution_capability(**kwargs)
            self.capabilities.append(cap)
            return cap

    def _fail(_request):
        raise RuntimeError("synthetic browser-flow failure")

    failed_runner = _RecordingRunner(config, process_job=_fail)
    try:
        failed_report = failed_runner.run_task(
            task_id, tmp_path / "offline-failed", actor="tester",
            register_trace=True)
        assert failed_report["status"] == "failed"
        failed_run_id = failed_report["trace_registration"]["run_id"]
        rows_before_replay = service.db.scalar(
            "SELECT COUNT(*) FROM offline_trace_runs")
        replay = failed_runner.trace_registry.publish(
            failed_runner.capabilities[-1])
    finally:
        failed_runner.close()
    assert replay["id"] == failed_run_id
    assert replay["integrity_ok"] is True
    assert service.db.scalar(
        "SELECT COUNT(*) FROM offline_trace_runs") == rows_before_replay

    # A second server-owned context for the same semantic run reuses the
    # existing catalog row (no duplicate publication).
    failed_bytes = (Path(tmp_path / "offline-failed")
                    / "offline_report.json").read_bytes()
    cap_runner = BatchOfflineRunner(config)
    try:
        duplicate_cap = cap_runner._execution_capability(
            task_id=task_id, task_version=1, report=failed_report,
            report_bytes=failed_bytes, normalized=None,
            output_dir=Path(tmp_path / "offline-failed"),
            reference_payload=service.references.core_references(),
            reference_version=service.references.reference_version(),
            destination=service.offline_trace.destination(task_id),
            boundary_before=service.offline_trace.boundary(task_id),
            boundary_after=service.offline_trace.boundary(task_id),
            actor="tester")
        duplicate = cap_runner.trace_registry.publish(duplicate_cap)
    finally:
        cap_runner.close()
    assert duplicate["id"] == failed_run_id
    assert service.db.scalar(
        "SELECT COUNT(*) FROM offline_trace_runs") == rows_before_replay
    catalog = service.offline_trace._catalog_root()
    assert not list(catalog.glob(".staging-*"))

    # A changed report is rejected by the real runner before publication.
    class _BadReportRunner(BatchOfflineRunner):
        def _write_report(self, out_dir, report):
            target = super()._write_report(out_dir, report)
            target.write_bytes(b'{"status": "failed"}')
            return target

    run_rows = service.db.scalar("SELECT COUNT(*) FROM offline_trace_runs")
    bad_runner = _BadReportRunner(config)
    try:
        with pytest.raises(OfflineTraceError):
            bad_runner.run_task(
                task_id, tmp_path / "offline-bad-report", actor="tester",
                register_trace=True)
    finally:
        bad_runner.close()
    assert service.db.scalar(
        "SELECT COUNT(*) FROM offline_trace_runs") == run_rows

    # Crash/retry shape: an orphan run directory with no catalog row is
    # removed under the serializing transaction and the retry publishes once.
    def _fail_orphan(_request):
        raise RuntimeError("synthetic orphan run")

    orphan_runner = BatchOfflineRunner(config, process_job=_fail_orphan)
    try:
        orphan_report = orphan_runner.run_task(
            task_id, tmp_path / "offline-orphan-source", actor="tester")
    finally:
        orphan_runner.close()
    orphan_bytes = (Path(tmp_path / "offline-orphan-source")
                    / "offline_report.json").read_bytes()
    orphan_cap_runner = BatchOfflineRunner(config)
    try:
        orphan_cap = orphan_cap_runner._execution_capability(
            task_id=task_id, task_version=1, report=orphan_report,
            report_bytes=orphan_bytes, normalized=None,
            output_dir=Path(tmp_path / "offline-orphan-source"),
            reference_payload=service.references.core_references(),
            reference_version=service.references.reference_version(),
            destination=service.offline_trace.destination(task_id),
            boundary_before=service.offline_trace.boundary(task_id),
            boundary_after=service.offline_trace.boundary(task_id),
            actor="tester")
        orphan_execution = orphan_cap_runner.trace_registry._validate_capability(
            orphan_cap)
        orphan_id = orphan_execution.run_id
        orphan_dir = orphan_cap_runner.trace_registry._run_dir(orphan_id)
        orphan_dir.mkdir(parents=True, exist_ok=True)
        (orphan_dir / "orphan.txt").write_text(
            "incomplete", encoding="utf-8")
        orphan = orphan_cap_runner.trace_registry.publish(orphan_cap)
    finally:
        orphan_cap_runner.close()
    assert orphan["id"] == orphan_id
    assert orphan["integrity_ok"] is True
    assert not (orphan_dir / "orphan.txt").exists()
    assert (orphan_dir / "manifest.json").is_file()

    # Two concurrent server-owned contexts for the same run serialize on the
    # catalog transaction: one publishes, the other verifies/reuses it.
    concurrent_runner = BatchOfflineRunner(config, process_job=_fail_orphan)
    try:
        concurrent_report = concurrent_runner.run_task(
            task_id, tmp_path / "offline-concurrent-source", actor="tester")
    finally:
        concurrent_runner.close()
    concurrent_bytes = (Path(tmp_path / "offline-concurrent-source")
                        / "offline_report.json").read_bytes()
    import concurrent.futures
    import threading

    concurrent_cap_runner = BatchOfflineRunner(config)
    try:
        capabilities = [
            concurrent_cap_runner._execution_capability(
                task_id=task_id, task_version=1,
                report=concurrent_report, report_bytes=concurrent_bytes,
                normalized=None,
                output_dir=Path(tmp_path / "offline-concurrent-source"),
                reference_payload=service.references.core_references(),
                reference_version=service.references.reference_version(),
                destination=service.offline_trace.destination(task_id),
                boundary_before=service.offline_trace.boundary(task_id),
                boundary_after=service.offline_trace.boundary(task_id),
                actor="tester")
            for _ in range(2)
        ]
        barrier = threading.Barrier(2)

        def _publish(registry, capability):
            barrier.wait(timeout=5)
            return registry.publish(capability)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(_publish, concurrent_cap_runner.trace_registry,
                            capability)
                for capability in capabilities
            ]
            concurrent_results = [future.result(timeout=10)
                                for future in futures]
    finally:
        concurrent_cap_runner.close()
    assert concurrent_results[0]["id"] == concurrent_results[1]["id"]
    assert all(item["integrity_ok"] is True
               for item in concurrent_results)
    assert service.db.scalar(
        "SELECT COUNT(*) FROM offline_trace_runs WHERE id = ?",
        (concurrent_results[0]["id"],)) == 1

    # A source artifact changed after the validated run is rejected at the
    # final publication boundary, with zero catalog rows.
    class _BadSourceRunner(BatchOfflineRunner):
        def _write_report(self, out_dir, report):
            target = super()._write_report(out_dir, report)
            ledger = Path(out_dir) / "出口台账表体.xlsx"
            if ledger.is_file():
                ledger.write_bytes(b"tampered-after-validation")
            return target

    run_rows = service.db.scalar("SELECT COUNT(*) FROM offline_trace_runs")
    source_runner = _BadSourceRunner(config)
    try:
        with pytest.raises(OfflineTraceError):
            source_runner.run_task(
                task_id, tmp_path / "offline-bad-source", actor="tester",
                register_trace=True)
    finally:
        source_runner.close()
    assert service.db.scalar(
        "SELECT COUNT(*) FROM offline_trace_runs") == run_rows

    # A reference version/bytes change during the run is rejected with zero
    # publication (the consumed reference must still be the server state).
    class _BadReferenceRunner(BatchOfflineRunner):
        def _write_report(self, out_dir, report):
            target = super()._write_report(out_dir, report)
            self.references.create_machine(
                "P4-TAMPER-MODEL", english_name="P4 tamper",
                hs_code="0000000000", product_name="合成",
                declaration="0|0|合成|无|无|无|无|无|无",
                special_rule_confirmed=False, actor="tester")
            return target

    run_rows = service.db.scalar("SELECT COUNT(*) FROM offline_trace_runs")
    reference_runner = _BadReferenceRunner(config)
    try:
        with pytest.raises(OfflineTraceError):
            reference_runner.run_task(
                task_id, tmp_path / "offline-bad-reference", actor="tester",
                register_trace=True)
    finally:
        reference_runner.close()
    assert service.db.scalar(
        "SELECT COUNT(*) FROM offline_trace_runs") == run_rows

    # A boundary change after the run is rejected with zero publication.
    class _BadBoundaryRunner(BatchOfflineRunner):
        def _write_report(self, out_dir, report):
            target = super()._write_report(out_dir, report)
            self.db.execute(
                "UPDATE tasks SET status = 'COMPLETED' WHERE id = ?",
                (task_id,))
            return target

    run_rows = service.db.scalar("SELECT COUNT(*) FROM offline_trace_runs")
    boundary_runner = _BadBoundaryRunner(config)
    try:
        with pytest.raises(OfflineTraceError):
            boundary_runner.run_task(
                task_id, tmp_path / "offline-bad-boundary", actor="tester",
                register_trace=True)
    finally:
        boundary_runner.close()
    assert service.db.scalar(
        "SELECT COUNT(*) FROM offline_trace_runs") == run_rows
    # The runner must not "restore" the externally changed task state.
    assert service.tasks.require(task_id)["status"] == "COMPLETED"

    # A changed catalog truth row (same row count) is not trusted just because
    # artifact bytes are still intact.
    changed = service.db.fetchone(
        "SELECT id, value_json FROM offline_trace_provenance"
        " WHERE run_id = ? ORDER BY id LIMIT 1", (run["id"],))
    service.db.execute(
        "UPDATE offline_trace_provenance SET value_json = ? WHERE id = ?",
        ('"TAMPERED"', changed["id"]))
    with pytest.raises(Exception):
        service.review_trace.trace_cell(
            task_id, None, "B6", version=1,
            offline_run_id=run["id"], artifact_key=artifact["key"])
    with pytest.raises(OfflineTraceError):
        service.offline_trace._get_by_id(run["id"])
    service.db.execute(
        "UPDATE offline_trace_provenance SET value_json = ? WHERE id = ?",
        (changed["value_json"], changed["id"]))

    # Tampered retained bytes are refused on query, not silently served.
    run_dir = service.offline_trace._run_dir(run["id"])
    artifact_row = service.offline_trace.artifacts(run["id"])[0]
    (run_dir / artifact_row["relative_path"]).write_bytes(b"tampered")
    with pytest.raises(Exception):
        service.review_trace.trace_cell(
            task_id, None, "B6", version=1,
            offline_run_id=run["id"], artifact_key=artifact["key"])
    with _client(service) as client:
        tampered = client.get(
            f"/tasks/{task_id}/trace?version=1&run_id={run['id']}"
            f"&artifact={artifact['key']}&cell=B6")
        assert tampered.status_code == 200
        assert "manifest/文件复核失败" in tampered.text or "不可信" in tampered.text


def test_cli_run_batch_offline_accepts_register_trace_flag():
    from cater.app.cli import build_parser

    parser = build_parser()
    args = parser.parse_args([
        "run-batch-offline", "task_x", "--output-dir", "/tmp/x",
        "--register-trace",
    ])
    assert args.register_trace is True
    default = parser.parse_args([
        "run-batch-offline", "task_x", "--output-dir", "/tmp/x",
    ])
    assert default.register_trace is False


# ---------------------------------------------------------------------------
# F4b — allocated final price/fee provenance has structured inputs
# ---------------------------------------------------------------------------
def test_allocated_final_price_provenance_has_structured_inputs(
        service, tmp_path):
    from test_mapping_freeze import _run_confirmed, _stage_alt_rule

    batch_id, plan, key, staged = _stage_alt_rule(
        service, None, None, None, rule_key="p4_alloc_map_v1",
        unit_price_index=15,  # final O column
        mail=kit_mail(allocated=True), profile="parts_invoice_kit_v1",
        index_mappings={"amount": 10})
    response, out_dir = _run_confirmed(
        service, tmp_path, staged=staged, batch_id=batch_id, plan=plan,
        key=key)
    assert response["status"] == "ready", response["issues"]
    allocated = response["layout"]["kit_invoice"]["allocated_final"]
    assert allocated and allocated["policy"] == "kit_allocated_final_v1"
    rows = [row for row in response["provenance"]
            if row.get("field") == "unit_price"
            and row.get("record_key") == "SYN-P001"]
    assert rows, "allocated final unit price provenance missing"
    source = rows[0]["source"]
    assert source["operation"]["rule"] == "kit_allocated_final_v1"
    assert source["operation"]["version"] == 1
    names = [item.get("name") for item in source.get("inputs") or []]
    for required in ("original_unit_price", "original_line_total", "qty",
                     "net_weight", "total_net", "fee_allocated",
                     "amended_line_total", "fee_line_1"):
        assert required in names, (required, names)
    for item in source["inputs"]:
        assert item.get("source"), item
        assert item.get("value") not in (None, ""), item
    units = {item.get("name"): item.get("unit")
             for item in source["inputs"]}
    assert units["original_unit_price"] == "CURRENCY"
    assert units["original_line_total"] == "CURRENCY"
    assert units["qty"] == "UNITS"
    assert units["net_weight"] == "KG"
    assert units["total_net"] == "KG"
    assert units["fee_allocated"] == "CURRENCY"
    assert units["amended_line_total"] == "CURRENCY"
    assert units["fee_line_1"] == "CURRENCY"
    # Original and final values remain distinguishable in the record fields.
    fields = {item.get("field"): item.get("value")
              for item in response["provenance"]
              if item.get("record_key") == "SYN-P001"}
    assert fields["original_unit_price"] != fields["final_unit_price"]
    assert fields["fee_allocated"]
    assert fields["final_line_total"]


# ---------------------------------------------------------------------------
# F6b — artifact symlink escaping runtime is refused, not followed
# ---------------------------------------------------------------------------
def test_artifact_symlink_escape_is_refused(tmp_path):
    service, task = _legacy_service(tmp_path)
    try:
        artifact = service.tasks.artifacts(task["id"])[0]
        outside = tmp_path / "outside-artifact.xlsx"
        outside.write_bytes(Path(artifact["path"]).read_bytes())
        Path(artifact["path"]).unlink()
        Path(artifact["path"]).symlink_to(outside)
        with _client(service) as client:
            page = client.get(
                f"/tasks/{task['id']}/trace"
                f"?artifact_id={artifact['id']}&cell=B6")
            assert page.status_code == 200
            assert ("越界" in page.text or "拒绝读取" in page.text)
            assert "追溯链" not in page.text or "1. 输出" not in page.text
    finally:
        service.close()


# ---------------------------------------------------------------------------
# F2b — catalog/run path containment and full truth binding
# ---------------------------------------------------------------------------
def test_offline_catalog_root_symlink_is_refused(service, config):
    from cater.app.offline_trace import OfflineTraceRegistry

    runtime = Path(config.paths.runtime_dir)
    runtime.mkdir(parents=True, exist_ok=True)
    catalog = runtime / "offline-runs"
    if catalog.exists() or catalog.is_symlink():
        if catalog.is_dir() and not catalog.is_symlink():
            import shutil

            shutil.rmtree(catalog)
        else:
            catalog.unlink()
    outside = runtime.parent / "outside-offline-runs"
    outside.mkdir(exist_ok=True)
    catalog.symlink_to(outside, target_is_directory=True)
    registry = OfflineTraceRegistry(
        service.db, config, service.batches, service.tasks, service.logger)
    with pytest.raises(OfflineTraceError):
        registry._catalog_root(create=True)
    with pytest.raises(OfflineTraceError):
        registry._run_dir("offrun_" + "0" * 24)


# ---------------------------------------------------------------------------
# V2-A/B — declared input values and mail input evidence are authoritative
# ---------------------------------------------------------------------------
def _provenance_rows(service, task_id):
    return [dict(row) for row in service.tasks.provenance(task_id, 1)]


def test_wrong_structured_input_value_is_not_complete(tmp_path):
    service, task = _machine_structured_service(tmp_path)
    try:
        original = _provenance_rows(service, task["id"])
        tampered = json.loads(json.dumps(original))
        for row in tampered:
            if row.get("field") == "unit_net_weight":
                inputs = (row.get("source_ref") or {}).get("inputs") or []
                qty = next(item for item in inputs if item["name"] == "qty")
                qty["value"] = "3"
        service.tasks.replace_provenance(task["id"], 1, tampered)
        trace = service.review_trace.trace_record(
            task["id"], "FAKE001", "unit_net_weight")
        assert trace["completeness"]["status"] != "legacy_complete"
        source = trace["chains"][0]["source"]
        qty = next(item for item in source["inputs"] if item["name"] == "qty")
        assert qty["available"] is False
        assert qty["value_matches"] is False
        assert qty["input_mismatch"] is True
        assert "不一致" in (qty["reason"] or "")
        assert source["available"] is False

        # Blank/removed actual cell is not proof either.
        blanked = json.loads(json.dumps(original))
        for row in blanked:
            if row.get("field") == "unit_net_weight":
                for item in (row.get("source_ref") or {}).get("inputs") or []:
                    if item["name"] == "qty":
                        item["source"] = {
                            **item["source"], "cell": "M40"}
        service.tasks.replace_provenance(task["id"], 1, blanked)
        blank = service.review_trace.trace_record(
            task["id"], "FAKE001", "unit_net_weight")
        assert blank["completeness"]["status"] != "legacy_complete"
        blank_qty = next(
            item for item in blank["chains"][0]["source"]["inputs"]
            if item["name"] == "qty")
        assert blank_qty["available"] is False
        assert "空" in (blank_qty["reason"] or "") or "缺失" in (
            blank_qty["reason"] or "")
    finally:
        service.close()


def test_mail_sourced_input_is_resolved_and_tamper_visible(tmp_path):
    service, task = _machine_structured_service(tmp_path)
    try:
        original = _provenance_rows(service, task["id"])
        good = service.review_trace.trace_record(
            task["id"], "FAKE001", "so")
        source = good["chains"][0]["source"]
        order_input = source["inputs"][0]
        assert order_input["available"] is True
        assert order_input["value_matches"] is True
        assert order_input["mail"]["available"] is True
        assert order_input["mail"]["row"] == source["mail"]["row"]
        assert order_input["mail"]["raw_sha256"] == source["mail"]["raw_sha256"]
        assert order_input["mail"]["fields"]["order"] == "620192963"
        assert good["completeness"]["status"] == "legacy_complete"

        tampered = json.loads(json.dumps(original))
        for row in tampered:
            if row.get("field") == "so":
                for item in (row.get("source_ref") or {}).get("inputs") or []:
                    item["value"] = "999999999"
        service.tasks.replace_provenance(task["id"], 1, tampered)
        bad = service.review_trace.trace_record(
            task["id"], "FAKE001", "so")
        bad_input = bad["chains"][0]["source"]["inputs"][0]
        assert bad_input["available"] is False
        assert bad_input["input_mismatch"] is True
        assert bad["completeness"]["status"] != "legacy_complete"
    finally:
        service.close()


# ---------------------------------------------------------------------------
# V2-C — record view renders structured input/operation/mail details
# ---------------------------------------------------------------------------
def test_record_trace_renders_structured_inputs_and_mail(tmp_path):
    service, task = _machine_structured_service(tmp_path)
    try:
        with _client(service) as client:
            record_page = client.get(
                f"/tasks/{task['id']}/trace"
                "?record_key=FAKE001&field=unit_net_weight")
            assert record_page.status_code == 200
            assert "结构化计算输入" in record_page.text
            assert "net_weight_total" in record_page.text
            assert "per_unit_net_weight" in record_page.text
            assert "M30" in record_page.text

            so_page = client.get(
                f"/tasks/{task['id']}/trace"
                "?record_key=FAKE001&field=so")
            assert so_page.status_code == 200
            assert "结构化计算输入" in so_page.text
            assert "保留的原始邮件证据" in so_page.text
            assert "order_raw" in so_page.text
            assert "620192963" in so_page.text

            cell_page = client.get(
                f"/tasks/{task['id']}/trace"
                f"?artifact_id={service.tasks.artifacts(task['id'])[0]['id']}"
                "&cell=N6")
            assert cell_page.status_code == 200
            assert "结构化计算输入" in cell_page.text
    finally:
        service.close()


# ---------------------------------------------------------------------------
# V2-D — current template drift is historical, not artifact corruption
# ---------------------------------------------------------------------------
def test_historical_template_drift_is_not_untrusted(tmp_path):
    service, task = _legacy_service(tmp_path)
    source_dir = service.review_trace._template_dir()
    assert source_dir is not None
    safe_dir = tmp_path / "safe-templates"
    safe_dir.mkdir()
    import os
    import shutil
    for name in ("parts_ledger.xlsx", "machine_materials.xlsx",
                 "machine_comm.xlsx"):
        shutil.copyfile(Path(source_dir) / name, safe_dir / name)
    old_template_env = os.environ.get("CATER_TEMPLATE_DIR")
    os.environ["CATER_TEMPLATE_DIR"] = str(safe_dir)
    template_path = safe_dir / "parts_ledger.xlsx"
    original = template_path.read_bytes()
    try:
        artifact = service.tasks.artifacts(task["id"])[0]
        before = service.review_trace.trace_cell(
            task["id"], artifact["id"], "B6")
        assert before["completeness"]["status"] == "legacy_complete"
        assert before["template"]["verified"] is True
        assert before["template"]["current_drift"] is False

        import openpyxl

        workbook = openpyxl.load_workbook(template_path)
        workbook["导入模板"]["A1"] = "CURRENT TEMPLATE DRIFT"
        workbook.save(template_path)
        workbook.close()
        drifted = service.review_trace.trace_cell(
            task["id"], artifact["id"], "B6")
        assert drifted["template"]["verified"] is True
        assert drifted["template"]["current_drift"] is True
        assert drifted["completeness"]["status"] == "partial"
        assert "不可信" not in drifted["completeness"]["label"]
        assert any("当前固定模板" in warning for warning in drifted["warnings"])
        assert drifted["output_value"] == before["output_value"]

        # A real artifact-byte/value tamper is still untrusted.
        template_path.write_bytes(original)
        path = Path(artifact["path"])
        artifact_bytes = path.read_bytes()
        workbook = openpyxl.load_workbook(path)
        workbook["导入模板"]["B6"] = "TAMPERED-VALUE"
        workbook.save(path)
        workbook.close()
        try:
            corrupted = service.review_trace.trace_cell(
                task["id"], artifact["id"], "B6")
            assert corrupted["completeness"]["status"] == "untrusted"
        finally:
            path.write_bytes(artifact_bytes)
    finally:
        template_path.write_bytes(original)
        if old_template_env is None:
            os.environ.pop("CATER_TEMPLATE_DIR", None)
        else:
            os.environ["CATER_TEMPLATE_DIR"] = old_template_env
        service.close()


# ---------------------------------------------------------------------------
# V2-F — clear-test-data batch dependency preflight and rollback
# ---------------------------------------------------------------------------
def test_clear_test_data_refuses_batch_dependencies_before_files(
        service_factory, config, tmp_path):
    from cater.app.errors import ValidationError

    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = service_factory(config, model_provider=provider)
    _set_mode(service, "assisted")
    batch_id, plan, key = _batch(service)
    service.model_jobs.route_candidate(
        batch_id=batch_id, candidate_key=key, actor="tester")
    service.model_jobs.pump(owner="worker")
    proposal = _proposal_for(service, batch_id, key)
    service.mapping_confirm.stage_proposal(
        proposal["proposal_id"], batch_id=batch_id, plan_id=plan["id"],
        candidate_key=key, actor="tester", reason="clear preflight")
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=plan["id"],
        fingerprint=plan["source_fingerprint"], selected=[key],
        exclusions={}, actor="tester",
        staged_proposals={key: proposal["proposal_id"]})
    task_id = outcome["tasks"][0]["task_id"]
    BatchDestinationService(
        service.db, service.references, service.tasks, service.logger
    ).confirm_destinations(
        batch_id, plan_id=plan["id"],
        updates=[{"task_id": task_id, "country": "FRA",
                  "expected_revision": 0}],
        actor="tester", reason="clear preflight destination",
        expected_reference_version=service.references.reference_version())
    runner = BatchOfflineRunner(config)
    try:
        runner.run_task(task_id, tmp_path / "clear-offline",
                        actor="tester", register_trace=True)
    finally:
        runner.close()

    runtime = Path(config.paths.runtime_dir)
    def snapshot():
        files = {}
        for root in (Path(config.tasks_dir), Path(config.mail_dir),
                     runtime / "offline-runs"):
            if root.is_dir():
                for path in root.rglob("*"):
                    if path.is_file():
                        files[str(path)] = hashlib.sha256(
                            path.read_bytes()).hexdigest()
        return files

    before = snapshot()
    before_counts = (
        service.db.scalar("SELECT COUNT(*) FROM tasks"),
        service.db.scalar("SELECT COUNT(*) FROM offline_trace_runs"),
    )
    preview = service.clear_test_data_preview()
    assert preview["batch_task_count"] >= 1
    assert any("batch_tasks" in blocker for blocker in preview["blockers"])
    with pytest.raises(ValidationError, match="batch_tasks"):
        service.clear_test_data(actor="tester", confirm=True)
    assert snapshot() == before
    assert (
        service.db.scalar("SELECT COUNT(*) FROM tasks"),
        service.db.scalar("SELECT COUNT(*) FROM offline_trace_runs"),
    ) == before_counts
    assert not list(runtime.glob(".clear-quarantine-*"))


def test_clear_test_data_restores_files_when_db_transaction_fails(tmp_path):
    from cater.app.errors import ValidationError

    service, _task = _legacy_service(tmp_path)
    try:
        runtime = Path(service.config.paths.runtime_dir)
        def snapshot():
            files = {}
            for root in (Path(service.config.tasks_dir),
                         Path(service.config.mail_dir),
                         runtime / "offline-runs"):
                if root.is_dir():
                    for path in root.rglob("*"):
                        if path.is_file():
                            files[str(path)] = hashlib.sha256(
                                path.read_bytes()).hexdigest()
            return files

        before = snapshot()
        tasks_before = service.db.scalar("SELECT COUNT(*) FROM tasks")

        class _BoomTransaction:
            def __enter__(self):
                raise RuntimeError("forced DB failure after quarantine")

            def __exit__(self, exc_type, exc, tb):
                return False

        service.db.transaction = lambda: _BoomTransaction()
        from cater.app.errors import ValidationError as AppValidationError
        with pytest.raises(AppValidationError, match="恢复|恢复流程"):
            service.clear_test_data(actor="tester", confirm=True)
        assert snapshot() == before
        assert service.db.scalar("SELECT COUNT(*) FROM tasks") == tasks_before
        assert not list(runtime.glob(".clear-quarantine-*"))
    finally:
        service.close()


# ---------------------------------------------------------------------------
# V2-E — no registry rich-payload factory; only runner capability publishes
# ---------------------------------------------------------------------------
def test_registry_has_no_public_payload_minting_primitive(service):
    assert not hasattr(service.offline_trace, "_begin_execution")
    with pytest.raises(Exception):
        service.offline_trace.publish(object())
    with pytest.raises(Exception):
        service.offline_trace._validate_capability(object())


def test_clear_test_data_restores_files_on_real_db_constraint_failure(tmp_path):
    service, _task = _legacy_service(tmp_path)
    try:
        runtime = Path(service.config.paths.runtime_dir)
        def snapshot():
            files = {}
            for root in (Path(service.config.tasks_dir),
                         Path(service.config.mail_dir),
                         runtime / "offline-runs"):
                if root.is_dir():
                    for path in root.rglob("*"):
                        if path.is_file():
                            files[str(path)] = hashlib.sha256(
                                path.read_bytes()).hexdigest()
            return files

        before = snapshot()
        tasks_before = service.db.scalar("SELECT COUNT(*) FROM tasks")
        service.db.execute(
            "CREATE TRIGGER p4_force_clear_failure "
            "BEFORE DELETE ON tasks BEGIN "
            "SELECT RAISE(ABORT, 'forced clear DB failure'); END")
        try:
            with pytest.raises(Exception, match="forced clear DB failure"):
                service.clear_test_data(actor="tester", confirm=True)
        finally:
            service.db.execute("DROP TRIGGER p4_force_clear_failure")
        assert snapshot() == before
        assert service.db.scalar("SELECT COUNT(*) FROM tasks") == tasks_before
        assert not list(runtime.glob(".clear-quarantine-*"))
    finally:
        service.close()


def test_clear_test_data_refuses_symlinked_catalog_without_batch(service, config):
    from cater.app.errors import ValidationError

    runtime = Path(config.paths.runtime_dir)
    catalog = runtime / "offline-runs"
    if catalog.exists() or catalog.is_symlink():
        if catalog.is_dir() and not catalog.is_symlink():
            import shutil
            shutil.rmtree(catalog)
        else:
            catalog.unlink()
    outside = runtime.parent / "outside-clear-catalog"
    outside.mkdir(exist_ok=True)
    keep = outside / "keep.txt"
    keep.write_text("outside", encoding="utf-8")
    catalog.symlink_to(outside, target_is_directory=True)
    try:
        tasks_before = service.db.scalar("SELECT COUNT(*) FROM tasks")
        with pytest.raises(ValidationError, match="符号链接|越界"):
            service.clear_test_data(actor="tester", confirm=True)
        assert keep.is_file()
        assert service.db.scalar("SELECT COUNT(*) FROM tasks") == tasks_before
    finally:
        catalog.unlink()


# ---------------------------------------------------------------------------
# P4-V4-03 — authoritative units, not declared-unit trust
# ---------------------------------------------------------------------------
def test_structured_input_units_are_authoritative(tmp_path):
    service, task = _machine_structured_service(tmp_path)
    try:
        original = _provenance_rows(service, task["id"])
        good = service.review_trace.trace_record(
            task["id"], "FAKE001", "unit_net_weight")
        source = good["chains"][0]["source"]
        units = {item["name"]: item["unit"] for item in source["inputs"]}
        assert units["net_weight_total"] == "KG"
        assert units["qty"] == "UNITS"
        assert all(item["unit_matches"] is True for item in source["inputs"])
        assert good["completeness"]["status"] == "legacy_complete"

        tampered = json.loads(json.dumps(original))
        for row in tampered:
            if row.get("field") == "unit_net_weight":
                for item in (row.get("source_ref") or {}).get("inputs") or []:
                    if item["name"] == "net_weight_total":
                        item["unit"] = "WRONG_UNIT"
        service.tasks.replace_provenance(task["id"], 1, tampered)
        wrong = service.review_trace.trace_record(
            task["id"], "FAKE001", "unit_net_weight")
        assert wrong["completeness"]["status"] != "legacy_complete"
        bad = next(item for item in wrong["chains"][0]["source"]["inputs"]
                   if item["name"] == "net_weight_total")
        assert bad["available"] is False
        assert bad["unit_matches"] is False
        assert bad["input_mismatch"] is True
        assert "单位" in (bad["reason"] or "")

        domain = json.loads(json.dumps(original))
        for row in domain:
            if row.get("field") == "unit_net_weight":
                for item in (row.get("source_ref") or {}).get("inputs") or []:
                    if item["name"] == "qty":
                        item["unit"] = "KG"
        service.tasks.replace_provenance(task["id"], 1, domain)
        wrong_domain = service.review_trace.trace_record(
            task["id"], "FAKE001", "unit_net_weight")
        assert wrong_domain["completeness"]["status"] != "legacy_complete"
        bad_qty = next(
            item for item in wrong_domain["chains"][0]["source"]["inputs"]
            if item["name"] == "qty")
        assert bad_qty["input_mismatch"] is True

        # Same wrong unit is visible in both record and cell HTML.
        with _client(service) as client:
            record_page = client.get(
                f"/tasks/{task['id']}/trace"
                "?record_key=FAKE001&field=unit_net_weight")
            assert "WRONG_UNIT" in record_page.text or "KG" in record_page.text
            cell_page = client.get(
                f"/tasks/{task['id']}/trace"
                f"?artifact_id={service.tasks.artifacts(task['id'])[0]['id']}"
                "&cell=N6")
            assert cell_page.status_code == 200
            assert "不一致" in cell_page.text or "单位" in cell_page.text

        # Missing unit metadata is not silently complete.
        missing = json.loads(json.dumps(original))
        for row in missing:
            if row.get("field") == "unit_net_weight":
                for item in (row.get("source_ref") or {}).get("inputs") or []:
                    if item["name"] == "qty":
                        item.pop("unit", None)
        service.tasks.replace_provenance(task["id"], 1, missing)
        no_unit = service.review_trace.trace_record(
            task["id"], "FAKE001", "unit_net_weight")
        assert no_unit["completeness"]["status"] != "legacy_complete"
        missing_qty = next(
            item for item in no_unit["chains"][0]["source"]["inputs"]
            if item["name"] == "qty")
        assert missing_qty["unit_missing"] is True
    finally:
        service.close()


def test_clear_quarantine_preserves_originals_when_restore_fails(
        tmp_path, monkeypatch):
    import cater.app.application as application_module
    from cater.app.errors import ValidationError

    service, task = _legacy_service(tmp_path)
    try:
        runtime = Path(service.config.paths.runtime_dir)
        tasks_root = Path(service.config.tasks_dir)
        # Add a second top-level child so the second move can fail after the
        # first task directory has already moved.
        extra = tasks_root / "extra-original.txt"
        extra.write_text("extra-original", encoding="utf-8")
        task_dir = tasks_root / str(task["id"])
        before_task_bytes = {
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in task_dir.rglob("*") if p.is_file()
        }
        db_before = service.db.scalar("SELECT COUNT(*) FROM tasks")
        real_replace = application_module.os.replace
        moves = {"count": 0}

        def flaky_replace(source, target):
            src = Path(source)
            dst = Path(target)
            if ".clear-quarantine-" in str(dst) and dst.name not in {
                    "recovery-manifest.json"}:
                moves["count"] += 1
                if moves["count"] == 2:
                    raise OSError("synthetic second move failure")
            if ".clear-quarantine-" in str(src) \
                    and not src.name.startswith("recovery-manifest"):
                raise OSError("synthetic restore failure")
            return real_replace(source, target)

        monkeypatch.setattr(application_module.os, "replace", flaky_replace)
        with pytest.raises(ValidationError) as caught:
            service.clear_test_data(actor="tester", confirm=True)
        message = str(caught.value)
        assert "隔离区" in message or "恢复" in message
        assert "数据库未改动" in message
        assert service.db.scalar("SELECT COUNT(*) FROM tasks") == db_before
        quarantine_dirs = list(runtime.glob(".clear-quarantine-*"))
        assert quarantine_dirs, "quarantine containing originals was removed"
        quarantine = quarantine_dirs[0]
        manifest_path = quarantine / "recovery-manifest.json"
        assert manifest_path.is_file()
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        retained = [
            entry for entry in manifest["entries"]
            if entry.get("restored") is False
        ]
        assert retained, manifest
        # Every retained file still exists in quarantine with its hash.
        retained_files = [
            item for entry in retained for item in entry.get("files") or []
        ]
        assert retained_files
        for item in retained_files:
            assert Path(item["retained"]).is_file()
            assert hashlib.sha256(
                Path(item["retained"]).read_bytes()).hexdigest() == item["sha256"]
        # The task directory is either restored byte-identically or retained
        # in quarantine; no original was silently discarded.
        restored_files = {
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in task_dir.rglob("*") if p.is_file()
        } if task_dir.exists() else {}
        retained_names = {
            Path(item["original"]).name for item in retained_files
        }
        for path, digest in before_task_bytes.items():
            if path in restored_files:
                assert restored_files[path] == digest
            else:
                assert Path(path).name in retained_names
    finally:
        service.close()


def test_clear_quarantine_restores_after_later_root_move_failure(
        tmp_path, monkeypatch):
    import cater.app.application as application_module
    from cater.app.errors import ValidationError

    service, task = _legacy_service(tmp_path)
    try:
        runtime = Path(service.config.paths.runtime_dir)
        tasks_root = Path(service.config.tasks_dir)
        mail_root = Path(service.config.mail_dir)
        mail_root.mkdir(parents=True, exist_ok=True)
        (mail_root / "mail-original.txt").write_text(
            "mail-original", encoding="utf-8")
        task_dir = tasks_root / str(task["id"])
        before = {
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in task_dir.rglob("*") if p.is_file()
        }
        db_before = service.db.scalar("SELECT COUNT(*) FROM tasks")
        real_replace = application_module.os.replace

        def fail_mail_move(source, target):
            if "/mail/" in str(target) and ".clear-quarantine-" in str(target):
                raise OSError("synthetic later-root move failure")
            return real_replace(source, target)

        monkeypatch.setattr(application_module.os, "replace", fail_mail_move)
        with pytest.raises(ValidationError) as caught:
            service.clear_test_data(actor="tester", confirm=True)
        assert "数据库未改动" in str(caught.value)
        assert service.db.scalar("SELECT COUNT(*) FROM tasks") == db_before
        after = {
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in task_dir.rglob("*") if p.is_file()
        }
        assert after == before
        assert (mail_root / "mail-original.txt").is_file()
        assert not list(runtime.glob(".clear-quarantine-*"))
    finally:
        service.close()


def test_clear_quarantine_does_not_overwrite_concurrent_source(
        tmp_path, monkeypatch):
    import cater.app.application as application_module
    from cater.app.errors import ValidationError

    service, task = _legacy_service(tmp_path)
    try:
        runtime = Path(service.config.paths.runtime_dir)
        tasks_root = Path(service.config.tasks_dir)
        extra = tasks_root / "extra-original.txt"
        extra.write_text("extra-original", encoding="utf-8")
        task_dir = tasks_root / str(task["id"])
        sentinel = "concurrent-new-original"
        real_replace = application_module.os.replace
        moves = {"count": 0}

        def conflict_replace(source, target):
            src = Path(source)
            dst = Path(target)
            if ".clear-quarantine-" in str(dst) and dst.name != \
                    "recovery-manifest.json":
                moves["count"] += 1
                if moves["count"] == 2:
                    # Simulate a concurrent creator taking the original path
                    # before restore; the quarantine must not overwrite it.
                    task_dir.mkdir(parents=True, exist_ok=True)
                    (task_dir / "new.txt").write_text(
                        sentinel, encoding="utf-8")
                    raise OSError("synthetic second move failure")
            if ".clear-quarantine-" in str(src) and not src.name.startswith(
                    "recovery-manifest"):
                raise OSError("synthetic restore failure")
            return real_replace(source, target)

        monkeypatch.setattr(application_module.os, "replace", conflict_replace)
        with pytest.raises(ValidationError) as caught:
            service.clear_test_data(actor="tester", confirm=True)
        assert "隔离区" in str(caught.value)
        assert (task_dir / "new.txt").read_text(encoding="utf-8") == sentinel
        quarantine_dirs = list(runtime.glob(".clear-quarantine-*"))
        assert quarantine_dirs
        manifest = json.loads(
            (quarantine_dirs[0] / "recovery-manifest.json").read_text(
                encoding="utf-8"))
        assert any(entry.get("restored") is False
                   for entry in manifest["entries"])
    finally:
        service.close()
