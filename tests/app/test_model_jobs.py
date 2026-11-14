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


def test_off_mode_blocks_submit_and_pump(service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    assert svc.settings.current().ai_mode == "off"
    batch_id, plan, key = _import_kit(svc)
    with pytest.raises(ModelJobError, match="off"):
        svc.model_jobs.submit_document_understanding(
            batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key,
            actor="tester")
    assert provider.calls == []
    report = svc.model_jobs.pump(owner="worker")
    assert report["provider_calls"] == 0
    assert provider.calls == []


def test_off_mode_route_with_assisted_param_rejected(service_factory, config):
    """初审反例①：off 下 route_candidate(mode='assisted') 不得提交作业。"""
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    batch_id, plan, key = _import_kit(svc)
    with pytest.raises(ModelJobError):
        svc.model_jobs.route_candidate(batch_id=batch_id, candidate_key=key,
                                       actor="tester", mode="assisted")
    assert svc.db.scalar("SELECT COUNT(*) FROM model_jobs") == 0
    assert provider.calls == []


def test_shadow_global_rejects_assisted_param(service_factory, config):
    """初审反例①补充：shadow 全局 + 调用者 mode='assisted' 不得越权。"""
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _set_mode(svc, "shadow")
    batch_id, plan, key = _import_kit(svc)
    with pytest.raises(ModelJobError, match="不一致"):
        svc.model_jobs.submit_document_understanding(
            batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key,
            actor="tester", mode="assisted")
    assert svc.db.scalar("SELECT COUNT(*) FROM model_jobs") == 0
    # 不带 mode 参数：shadow 下可提交（绝不提升为 assisted）
    job = svc.model_jobs.submit_document_understanding(
        batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key,
        actor="tester")
    assert svc.model_jobs.get(job["id"])["mode"] == "shadow"


def test_mode_switch_to_off_stops_queued_jobs(service_factory, config):
    """全局切 off 后：队列中 pending 作业 pump 零调用、不被静默执行。"""
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    _set_mode(svc, "off")
    report = svc.model_jobs.pump(owner="worker")
    assert report["provider_calls"] == 0
    assert provider.calls == []
    assert svc.model_jobs.get(job["id"])["status"] == "pending"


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
    """应用绑定公开入口：只给批次/方案/候选 ID，scope 由服务端推导。"""
    return svc.model_jobs.submit_document_understanding(
        batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key,
        actor="tester", **kwargs)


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
    with pytest.raises(ModelJobConflict):
        svc.model_jobs.submit_document_understanding(
            batch_id=batch2, plan_id=str(plan2["id"]), candidate_key=key2,
            actor="tester", idempotency_key="explicit-key-1")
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
        # P2 风格 profile 钉死规则：不得因 route profile=None 被跳过（§5）
        applies_to={"kind": "parts", "profile": "parts_invoice_v1"},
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
    # deadline 已过的结果：落库 SQL 条件拒绝（零写入、零提案）
    with pytest.raises(StaleResponseError):
        svc.model_jobs.complete(
            job["id"], token,
            response=ProviderResponse(payload=payload, model_id="fake"))
    assert svc.model_jobs.get(job["id"])["status"] == "running"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
    # 过期收割把该作业落到 failed/deadline_exceeded（可审计终态）
    svc.model_jobs.expire_deadlines()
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


# ---------------------------------------------------------------------------
# P3 初审反例回归（plan/ai-integration/tasks/p3-review1.md §1-§6）
# ---------------------------------------------------------------------------


def test_forged_record_suggestion_on_pending_job_rejected(service_factory,
                                                          config):
    """初审反例②：pending 作业 + 调用者 record_suggestion(validated=..) 不得
    产生任何可 stage 的提案；登记权威只在 complete 事务内落库结果中。"""
    svc, provider = _assist_with_provider(service_factory, config)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    forged = _proposal_payload_from_job(svc, job)
    forged["proposal_id"] = "prop_forged_by_caller"
    # validated 参数被封闭：不得喂入、不得直达 stage/confirm 链
    with pytest.raises(ModelJobError):
        svc.model_jobs.record_suggestion(
            job["id"], validated=forged, actor="caller")
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "pending"
    assert done["suggestion_status"] == "none"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_stage_events") == 0
    with pytest.raises((MappingConfirmationError, ModelJobError, KeyError)):
        svc.mapping_confirm.stage_proposal(
            "prop_forged_by_caller", batch_id=batch_id,
            plan_id=str(plan["id"]), candidate_key=key,
            actor="operator-1", reason="伪造提案试图 stage")
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_stage_events") == 0
    assert provider.calls == []  # pending 作业从未执行


def test_clock_advancing_handler_result_rejected(service_factory, config):
    """初审反例③：provider 调用期间时钟推进 601s（越过 lease+deadline），
    complete 按完成时刻真实时钟拒绝：绝不沿用 pump 入口 now 静默采纳。"""
    from datetime import timedelta

    from cater.app.util import parse_utc

    base = parse_utc("2026-01-01T00:00:00Z")
    state = {"now": base}
    advanced = {"done": False}

    def clock():
        return state["now"].isoformat().replace("+00:00", "Z")

    def slow_handler(req):
        if not advanced["done"]:
            advanced["done"] = True
            state["now"] = state["now"] + timedelta(seconds=601)
        return _proposal_payload(req)

    provider = FakeModelProvider(slow_handler)
    svc = service_factory(config, model_provider=provider,
                          model_clock=clock)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    report = svc.model_jobs.pump(owner="worker")
    assert report["provider_calls"] == 1
    assert job["id"] not in report["processed"]  # 晚到结果未被采纳
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "running"  # 零写入，交由恢复流程
    assert done["suggestion_status"] == "none"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
    actions = [e["action"] for e in svc.model_jobs.events(job["id"])]
    assert "late_response_discarded" in actions
    # 时钟继续前进越过 deadline：过期收割落到 failed（一致终态）
    state["now"] = state["now"] + timedelta(seconds=120)
    svc.model_jobs.pump(owner="worker")
    final = svc.model_jobs.get(job["id"])
    assert final["status"] == "failed"
    assert final["error"]["code"] == "deadline_exceeded"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
    assert len(provider.calls) == 1  # 绝不静默重试到第二次调用


def test_lease_boundary_equal_is_expired(service_factory, config):
    """租约/deadline 有界规则：等于截止即过期（严格大于才有效）。"""
    from datetime import timedelta

    from cater.app.util import parse_utc

    base = parse_utc("2026-01-01T00:00:00Z")
    state = {"now": base}

    def clock():
        return state["now"].isoformat().replace("+00:00", "Z")

    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider,
                          model_clock=clock)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    leased = svc.model_jobs.acquire("worker")
    token = leased["_lease_token"]
    payload = _proposal_payload_from_job(svc, job)
    # 恰好等于 lease_expires_at：拒绝（等于=过期）
    state["now"] = parse_utc(str(leased["lease_expires_at"]))
    with pytest.raises(StaleResponseError):
        svc.model_jobs.complete(
            job["id"], token,
            response=ProviderResponse(payload=payload, model_id="fake"))
    assert svc.model_jobs.get(job["id"])["status"] == "running"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
    # deadline 同理：恰好等于 deadline_at 也拒绝
    state["now"] = parse_utc(str(leased["deadline_at"]))
    with pytest.raises(StaleResponseError):
        svc.model_jobs.complete(
            job["id"], token,
            response=ProviderResponse(payload=payload, model_id="fake"))
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
    # 时钟回拨到有效期内：同一 token 可以正常完成（证明是边界判定而非 token 失效）
    state["now"] = base + timedelta(seconds=30)
    done = svc.model_jobs.complete(
        job["id"], token,
        response=ProviderResponse(payload=payload, model_id="fake"))
    assert done["status"] == "succeeded"


