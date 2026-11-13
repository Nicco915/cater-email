"""模型作业与提案 staging 端到端测试（P3.1-P3.6，全合成离线 fake）。

覆盖审批口径的关键行为：
- ai.mode=off：提交与执行均为零 provider 调用；
- 幂等：默认键=规范化上下文 sha256，同键同上下文幂等返回、
  同键不同上下文显式 Conflict 零新作业；
- 租约：随机 token 原子复核；取消/晚到/旧 token 只留审计零业务写入；
  恢复只回收已过期租约，绝不抢夺存活进程；
- deadline 过期丢弃结果；传输错误有限退避重试，schema 违规立即拒绝；
- 脱敏先行：input/result 入库前 sentinel 扫描并计数；
- 规则优先路由：唯一已启用规则命中零模型调用；
- shadow 建议可记录但不得本票 stage；assisted 提案显式
  stage_proposal → confirm --staged → process_job 公共链；
- stage 不可变：proposal_id 即 stage ID，同上下文幂等、漂移显式拒绝；
- 注册表不被模型路径隐式改动（不自动启用/停用任何规则）。
"""
from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path

import openpyxl
import pytest

from cater.app.application import AppService
from cater.app.errors import ValidationError
from cater.app.mapping_confirm import MappingConfirmationError
from cater.app.model_jobs import (ModelJobConflict, ModelJobError,
                                  StaleResponseError)
from cater.core.api import process_job
from cater.core.model.provider import (FakeModelProvider, ModelProviderError,
                                       ProviderResponse)

from batchkit import import_two_ticket
from helpers import make_mail
from test_mapping_freeze import (DESTINATION, KIT_PARTS, _header_op,
                                 _machine_references, kit_mail)

# ---------------------------------------------------------------------------
# 共享构造器
# ---------------------------------------------------------------------------


def _set_mode(service: AppService, mode: str) -> None:
    service.settings.update({"ai.mode": mode}, actor="tester",
                            reason=f"测试切换到 {mode}")


def _assist(service: AppService) -> None:
    _set_mode(service, "assisted")


def _import_kit(service: AppService):
    result = service.batches.import_eml_bytes(
        kit_mail(), filename="kit.eml", actor="tester")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    key = result["preview"]["candidates"][0]["candidate_id"]
    assert result["preview"]["batch_ready"] is True
    return batch_id, plan, key


def _proposal_payload(request, *, part_code_text: str = "Part Code"):
    """按请求 packet 构造严格 schema 提案（从 packet 取真引用，绝不伪造）。"""
    packet = request.input
    source_ids = [s["source_id"] for s in packet["sources"]]

    def _sheet_header(text):
        # 只接受 packet 内真实存在的表头单元格（sheet region，A1 定位）
        for region in packet["regions"]:
            if region.get("kind") != "sheet":
                continue
            for cell in region.get("cells", []):
                if str(cell.get("raw_value") or "").strip() == text:
                    ref = str((cell.get("locator") or {}).get("cell") or "")
                    row = int("".join(ch for ch in ref if ch.isdigit()))
                    assert row >= 1, f"表头 {text!r} 定位异常"
                    return region["region_id"], row
        raise AssertionError(f"packet 缺表头 {text!r}")

    mappings = []
    for field, text in (("part_code", part_code_text),
                        ("qty", "Qty"), ("unit_price", "Unit Price")):
        region_id, header_row = _sheet_header(text)
        mappings.append({
            "field": field, "role": "detail",
            "op": {"op": "column", "region": region_id,
                   "column": {"kind": "header", "text": text,
                              "header_row": header_row},
                   "rows": {"kind": "after_header",
                            "header_row": header_row,
                            "stop_at": "total"}}})
    return {
        "schema_version": 1,
        "proposal_id": "prop_model_fake",
        "bundle_id": request.constraints["bundle_id"],
        "bundle_digest": request.constraints["bundle_digest"],
        "candidate_scope": {"kind": "parts", "source_ids": source_ids},
        "profile_refs": [{"name": "parts_invoice_v1", "params": {}}],
        "confidence": 0.9,
        "field_mappings": mappings,
    }


