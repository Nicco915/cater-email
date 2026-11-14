"""P4：人工审核准备、异步作业可查、完整追溯与安全边界。

全部使用合成数据 / 离线 fake provider / 隔离临时 runtime：
- stage 只是准备，采用只在确认建票事务内发生；
- off/shadow 明确拒绝，不静默升级；
- 追溯从输出单元格/记录字段读到标准值、来源单元格（原值/公式/缓存/
  哈希）、映射/提案/规则、checks、审批、快照和固定模板哈希；
- 跨票/跨任务不可见；过期提交零写入；CSRF/Origin/Host/转义保留。
"""
from __future__ import annotations

import json
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

from cater.app.application import AppService
from cater.app.engine import CoreProcessEngine
from cater.app.mail.simulator import SimulatorMailGateway
from cater.app.model_jobs import StaleResponseError
from cater.app.web.app import create_app
from cater.app.web.security import COOKIE_NAME, CSRF_FIELD
from cater.core.model.provider import FakeModelProvider

from helpers import make_config
from test_mapping_freeze import _rule_template, kit_mail
from test_model_jobs import _proposal_payload

BASE_URL = "http://127.0.0.1:8765"
REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_DIR = REPO_ROOT / "templates"


# ---------------------------------------------------------------------------
# 合成来源 / 客户端工具
# ---------------------------------------------------------------------------
def _parts_workbook(path: Path, *, duplicate: bool = False) -> Path:
    """合成旧单票配件发票 + 箱单（无任何真实商业数据）。"""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "CI-For Dealer (2)"
    sheet["A1"] = "INVOICE NO.: SYN-P4-INV-001"
    headers = ["Part Code", "Qty", "Unit Price", "COO",
               "U'weight/kg", "T'weight/kg", None, "HS Code"]
    for column, header in enumerate(headers, 1):
        if header:
            sheet.cell(3, column, header)
    parts = [
        ("SYN-P4-001", 2, 10.5, "US", 1.5, 3.0, "8414809090"),
        ("SYN-P4-002", 1, 4.25, "US", 2.0, 2.0, "8414809090"),
    ]
    if duplicate:
        parts = [
            ("SYN-P4-DUP", 2, 10.5, "US", 1.5, 3.0, "8414809090"),
            ("SYN-P4-DUP", 1, 4.25, "US", 2.0, 2.0, "8414809090"),
        ]
    for row_number, (code, qty, price, coo, unit, net, hs) in enumerate(
            parts, start=4):
        values = [code, qty, price, coo, unit, net, None, hs]
        for column, value in enumerate(values, 1):
            if value is not None:
                sheet.cell(row_number, column, value)
        sheet.cell(row_number, 9, hs)
        sheet.cell(row_number, 10, "合成品名")
        sheet.cell(row_number, 11, "1|0|合成")
    sheet.cell(6, 1, "TOTAL")
    sheet.cell(6, 2, 3)
    sheet.cell(6, 6, 5.0)
    packing = workbook.create_sheet("Packing List")
    packing["A1"] = "PACKING LIST"
    packing.cell(2, 1, "DESCRIPTION")
    packing.cell(2, 7, "PACKAGE")
    packing.cell(2, 10, "GROSS WEIGHT")
    packing.cell(3, 1, "SYNTHETIC GOODS")
    packing.cell(3, 7, 2)
    packing.cell(3, 10, 110.0)
    packing.cell(4, 1, "TOTAL")
    packing.cell(4, 7, 2)
    packing.cell(4, 10, 110.0)
    workbook.save(path)
    return path


def _legacy_service(tmp_path: Path, *, duplicate: bool = False,
                    sender: str = "tester@example.com"):
    config = make_config(
        tmp_path / "legacy-config",
        test_addresses=("tester@example.com", "tester2@example.com"))
    service = AppService(
        config, engine=CoreProcessEngine(), gateway=SimulatorMailGateway())
    source = _parts_workbook(tmp_path / "legacy-parts.xlsx",
                             duplicate=duplicate)
    task = service.submit_offline_sources(
        sender=sender, kind="parts", destination="多哥",
        source_paths=[source])
    assert task["status"] == "READY_TO_SEND", service.tasks.issues(task["id"])
    return service, task


def _client(service: AppService) -> TestClient:
    return TestClient(create_app(service), base_url=BASE_URL)


def _csrf(client: TestClient) -> str:
    if client.cookies.get(COOKIE_NAME) is None:
        client.get("/")
    cookie = client.cookies.get(COOKIE_NAME)
    assert cookie
    signer = client.app.state.session_signer
    session = signer.load(cookie)
    return str(session.get("csrf"))


def _set_mode(service: AppService, mode: str) -> None:
    service.settings.update({"ai.mode": mode}, actor="tester",
                            reason=f"P4 测试切换到 {mode}")


def _batch(service: AppService, *, mail: bytes | None = None):
    result = service.batches.import_eml_bytes(
        mail or kit_mail(), filename="kit.eml", actor="tester")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    key = result["preview"]["candidates"][0]["candidate_id"]
    return batch_id, plan, key


