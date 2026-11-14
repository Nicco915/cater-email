"""P3 adoption authority (ADV-4): model proposals adopt only in confirm.

独立复核发现公开 ProposalStore.decide_proposal(adopt=True) 在 stage 前后
都能直接 adopted 模型提案，绕过确认建票事务。本轮封闭：
- 模型来源（真实 model_jobs lineage 或 created_by 以 model: 开头）的
  adopt 只在 BatchService.confirm_and_create 的受控能力 + 同一事务内；
- 公开 decide(adopt=True) 在 stage 前后、任意 mode/epoch、传 conn 时都
  真实拒绝且零状态/零决定/零任务；adopt=False 仍允许；
- 非模型 P2 规则提案的公开 decide 保持原权限流程。
"""
from __future__ import annotations

import copy
import os

import pytest

from cater.app.batches import _ConfirmedAdoption
from cater.app.errors import ValidationError
from cater.core.model.provider import FakeModelProvider

from test_model_jobs import (_assist, _import_kit, _proposal_payload,
                             _set_mode)
from test_model_jobs_review2 import _recorded


@pytest.fixture(autouse=True)
def _isolated_cater_env(monkeypatch, tmp_path):
    for key in list(os.environ):
        if key.startswith("CATER_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CATER_ENV_FILE",
                       str(tmp_path / "nonexistent-isolated.env"))


def _setup(service_factory, config):
    provider = FakeModelProvider(lambda req: _proposal_payload(req))
    svc = service_factory(config, model_provider=provider)
    _assist(svc)
    batch_id, plan, key = _import_kit(svc)
    done = _recorded(svc, batch_id, plan, key)
    return svc, batch_id, plan, key, done


def _adopt(svc, proposal_id, *, conn=None, actor="operator-1",
           reason="独立采用测试"):
    return svc.proposal_store.decide_proposal(
        proposal_id=proposal_id, adopt=True, actor=actor,
        reason=reason, conn=conn)


def _assert_pending_untouched(svc, proposal_id):
    proposal = svc.proposal_store.get_proposal(proposal_id)
    assert proposal["status"] == "pending"
    assert proposal.get("decided_by") is None
    assert proposal.get("decided_at") is None
    assert proposal.get("decision_reason") is None
    assert svc.db.scalar("SELECT COUNT(*) FROM batch_tasks") == 0


def test_public_model_adopt_rejected_before_and_after_stage_then_confirm(
        service_factory, config):
    svc, batch_id, plan, key, done = _setup(service_factory, config)
    proposal_id = done["proposal_id"]

    # stage 前：公开独立采用真实拒绝、零状态/零任务（含传入真实 conn）
    with pytest.raises(ValidationError, match="confirm|模型|封闭"):
        _adopt(svc, proposal_id)
    with pytest.raises(ValidationError, match="confirm|模型|封闭"):
        with svc.db.transaction() as conn:
            _adopt(svc, proposal_id, conn=conn)
    _assert_pending_untouched(svc, proposal_id)

    # 合法 stage 仍成功（拒绝旁路不等于阻止正常 stage）
    staged = svc.mapping_confirm.stage_proposal(
        proposal_id, batch_id=batch_id, plan_id=str(plan["id"]),
        candidate_key=key, actor="operator-1", reason="正常 stage")
    assert staged["block"]["schema_version"] == 3

    # stage 后：同一公开独立采用仍拒绝（含传入真实 conn），context/
    # 任务不变化
    with pytest.raises(ValidationError, match="confirm|模型|封闭"):
        _adopt(svc, proposal_id)
    with pytest.raises(ValidationError, match="confirm|模型|封闭"):
        with svc.db.transaction() as conn:
            _adopt(svc, proposal_id, conn=conn)
    proposal = svc.proposal_store.get_proposal(proposal_id)
    assert proposal["status"] == "pending"
    assert proposal.get("decided_by") is None
    assert svc.db.scalar("SELECT COUNT(*) FROM batch_tasks") == 0

    # 唯一合法路径：stage → confirm 事务采用并建票
    outcome = svc.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="confirmer",
        staged_proposals={key: proposal_id})
    assert len(outcome["tasks"]) == 1
    adopted = svc.proposal_store.get_proposal(proposal_id)
    assert adopted["status"] == "adopted"
    assert adopted["decided_by"] == "confirmer"


