"""P3 e9384ee final-boundary review regressions.

Independent review reproduced two narrow windows:
1. mode/version drift after the expensive stage block build still wrote a
   stage/context/block because the final stage transaction did not re-read
   job lineage/mode epoch/request versions;
2. a provider call happened after the second execution-authorization check
   advanced the clock past the job deadline because the last real-time check
   preceded that authorization work.

All tests are offline/synthetic with the real AppService and real SQLite
connections; only explicit slow boundaries (block build / authorization
callbacks) are wrapped, without mocking validators.
"""
from __future__ import annotations

import json
import os
from datetime import timedelta

import pytest

from cater.app.mapping_confirm import MappingConfirmationError
from cater.app.util import parse_utc
from cater.core.mapping import PROFILES
from cater.core.model.provider import FakeModelProvider

from test_model_jobs import (_assist, _import_kit, _proposal_payload,
                             _set_mode, _submit_kit)
from test_model_jobs_review2 import _clock_state, _recorded


@pytest.fixture(autouse=True)
def _isolated_cater_env(monkeypatch, tmp_path):
    """清空继承的 CATER_*，并把 CATER_ENV_FILE 指向不存在的隔离文件。"""
    for key in list(os.environ):
        if key.startswith("CATER_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CATER_ENV_FILE",
                       str(tmp_path / "nonexistent-isolated.env"))


def _stage(svc, proposal_id, batch_id, plan, key, *,
           actor="operator-1", reason="最终边界复核"):
    return svc.mapping_confirm.stage_proposal(
        proposal_id, batch_id=batch_id, plan_id=str(plan["id"]),
        candidate_key=key, actor=actor, reason=reason)


def _assert_no_stage_product(svc, proposal_id):
    proposal = svc.proposal_store.get_proposal(proposal_id)
    assert proposal["status"] == "pending"
    assert proposal.get("staged_context") is None
    assert proposal.get("frozen_block") is None
    assert svc.db.scalar(
        "SELECT COUNT(*) FROM mapping_stage_events"
        " WHERE proposal_id = ? AND action = 'stage'",
        (proposal_id,)) == 0
    # 失败保留拒绝审计（不是 stage 成功事件）
    assert svc.db.scalar(
        "SELECT COUNT(*) FROM mapping_stage_events"
        " WHERE proposal_id = ? AND action = 'reject'",
        (proposal_id,)) >= 1
    assert svc.db.scalar(
        "SELECT COUNT(*) FROM batch_tasks") == 0


def _wrap_build_after(service, mutate):
    """包装真实 _build_proposal_block：先完成构块，再注入突变。"""
    original = service.mapping_confirm._build_proposal_block

    def build_then_mutate(*args, **kwargs):
        block = original(*args, **kwargs)
        mutate()
        return block

    return original, build_then_mutate


# ---------------------------------------------------------------------------
# 1. stage: build 后模式/版本撤销，最终写锁内复核零产物
# ---------------------------------------------------------------------------