def _analyze(service: AppService, client: TestClient, batch_id: str,
             plan: dict, key: str, *, reanalyze: bool = False,
             reason: str = "人工请求分析") -> None:
    data = {
        CSRF_FIELD: _csrf(client),
        "candidate": key,
        "plan_id": str(plan["id"]),
        "reason": reason,
    }
    if reanalyze:
        data["reanalyze"] = "1"
    response = client.post(
        f"/batches/{batch_id}/review/analyze", data=data,
        follow_redirects=False)
    assert response.status_code == 303


def _proposal_for(service: AppService, batch_id: str, key: str) -> dict:
    proposals = service.proposal_store.list_proposals(
        batch_id=batch_id, status="pending")
    matches = [item for item in proposals
               if str(item.get("candidate_key")) == key]
    assert matches
    return matches[-1]


# ---------------------------------------------------------------------------
# 1. 输出 artifact/sheet/cell 与 record/field 的完整追溯
# ---------------------------------------------------------------------------
def test_trace_cell_and_record_chain_for_real_core_output(tmp_path):
    service, task = _legacy_service(tmp_path)
    try:
        artifacts = service.tasks.artifacts(task["id"])
        assert artifacts, "真实核心应生成台账产物"
        artifact = artifacts[0]
        assert artifact["template_key"] == "parts_ledger"
        assert artifact["template_sha256"], "必须登记实际使用的模板哈希"

        with _client(service) as client:
            overview = client.get(f"/tasks/{task['id']}/trace")
            assert overview.status_code == 200
            assert "输出与字段追溯" in overview.text
            assert "出口台账表体.xlsx" in overview.text
            assert "parts_ledger" in overview.text

            page = client.get(
                f"/tasks/{task['id']}/trace?artifact_id={artifact['id']}&cell=B6")
            assert page.status_code == 200
            for expected in ("SYN-P4-001", "原值", "来源证据", "固定模板契约",
                             "旧单票路径", "字节哈希与登记一致"):
                assert expected in page.text, expected
            assert "审计列" in page.text
            # 产物下载链接仍然有效（既有受控 artifact 路由）
            assert client.get(f"/artifacts/{artifact['id']}").status_code == 200

            record_page = client.get(
                f"/tasks/{task['id']}/trace?record_key=SYN-P4-001&field=qty")
            assert record_page.status_code == 200
            assert "D6" in record_page.text
            assert "输出值与标准值一致" in record_page.text or "一致" in record_page.text

        result = service.review_trace.trace_cell(
            task["id"], artifact["id"], "B6")
        assert result["record_key"] == "SYN-P4-001"
        assert result["field"] == "part_code"
        assert result["output_value"] == "SYN-P4-001"
        assert result["chain"]["standard_value"] == "SYN-P4-001"
        assert result["chain"]["matches_output"] is True
        source = result["chain"]["source"]
        assert source["available"] is True
        assert source["kind"] == "workbook"
        assert source["file"]["hash_verified"] is True
        assert source["cell"]["raw"] == "SYN-P4-001"
        assert result["template"]["recorded_sha256"]
        assert result["template"]["hash_match"] is True
        assert result["completeness"]["status"] == "legacy_complete"
        assert not result["completeness"]["missing"]

        quantity = service.review_trace.trace_record(
            task["id"], "SYN-P4-001", "qty")
        assert len(quantity["chains"]) == 1
        assert quantity["chains"][0]["output_cell"] == "D6"
        assert quantity["chains"][0]["output_value"] == 2
        assert quantity["chains"][0]["matches_output"] is True
        assert quantity["chains"][0]["source"]["cell"]["raw"] == 2

        # 输出模板没有新增审计列：表头 1-5 行与固定模板逐格一致，
        # 输出数据区仍只写模板白名单列。
        generated = openpyxl.load_workbook(artifact["path"])["导入模板"]
        template = openpyxl.load_workbook(
            TEMPLATE_DIR / "parts_ledger.xlsx")["导入模板"]
        for row in range(1, 6):
            for column in range(1, template.max_column + 1):
                assert generated.cell(row, column).value == \
                    template.cell(row, column).value
        assert generated.max_column <= template.max_column
    finally:
        service.close()


def test_trace_duplicate_record_key_uses_output_row_identity(tmp_path):
    service, task = _legacy_service(tmp_path, duplicate=True)
    try:
        artifact = service.tasks.artifacts(task["id"])[0]
        first = service.review_trace.trace_cell(
            task["id"], artifact["id"], "D6")
        second = service.review_trace.trace_cell(
            task["id"], artifact["id"], "D7")
        assert first["record_key"] == second["record_key"] == "SYN-P4-DUP"
        assert first["chain"]["row_index"] == 0
        assert second["chain"]["row_index"] == 1
        assert first["chain"]["output_value"] == 2
        assert second["chain"]["output_value"] == 1
        assert first["chain"]["source"]["cell"]["raw"] == 2
        assert second["chain"]["source"]["cell"]["raw"] == 1
        assert first["chain"]["matches_output"] is True
        assert second["chain"]["matches_output"] is True

        both = service.review_trace.trace_record(
            task["id"], "SYN-P4-DUP", "qty")
        assert {chain["output_cell"] for chain in both["chains"]} == {"D6", "D7"}
        assert {chain["output_value"] for chain in both["chains"]} == {2, 1}
    finally:
        service.close()


