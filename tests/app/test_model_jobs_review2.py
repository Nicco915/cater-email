"""P3 二审返工回归（plan/ai-integration/tasks/p3-review2.md）。

全部离线、合成、fake provider；使用真实 AppService/真实 DB 连接：
- 调用期间 off/off→assisted：在途结果绑定执行授权代次，不成为可采用提案；
- 同一 candidate 两作业 + handler 每次推进 601s：过期第二作业零新调用；
- 真实第二连接持有写锁、等待期间时钟越过 deadline：事务取锁后终判拒绝；
- profile 目录/最小化器版本漂移：执行/发布/stage/confirm 逐项比较作业
  原始受保护请求版本，绝不静默重签；
- 发布 IntegrityError 只在同一作业/摘要/范围时幂等；rowcount=0 原子回滚；
- 越界/未知对象/NaN/Inf 只在预算内生成有界摘要，服务可继续处理；
- 授权内必要证据被秘密脱敏 → input_complete=0，不得进入采用链。
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest

from cater.app.db import Database
from cater.app.errors import ValidationError
from cater.app.mapping_confirm import MappingConfirmationError
from cater.app.model_jobs import ModelJobError, StaleResponseError
from cater.app.util import parse_utc, utc_now
from cater.core.mapping import PROFILES, profile_catalog_digest
from cater.core.model.provider import FakeModelProvider, ProviderResponse

from test_mapping_freeze import KIT_PARTS, kit_mail
from test_model_jobs import (_assist, _import_kit, _proposal_payload,
                             _proposal_payload_from_job, _set_mode,
                             _submit_kit)

SENTINEL_PART = ("sk-ABCDEFGHIJKLMNOP", "8414809090", "US", 2, "10.50",
                 "1.5", "合成品名一", "1|0|合成")


@pytest.fixture(autouse=True)
def _isolated_cater_env(monkeypatch, tmp_path):
    """清空继承的 CATER_*，并把 CATER_ENV_FILE 指向不存在的隔离文件。"""
    for key in list(os.environ):
        if key.startswith("CATER_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CATER_ENV_FILE",
                       str(tmp_path / "nonexistent-isolated.env"))


def _clock_state(start: str = "2026-01-01T00:00:00Z"):
    base = parse_utc(start)
    state = {"now": base}

    def clock() -> str:
        return state["now"].isoformat().replace("+00:00", "Z")

    return state, clock


def _recorded(svc, batch_id, plan, key):
    job = _submit_kit(svc, batch_id, plan, key)
    svc.model_jobs.pump(owner="worker")
    done = svc.model_jobs.get(job["id"])
    assert done["suggestion_status"] == "recorded"
    return done


# ---------------------------------------------------------------------------
# §1 模式撤销：在途 assisted 结果不得因“切回 assisted”变成可采用提案
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("transient", ["off", "shadow"])
def test_mode_revoked_inside_call_blocks_result_even_after_switch_back(
        service_factory, config, transient):
    holder = {}
    switched = {"done": False}

    def handler(req):
        if not switched["done"]:
            switched["done"] = True
            # assisted → off/shadow → assisted：当前模式又回到 assisted，
            # 但授权代次已推进；在途结果必须绑定执行时代次而不是最终模式。
            _set_mode(holder["svc"], transient)
            _set_mode(holder["svc"], "assisted")
        return _proposal_payload(req)

    provider = FakeModelProvider(handler)
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    holder["svc"] = svc
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    report = svc.model_jobs.pump(owner="worker")
    assert report["provider_calls"] == 1
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "succeeded"  # 调用本身成功，安全审计结果保留
    assert done["suggestion_status"] == "rejected"
    assert done["proposal_id"] is None
    assert done["mode"] == "assisted"  # 绝不改旧 job.mode 来升级
    assert done["execution_mode"] == "assisted"
    assert any("代次" in reason for reason in done["reject_reasons"])
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
    assert svc.settings.current().ai_mode == "assisted"

    # 切回 assisted 后再泵：旧在途结果仍不得发布为可采用提案
    svc.model_jobs.pump(owner="worker")
    final = svc.model_jobs.get(job["id"])
    assert final["suggestion_status"] == "rejected"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
    assert svc.db.scalar(
        "SELECT COUNT(*) FROM mapping_stage_events WHERE action = 'stage'"
    ) == 0


def test_mode_off_during_call_stops_queue_and_fresh_generation_can_run(
        service_factory, config):
    holder = {}
    switched = {"done": False}

    def handler(req):
        if not switched["done"]:
            switched["done"] = True
            _set_mode(holder["svc"], "off")
        return _proposal_payload(req)

    provider = FakeModelProvider(handler)
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    holder["svc"] = svc
    batch_id, plan, key = _import_kit(svc)
    old_job = _submit_kit(svc, batch_id, plan, key,
                          idempotency_key="old-generation")
    pending_job = _submit_kit(svc, batch_id, plan, key,
                              idempotency_key="next-job")
    report = svc.model_jobs.pump(owner="worker")
    assert report["provider_calls"] == 1  # off 切换期间零新调用
    executed = svc.model_jobs.get(old_job["id"])
    queued = svc.model_jobs.get(pending_job["id"])
    if executed["status"] == "pending":  # 同秒创建时按 id 排序，不能假设提交顺序
        executed, queued = queued, executed
    assert executed["status"] == "succeeded"
    assert executed["suggestion_status"] == "rejected"
    assert queued["status"] == "pending"
    assert len(provider.calls) == 1

    # 新的 assisted 授权代次：未执行的下一作业可正常运行；旧结果仍失效
    _assist(svc)
    svc.model_jobs.pump(owner="worker")
    assert len(provider.calls) == 2
    assert svc.model_jobs.get(str(executed["id"]))["suggestion_status"] == \
        "rejected"
    assert svc.model_jobs.get(str(queued["id"]))["suggestion_status"] == \
        "recorded"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 1


# ---------------------------------------------------------------------------
# §2 时钟：每轮/调用前/事务取锁后都读真实时刻
# ---------------------------------------------------------------------------


def test_two_jobs_clock_advance_never_calls_expired_second_job(
        service_factory, config):
    state, clock = _clock_state()

    def handler(req):
        state["now"] = state["now"] + timedelta(seconds=601)
        return _proposal_payload(req)

    provider = FakeModelProvider(handler)
    svc = service_factory(config, model_provider=provider,
                          model_clock=clock)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    first = _submit_kit(svc, batch_id, plan, key, idempotency_key="first")
    second = _submit_kit(svc, batch_id, plan, key, idempotency_key="second")
    report = svc.model_jobs.pump(owner="worker")
    # 第一作业返回时已 +601s；第二作业的 deadline（+300s）已过，绝不能再
    # 用 pump 入口 now 认领调用。
    assert report["provider_calls"] == 1
    assert len(provider.calls) == 1
    # 同秒创建时按 id 排序，不能假设提交顺序：一个被长期调用（零写入），
    # 另一个已过期却从未进入 running。
    executed = svc.model_jobs.get(first["id"])
    queued = svc.model_jobs.get(second["id"])
    if executed["status"] == "pending":
        executed, queued = queued, executed
    assert executed["status"] == "running"  # 结果零写入
    assert queued["status"] == "pending"  # 从未运行/零调用
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
    # 下一轮按真实时钟收割：两作业都落 failed，绝不重调模型
    state["now"] = state["now"] + timedelta(seconds=120)
    svc.model_jobs.pump(owner="worker")
    assert len(provider.calls) == 1
    for job in (executed, queued):
        done = svc.model_jobs.get(str(job["id"]))
        assert done["status"] == "failed"
        assert done["error"]["code"] == "deadline_exceeded"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0


def test_complete_rechecks_clock_immediately_before_final_write(
        service_factory, config):
    """锁后授权/版本判定耗时也不能把早期 tx_now 当最终提交时刻。"""
    state, clock = _clock_state()
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider,
                          model_clock=clock)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    leased = svc.model_jobs.acquire("worker")
    token = leased["_lease_token"]
    payload = _proposal_payload_from_job(svc, job)
    original_auth = svc.model_jobs._execution_authorization_error
    advanced = {"done": False}

    def auth_then_clock_advance(job_dict):
        result = original_auth(job_dict)
        if not advanced["done"]:
            advanced["done"] = True
            # 模拟事务开始后的授权/版本工作耗时越过 deadline；真正的
            # 最终写入前 guard_now 必须重新读取并拒绝（等号也算过期）。
            state["now"] = state["now"] + timedelta(seconds=400)
        return result

    svc.model_jobs._execution_authorization_error = auth_then_clock_advance
    try:
        with pytest.raises(StaleResponseError):
            svc.model_jobs.complete(
                job["id"], token,
                response=ProviderResponse(payload=payload, model_id="fake"))
    finally:
        svc.model_jobs._execution_authorization_error = original_auth
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "running"  # 结果零写入
    assert done["suggestion_status"] == "none"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
    actions = [e["action"] for e in svc.model_jobs.events(job["id"])]
    assert "late_response_discarded" in actions


def test_acquire_rechecks_claim_time_and_never_claims_expired_job(
        service_factory, config):
    state, clock = _clock_state()
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider,
                          model_clock=clock)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    original_versions = svc.model_jobs._versions_error
    advanced = {"done": False}

    def versions_then_clock_advance(job_dict):
        result = original_versions(job_dict)
        if not advanced["done"]:
            advanced["done"] = True
            # 锁内候选/版本判定耗时越过 deadline：认领 UPDATE 前必须
            # 重读真实时间，过期作业绝不进入 running/provider 调用。
            state["now"] = state["now"] + timedelta(seconds=400)
        return result

    svc.model_jobs._versions_error = versions_then_clock_advance
    try:
        report = svc.model_jobs.pump(owner="worker")
    finally:
        svc.model_jobs._versions_error = original_versions
    assert report["provider_calls"] == 0
    assert provider.calls == []
    done = svc.model_jobs.get(job["id"])
    assert done["status"] in ("pending", "failed")
    assert done["suggestion_status"] in ("none", "rejected")
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0


def test_complete_after_real_lock_wait_rejects_expired_result(
        service_factory, config):
    state, clock = _clock_state()
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider,
                          model_clock=clock)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    leased = svc.model_jobs.acquire("worker")
    token = leased["_lease_token"]
    payload = _proposal_payload_from_job(svc, job)

    blocker = Database(svc.db.path)
    outcome: dict = {}

    def run_complete():
        try:
            svc.model_jobs.complete(
                job["id"], token,
                response=ProviderResponse(payload=payload, model_id="fake"))
        except Exception as exc:  # 收集后由主线程断言
            outcome["exc"] = exc

    try:
        with blocker.transaction():
            thread = threading.Thread(target=run_complete)
            thread.start()
            time.sleep(0.4)  # 让 complete 走到 BEGIN IMMEDIATE 并等待写锁
            # 锁等待期间越过 lease(60s) 与 deadline(300s)：等于截止即过期
            state["now"] = state["now"] + timedelta(seconds=400)
        thread.join(timeout=20)
    finally:
        blocker.close()
    assert not thread.is_alive()
    assert isinstance(outcome.get("exc"), StaleResponseError)
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "running"  # 结果零写入，由恢复流程处理
    assert done["suggestion_status"] == "none"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
    actions = [e["action"] for e in svc.model_jobs.events(job["id"])]
    assert "late_response_discarded" in actions  # 回滚后审计仍保留


# ---------------------------------------------------------------------------
# §3 原始请求版本/语义目录绑定：执行、发布、stage、confirm
# ---------------------------------------------------------------------------


def test_execution_rejects_profile_catalog_drift_zero_calls(
        service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    original = PROFILES["parts_invoice_v1"]
    drifted = dict(original)
    drifted["version"] = 3
    PROFILES["parts_invoice_v1"] = drifted
    try:
        report = svc.model_jobs.pump(owner="worker")
    finally:
        PROFILES["parts_invoice_v1"] = original
    assert report["provider_calls"] == 0  # 版本漂移：零调用
    assert provider.calls == []
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "failed"
    assert done["suggestion_status"] == "rejected"
    assert done["error"]["code"] == "request_versions_drift"


def test_publish_rejects_drift_after_result_recorded(
        service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    original_publish = svc.model_jobs.publish_suggestion
    svc.model_jobs.publish_suggestion = lambda *a, **k: None
    try:
        leased = svc.model_jobs.acquire("worker")
        token = leased["_lease_token"]
        payload = _proposal_payload_from_job(svc, job)
        mid = svc.model_jobs.complete(
            job["id"], token,
            response=ProviderResponse(payload=payload, model_id="fake"))
    finally:
        svc.model_jobs.publish_suggestion = original_publish
    assert mid["suggestion_status"] == "pending_record"

    original = PROFILES["parts_invoice_v1"]
    drifted = dict(original)
    drifted["version"] = 3
    PROFILES["parts_invoice_v1"] = drifted
    try:
        published = svc.model_jobs.publish_pending_records()
    finally:
        PROFILES["parts_invoice_v1"] = original
    assert published == []
    done = svc.model_jobs.get(job["id"])
    assert done["suggestion_status"] == "rejected"
    assert done["proposal_id"] is None
    assert any("漂移" in reason for reason in done["reject_reasons"])
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0


def test_stage_rejects_profile_catalog_drift_and_restore_works(
        service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    done = _recorded(svc, batch_id, plan, key)
    proposal_id = done["proposal_id"]
    baseline_digest = profile_catalog_digest()

    original = PROFILES["parts_invoice_v1"]
    drifted = dict(original)
    drifted["version"] = 3
    PROFILES["parts_invoice_v1"] = drifted
    try:
        assert profile_catalog_digest() != baseline_digest
        with pytest.raises(MappingConfirmationError,
                           match="版本|漂移|分析"):
            svc.mapping_confirm.stage_proposal(
                proposal_id, batch_id=batch_id, plan_id=str(plan["id"]),
                candidate_key=key, actor="operator-1",
                reason="部署后旧结果试图重签")
    finally:
        PROFILES["parts_invoice_v1"] = original
    proposal = svc.proposal_store.get_proposal(proposal_id)
    assert proposal["status"] == "pending"
    assert proposal.get("staged_context") is None
    assert proposal.get("frozen_block") is None
    assert svc.db.scalar(
        "SELECT COUNT(*) FROM mapping_stage_events WHERE action = 'stage'"
    ) == 0

    # 恢复当前语义后同一作业可正常 stage：证明拒绝来自版本绑定而非坏数据
    staged = svc.mapping_confirm.stage_proposal(
        proposal_id, batch_id=batch_id, plan_id=str(plan["id"]),
        candidate_key=key, actor="operator-1", reason="恢复正常后 staging")
    assert staged["block"]["schema_version"] == 3
    context = svc.proposal_store.get_proposal(proposal_id)["staged_context"]
    assert context["authorization"]["mode"] == "assisted"
    assert context["authorization"]["request_versions_digest"]


def test_confirm_rejects_minimizer_drift_registered_after_stage(
        service_factory, config, monkeypatch):
    from cater.app import model_jobs as model_jobs_module

    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    done = _recorded(svc, batch_id, plan, key)
    proposal_id = done["proposal_id"]
    svc.mapping_confirm.stage_proposal(
        proposal_id, batch_id=batch_id, plan_id=str(plan["id"]),
        candidate_key=key, actor="operator-1", reason="正常 staging")
    # 冻结块并不 pin minimizer；只有作业原始请求版本绑定能发现该漂移。
    original = model_jobs_module.MINIMIZER_VERSION
    monkeypatch.setattr(model_jobs_module, "MINIMIZER_VERSION",
                        int(original) + 1)
    with pytest.raises(ValidationError, match="版本|漂移"):
        svc.batches.confirm_and_create(
            batch_id, plan_id=str(plan["id"]),
            fingerprint=str(plan["source_fingerprint"]),
            selected=[key], exclusions={}, actor="confirmer",
            staged_proposals={key: proposal_id})
    assert svc.db.scalar(
        "SELECT COUNT(*) FROM batch_tasks WHERE batch_id = ?",
        (batch_id,)) == 0
    assert svc.proposal_store.get_proposal(proposal_id)["status"] == "pending"
    # 恢复版本后可正常确认建票（同一 staging 无需重做）
    monkeypatch.setattr(model_jobs_module, "MINIMIZER_VERSION", original)
    outcome = svc.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="confirmer",
        staged_proposals={key: proposal_id})
    assert outcome["tasks"]


# ---------------------------------------------------------------------------
# §4 原子发布：IntegrityError 不盲当幂等；rowcount=0 整体回滚
# ---------------------------------------------------------------------------


def _prepare_pending_record(svc, batch_id, plan, key):
    """执行成功但抑制自动发布，得到 succeeded/pending_record 作业。"""
    job = _submit_kit(svc, batch_id, plan, key)
    original_publish = svc.model_jobs.publish_suggestion
    svc.model_jobs.publish_suggestion = lambda *a, **k: None
    try:
        leased = svc.model_jobs.acquire("worker")
        token = leased["_lease_token"]
        payload = _proposal_payload_from_job(svc, job)
        mid = svc.model_jobs.complete(
            job["id"], token,
            response=ProviderResponse(payload=payload, model_id="fake"))
    finally:
        svc.model_jobs.publish_suggestion = original_publish
    assert mid["suggestion_status"] == "pending_record"
    return job, mid


def test_publish_integrity_conflict_with_foreign_row_is_not_idempotent(
        service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job, mid = _prepare_pending_record(svc, batch_id, plan, key)
    proposal_id = mid["result"]["validated"]["proposal"]["proposal_id"]
    # 预置同 proposal_id 的“别票”行（模拟历史孤儿/冒用）：发布必须核对
    # batch/plan/candidate/digest/manifest，绝不能把任意 IntegrityError
    # 当幂等成功。
    svc.db.execute(
        """
        INSERT INTO mapping_proposals (
            proposal_id, batch_id, plan_id, candidate_key, payload_json,
            status, created_by, created_at
        ) VALUES (?, 'batch-other', 'plan-other', 'cand-other', '{}',
                  'pending', 'model:fake', ?)
        """,
        (proposal_id, utc_now()))
    published = svc.model_jobs.publish_suggestion(job["id"])
    assert published["suggestion_status"] == "rejected"
    assert published["proposal_id"] is None
    assert any("完整性" in reason or "同一作业" in reason
               for reason in published["reject_reasons"])
    row = svc.db.fetchone(
        "SELECT batch_id FROM mapping_proposals WHERE proposal_id = ?",
        (proposal_id,))
    assert row["batch_id"] == "batch-other"  # 既有行未被冒名接管
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 1
    actions = [e["action"] for e in svc.model_jobs.events(job["id"])]
    assert "suggestion_recorded" not in actions


def test_publish_final_tx_detects_asset_replaced_after_validation(
        service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job, _ = _prepare_pending_record(svc, batch_id, plan, key)
    asset = svc.db.fetchone(
        "SELECT path FROM batch_assets WHERE batch_id = ? LIMIT 1",
        (batch_id,))
    path = Path(str(asset["path"]))
    original_bytes = path.read_bytes()
    original_resolve = svc.model_jobs._resolve_ticket_context

    def render_then_tamper(*args, **kwargs):
        resolved = original_resolve(*args, **kwargs)
        # 昂贵重验完成后、发布事务开始前替换来源字节：事务内最终资产
        # 哈希复核必须拦截，绝不能发布基于旧字节的提案。
        path.write_bytes(original_bytes + b"TAMPERED-AFTER-VALIDATION")
        return resolved

    svc.model_jobs._resolve_ticket_context = render_then_tamper
    try:
        done = svc.model_jobs.publish_suggestion(job["id"])
    finally:
        svc.model_jobs._resolve_ticket_context = original_resolve
        path.write_bytes(original_bytes)
    assert done["suggestion_status"] == "rejected"
    assert done["proposal_id"] is None
    assert any("篡改" in reason or "修改" in reason
               for reason in done["reject_reasons"])
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0


def test_publish_rowcount_zero_rolls_back_proposal_and_event(
        service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job, _ = _prepare_pending_record(svc, batch_id, plan, key)
    original = svc.proposal_store.record_proposal

    def racing_record(**kwargs):
        conn = kwargs.get("conn")
        # 受控交错：INSERT 前并发状态漂移，使 job 指针终判 rowcount=0；
        # 发布事务必须整体回滚（INSERT 的提案也不得遗留）。
        conn.execute(
            "UPDATE model_jobs SET suggestion_status = 'rejected'"
            " WHERE id = ?", (job["id"],))
        return original(**kwargs)

    svc.proposal_store.record_proposal = racing_record
    try:
        done = svc.model_jobs.publish_suggestion(job["id"])
    finally:
        svc.proposal_store.record_proposal = original
    assert done["suggestion_status"] == "rejected"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0
    actions = [e["action"] for e in svc.model_jobs.events(job["id"])]
    assert "suggestion_recorded" not in actions


# ---------------------------------------------------------------------------
# §5 有界摘要 / metadata 类型预算
# ---------------------------------------------------------------------------


class _UnsafeStr:
    def __str__(self):  # 若实现先 str()/repr() 展开就会触发，测试即失败
        raise AssertionError("unbounded object was stringified")


def test_unknown_nested_object_rejected_bounded_and_service_survives(
        service_factory, config):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"schema_version": 1, "nested": {"bad": _UnsafeStr()},
                    "overflow": 10 ** 2000}
        return _proposal_payload(req)

    provider = FakeModelProvider(handler)
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    bad = _submit_kit(svc, batch_id, plan, key, idempotency_key="bad-output")
    report = svc.model_jobs.pump(owner="worker")
    assert report["provider_calls"] == 1
    bad_done = svc.model_jobs.get(bad["id"])
    assert bad_done["status"] == "succeeded"
    assert bad_done["suggestion_status"] == "rejected"
    result = bad_done["result"]
    assert len(result["preview"]) <= 500
    assert '"unbounded": true' in result["preview"]
    assert any("不支持" in reason or "越界" in reason
               for reason in bad_done["reject_reasons"])
    # 后续作业不受影响（服务存活，同一连接可继续处理）
    good = _submit_kit(svc, batch_id, plan, key, idempotency_key="good-output")
    report = svc.model_jobs.pump(owner="worker")
    assert report["provider_calls"] == 1
    assert svc.model_jobs.get(good["id"])["suggestion_status"] == "recorded"


def test_metadata_inf_and_nested_object_rejected_without_crash(
        service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    first = _submit_kit(svc, batch_id, plan, key, idempotency_key="inf-meta")
    leased = svc.model_jobs.acquire("worker")
    payload = _proposal_payload_from_job(svc, first)
    rejected = svc.model_jobs.complete(
        first["id"], leased["_lease_token"],
        response=ProviderResponse(payload=payload, model_id="fake",
                                  tokens_used=float("inf")))
    assert rejected["status"] == "succeeded"
    assert rejected["suggestion_status"] == "rejected"
    assert any("tokens_used" in reason
               for reason in rejected["reject_reasons"])
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0

    second = _submit_kit(svc, batch_id, plan, key,
                         idempotency_key="dict-meta")
    leased = svc.model_jobs.acquire("worker")
    payload = _proposal_payload_from_job(svc, second)
    rejected = svc.model_jobs.complete(
        second["id"], leased["_lease_token"],
        response=ProviderResponse(payload=payload,
                                  model_id={"nested": "object"}))
    assert rejected["suggestion_status"] == "rejected"
    assert any("model_id" in reason for reason in rejected["reject_reasons"])
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0

    # 服务仍可处理后续合法作业（正例不受影响）
    third = _submit_kit(svc, batch_id, plan, key, idempotency_key="good-meta")
    svc.model_jobs.pump(owner="worker")
    assert svc.model_jobs.get(third["id"])["suggestion_status"] == "recorded"


# ---------------------------------------------------------------------------
# §6 授权内必要证据被秘密脱敏 = 内容完整性丢失
# ---------------------------------------------------------------------------


def test_authorized_evidence_redaction_marks_input_incomplete(
        service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    mail = kit_mail(parts=(SENTINEL_PART,) + tuple(KIT_PARTS[1:]))
    result = svc.batches.import_eml_bytes(
        mail, filename="kit-secret.eml", actor="tester")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    key = result["preview"]["candidates"][0]["candidate_id"]
    job = _submit_kit(svc, batch_id, plan, key)
    assert job["input_complete"] == 0
    assert job["redactions"] >= 1
    assert "sk-ABCDEFGHIJKLMNOP" not in json.dumps(
        job["input"], ensure_ascii=False)
    integrity = job["input"]["content_integrity"]
    assert integrity["version"] == 1
    assert integrity["definition"] == "authorized_evidence_cells"
    assert integrity["complete"] is False
    assert integrity["redacted_evidence_ids"]
    assert any("authorized_content_redacted:" in reason
               for reason in job["input"]["incomplete_reasons"])
    # 授权内内容丢失：采用侧 fail-closed，绝不产生可采用提案
    svc.model_jobs.pump(owner="worker")
    done = svc.model_jobs.get(job["id"])
    assert done["suggestion_status"] == "rejected"
    assert done["proposal_id"] is None
    assert any("闭包不全" in reason for reason in done["reject_reasons"])
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0


def test_out_of_scope_exclusion_still_not_incomplete(service_factory, config):
    """授权外排除（scope_exclusion）与授权内脱敏丢失是不同事实。"""
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    assert job["input_complete"] == 1
    exclusion = job["input"]["scope_exclusion"]
    assert exclusion["version"] == 1
    assert exclusion["definition"] == "authorized_scope_completeness"
    assert job["input"]["content_integrity"]["complete"] is True