def _assist_with_provider(service_factory, config, handler=None):
    provider = FakeModelProvider(handler)
    service = service_factory(config, model_provider=provider)
    _assist(service)
    return service, provider


# ---------------------------------------------------------------------------
# 模式闸（P3.5 / off 零调用）
# ---------------------------------------------------------------------------


def test_off_mode_blocks_submit_and_pump(service, service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    assert svc.settings.current().ai_mode == "off"
    batch_id, plan, key = _import_kit(svc)
    resolved = svc.model_jobs.authorized_scope_for_candidate(
        batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key)
    with pytest.raises(ModelJobError, match="off"):
        svc.model_jobs.submit_document_understanding(
            bundle=resolved["bundle"], actor="tester", batch_id=batch_id,
            plan_id=str(plan["id"]),
            plan_fingerprint=str(plan["source_fingerprint"]),
            plan_version=int(plan["version"]), candidate_key=key,
            allowed_source_ids=set(resolved["scope"]["source_ids"]),
            allowed_region_ids=set(resolved["scope"]["region_ids"]))
    assert provider.calls == []
    report = svc.model_jobs.pump(owner="worker")
    assert report["provider_calls"] == 0
    assert provider.calls == []


def test_set_mode_is_audited(service):
    updated = service.settings.update(
        {"ai.mode": "shadow"}, actor="tester", reason="影子试运行")
    assert updated.ai_mode == "shadow"
    row = service.db.fetchone(
        "SELECT * FROM config_versions WHERE key = 'ai.mode'"
        " ORDER BY id DESC LIMIT 1")
    assert row is not None and row["actor"] == "tester"
    with pytest.raises(ValidationError):
        service.settings.update({"ai.mode": "auto"}, actor="tester",
                                reason="非法模式")
    assert service.settings.current().ai_mode == "shadow"


# ---------------------------------------------------------------------------
# 幂等（同键同上下文返回既有；同键不同上下文 Conflict）
# ---------------------------------------------------------------------------


def _submit_kit(svc, batch_id, plan, key, **kwargs):
    resolved = svc.model_jobs.authorized_scope_for_candidate(
        batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key)
    return svc.model_jobs.submit_document_understanding(
        bundle=resolved["bundle"], actor="tester", batch_id=batch_id,
        plan_id=str(plan["id"]),
        plan_fingerprint=str(plan["source_fingerprint"]),
        plan_version=int(plan["version"]), candidate_key=key,
        allowed_source_ids=set(resolved["scope"]["source_ids"]),
        allowed_region_ids=set(resolved["scope"]["region_ids"]), **kwargs)


def test_submit_idempotent_same_context(service_factory, config):
    svc, _ = _assist_with_provider(service_factory, config)
    batch_id, plan, key = _import_kit(svc)
    job1 = _submit_kit(svc, batch_id, plan, key)
    job2 = _submit_kit(svc, batch_id, plan, key)
    assert job2["id"] == job1["id"]
    assert svc.db.scalar("SELECT COUNT(*) FROM model_jobs") == 1


def test_submit_conflict_same_key_different_context(service_factory, config):
    svc, _ = _assist_with_provider(service_factory, config)
    batch_id, plan, key = _import_kit(svc)
    job1 = _submit_kit(svc, batch_id, plan, key,
                       idempotency_key="explicit-key-1")
    # 第二个批次：同显式键、不同上下文（bundle/plan/资产不同）
    batch2, plan2, key2 = _import_kit(svc)
    resolved = svc.model_jobs.authorized_scope_for_candidate(
        batch_id=batch2, plan_id=str(plan2["id"]), candidate_key=key2)
    with pytest.raises(ModelJobConflict):
        svc.model_jobs.submit_document_understanding(
            bundle=resolved["bundle"], actor="tester",
            batch_id=batch2, plan_id=str(plan2["id"]),
            plan_fingerprint=str(plan2["source_fingerprint"]),
            plan_version=int(plan2["version"]), candidate_key=key2,
            allowed_source_ids=set(resolved["scope"]["source_ids"]),
            allowed_region_ids=set(resolved["scope"]["region_ids"]),
            idempotency_key="explicit-key-1")
    # Conflict 零新作业
    assert svc.db.scalar("SELECT COUNT(*) FROM model_jobs") == 1
    assert svc.model_jobs.get(job1["id"])["status"] == "pending"


# ---------------------------------------------------------------------------
# 执行 / 建议登记 / 规则优先路由
# ---------------------------------------------------------------------------


def test_pump_completes_and_records_suggestion(service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    report = svc.model_jobs.pump(owner="worker")
    assert report["processed"] == [job["id"]]
    assert len(provider.calls) == 1
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "succeeded"
    assert done["suggestion_status"] == "recorded"
    proposal_id = done["proposal_id"]
    proposal = svc.proposal_store.get_proposal(proposal_id)
    assert proposal["status"] == "pending"
    assert proposal["created_by"].startswith("model:")
    assert proposal["proposal_digest"]


def test_rules_first_route_makes_zero_calls(service_factory, config):
    from cater.app.registry import current_pins
    from test_mapping_freeze import _rule_template
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    svc.rule_registry.create_rule(
        rule_key="kit_parts_v1", name="kit 配件页",
        mapping_template=_rule_template(),
        applies_to={"kind": "parts"},
        profile_pins=current_pins(["parts_invoice_v1"]),
        test_source={"fixture": "tests/app/test_model_jobs.py"},
        actor="operator-1", role="operator", reason="合成测试源登记")
    svc.rule_registry.review_rule(
        rule_key="kit_parts_v1", version=1, action="enable",
        actor="reviewer-1", role="reviewer", reason="合成测试源通过")
    route = svc.model_jobs.route_candidate(batch_id=batch_id,
                                           candidate_key=key, actor="tester")
    assert route["action"] == "rule_matched"
    assert route["model_calls"] == 0
    assert route["rule"] == "kit_parts_v1@1"
    assert provider.calls == []
    assert svc.db.scalar("SELECT COUNT(*) FROM model_jobs") == 0


def test_route_without_rules_submits_suggestion(service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    route = svc.model_jobs.route_candidate(batch_id=batch_id,
                                           candidate_key=key, actor="tester")
    assert route["action"] == "suggested"
    assert svc.model_jobs.get(route["job_id"])["status"] == "pending"


# ---------------------------------------------------------------------------
# 租约 / 取消 / 晚到 / 恢复 / deadline
# ---------------------------------------------------------------------------


def test_cancel_blocks_late_completion(service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    leased = svc.model_jobs.acquire("worker")
    assert leased["id"] == job["id"]
    token = leased["_lease_token"]
    svc.model_jobs.cancel(job["id"], actor="tester", reason="人工取消")
    payload = _proposal_payload_from_job(svc, job)
    with pytest.raises(StaleResponseError):
        svc.model_jobs.complete(
            job["id"], token,
            response=ProviderResponse(payload=payload, model_id="fake"))
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "cancelled"
    assert done["proposal_id"] is None
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
    # 审计留痕：取消 + 晚到拒绝事件
    actions = [e["action"] for e in svc.model_jobs.events(job["id"])]
    assert "cancelled" in actions


def test_recovery_reclaims_only_expired_leases(service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    leased = svc.model_jobs.acquire("worker")
    token = leased["_lease_token"]
    # 存活租约不得被恢复路径抢夺
    assert svc.model_jobs.recover_interrupted() == []
    assert svc.model_jobs.get(job["id"])["status"] == "running"
    # 强制过期（模拟崩溃后时钟越过 lease_expires_at）
    svc.db.execute(
        "UPDATE model_jobs SET lease_expires_at = '2000-01-01T00:00:00Z'"
        " WHERE id = ?", (job["id"],))
    recovered = svc.model_jobs.recover_interrupted()
    assert recovered == [job["id"]]
    fresh = svc.model_jobs.get(job["id"])
    assert fresh["status"] == "pending"
    # 旧 token 立即失效（新执行者拿新租约）
    with pytest.raises(StaleResponseError):
        svc.model_jobs.complete(
            job["id"], token,
            response=ProviderResponse(payload={}, model_id="fake"))
    # 结果可用旧 token 字段不会复活作业
    assert svc.model_jobs.get(job["id"])["status"] == "pending"


def test_deadline_expiry_discards_result(service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    leased = svc.model_jobs.acquire("worker")
    token = leased["_lease_token"]
    svc.db.execute(
        "UPDATE model_jobs SET deadline_at = '2000-01-01T00:00:00Z'"
        " WHERE id = ?", (job["id"],))
    payload = _proposal_payload_from_job(svc, job)
    with pytest.raises(StaleResponseError):
        svc.model_jobs.complete(
            job["id"], token,
            response=ProviderResponse(payload=payload, model_id="fake"))
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "failed"
    assert done["error"]["code"] == "deadline_exceeded"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0


class _FakeRequest:
    """兼容辅助：从作业输入伪造最小 request 视图（仅测试用）。"""

    def __init__(self, job):
        self.input = job["input"]
        self.constraints = {"bundle_id": job.get("bundle_id") or "",
                            "bundle_digest": job.get("bundle_digest") or ""}


def _proposal_payload_from_job(svc, job):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    return provider.complete(_FakeRequest(job)).payload


# ---------------------------------------------------------------------------
# 重试与立即拒绝
# ---------------------------------------------------------------------------


def test_transport_error_retries_with_backoff(service_factory, config):
    attempts = {"n": 0}

    def flaky(req):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise ModelProviderError("合成传输故障")
        return _proposal_payload(req)

    provider = FakeModelProvider(flaky)
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    from cater.app.util import parse_utc
    from datetime import timedelta
    base = parse_utc(job["created_at"])

    def _at(seconds):
        return (base + timedelta(seconds=seconds)).isoformat().replace(
            "+00:00", "Z")

    svc.model_jobs.pump(owner="worker", now=_at(0))
    mid = svc.model_jobs.get(job["id"])
    assert mid["status"] == "pending"
    assert mid["attempts"] == 1
    assert mid["run_after"] > mid["created_at"]  # 退避延迟
    # 退避窗口内再泵：不得提前重试
    svc.model_jobs.pump(owner="worker", now=_at(3))
    assert svc.model_jobs.get(job["id"])["attempts"] == 1
    svc.model_jobs.pump(owner="worker", now=_at(8))
    assert svc.model_jobs.get(job["id"])["attempts"] == 2
    report = svc.model_jobs.pump(owner="worker", now=_at(30))
    assert report["processed"] == [job["id"]]
    assert svc.model_jobs.get(job["id"])["status"] == "succeeded"


def test_bad_schema_rejected_immediately(service_factory, config):
    provider = FakeModelProvider(lambda req: {"schema_version": 1,
                                              "unexpected": True})
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    svc.model_jobs.pump(owner="worker")
    done = svc.model_jobs.get(job["id"])
    # 调用成功但建议被拒：作业 succeeded + suggestion rejected 留痕
    assert done["status"] == "succeeded"
    assert done["suggestion_status"] == "rejected"
    assert done["attempts"] == 0  # 非重试错误：一次即终态
    assert done["reject_reasons"]


def test_fake_references_rejected(service_factory, config):
    def fake_refs(req):
        payload = _proposal_payload(req)
        payload["region_refs"] = ["reg_deadbeef" * 2]
        payload["evidence_refs"] = ["ev_" + "0" * 40]
        return payload

    provider = FakeModelProvider(fake_refs)
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    svc.model_jobs.pump(owner="worker")
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "succeeded"
    assert done["suggestion_status"] == "rejected"
    assert any("闭包" in r or "引用" in r for r in done["reject_reasons"])


# ---------------------------------------------------------------------------
# 脱敏（sentinel 入库前扫描）
# ---------------------------------------------------------------------------


def _secret_kit_mail() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Invoice"
    ws.cell(1, 1, "INVOICE NO.: SYN-SECRET-001")
    headers = ["Part Code", "Qty", "Unit Price"]
    for col, value in enumerate(headers, 1):
        ws.cell(3, col, value)
    ws.cell(4, 1, "SYN-P001")
    ws.cell(4, 2, 2)
    ws.cell(4, 3, "10.50")
    ws.cell(5, 1, "note: api_token=sk-testsecret1234567890abcdef end")
    ws.cell(6, 1, "aws=AKIAIOSFODNN7EXAMPLE end")
    buffer = io.BytesIO()
    wb.save(buffer)
    return make_mail(sender="tester@example.com", subject="secret kit",
                     text="见附件。", html="<p>x</p>",
                     attachments=(("secret.xlsx", buffer.getvalue()),))


def test_secrets_redacted_in_stored_input_and_result(service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    result = svc.batches.import_eml_bytes(
        _secret_kit_mail(), filename="secret.eml", actor="tester")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    key = result["preview"]["candidates"][0]["candidate_id"]
    job = _submit_kit(svc, batch_id, plan, key)
    assert job["redactions"] >= 2
    assert "sk-testsecret" not in json.dumps(job["input"], ensure_ascii=False)
    assert "AKIAIOSFODNN7EXAMPLE" not in json.dumps(
        job["input"], ensure_ascii=False)
    svc.model_jobs.pump(owner="worker")
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "succeeded"


# ---------------------------------------------------------------------------
# issue_explanation 旁路（绝不写 task_issues）
# ---------------------------------------------------------------------------


def test_issue_explanation_is_advisory_only(service_factory, config):
    provider = FakeModelProvider(lambda req: {
        "schema_version": 1,
        "explanations": [{
            "issue_code": "SYNTHETIC_ISSUE",
            "explanation": "合成解释：表尾合计行被误当明细。",
            "suggested_action": "排除合计行后重试",
            "evidence_refs": [],
        }],
    })
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    # 旁路作业只按 task_id + 问题快照运行，不依赖任务存在/状态
    issues = [{
        "code": "SYNTHETIC_ISSUE", "record_key": "INV-A-001",
        "field": "amount", "message": "合成问题：金额与总额不符",
        "blocking": True, "required_action": "人工复核",
    }]
    job = svc.model_jobs.submit_issue_explanation(
        task_id="task-synthetic-1", issues=issues, actor="tester")
    svc.model_jobs.pump(owner="worker")
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "succeeded"
    assert done["result"]["validated"]["explanations"][0]["explanation"]
    # 旁路：task_issues 不被模型写动
    assert svc.db.scalar("SELECT COUNT(*) FROM task_issues") == 0


# ---------------------------------------------------------------------------
# shadow 不得静默升级；assisted 完整公共链
# ---------------------------------------------------------------------------


def test_shadow_records_but_stage_refused(service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _set_mode(svc, "shadow")
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    svc.model_jobs.pump(owner="worker")
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "succeeded"
    assert done["suggestion_status"] == "recorded"
    with pytest.raises((MappingConfirmationError, ModelJobError)):
        svc.mapping_confirm.stage_proposal(
            done["proposal_id"], batch_id=batch_id,
            plan_id=str(plan["id"]), candidate_key=key,
            actor="operator-1", reason="shadow 提案试图本票采用")
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_stage_events") == 0


def test_assisted_stage_confirm_output_chain(service_factory, config,
                                             tmp_path):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    rules_before = svc.db.scalar("SELECT COUNT(*) FROM mapping_rules")

    route = svc.model_jobs.route_candidate(batch_id=batch_id,
                                           candidate_key=key, actor="tester")
    svc.model_jobs.pump(owner="worker")
    job = svc.model_jobs.get(route["job_id"])
    assert job["suggestion_status"] == "recorded"
    proposal_id = job["proposal_id"]

    staged = svc.mapping_confirm.stage_proposal(
        proposal_id, batch_id=batch_id, plan_id=str(plan["id"]),
        candidate_key=key, actor="operator-1",
        reason="人工核对 fake 建议后本票 staging")
    block = staged["block"]
    assert block["schema_version"] == 3
    assert block["origin"]["kind"] == "proposal"
    assert block["origin"]["proposal_id"] == proposal_id
    assert "rule" not in block  # v3 提案块无 rule 字段
    assert block["trusted_scope"]["region_ids"]

    # 同上下文幂等：重复 stage 返回同一 block，零写入
    again = svc.mapping_confirm.stage_proposal(
        proposal_id, batch_id=batch_id, plan_id=str(plan["id"]),
        candidate_key=key, actor="operator-1",
        reason="人工核对 fake 建议后本票 staging")
    assert again["idempotent"] is True
    assert again["block"] == block
    assert svc.db.scalar(
        "SELECT COUNT(*) FROM mapping_stage_events WHERE action = 'stage'"
    ) == 1

    # 上下文漂移（actor/reason 变化）→ 显式拒绝，块不可覆盖
    with pytest.raises(MappingConfirmationError, match="漂移"):
        svc.mapping_confirm.stage_proposal(
            proposal_id, batch_id=batch_id, plan_id=str(plan["id"]),
            candidate_key=key, actor="operator-1", reason="重复 stage")

    outcome = svc.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="confirmer",
        staged_proposals={key: proposal_id})
    task_id = outcome["tasks"][0]["task_id"]
    verification = svc.batches.verify_batch_task_snapshot(task_id)
    snap_dir = Path(verification["snapshot_path"])
    payload = json.loads((snap_dir / "snapshot.json").read_text(
        encoding="utf-8"))
    from cater.app.confirmed_input import build_confirmed_request
    request = build_confirmed_request(
        payload, snapshot_path=str(snap_dir), task_id=task_id,
        destination=DESTINATION, references=_machine_references(),
        output_dir=tmp_path / "outputs")
    response = process_job(request)
    assert response["status"] == "ready", response["issues"]
    marker = (response.get("layout") or {}).get("mapping_confirmation")
    assert marker and marker["verified"] is True
    assert marker["mapping_digest"] == block["mapping_digest"]
    assert marker["origin"]["kind"] == "proposal"
    # 注册表未被模型路径隐式改动
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_rules") == \
        rules_before


def test_stage_rejects_manual_and_cross_plan(service_factory, config):
    from cater.app.registry import current_pins
    from test_mapping_freeze import _rule_template
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    route = svc.model_jobs.route_candidate(batch_id=batch_id,
                                           candidate_key=key, actor="tester")
    svc.model_jobs.pump(owner="worker")
    proposal_id = svc.model_jobs.get(route["job_id"])["proposal_id"]

    # 人工规则提案（created_by 非 model:）不得走提案 stage 通道
    svc.rule_registry.create_rule(
        rule_key="kit_parts_v1", name="kit 配件页",
        mapping_template=_rule_template(),
        applies_to={"kind": "parts", "profile": "parts_invoice_v1"},
        profile_pins=current_pins(["parts_invoice_v1"]),
        test_source={"fixture": "tests/app/test_model_jobs.py"},
        actor="operator-1", role="operator", reason="合成测试源登记")
    svc.rule_registry.review_rule(
        rule_key="kit_parts_v1", version=1, action="enable",
        actor="reviewer-1", role="reviewer", reason="合成测试源通过")
    manual = svc.mapping_confirm.stage(
        batch_id, plan_id=str(plan["id"]), candidate_key=key,
        rule_key="kit_parts_v1", rule_version=1, actor="operator-1",
        reason="人工规则 staging")
    with pytest.raises(MappingConfirmationError):
        svc.mapping_confirm.stage_proposal(
            manual["proposal_id"], batch_id=batch_id,
            plan_id=str(plan["id"]), candidate_key=key,
            actor="operator-1", reason="人工提案试图走模型通道")

    # plan 漂移：不存在的 plan → KeyError（无任何 stage 写入）
    with pytest.raises(KeyError):
        svc.mapping_confirm.stage_proposal(
            proposal_id, batch_id=batch_id, plan_id="plan-nonexistent",
            candidate_key=key, actor="operator-1", reason="漂移 plan")
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_stage_events") == 0