def test_stage_after_block_build_off_writes_nothing(service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    done = _recorded(svc, batch_id, plan, key)
    proposal_id = done["proposal_id"]
    original, wrapped = _wrap_build_after(
        svc, lambda: _set_mode(svc, "off"))
    svc.mapping_confirm._build_proposal_block = wrapped
    try:
        with pytest.raises(MappingConfirmationError,
                           match="最终 stage|授权|off|模式"):
            _stage(svc, proposal_id, batch_id, plan, key)
    finally:
        svc.mapping_confirm._build_proposal_block = original
    assert svc.settings.current().ai_mode == "off"
    _assert_no_stage_product(svc, proposal_id)


def test_stage_after_block_build_off_then_assisted_revokes_epoch(
        service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    done = _recorded(svc, batch_id, plan, key)
    proposal_id = done["proposal_id"]

    def off_then_assisted():
        _set_mode(svc, "off")
        _set_mode(svc, "assisted")

    original, wrapped = _wrap_build_after(svc, off_then_assisted)
    svc.mapping_confirm._build_proposal_block = wrapped
    try:
        with pytest.raises(MappingConfirmationError,
                           match="代次|授权|最终 stage"):
            _stage(svc, proposal_id, batch_id, plan, key)
    finally:
        svc.mapping_confirm._build_proposal_block = original
    assert svc.settings.current().ai_mode == "assisted"
    _assert_no_stage_product(svc, proposal_id)


def test_stage_after_block_build_version_drift_restore_then_stage(
        service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    done = _recorded(svc, batch_id, plan, key)
    proposal_id = done["proposal_id"]
    original_profile = PROFILES["parts_invoice_v1"]

    def drift_profile():
        drifted = dict(original_profile)
        drifted["version"] = 3
        PROFILES["parts_invoice_v1"] = drifted

    original, wrapped = _wrap_build_after(svc, drift_profile)
    svc.mapping_confirm._build_proposal_block = wrapped
    try:
        with pytest.raises(MappingConfirmationError,
                           match="版本|漂移|最终 stage"):
            _stage(svc, proposal_id, batch_id, plan, key)
    finally:
        svc.mapping_confirm._build_proposal_block = original
        PROFILES["parts_invoice_v1"] = original_profile
    _assert_no_stage_product(svc, proposal_id)

    # 恢复当前语义后同一提案可合法 stage（拒绝来自最终版本绑定而非坏块）
    staged = _stage(svc, proposal_id, batch_id, plan, key)
    assert staged["block"]["schema_version"] == 3
    proposal = svc.proposal_store.get_proposal(proposal_id)
    assert proposal["status"] == "pending"
    assert proposal.get("staged_context") is not None


# ---------------------------------------------------------------------------
# 2. provider 调用前：所有慢授权/源复核结束后再做最终真实时刻核对
# ---------------------------------------------------------------------------


def _auth_clock_wrapper(svc, state, *, seconds, call_number=2, on_second=None):
    original = svc.model_jobs._execution_authorization_error
    counter = {"n": 0}

    def wrapped(job):
        result = original(job)
        counter["n"] += 1
        if counter["n"] == call_number:
            state["now"] = state["now"] + timedelta(seconds=seconds)
            if on_second is not None:
                on_second()
        return result

    return original, wrapped, counter


def test_pump_final_clock_after_second_auth_blocks_expired_call(
        service_factory, config):
    state, clock = _clock_state()
    call_times: list[str] = []

    def handler(req):
        call_times.append(clock())
        return _proposal_payload(req)

    provider = FakeModelProvider(handler)
    svc = service_factory(config, model_provider=provider,
                          model_clock=clock)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    original, wrapped, counter = _auth_clock_wrapper(
        svc, state, seconds=601)
    svc.model_jobs._execution_authorization_error = wrapped
    try:
        report = svc.model_jobs.pump(owner="worker")
    finally:
        svc.model_jobs._execution_authorization_error = original
    assert counter["n"] >= 2  # 第二次真实授权检查后推进时钟
    assert report["provider_calls"] == 0
    assert provider.calls == []
    assert call_times == []
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "failed"
    assert done["error"]["code"] == "deadline_exceeded"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0


def test_pump_final_clock_equal_deadline_is_expired(service_factory, config):
    state, clock = _clock_state()
    call_times: list[str] = []

    def handler(req):
        call_times.append(clock())
        return _proposal_payload(req)

    provider = FakeModelProvider(handler)
    svc = service_factory(config, model_provider=provider,
                          model_clock=clock)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    deadline = parse_utc(str(job["deadline_at"]))
    base = parse_utc(job["created_at"])
    assert deadline is not None and base is not None
    # 第二次授权检查完成后恰好到达 deadline（等号也过期）。
    seconds = int((deadline - base).total_seconds())
    original, wrapped, _ = _auth_clock_wrapper(svc, state, seconds=seconds)
    svc.model_jobs._execution_authorization_error = wrapped
    try:
        report = svc.model_jobs.pump(owner="worker")
    finally:
        svc.model_jobs._execution_authorization_error = original
    assert report["provider_calls"] == 0
    assert provider.calls == []
    assert call_times == []
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "failed"
    assert done["error"]["code"] == "deadline_exceeded"


def test_pump_final_check_blocks_cancel_during_second_auth(
        service_factory, config):
    state, clock = _clock_state()

    def handler(req):
        return _proposal_payload(req)

    provider = FakeModelProvider(handler)
    svc = service_factory(config, model_provider=provider,
                          model_clock=clock)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)

    def cancel_now():
        svc.model_jobs.cancel(job["id"], actor="operator-2",
                              reason="最终调用边界测试取消")

    original, wrapped, _ = _auth_clock_wrapper(
        svc, state, seconds=0, on_second=cancel_now)
    svc.model_jobs._execution_authorization_error = wrapped
    try:
        report = svc.model_jobs.pump(owner="worker")
    finally:
        svc.model_jobs._execution_authorization_error = original
    assert report["provider_calls"] == 0
    assert provider.calls == []
    done = svc.model_jobs.get(job["id"])
    assert done["status"] == "cancelled"
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0


def test_pump_normal_call_still_records(service_factory, config):
    state, clock = _clock_state()
    call_times: list[str] = []

    def handler(req):
        call_times.append(clock())
        return _proposal_payload(req)

    provider = FakeModelProvider(handler)
    svc = service_factory(config, model_provider=provider,
                          model_clock=clock)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    report = svc.model_jobs.pump(owner="worker")
    assert report["provider_calls"] == 1
    assert len(call_times) == 1
    assert svc.model_jobs.get(job["id"])["suggestion_status"] == "recorded"


# ---------------------------------------------------------------------------
# acquire: 第二次耗时版本检查后不得复用旧 claim_now
# ---------------------------------------------------------------------------


def test_acquire_rechecks_clock_after_second_version_check(
        service_factory, config):
    state, clock = _clock_state()
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider,
                          model_clock=clock)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    original = svc.model_jobs._versions_error
    counter = {"n": 0}

    def versions_then_clock(job_dict):
        result = original(job_dict)
        counter["n"] += 1
        if counter["n"] == 2:
            state["now"] = state["now"] + timedelta(seconds=601)
        return result

    svc.model_jobs._versions_error = versions_then_clock
    try:
        claimed = svc.model_jobs.acquire("worker")
    finally:
        svc.model_jobs._versions_error = original
    assert counter["n"] >= 2
    assert claimed is None  # 第二次版本检查后已过 deadline：不认领
    fresh = svc.model_jobs.get(job["id"])
    assert fresh["status"] == "pending"
    assert fresh["lease_token"] is None
    assert provider.calls == []
    assert svc.db.scalar("SELECT COUNT(*) FROM mapping_proposals") == 0


def test_acquire_final_claim_at_deadline_equality_is_expired(
        service_factory, config):
    state, clock = _clock_state()
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider,
                          model_clock=clock)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    job = _submit_kit(svc, batch_id, plan, key)
    deadline = parse_utc(str(job["deadline_at"]))
    base = parse_utc(job["created_at"])
    seconds = int((deadline - base).total_seconds())
    original = svc.model_jobs._versions_error
    counter = {"n": 0}

    def versions_then_equality(job_dict):
        result = original(job_dict)
        counter["n"] += 1
        if counter["n"] == 2:
            state["now"] = state["now"] + timedelta(seconds=seconds)
        return result

    svc.model_jobs._versions_error = versions_then_equality
    try:
        claimed = svc.model_jobs.acquire("worker")
    finally:
        svc.model_jobs._versions_error = original
    assert claimed is None
    assert svc.model_jobs.get(job["id"])["status"] == "pending"
    assert provider.calls == []