def test_tampered_asset_drift_rejected_zero_calls(service_factory, config):
    """初审反例④：提交后篡改合成资产 → preflight 拒：零 provider 调用、
    受控 failed/rejected 终态 + 审计（不再出现 UnboundLocalError 半状态）。"""
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    asset = svc.db.fetchone(
        "SELECT path FROM batch_assets WHERE batch_id = ? LIMIT 1",
        (batch_id,))
    assert asset is not None
    path = Path(str(asset["path"]))
    original = path.read_bytes()
    try:
        path.write_bytes(original + b"TAMPERED")  # 同一批次资产字节被改
        report = svc.model_jobs.pump(owner="worker")
        assert report["provider_calls"] == 0  # 调用前复核，绝不先发后拒
        done = svc.model_jobs.get(job["id"])
        assert done["status"] == "failed"
        assert done["error"]["code"] == "source_or_plan_drift"
        assert done["suggestion_status"] == "rejected"
        assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
        actions = [e["action"] for e in svc.model_jobs.events(job["id"])]
        assert "drift_rejected" in actions
    finally:
        path.write_bytes(original)


def test_unbounded_response_rejected_with_bounded_summary(service_factory,
                                                          config):
    """初审反例⑥：深层/超限响应在递归转换/脱敏/序列化**之前**被拒绝，
    落库只有有界摘要（preview ≤500 字符 + digest），作业不崩溃。"""
    def deep_payload(req, _depth=30):
        node = {"schema_version": 1}
        for _ in range(_depth):
            node = {"nested": node}
        return node

    provider = FakeModelProvider(deep_payload)
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    svc.model_jobs.pump(owner="worker")
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "succeeded"  # 调用成功
    assert done["suggestion_status"] == "rejected"
    assert any("越界" in r for r in done["reject_reasons"])
    result = done["result"]
    assert len(result["preview"]) <= 500
    assert result["rejected_result_digest"]
    assert '"unbounded": true' in result["preview"]  # 有界摘要仍带判据
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0