def test_trace_formula_and_cache_are_displayed_without_execution(tmp_path):
    service, _task = _legacy_service(tmp_path)
    try:
        source = tmp_path / "formula.xlsx"
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = "CI-For Dealer (2)"
        sheet["A1"] = "INVOICE NO.: FORMULA"
        sheet["B4"] = "=1+1"
        workbook.save(source)
        cell = service.review_trace._read_workbook_cell(
            source, "CI-For Dealer (2)", "B4")
        assert cell["formula"] == "=1+1"
        assert cell["cache_present"] is False
        assert cell["cached_value"] is None
    finally:
        service.close()


# ---------------------------------------------------------------------------
# 2. 跨票/跨任务边界与篡改检测
# ---------------------------------------------------------------------------
def test_trace_rejects_cross_ticket_and_bad_locations(tmp_path):
    service, first_task = _legacy_service(tmp_path)
    try:
        second_task = service.submit_offline_sources(
            sender="tester2@example.com", kind="parts", destination="多哥",
            source_paths=[_parts_workbook(tmp_path / "second-parts.xlsx",
                                          duplicate=True)])
        assert second_task["status"] == "READY_TO_SEND"
        first_artifact = service.tasks.artifacts(first_task["id"])[0]
        second_artifact = service.tasks.artifacts(second_task["id"])[0]
        assert first_artifact["id"] != second_artifact["id"]
        with _client(service) as client:
            # 别票的 artifact id 不能在本任务追溯
            denied = client.get(
                f"/tasks/{first_task['id']}/trace"
                f"?artifact_id={second_artifact['id']}&cell=B6")
            assert denied.status_code == 404
            # 别票 record_key 不可见
            denied = client.get(
                f"/tasks/{first_task['id']}/trace"
                f"?record_key={second_task['id']}")
            assert denied.status_code == 404
            # 非法单元格/列/数据区之外：明确业务错误，不 500
            for cell in ("ZZZ", "ZZ9", "A6", "B5", "B99999"):
                response = client.get(
                    f"/tasks/{first_task['id']}/trace"
                    f"?artifact_id={first_artifact['id']}&cell={cell}")
                assert response.status_code == 200
                assert "列 " in response.text or "行 " in response.text \
                    or "单元格" in response.text
            # 一次提交两种追溯对象 → 400
            mixed = client.get(
                f"/tasks/{first_task['id']}/trace"
                f"?artifact_id={first_artifact['id']}&cell=B6"
                "&record_key=SYN-P4-001")
            assert mixed.status_code == 400
    finally:
        service.close()


def test_trace_detects_artifact_and_source_tampering(tmp_path):
    service, task = _legacy_service(tmp_path)
    try:
        artifact = service.tasks.artifacts(task["id"])[0]
        artifact_path = Path(artifact["path"])
        artifact_path.write_bytes(artifact_path.read_bytes() + b"tampered")
        result = service.review_trace.trace_cell(
            task["id"], artifact["id"], "B6")
        assert result["warnings"]
        assert result["completeness"]["status"] == "untrusted"
        assert any("哈希" in warning or "不可读" in warning
                   for warning in result["warnings"])
    finally:
        service.close()

    service2, task2 = _legacy_service(tmp_path / "source")
    try:
        artifact2 = service2.tasks.artifacts(task2["id"])[0]
        source_input = service2.tasks.inputs(task2["id"], 1)[0]
        source_path = Path(source_input["path"])
        source_path.write_bytes(source_path.read_bytes() + b"tampered")
        result = service2.review_trace.trace_cell(
            task2["id"], artifact2["id"], "B6")
        assert result["chain"]["source"]["file"]["hash_verified"] is False
        assert any("字节哈希" in warning for warning in result["warnings"])
        assert result["completeness"]["status"] == "untrusted"
    finally:
        service2.close()


# ---------------------------------------------------------------------------
# 3. 批次页识别状态 / 模型建议 / 验证结果 / 异步作业
# ---------------------------------------------------------------------------
def test_batch_page_shows_recognition_suggestions_and_async_jobs(
        service_factory, config):
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = service_factory(config, model_provider=provider)
    _set_mode(service, "assisted")
    batch_id, plan, key = _batch(service)

    with _client(service) as client:
        page = client.get(f"/batches/{batch_id}")
        assert page.status_code == 200
        assert "识别状态、规则匹配与模型建议" in page.text

        _analyze(service, client, batch_id, plan, key)
        assert provider.calls == []
        # 提交分析后页面立即可见 pending 作业，且渲染不触发 provider
        pending_page = client.get(f"/batches/{batch_id}/review")
        assert pending_page.status_code == 200
        assert "pending" in pending_page.text
        assert provider.calls == []

        service.model_jobs.pump(owner="worker")
        assert len(provider.calls) == 1
        proposal = _proposal_for(service, batch_id, key)
        page = client.get(f"/batches/{batch_id}")
        assert proposal["proposal_id"][:12] in page.text
        assert "验证 pass" in page.text
        review_page = client.get(
            f"/batches/{batch_id}/review?candidate={key}")
        assert review_page.status_code == 200
        assert "模型建议与验证结果" in review_page.text
        assert "stage 只是准备" in review_page.text
        assert "无阻断" in review_page.text
        assert "采用只在批次确认建票事务内发生" in review_page.text
        assert proposal["proposal_id"] in review_page.text
        assert "逐条验证 checks" in review_page.text
    assert service.batches.require_batch(batch_id)["status"] == "open"