@pytest.mark.parametrize("mode", ["off", "shadow", "assisted"])
def test_public_model_adopt_with_real_conn_rejected_in_all_modes(
        service_factory, config, mode):
    svc, _batch, _plan, _key, done = _setup(service_factory, config)
    proposal_id = done["proposal_id"]
    _set_mode(svc, mode)
    with pytest.raises(ValidationError, match="confirm|模型|封闭"):
        with svc.db.transaction() as conn:
            _adopt(svc, proposal_id, conn=conn)
    _assert_pending_untouched(svc, proposal_id)
    # 调用方自开的真实事务也不能留下 adopted/决定字段
    fresh = svc.proposal_store.get_proposal(proposal_id)
    assert fresh["status"] == "pending"
    assert fresh.get("decided_by") is None


def test_public_model_adopt_rejected_after_epoch_revocation(
        service_factory, config):
    svc, _batch, _plan, _key, done = _setup(service_factory, config)
    proposal_id = done["proposal_id"]
    # assisted → off → assisted：旧 epoch 撤销后仍不得独立 adopted
    _set_mode(svc, "off")
    _set_mode(svc, "assisted")
    with pytest.raises(ValidationError, match="confirm|模型|封闭"):
        _adopt(svc, proposal_id)
    _assert_pending_untouched(svc, proposal_id)


def test_model_origin_detected_by_real_lineage_not_created_by_string(
        service_factory, config):
    svc, _batch, _plan, _key, done = _setup(service_factory, config)
    proposal_id = done["proposal_id"]
    # 篡改 created_by 为人工来源：真实 model_jobs lineage 仍使 adopt 拒绝
    svc.db.execute(
        "UPDATE mapping_proposals SET created_by = 'operator-manual'"
        " WHERE proposal_id = ?", (proposal_id,))
    with pytest.raises(ValidationError, match="confirm|模型|封闭"):
        _adopt(svc, proposal_id)
    assert svc.proposal_store.get_proposal(proposal_id)["status"] == "pending"


def test_model_origin_frozen_proposal_block_survives_lineage_tampering(
        service_factory, config):
    """v3 origin=proposal 冻结块本身即模型来源证据：即使 created_by 被改
    写且 model_jobs 行被删除，公开 adopt 仍 fail-closed 拒绝。"""
    svc, batch_id, plan, key, done = _setup(service_factory, config)
    proposal_id = done["proposal_id"]
    svc.mapping_confirm.stage_proposal(
        proposal_id, batch_id=batch_id, plan_id=str(plan["id"]),
        candidate_key=key, actor="operator-1", reason="正常 stage")
    svc.db.execute(
        "UPDATE mapping_proposals SET created_by = 'operator-manual'"
        " WHERE proposal_id = ?", (proposal_id,))
    svc.db.execute("DELETE FROM model_jobs WHERE id = ?", (done["id"],))
    with pytest.raises(ValidationError, match="confirm|模型|封闭"):
        _adopt(svc, proposal_id)
    proposal = svc.proposal_store.get_proposal(proposal_id)
    assert proposal["status"] == "pending"
    assert proposal.get("decided_by") is None
    assert svc.db.scalar("SELECT COUNT(*) FROM batch_tasks") == 0


def test_spoofed_model_created_by_without_lineage_fails_closed(
        service_factory, config):
    svc, _batch, _plan, _key, done = _setup(service_factory, config)
    original = svc.proposal_store.get_proposal(done["proposal_id"])
    payload = copy.deepcopy(original["payload"])
    payload["proposal_id"] = "prop_forged_model_no_lineage"
    forged = svc.proposal_store.record_proposal(
        proposal=payload, created_by="model:forged-no-job",
        validation=original["validation"])
    assert forged["status"] == "pending"
    with pytest.raises(ValidationError, match="confirm|模型|封闭"):
        _adopt(svc, forged["proposal_id"])
    _assert_pending_untouched(svc, forged["proposal_id"])