def test_provider_metadata_clamped_before_storage(service_factory, config):
    """metadata 脱敏/限幅：超长 model_id、超大 tokens_used 入库前有界截断。"""
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    leased = svc.model_jobs.acquire("worker")
    token = leased["_lease_token"]
    payload = _proposal_payload_from_job(svc, job)
    done = svc.model_jobs.complete(
        job["id"], token,
        response=ProviderResponse(
            payload=payload, model_id="m" * 5000, tokens_used=10 ** 15))
    assert done["status"] == "succeeded"
    assert len(done["model_id"]) <= 200
    assert done["tokens_used"] <= 10 ** 12
    assert done["suggestion_status"] == "recorded"  # 正常发布不受影响


def test_publish_crash_between_result_and_record_is_recoverable(
        service_factory, config):
    """两阶段发布的崩溃点：结果事务已落库、提案登记前崩溃 →
    succeeded/pending_record 中间态由恢复扫尾幂等补发布，不重调模型。"""
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    leased = svc.model_jobs.acquire("worker")
    token = leased["_lease_token"]
    payload = _proposal_payload_from_job(svc, job)
    original = svc.proposal_store.record_proposal
    calls = {"n": 0}

    def crash_once(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("合成崩溃：提案 INSERT 前进程终止")
        return original(**kwargs)

    svc.proposal_store.record_proposal = crash_once
    try:
        with pytest.raises(RuntimeError):
            svc.model_jobs.complete(
                job["id"], token,
                response=ProviderResponse(payload=payload, model_id="fake"))
    finally:
        svc.proposal_store.record_proposal = original
    # 中间态：结果权威落库、发布未完成
    mid = svc.model_jobs.get(job["id"])
    assert mid["status"] == "succeeded"
    assert mid["suggestion_status"] == "pending_record"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
    # 恢复扫尾：只读落库结果补发布，零模型重调
    published = svc.model_jobs.publish_pending_records()
    assert published == [job["id"]]
    done = svc.model_jobs.get(job["id"])
    assert done["suggestion_status"] == "recorded"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 1
    assert len(provider.calls) == 0
    # 扫尾幂等：重复调用零新增
    assert svc.model_jobs.publish_pending_records() == []
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 1


def test_publish_suggestion_is_idempotent(service_factory, config):
    """并发/重复发布同一作业：恰好一条提案（pending_record 守卫 +
    服务端签发 proposal_id 的 INSERT 唯一约束双保险）。"""
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    svc.model_jobs.pump(owner="worker")
    first = svc.model_jobs.get(job["id"])
    assert first["suggestion_status"] == "recorded"
    again = svc.model_jobs.publish_suggestion(job["id"])
    assert again["suggestion_status"] == "recorded"
    assert again["proposal_id"] == first["proposal_id"]
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 1


def test_idempotency_key_covers_full_version_set(service_factory, config):
    """完整幂等版本：键覆盖 prompt/validator/extractor/minimizer/adapter/
    provider 修订/profile 目录摘要——任何一处代码/目录变化 → 新键新作业。"""
    from cater.core.evidence.bundle import EXTRACTOR_VERSION
    from cater.core.mapping import (ADAPTER_SCHEMA_VERSION,
                                    VALIDATOR_VERSION,
                                    profile_catalog_digest,
                                    profile_definition_digest)
    from cater.core.mapping import PROFILES
    from cater.core.model.minimize import MINIMIZER_VERSION
    from cater.core.model.provider import PROMPT_VERSIONS

    svc, _ = _assist_with_provider(service_factory, config)
    batch_id, plan, key = _import_kit(svc)
    job1 = _submit_kit(svc, batch_id, plan, key)
    context = json.loads(str(job1["idempotency_context"]))
    assert context["prompt_version"] == PROMPT_VERSIONS["document_understanding"]
    assert context["validator_version"] == f"validator:{VALIDATOR_VERSION}"
    assert context["extractor_version"] == f"extractor:{EXTRACTOR_VERSION}"
    assert context["minimizer_version"] == MINIMIZER_VERSION
    assert context["adapter_version"] == ADAPTER_SCHEMA_VERSION
    assert context["profile_catalog_digest"] == profile_catalog_digest()
    # 目录摘要确实随 profile 定义变化（受控 digest，非占位符）
    digest_a = profile_definition_digest(PROFILES["parts_invoice_v1"])
    modified = dict(PROFILES["parts_invoice_v1"])
    modified["version"] = "parts_invoice_v1-test-drift"
    digest_b = profile_definition_digest(modified)
    assert digest_a != digest_b
    # provider 修订变化 → 默认键变化 → 新作业（同候选也不幂等撞键）
    svc.model_jobs.provider = FakeModelProvider(lambda req: {}, revision="v9")
    job2 = _submit_kit(svc, batch_id, plan, key)
    assert job2["id"] != job1["id"]
    context2 = json.loads(str(job2["idempotency_context"]))
    assert context2["provider_revision"] == "v9"
    keys = svc.db.fetchall("SELECT idempotency_key FROM model_jobs")
    assert len({row["idempotency_key"] for row in keys}) == 2
    assert svc.db.scalar("SELECT COUNT(*) FROM model_jobs") == 2


def test_concurrent_acquire_respects_limit_across_connections(
        service_factory, config):
    """并发额度在单事务内（计数+候选+认领原子）：两个真实连接同时
    acquire，被认领作业数绝不超过 max_running；存活租约不被抢夺。"""
    import threading

    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc1 = service_factory(config, model_provider=provider)
    svc1.model_jobs.max_running = 1
    _assist(svc1)
    batch_id, plan, key = _import_kit(svc1)
    job1 = _submit_kit(svc1, batch_id, plan, key)
    batch2, plan2, key2 = _import_kit(svc1)
    job2 = _submit_kit(svc1, batch2, plan2, key2)
    svc2 = service_factory(config, model_provider=provider)
    svc2.model_jobs.max_running = 1
    results: dict[str, dict] = {}
    barrier = threading.Barrier(2)

    def claim(svc, name):
        barrier.wait(timeout=10)
        results[name] = svc.model_jobs.acquire("worker-" + name)

    threads = [threading.Thread(target=claim, args=(svc1, "a")),
               threading.Thread(target=claim, args=(svc2, "b"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    claimed = [r for r in results.values() if r is not None]
    assert len(claimed) <= 1
    running = svc1.db.scalar(
        "SELECT COUNT(*) FROM model_jobs WHERE status = 'running'")
    assert running <= 1
    # 另一连接启动恢复：存活租约绝不抢夺
    assert svc2.model_jobs.recover_interrupted() == []
    assert svc1.db.scalar(
        "SELECT COUNT(*) FROM model_jobs WHERE status = 'running'") \
        == running
    # 未认领作业仍是 pending，后续 pump 可正常执行（不丢作业）
    statuses = {j["id"]: j["status"] for j in (
        svc1.model_jobs.get(job1["id"]), svc1.model_jobs.get(job2["id"]))}
    assert sorted(statuses.values()) == ["pending", "running"]


def test_rules_first_off_mode_profile_pinned_rule_still_matches(
        service_factory, config):
    """初审§5：profile 钉死规则不再因 route profile=None 被跳过；
    已知唯一规则在 off 下仍 rule_matched（零模型作业/调用）。"""
    from cater.app.registry import current_pins
    from test_mapping_freeze import _rule_template

    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    assert svc.settings.current().ai_mode == "off"
    batch_id, plan, key = _import_kit(svc)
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
    route = svc.model_jobs.route_candidate(batch_id=batch_id,
                                           candidate_key=key, actor="tester")
    assert route["action"] == "rule_matched"
    assert route["model_calls"] == 0
    assert svc.db.scalar("SELECT COUNT(*) FROM model_jobs") == 0
    assert provider.calls == []


def test_route_ambiguous_rules_falls_to_suggestion(service_factory, config):
    """多匹配不裁判：两条同时命中的已启用规则 → 建议路径（歧义留人）。"""
    from cater.app.registry import current_pins
    from test_mapping_freeze import _rule_template

    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    for rule_key in ("kit_parts_a", "kit_parts_b"):
        svc.rule_registry.create_rule(
            rule_key=rule_key, name=f"{rule_key} 配件页",
            mapping_template=_rule_template(),
            applies_to={"kind": "parts", "profile": "parts_invoice_v1"},
            profile_pins=current_pins(["parts_invoice_v1"]),
            test_source={"fixture": "tests/app/test_model_jobs.py"},
            actor="operator-1", role="operator", reason="合成测试源登记")
        svc.rule_registry.review_rule(
            rule_key=rule_key, version=1, action="enable",
            actor="reviewer-1", role="reviewer", reason="合成测试源通过")
    route = svc.model_jobs.route_candidate(batch_id=batch_id,
                                           candidate_key=key, actor="tester")
    assert route["action"] == "suggested"
    assert route["ambiguous_rules"] is True
    assert svc.model_jobs.get(route["job_id"])["status"] == "pending"


# ---------------------------------------------------------------------------
# 独立审核 ADV-1A/1B/2/3/4 反例（reviews/p3-independent/REPORT.md）
# ---------------------------------------------------------------------------


def _recorded_proposal(svc, batch_id, plan, key):
    """assisted 链执行到提案 recorded，返回 (job, proposal_id)。"""
    job = _submit_kit(svc, batch_id, plan, key)
    svc.model_jobs.pump(owner="worker")
    done = svc.model_jobs.get(job["id"])
    assert done["suggestion_status"] == "recorded"
    return done, done["proposal_id"]


def test_adv1_public_submit_has_no_caller_scope_params(service_factory, config):
    """ADV-1A/1B：公开提交入口不接受调用者 bundle/allowed_ids（结构封闭）；
    私有 packet 入口对显式空 region 授权提交即拒（零 provider 调用）。"""
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    resolved = svc.model_jobs.authorized_scope_for_candidate(
        batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key)
    # 公开入口没有 bundle/allowed_* 参数：调用者想自带越界 bundle 直接 TypeError
    with pytest.raises(TypeError):
        svc.model_jobs.submit_document_understanding(
            bundle=resolved["bundle"], actor="tester", batch_id=batch_id,
            plan_id=str(plan["id"]), candidate_key=key)
    # 显式空 region 授权 = 拒绝全部访问：packet 入口也提交即拒
    with pytest.raises(ModelJobError, match="拒绝全部访问|空"):
        svc.model_jobs._submit_document_understanding_packet(
            bundle=resolved["bundle"], actor="tester", batch_id=batch_id,
            plan_id=str(plan["id"]), candidate_key=key,
            allowed_source_ids=set(resolved["scope"]["source_ids"]),
            allowed_region_ids=set())
    assert svc.db.scalar("SELECT COUNT(*) FROM model_jobs") == 0
    assert provider.calls == []


def test_adv2_incomplete_packet_cannot_reach_adoption(service_factory, config):
    """ADV-2：>200 字符单元格被真实截断（input_complete=0）→ 作业可执行
    留评测，但发布闸 fail-closed：零提案、stage/confirm 无对象，全链不可采用。"""
    long_text = "SYN-LONG-" + "x" * 400

    def long_cell_mail() -> bytes:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Invoice"
        ws.cell(1, 1, "INVOICE NO.: SYN-LONG-001")
        for col, value in enumerate(["Part Code", "Qty", "Unit Price"], 1):
            ws.cell(3, col, value)
        ws.cell(4, 1, "SYN-P001")
        ws.cell(4, 2, 2)
        ws.cell(4, 3, "10.50")
        ws.cell(4, 4, long_text)  # >200 字符：真实截断，packet complete=False
        buffer = io.BytesIO()
        wb.save(buffer)
        return make_mail(sender="tester@example.com", subject="long kit",
                         text="见附件。", html="<p>x</p>",
                         attachments=(("long.xlsx", buffer.getvalue()),))

    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    result = svc.batches.import_eml_bytes(
        long_cell_mail(), filename="long.eml", actor="tester")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    key = result["preview"]["candidates"][0]["candidate_id"]
    job = _submit_kit(svc, batch_id, plan, key)
    assert svc.model_jobs.get(job["id"])["input_complete"] == 0
    svc.model_jobs.pump(owner="worker")
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "succeeded"  # 执行/评测允许
    assert done["suggestion_status"] == "rejected"  # 发布 fail-closed
    assert any("闭包不全" in r for r in done["reject_reasons"])
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
    with pytest.raises((KeyError, MappingConfirmationError, ModelJobError)):
        svc.mapping_confirm.stage_proposal(
            "prop_would_be", batch_id=batch_id, plan_id=str(plan["id"]),
            candidate_key=key, actor="operator-1", reason="不完整结果试图 stage")


def test_adv3_finalize_adopt_bypass_closed(service_factory, config):
    """ADV-3：finalize_proposal(adopted=True) 公开旁路封闭——off 模式、
    未 stage 的 pending 提案绝不能被直接 adopted；采用只走 confirm 事务。"""
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    _, proposal_id = _recorded_proposal(svc, batch_id, plan, key)
    _set_mode(svc, "off")
    with pytest.raises(MappingConfirmationError, match="封闭|confirm"):
        svc.mapping_confirm.finalize_proposal(
            proposal_id, adopted=True, actor="any-caller", reason="旁路采用")
    proposal = svc.proposal_store.get_proposal(proposal_id)
    assert proposal["status"] == "pending"  # 零越权状态写
    assert proposal.get("decided_by") is None
    # 显式拒绝路径保留（非采用，可审计）
    rejected = svc.mapping_confirm.finalize_proposal(
        proposal_id, adopted=False, actor="reviewer-1", reason="人工拒绝")
    assert rejected["status"] == "rejected"
    # 采用仍可由 confirm 事务完成（正链不被旁路封闭影响）——新票重登记
    _assist(svc)
    batch3, plan3, key3 = _import_kit(svc)
    _, proposal_id2 = _recorded_proposal(svc, batch3, plan3, key3)
    svc.mapping_confirm.stage_proposal(
        proposal_id2, batch_id=batch3, plan_id=str(plan3["id"]),
        candidate_key=key3, actor="operator-1", reason="正常 staging")
    outcome = svc.batches.confirm_and_create(
        batch3, plan_id=str(plan3["id"]),
        fingerprint=str(plan3["source_fingerprint"]),
        selected=[key3], exclusions={}, actor="confirmer",
        staged_proposals={key3: proposal_id2})
    assert outcome["tasks"]
    assert svc.proposal_store.get_proposal(proposal_id2)["status"] == "adopted"


def test_adv4_stage_decision_race_rejected(service_factory, config):
    """ADV-4：stage 块构建期间被并发决定 → UPDATE 带 status='pending'
    条件零写入，显式拒绝（不把非 pending 误当幂等成功），adopted 行
    不带 staged_context/冻结块，合法 confirm 被「已决定」阻断。"""
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    _, proposal_id = _recorded_proposal(svc, batch_id, plan, key)
    original = svc.mapping_confirm._build_proposal_block

    def racing_build(*args, **kwargs):
        # 受控交错：块构建（重提源+全量重验证）窗口内该提案已被决定。
        # 模型来源的公开 decide(adopt=True) 已封闭，故本测试用受控数据库
        # 状态迁移模拟“已被并发采用”，只验证 stage 的 pending CAS/零写入
        # 与 confirm 阻断，不构成应用采用入口。
        from cater.app.util import utc_now
        cursor = svc.db.execute(
            "UPDATE mapping_proposals SET status = 'adopted',"
            " decided_by = 'decider', decided_at = ?,"
            " decision_reason = 'stage 构建期间并发决定'"
            " WHERE proposal_id = ? AND status = 'pending'",
            (utc_now(), proposal_id))
        assert cursor.rowcount == 1
        return original(*args, **kwargs)

    svc.mapping_confirm._build_proposal_block = racing_build
    try:
        with pytest.raises(MappingConfirmationError, match="并发决定"):
            svc.mapping_confirm.stage_proposal(
                proposal_id, batch_id=batch_id, plan_id=str(plan["id"]),
                candidate_key=key, actor="operator-1", reason="竞态 stage")
    finally:
        svc.mapping_confirm._build_proposal_block = original
    proposal = svc.proposal_store.get_proposal(proposal_id)
    assert proposal["status"] == "adopted"
    assert proposal.get("staged_context") is None  # staged 产物绝不落 adopted 行
    assert proposal.get("frozen_block") is None
    assert svc.db.scalar(
        "SELECT COUNT(*) FROM mapping_stage_events WHERE action = 'stage'") == 0
    with pytest.raises(ValidationError, match="adopted|不能随确认重复决定"):
        svc.batches.confirm_and_create(
            batch_id, plan_id=str(plan["id"]),
            fingerprint=str(plan["source_fingerprint"]),
            selected=[key], exclusions={}, actor="confirmer",
            staged_proposals={key: proposal_id})
    assert svc.db.scalar("SELECT COUNT(*) FROM batch_tasks WHERE batch_id = ?",
                         (batch_id,)) == 0


def test_confirm_rejects_stale_version_pins(service_factory, config):
    """confirm 建票前复核 profile/validator/extractor/adapter pin：
    stage 后版本漂移（旧 stage 记录）显式拒绝，零建票。"""
    import copy

    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    _, proposal_id = _recorded_proposal(svc, batch_id, plan, key)
    svc.mapping_confirm.stage_proposal(
        proposal_id, batch_id=batch_id, plan_id=str(plan["id"]),
        candidate_key=key, actor="operator-1", reason="正常 staging")
    # 模拟"stage 后代码版本漂移"：冻结块记录的 validator 版本过期
    row = svc.db.fetchone(
        "SELECT frozen_block_json FROM mapping_proposals WHERE proposal_id = ?",
        (proposal_id,))
    block = json.loads(str(row["frozen_block_json"]))
    assert block["validator_version"] != "validator:999999"
    stale = copy.deepcopy(block)
    stale["validator_version"] = "validator:999999"
    svc.db.execute(
        "UPDATE mapping_proposals SET frozen_block_json = ?"
        " WHERE proposal_id = ?",
        (json.dumps(stale, ensure_ascii=False, sort_keys=True), proposal_id))
    with pytest.raises(ValidationError, match="validator"):
        svc.batches.confirm_and_create(
            batch_id, plan_id=str(plan["id"]),
            fingerprint=str(plan["source_fingerprint"]),
            selected=[key], exclusions={}, actor="confirmer",
            staged_proposals={key: proposal_id})
    assert svc.db.scalar("SELECT COUNT(*) FROM batch_tasks WHERE batch_id = ?",
                         (batch_id,)) == 0  # 零建票
    # 恢复块：confirm 正链通过（证明是 pin 复核而非其他阻断）
    svc.db.execute(
        "UPDATE mapping_proposals SET frozen_block_json = ?"
        " WHERE proposal_id = ?",
        (json.dumps(block, ensure_ascii=False, sort_keys=True), proposal_id))
    outcome = svc.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="confirmer",
        staged_proposals={key: proposal_id})
    assert outcome["tasks"]


def test_inline_link_region_ref_closure_rejected(service_factory, config):
    """统一闭包：identity_link 内联 region 引用越界在 complete 期即拒
    （与 evidence/question 引用同一防线，不再只依赖 record 期复核）。"""
    def forged_link(req):
        payload = _proposal_payload(req)
        payload["identity_links"] = [{
            "left": {"field": "part_code", "region": "reg_" + "f" * 24},
            "right": {"field": "part_code", "region": "reg_" + "e" * 24},
        }]
        return payload

    provider = FakeModelProvider(forged_link)
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    svc.model_jobs.pump(owner="worker")
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "succeeded"
    assert done["suggestion_status"] == "rejected"
    assert any("闭包" in r for r in done["reject_reasons"])
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