# ---------------------------------------------------------------------------
# 4. stage → confirm 才采用；stage 本身零建票、零规则泛化
# ---------------------------------------------------------------------------
def test_stage_then_confirm_is_the_only_adoption_path(service_factory, config):
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = service_factory(config, model_provider=provider)
    _set_mode(service, "assisted")
    batch_id, plan, key = _batch(service)
    rules_before = service.db.scalar("SELECT COUNT(*) FROM mapping_rules")
    with _client(service) as client:
        _analyze(service, client, batch_id, plan, key)
        service.model_jobs.pump(owner="worker")
        proposal = _proposal_for(service, batch_id, key)

        staged_response = client.post(
            f"/batches/{batch_id}/review/stage",
            data={
                CSRF_FIELD: _csrf(client),
                "candidate": key,
                "plan_id": str(plan["id"]),
                "proposal_id": proposal["proposal_id"],
                "reason": "人工核对验证结果后准备本票映射",
            },
            follow_redirects=False)
        assert staged_response.status_code == 303
        staged = service.proposal_store.get_proposal(proposal["proposal_id"])
        assert staged["status"] == "pending"      # stage 不是采用
        assert staged["frozen_block"]["mapping_digest"]
        assert service.db.scalar(
            "SELECT COUNT(*) FROM batch_tasks") == 0
        assert service.batches.require_batch(batch_id)["status"] == "open"

        confirm = client.post(
            f"/batches/{batch_id}/confirm",
            data={
                CSRF_FIELD: _csrf(client),
                "plan_id": str(plan["id"]),
                "fingerprint": str(plan["source_fingerprint"]),
                "selected": key,
                f"staged_{key}": proposal["proposal_id"],
            },
            follow_redirects=False)
        assert confirm.status_code == 303
        adopted = service.proposal_store.get_proposal(proposal["proposal_id"])
        assert adopted["status"] == "adopted"
        assert service.batches.require_batch(batch_id)["status"] == "materialized"
        assert service.db.scalar("SELECT COUNT(*) FROM batch_tasks") == 1
        # 模型采用不自动启用/改写通用规则
        assert service.db.scalar("SELECT COUNT(*) FROM mapping_rules") == rules_before
        assert service.db.scalar("SELECT COUNT(*) FROM rule_reviews") == 0


def test_stage_rejects_stale_plan_with_zero_write(service_factory, config):
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = service_factory(config, model_provider=provider)
    _set_mode(service, "assisted")
    batch_id, plan, key = _batch(service)
    with _client(service) as client:
        _analyze(service, client, batch_id, plan, key)
        service.model_jobs.pump(owner="worker")
        proposal = _proposal_for(service, batch_id, key)

        # 生成新的当前方案版本（同一 preview 也是新版本；旧提案即过期）。
        batch = service.batches.require_batch(batch_id)
        base = service.batches.require_plan(str(plan["id"]))
        preview = json.loads(str(base["preview_json"]))
        new_plan = service.batches._add_plan_version(
            batch, base=base, preview=preview, assignments=[],
            actor="tester", reason="P4 过期方案测试")
        assert new_plan["version"] == 2

        before_events = service.db.scalar(
            "SELECT COUNT(*) FROM mapping_stage_events")
        response = client.post(
            f"/batches/{batch_id}/review/stage",
            data={
                CSRF_FIELD: _csrf(client),
                "candidate": key,
                "plan_id": str(plan["id"]),
                "proposal_id": proposal["proposal_id"],
                "reason": "旧方案提交必须拒绝",
            },
            follow_redirects=True)
        assert response.status_code == 200
        current = service.proposal_store.get_proposal(proposal["proposal_id"])
        assert current["frozen_block"] is None
        assert service.db.scalar(
            "SELECT COUNT(*) FROM mapping_stage_events") == before_events
        assert "过期" in response.text
        # 旧方案提案在概览里显式标记 stale，不冒充当前方案
        for viewed_plan in (str(new_plan["id"]), str(plan["id"])):
            overview = service.review_trace.batch_overview(
                batch_id, plan_id=viewed_plan)
            stale = [
                item for item in overview["proposals"]
                if item["proposal_id"] == proposal["proposal_id"]
            ]
            assert stale and stale[0]["stale_plan"] is True