def test_public_model_reject_action_still_allowed(
        service_factory, config):
    svc, _batch, _plan, _key, done = _setup(service_factory, config)
    proposal_id = done["proposal_id"]
    rejected = svc.proposal_store.decide_proposal(
        proposal_id=proposal_id, adopt=False, actor="operator-2",
        reason="人工拒绝该模型建议")
    assert rejected["status"] == "rejected"
    assert rejected["decided_by"] == "operator-2"
    assert rejected["decision_reason"] == "人工拒绝该模型建议"
    assert svc.db.scalar("SELECT COUNT(*) FROM batch_tasks") == 0


def test_non_model_p2_proposal_public_adopt_still_works(
        service_factory, config):
    svc, _batch, _plan, _key, done = _setup(service_factory, config)
    original = svc.proposal_store.get_proposal(done["proposal_id"])
    payload = copy.deepcopy(original["payload"])
    payload["proposal_id"] = "prop_manual_p2_positive"
    manual = svc.proposal_store.record_proposal(
        proposal=payload, created_by="operator-1",
        validation=original["validation"])
    adopted = _adopt(svc, manual["proposal_id"], actor="operator-1",
                     reason="P2 人工/规则提案正常采用")
    assert adopted["status"] == "adopted"
    assert adopted["decided_by"] == "operator-1"


def test_internal_confirmed_adoption_requires_live_capability(
        service_factory, config):
    svc, batch_id, plan, _key, done = _setup(service_factory, config)
    proposal_id = done["proposal_id"]
    proposal = svc.proposal_store.get_proposal(proposal_id)
    with pytest.raises(ValidationError, match="受控能力|确认建票事务"):
        svc.batches._adopt_confirmed_proposal(
            proposal, actor="operator-1", reason="伪造能力",
            context=object())
    # 即使伪造同形 _ConfirmedAdoption + 真实连接，没有 confirm 期间
    # 的线程本地 capability 也不能写 adopted。
    fake_context = _ConfirmedAdoption(
        conn=svc.db._conn, batch_id=batch_id, plan_id=str(plan["id"]),
        proposal_ids={proposal_id}, capability=object())
    with pytest.raises(ValidationError, match="受控能力|确认建票事务"):
        svc.batches._adopt_confirmed_proposal(
            proposal, actor="operator-1", reason="伪造上下文",
            context=fake_context)
    _assert_pending_untouched(svc, proposal_id)


def test_confirm_failure_after_adoption_rolls_back_whole_transaction(
        service_factory, config):
    svc, batch_id, plan, key, done = _setup(service_factory, config)
    proposal_id = done["proposal_id"]
    svc.mapping_confirm.stage_proposal(
        proposal_id, batch_id=batch_id, plan_id=str(plan["id"]),
        candidate_key=key, actor="operator-1", reason="正常 stage")
    original_publish = svc.batches._publish_snapshot_dirs

    def fail_after_snapshot(*args, **kwargs):
        original_publish(*args, **kwargs)
        raise RuntimeError("合成 confirm 失败：采用/建票必须整体回滚")

    svc.batches._publish_snapshot_dirs = fail_after_snapshot
    try:
        with pytest.raises(RuntimeError, match="合成 confirm 失败"):
            svc.batches.confirm_and_create(
                batch_id, plan_id=str(plan["id"]),
                fingerprint=str(plan["source_fingerprint"]),
                selected=[key], exclusions={}, actor="confirmer",
                staged_proposals={key: proposal_id})
    finally:
        svc.batches._publish_snapshot_dirs = original_publish

    # 采用 UPDATE 已执行过，但整个确认事务回滚：提案仍 pending、无任务
    proposal = svc.proposal_store.get_proposal(proposal_id)
    assert proposal["status"] == "pending"
    assert proposal.get("decided_by") is None
    assert proposal.get("staged_context") is not None  # stage 本身保留
    assert svc.db.scalar("SELECT COUNT(*) FROM batch_tasks") == 0
    assert svc.db.scalar(
        "SELECT COUNT(*) FROM batch_events WHERE action = 'batch_materialized'"
    ) == 0
    assert svc.batches.require_batch(batch_id)["status"] == "open"

    # 恢复后可重试合法 confirm，采用与建票同事务成功
    outcome = svc.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="confirmer",
        staged_proposals={key: proposal_id})
    assert len(outcome["tasks"]) == 1
    assert svc.proposal_store.get_proposal(proposal_id)["status"] == "adopted"