# ---------------------------------------------------------------------------
# 5. 拒绝 / 重新分析 / off / shadow / 晚到作业
# ---------------------------------------------------------------------------
def test_reject_then_reanalyze_and_no_parallel_pending(
        service_factory, config):
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = service_factory(config, model_provider=provider)
    _set_mode(service, "assisted")
    batch_id, plan, key = _batch(service)
    with _client(service) as client:
        _analyze(service, client, batch_id, plan, key)
        service.model_jobs.pump(owner="worker")
        proposal = _proposal_for(service, batch_id, key)
        jobs_before = service.db.scalar("SELECT COUNT(*) FROM model_jobs")

        # pending 提案存在时不允许再生成并存的 pending 提案
        _analyze(service, client, batch_id, plan, key, reanalyze=True,
                 reason="不应创建并存 pending")
        assert service.db.scalar("SELECT COUNT(*) FROM model_jobs") == jobs_before
        rejected_page = client.get(
            f"/batches/{batch_id}/review?candidate={key}")
        assert "必须" in rejected_page.text or "pending" in rejected_page.text

        response = client.post(
            f"/batches/{batch_id}/review/reject",
            data={
                CSRF_FIELD: _csrf(client),
                "proposal_id": proposal["proposal_id"],
                "candidate": key,
                "plan_id": str(plan["id"]),
                "reason": "人工核对后拒绝该建议",
            },
            follow_redirects=False)
        assert response.status_code == 303
        rejected = service.proposal_store.get_proposal(proposal["proposal_id"])
        assert rejected["status"] == "rejected"
        assert rejected["decided_by"] == "web-admin"
        assert rejected["decision_reason"] == "人工核对后拒绝该建议"

        # 拒绝后可显式重新分析（新作业，旧提案/作业审计不覆盖）
        _analyze(service, client, batch_id, plan, key, reanalyze=True,
                 reason="拒绝后请求新版本建议")
        assert service.db.scalar("SELECT COUNT(*) FROM model_jobs") == jobs_before + 1
        service.model_jobs.pump(owner="worker")
        jobs = service.model_jobs.list_jobs(batch_id=batch_id)
        assert len(jobs) >= 2
        new_pending = [
            item for item in service.proposal_store.list_proposals(
                batch_id=batch_id, status="pending")
            if item["candidate_key"] == key
        ]
        assert new_pending
        assert new_pending[0]["proposal_id"] != proposal["proposal_id"]


def test_off_and_shadow_are_explicit_and_not_silent(service_factory, config):
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = service_factory(config, model_provider=provider)
    batch_id, plan, key = _batch(service)
    with _client(service) as client:
        # 默认 off：明确提示，提交被拒且零 provider 调用
        assert service.model_jobs.current_mode() == "off"
        page = client.get(f"/batches/{batch_id}/review")
        assert page.status_code == 200
        assert "模型分析未启用" in page.text
        _analyze(service, client, batch_id, plan, key)
        assert provider.calls == []
        assert service.db.scalar("SELECT COUNT(*) FROM model_jobs") == 0

        # shadow：建议可记录，但不得本票 stage/采用，也不静默升级
        _set_mode(service, "shadow")
        _analyze(service, client, batch_id, plan, key)
        service.model_jobs.pump(owner="worker")
        assert len(provider.calls) == 1
        proposal = _proposal_for(service, batch_id, key)
        shadow_page = client.get(f"/batches/{batch_id}/review?candidate={key}")
        assert "ai.mode=shadow" in shadow_page.text
        assert "不能本票 stage" in shadow_page.text
        response = client.post(
            f"/batches/{batch_id}/review/stage",
            data={
                CSRF_FIELD: _csrf(client),
                "candidate": key,
                "plan_id": str(plan["id"]),
                "proposal_id": proposal["proposal_id"],
                "reason": "shadow 不得 stage",
            },
            follow_redirects=False)
        assert response.status_code == 303
        assert service.proposal_store.get_proposal(
            proposal["proposal_id"])["frozen_block"] is None
        assert service.db.scalar("SELECT COUNT(*) FROM mapping_stage_events") == 0
        assert service.model_jobs.current_mode() == "shadow"


def test_job_detail_exposes_cancel_and_stale_paths(service_factory, config):
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = service_factory(config, model_provider=provider)
    _set_mode(service, "assisted")
    batch_id, plan, key = _batch(service)
    with _client(service) as client:
        _analyze(service, client, batch_id, plan, key)
        job_id = service.model_jobs.list_jobs(batch_id=batch_id)[0]["id"]
        service.model_jobs.cancel(job_id, actor="web-admin",
                                  reason="测试取消路径")
        page = client.get(f"/model-jobs/{job_id}")
        assert page.status_code == 200
        assert "cancelled" in page.text
        assert "测试取消路径" in page.text
        assert "lease_token" not in page.text

        _analyze(service, client, batch_id, plan, key, reanalyze=True,
                 reason="取消后重新分析")
        pending_jobs = [
            item for item in service.model_jobs.list_jobs(batch_id=batch_id)
            if item["status"] == "pending"
        ]
        assert len(pending_jobs) == 1
        new_job = pending_jobs[0]["id"]
        acquired = service.model_jobs.acquire("worker")
        assert acquired is not None and acquired["id"] == new_job
        with pytest.raises(StaleResponseError):
            service.model_jobs.complete(new_job, "wrong-token", response=None)
        detail = client.get(f"/model-jobs/{new_job}")
        assert detail.status_code == 200
        assert "lease_token_mismatch" in detail.text


def test_job_detail_shows_rejected_suggestion_and_retained_summary(
        service_factory, config):
    provider = FakeModelProvider(
        lambda request: {"schema_version": 1, "unexpected": True})
    service = service_factory(config, model_provider=provider)
    _set_mode(service, "assisted")
    batch_id, plan, key = _batch(service)
    with _client(service) as client:
        _analyze(service, client, batch_id, plan, key)
        service.model_jobs.pump(owner="worker")
        job = service.model_jobs.list_jobs(batch_id=batch_id)[0]
        assert job["status"] == "succeeded"
        assert job["suggestion_status"] == "rejected"
        page = client.get(f"/model-jobs/{job['id']}")
        assert page.status_code == 200
        assert "rejected" in page.text
        assert "拒绝理由" in page.text
        assert "request_versions" in page.text or "受保护版本" in page.text
        assert "prompt_version" in page.text or "prompt" in page.text
        assert "展开输入 packet" in page.text
        assert "内部思考链" in page.text  # 明确不采集/不展示


# ---------------------------------------------------------------------------
# 6. 规则启用职责分离
# ---------------------------------------------------------------------------
def test_rule_enablement_is_a_separate_review_action(service_factory, config):
    from cater.app.registry import current_pins

    service = service_factory(config)
    service.rule_registry.create_rule(
        rule_key="p4_rule_v1", name="P4 独立审核规则",
        mapping_template=_rule_template(),
        applies_to={"kind": "parts", "profile": "parts_invoice_v1"},
        profile_pins=current_pins(["parts_invoice_v1"]),
        test_source={"fixture": "synthetic"},
        actor="operator-1", role="operator", reason="合成测试源登记")
    with _client(service) as client:
        page = client.get("/rules")
        assert page.status_code == 200
        assert "p4_rule_v1@1" in page.text
        assert "draft" in page.text
        # 缺少独立确认 → 不启用、不写 review
        denied = client.post(
            "/rules/p4_rule_v1/1/review",
            data={CSRF_FIELD: _csrf(client), "action": "enable",
                  "reason": "未确认"},
            follow_redirects=True)
        assert denied.status_code == 200
        assert service.rule_registry.require_rule(
            "p4_rule_v1", 1)["status"] == "draft"
        assert [review["action"] for review in
                service.rule_registry.reviews("p4_rule_v1", 1)] == ["create"]
        # 明确勾选 + 理由 → 启用并独立审计
        enabled = client.post(
            "/rules/p4_rule_v1/1/review",
            data={CSRF_FIELD: _csrf(client), "action": "enable",
                  "reason": "人工审核测试来源后启用", "confirm": "1"},
            follow_redirects=True)
        assert enabled.status_code == 200
        assert service.rule_registry.require_rule(
            "p4_rule_v1", 1)["status"] == "enabled"
        reviews = service.rule_registry.reviews("p4_rule_v1", 1)
        assert [review["action"] for review in reviews] == ["create", "enable"]
        assert reviews[-1]["actor"] == "web-admin"
        assert reviews[-1]["role"] == "reviewer"


# ---------------------------------------------------------------------------
# 7. 跨批次提案不可见 / CSRF / Origin / Host / 转义
# ---------------------------------------------------------------------------
def test_review_cross_batch_denial(service_factory, config):
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = service_factory(config, model_provider=provider)
    _set_mode(service, "assisted")
    batch_a, plan_a, key_a = _batch(service)
    # 第二封 kit 邮件（不同内容 → 不同批次）
    batch_b, plan_b, key_b = _batch(service, mail=kit_mail(alt_description=True))
    with _client(service) as client:
        _analyze(service, client, batch_b, plan_b, key_b)
        service.model_jobs.pump(owner="worker")
        proposal_b = _proposal_for(service, batch_b, key_b)

        page_a = client.get(
            f"/batches/{batch_a}/review?candidate={key_a}")
        assert page_a.status_code == 200
        assert proposal_b["proposal_id"] not in page_a.text
        # 跨批次 stage 直接 404，零写入
        before = service.db.scalar("SELECT COUNT(*) FROM mapping_stage_events")
        denied = client.post(
            f"/batches/{batch_a}/review/stage",
            data={CSRF_FIELD: _csrf(client), "candidate": key_a,
                  "plan_id": str(plan_a["id"]),
                  "proposal_id": proposal_b["proposal_id"],
                  "reason": "跨批次尝试"},
            follow_redirects=False)
        assert denied.status_code == 404
        assert service.db.scalar("SELECT COUNT(*) FROM mapping_stage_events") == before
        assert service.proposal_store.get_proposal(
            proposal_b["proposal_id"])["frozen_block"] is None

        # 缺 CSRF → 403
        missing = client.post(
            f"/batches/{batch_b}/review/analyze",
            data={"candidate": key_b, "plan_id": str(plan_b["id"]),
                  "reason": "no csrf"},
            follow_redirects=False)
        assert missing.status_code == 403
        # 跨站 Origin → 403
        cross = client.post(
            f"/batches/{batch_b}/review/analyze",
            data={CSRF_FIELD: _csrf(client), "candidate": key_b,
                  "plan_id": str(plan_b["id"]), "reason": "cross origin"},
            headers={"Origin": "http://evil.example"},
            follow_redirects=False)
        assert cross.status_code == 403
        # 非法 Host → 400（DNS rebinding 防护仍在）
        assert client.get("/rules", headers={"Host": "evil.example"}).status_code == 400


def test_model_text_is_html_escaped(service_factory, config):
    from cater.core.model.provider import ModelProviderError

    def failed(request):
        raise ModelProviderError('<script>alert("p4")</script>')

    provider = FakeModelProvider(failed)
    service = service_factory(config, model_provider=provider)
    _set_mode(service, "assisted")
    batch_id, plan, key = _batch(service)
    with _client(service) as client:
        _analyze(service, client, batch_id, plan, key)
        service.model_jobs.pump(owner="worker")
        job = service.model_jobs.list_jobs(batch_id=batch_id)[0]
        # 传输错误按有限退避重试：首次泵送后仍是 pending，但错误已
        # 有界入库；页面必须如实展示且转义。
        assert job["status"] in {"pending", "failed"}
        assert job["error"]
        assert "script" in str(job["error"])
        detail = client.get(f"/model-jobs/{job['id']}")
        assert detail.status_code == 200
        assert "&lt;script&gt;alert" in detail.text
        assert '<script>alert("p4")</script>' not in detail.text
        review = client.get(f"/batches/{batch_id}/review?candidate={key}")
        assert review.status_code == 200
        assert "&lt;script&gt;alert" in review.text
        assert '<script>alert("p4")</script>' not in review.text


# ---------------------------------------------------------------------------
# 8. 已确认批次的 snapshot/mapping 可在追溯页查看并检出篡改
# ---------------------------------------------------------------------------
def test_trace_shows_frozen_mapping_and_detects_snapshot_tamper(
        service_factory, config, tmp_path):
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = service_factory(config, model_provider=provider)
    _set_mode(service, "assisted")
    batch_id, plan, key = _batch(service)
    with _client(service) as client:
        _analyze(service, client, batch_id, plan, key)
        service.model_jobs.pump(owner="worker")
        proposal = _proposal_for(service, batch_id, key)
        service.review_trace.stage_candidate(
            batch_id, candidate_key=key, plan_id=str(plan["id"]),
            proposal_id=proposal["proposal_id"], actor="web-admin",
            reason="准备冻结映射")
        outcome = service.batches.confirm_and_create(
            batch_id, plan_id=str(plan["id"]),
            fingerprint=str(plan["source_fingerprint"]),
            selected=[key], exclusions={}, actor="web-admin",
            staged_proposals={key: proposal["proposal_id"]})
        task_id = outcome["tasks"][0]["task_id"]

        overview = service.review_trace.task_overview(task_id)
        assert overview["batch"] is not None
        assert overview["snapshot"]["ok"] is True
        assert overview["mapping"]["origin_kind"] == "proposal"
        assert overview["mapping"]["proposal_id"] == proposal["proposal_id"]
        assert overview["mapping"]["job_id"]
        page = client.get(f"/tasks/{task_id}/trace")
        assert page.status_code == 200
        assert "冻结映射" in page.text
        assert proposal["proposal_id"] in page.text
        assert overview["snapshot"]["trusted_hash"] in page.text

        link = service.db.fetchone(
            "SELECT snapshot_path FROM batch_tasks WHERE task_id = ?",
            (task_id,))
        snapshot_dir = Path(str(link["snapshot_path"]))
        if snapshot_dir.is_file():
            snapshot_dir = snapshot_dir.parent
        snapshot_file = snapshot_dir / "snapshot.json"
        payload = json.loads(snapshot_file.read_text(encoding="utf-8"))
        payload["p4_tampered"] = True
        snapshot_file.write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        tampered = service.review_trace.task_overview(task_id)
        assert tampered["snapshot"]["ok"] is False
        tampered_page = client.get(f"/tasks/{task_id}/trace")
        assert tampered_page.status_code == 200
        assert "校验失败" in tampered_page.text or "不可信" in tampered_page.text


# ---------------------------------------------------------------------------
# 9. 批次无输出产物时仍可追溯 mapping/快照，且不伪造产物
# ---------------------------------------------------------------------------
def test_trace_without_artifact_is_partial_not_invented(service_factory, config):
    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = service_factory(config, model_provider=provider)
    _set_mode(service, "assisted")
    batch_id, plan, key = _batch(service)
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="web-admin")
    task_id = outcome["tasks"][0]["task_id"]
    overview = service.review_trace.task_overview(task_id)
    assert overview["artifacts"] == []
    assert overview["mapping"] is None
    with _client(service) as client:
        page = client.get(f"/tasks/{task_id}/trace")
        assert page.status_code == 200
        assert "当前版本没有已登记输出产物" in page.text


# ---------------------------------------------------------------------------
# 10. 已确认映射任务 + 真实核心产物：完整映射/快照/模板链（测试夹具）
# ---------------------------------------------------------------------------
def test_full_chain_with_confirmed_mapping_and_real_output(service_factory,
                                                           config, tmp_path):
    """构造“已确认映射 + 真实核心输出”的合成任务并登记到 task_artifacts。

    这是测试夹具：生产路径的批次子任务仍挂起，P5 才释放/登记离线产物。
    这里用与 confirmed_input 完全相同的公共构建器跑真实核心，再把核心的
    artifacts/provenance/layout 按应用正常的持久化字段原样登记，以证明
    P4 追溯能把输出 cell 一路追到映射/提案/快照/模板。
    """
    from cater.app import state
    from cater.app.confirmed_input import build_confirmed_request
    from cater.core.api import process_job
    from test_mapping_freeze import DESTINATION, _machine_references

    provider = FakeModelProvider(lambda request: _proposal_payload(request))
    service = service_factory(config, model_provider=provider)
    _set_mode(service, "assisted")
    batch_id, plan, key = _batch(service)
    job = service.model_jobs.route_candidate(
        batch_id=batch_id, candidate_key=key, actor="tester")
    service.model_jobs.pump(owner="worker")
    proposal = _proposal_for(service, batch_id, key)
    service.review_trace.stage_candidate(
        batch_id, candidate_key=key, plan_id=str(plan["id"]),
        proposal_id=proposal["proposal_id"], actor="web-admin",
        reason="夹具：staging 后确认建票")
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="web-admin",
        staged_proposals={key: proposal["proposal_id"]})
    task_id = outcome["tasks"][0]["task_id"]

    verification = service.batches.verify_batch_task_snapshot(task_id)
    assert verification["ok"] is True
    snapshot_dir = Path(verification["snapshot_path"])
    snapshot = json.loads(
        (snapshot_dir / "snapshot.json").read_text(encoding="utf-8"))
    output_dir = Path(config.tasks_dir) / task_id / "v1" / "outputs"
    output_dir.mkdir(parents=True, exist_ok=True)
    request = build_confirmed_request(
        snapshot, snapshot_path=str(snapshot_dir), task_id=task_id,
        destination=DESTINATION, references=_machine_references(),
        output_dir=output_dir)
    response = process_job(request)
    assert response["status"] == "ready", response.get("issues")
    from cater.app.response import validate_core_response

    response = validate_core_response(response, output_dir=output_dir)
    # 按应用正常持久化字段原样登记（不改变值/来源/摘要）。
    service.tasks.update_result(
        task_id, 1, content_hash=response.get("content_hash"),
        business_identity=response.get("business_identity"),
        template_hash=None, output_dir=str(output_dir),
        status=state.READY_TO_SEND, record_count=len(response["records"]),
        layout=response.get("layout") or None)
    service.tasks.replace_issues(task_id, 1, response["issues"])
    service.tasks.replace_provenance(task_id, 1, response["provenance"])
    for artifact in response["artifacts"]:
        service.tasks.add_artifact(
            task_id, 1, path=artifact["path"],
            filename=artifact["filename"], sha256=artifact["sha256"],
            size_bytes=Path(artifact["path"]).stat().st_size,
            kind=artifact.get("kind"),
            template_key=artifact.get("template"),
            template_sha256=artifact.get("template_sha256"),
            template_verified=artifact.get("template_verified"),
            template_error=artifact.get("template_error"))

    overview = service.review_trace.task_overview(task_id)
    assert overview["snapshot"]["ok"] is True
    assert overview["mapping"]["origin_kind"] == "proposal"
    assert overview["mapping"]["proposal_id"] == proposal["proposal_id"]
    assert overview["mapping"]["job_id"] == job["job_id"]
    assert overview["artifacts"]
    assert all(item["template"]["recorded_sha256"]
               for item in overview["artifacts"])

    artifact = overview["artifacts"][0]
    assert artifact["template_key"] == "parts_ledger"
    trace = service.review_trace.trace_cell(
        task_id, artifact["id"], "B6")
    assert trace["record_key"] == "SYN-P001"
    assert trace["field"] == "part_code"
    assert trace["output_value"] == "SYN-P001"
    assert trace["chain"]["matches_output"] is True
    source = trace["chain"]["source"]
    assert source["available"] is True
    assert source["kind"] == "workbook"
    assert source["cell"]["raw"] == "SYN-P001"
    assert trace["mapping"]["proposal_id"] == proposal["proposal_id"]
    assert trace["mapping"]["mapping_digest"]
    assert trace["approvals"]["batch"]["confirmed_by"] == "web-admin"
    assert any(item["proposal_id"] == proposal["proposal_id"]
               and item["status"] == "adopted"
               for item in trace["approvals"]["proposal_decisions"])
    assert any(item["action"] == "stage"
               and item["actor"] == "web-admin"
               for item in trace["approvals"]["stage_events"])
    assert trace["snapshot"]["ok"] is True
    assert trace["template"]["recorded_sha256"]
    assert trace["completeness"]["status"] == "complete"
    assert not trace["completeness"]["missing"]
    # 映射执行 checks 可从 layout 追溯
    assert trace["checks"]["mapping_confirmation"]


def test_settings_ai_mode_is_explicitly_audited(service_factory, config):
    service = service_factory(config)
    with _client(service) as client:
        page = client.get("/settings")
        assert 'name="ai_mode"' in page.text
        client.post(
            "/settings",
            data={
                CSRF_FIELD: _csrf(client),
                "mode": "test",
                "test": "tester@example.com",
                "production": "",
                "poll_interval": "60",
                "ai_mode": "shadow",
                "reason": "P4 显式切换 shadow",
            },
            follow_redirects=True)
        assert service.settings.current().ai_mode == "shadow"
        audit = service.settings.audit(limit=10)
        assert any(item["key"] == "ai.mode"
                   and item["reason"] == "P4 显式切换 shadow"
                   for item in audit)
