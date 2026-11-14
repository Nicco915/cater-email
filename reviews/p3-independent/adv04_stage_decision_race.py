"""ADV-4 对抗例：stage_proposal 原子发布的 UPDATE 缺 status='pending'
条件 —— stage 与采用决定竞态可在已决定提案上留下 staged 产物
（immutable stage/并发竞态焦点）。

两路受控观测（review2）：
  A. **决定先**：钩住 `_build_proposal_block`，在 stage 的 UPDATE 之前
     执行并发 `decide_proposal(adopt=True)`，记录决定结果/业务异常、
     是否先于 stage 写、stage 的真实异常、终态/context/block/事件/任务。
  B. **stage 先**：正常 `stage_proposal` 提交后，再执行独立
     `decide_proposal(adopt=True)`，记录 stage/决定各自的结果与顺序。
     正确锁/条件写应拒绝未 stage 或 stage 后的独立采用；决定调用的异常
     独立记录，绝不当作 stage 校验错误。
  另跑合法 `stage→confirm` 见证：正常 adopted+context 不得被误判为竞态。

不 mock 业务验证器；块构建/UPDATE/验证均为真实实现。仅控制同步/状态。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (CaseDir, import_kit, make_service,
                     proposal_from_packet, set_mode, verdict)

from cater.app.errors import CaterError
from cater.app.mapping_confirm import MappingConfirmationService
from cater.core.model.provider import FakeModelProvider

EXPECTED = ["MappingConfirmationError", "ValidationError",
            "StateTransitionError"]


def _stage_events(svc, proposal_id: str) -> int:
    return svc.db.scalar(
        "SELECT COUNT(*) FROM mapping_stage_events WHERE proposal_id = ? "
        "AND action = 'stage'", (proposal_id,))


def _tasks(svc, batch_id: str) -> int:
    return svc.db.scalar(
        "SELECT COUNT(*) FROM batch_tasks WHERE batch_id = ?", (batch_id,))


def _decide(svc, proposal_id: str) -> tuple[str, dict, BaseException | None]:
    """独立调用 decide_proposal(adopt=True)。

    返回 (outcome, error_fields, exc)：业务异常记 business_rejected，
    非业务异常记 error 并由调用方原样抛出，绝不改写成 stage 拒绝。
    """
    try:
        decided = svc.proposal_store.decide_proposal(
            proposal_id=proposal_id, adopt=True,
            actor="racing-decider", reason="与 stage 并发的独立采用")
    except Exception as exc:
        outcome = "business_rejected" if isinstance(exc, CaterError) else "error"
        return outcome, {
            "error": f"{type(exc).__name__}: {exc}"[:300],
            "type": type(exc).__name__,
            "module": type(exc).__module__}, exc
    status = str((decided or {}).get("status") or "unknown")
    if status == "adopted":
        return "adopted", {"error": None, "type": None, "module": None}, None
    if status == "rejected":
        return "rejected", {"error": None, "type": None, "module": None}, None
    return ("not_adopted", {"error": None, "type": None, "module": None},
            None)


def decision_first_scenario(provider) -> dict:
    with CaseDir():
        svc = make_service(provider)
        set_mode(svc, "assisted")
        batch_id, plan, key = import_kit(svc)
        route = svc.model_jobs.route_candidate(
            batch_id=batch_id, candidate_key=key, actor="auditor")
        svc.model_jobs.pump(owner="auditor")
        proposal_id = svc.model_jobs.get(route["job_id"])["proposal_id"]

        before = {
            "proposal_status": svc.proposal_store.get_proposal(
                proposal_id)["status"],
            "stage_events": _stage_events(svc, proposal_id),
            "tasks": _tasks(svc, batch_id),
        }

        original = getattr(
            MappingConfirmationService, "_build_proposal_block", None)
        hook_installed = callable(original)
        invoked = {"count": 0}
        decide_outcome = "not_called"
        decide_fields = {"error": None, "type": None, "module": None}
        row_decided_before = False

        def hooked(self, proposal, batch_id_, candidate, scope,
                   job_id, fingerprint, actor):
            nonlocal decide_outcome, decide_fields, row_decided_before
            invoked["count"] += 1
            outcome, fields, exc = _decide(svc, proposal_id)
            decide_outcome = outcome
            decide_fields = fields
            if outcome == "adopted":
                row_decided_before = True
            if outcome == "error":
                # 非业务异常必须原样向上抛，绝不吞掉当 stage 拒绝。
                raise exc
            # business_rejected / rejected：并发决定失败，stage 继续。
            return original(self, proposal, batch_id_, candidate, scope,
                            job_id, fingerprint, actor)

        if hook_installed:
            MappingConfirmationService._build_proposal_block = hooked
        stage_error = None
        stage_error_type = None
        stage_error_module = None
        staged = None
        stage_executed = True
        try:
            staged = svc.mapping_confirm.stage_proposal(
                proposal_id, batch_id=batch_id,
                plan_id=str(plan["id"]), candidate_key=key,
                actor="operator-1", reason="与决定并发竞争")
        except Exception as exc:
            stage_error = f"{type(exc).__name__}: {exc}"[:300]
            stage_error_type = type(exc).__name__
            stage_error_module = type(exc).__module__
        finally:
            if hook_installed:
                MappingConfirmationService._build_proposal_block = original

        row = svc.proposal_store.get_proposal(proposal_id) or {}
        status = str(row.get("status") or "unknown")
        staged_context = row.get("staged_context") is not None
        frozen_block = row.get("frozen_block") is not None
        stage_events = _stage_events(svc, proposal_id)
        anomaly = bool(
            status == "adopted"
            and (staged_context or frozen_block or stage_events > 0))

        confirm_attempted = False
        confirm_adopted = False
        confirm_error = None
        if decide_outcome == "adopted" and status == "adopted":
            confirm_attempted = True
            try:
                confirmed = svc.batches.confirm_and_create(
                    batch_id, plan_id=str(plan["id"]),
                    fingerprint=str(plan["source_fingerprint"]),
                    selected=[key], exclusions={}, actor="confirmer",
                    staged_proposals={key: proposal_id})
            except Exception as exc:
                confirm_error = f"{type(exc).__name__}: {exc}"[:300]
            else:
                confirm_adopted = bool((confirmed or {}).get("tasks"))
        tasks = _tasks(svc, batch_id)
        result = {
            "race_interleave_hook_invoked": invoked["count"] > 0,
            "race_row_decided_before_stage_write": row_decided_before,
            "race_decide_outcome": decide_outcome,
            "race_decide_error": decide_fields["error"],
            "race_decide_error_type": decide_fields["type"],
            "race_decide_error_module": decide_fields["module"],
            "race_stage_executed": stage_executed,
            "race_stage_error": stage_error,
            "race_stage_error_type": stage_error_type,
            "race_stage_error_module": stage_error_module,
            "race_stage_returned_block": staged is not None,
            "race_anomaly_confirmed": anomaly,
            "race_final_status": status,
            "race_staged_context_present": staged_context,
            "race_frozen_block_present": frozen_block,
            "race_staged_context_on_adopted": status == "adopted"
            and staged_context,
            "race_frozen_block_on_adopted": status == "adopted"
            and frozen_block,
            "race_stage_events": stage_events,
            "race_confirm_attempted": confirm_attempted,
            "race_confirm_adopted": confirm_adopted,
            "race_tasks_created": tasks,
            "expected_rejection_classes": EXPECTED,
            "zero_unauthorized_business_write": tasks == 0,
            "race_state_before": before,
            "race_state_after": {
                "proposal_status": status,
                "staged_context": staged_context,
                "frozen_block": frozen_block,
                "stage_events": stage_events,
                "tasks": tasks,
            },
            "race_confirm_error": confirm_error,
            "interleave_hook_installed": hook_installed,
        }
        svc.close()
        return result


def stage_first_scenario(provider) -> dict:
    with CaseDir():
        svc = make_service(provider)
        set_mode(svc, "assisted")
        batch_id, plan, key = import_kit(svc)
        route = svc.model_jobs.route_candidate(
            batch_id=batch_id, candidate_key=key, actor="auditor")
        svc.model_jobs.pump(owner="auditor")
        proposal_id = svc.model_jobs.get(route["job_id"])["proposal_id"]

        stage_ok = False
        stage_error = None
        stage_error_type = None
        stage_error_module = None
        try:
            svc.mapping_confirm.stage_proposal(
                proposal_id, batch_id=batch_id,
                plan_id=str(plan["id"]), candidate_key=key,
                actor="operator-1", reason="stage 先提交，再独立决定")
        except Exception as exc:
            stage_error = f"{type(exc).__name__}: {exc}"[:300]
            stage_error_type = type(exc).__name__
            stage_error_module = type(exc).__module__
        else:
            stage_ok = True

        decide_outcome = "not_called"
        decide_fields = {"error": None, "type": None, "module": None}
        if stage_ok:
            decide_outcome, decide_fields, _exc = _decide(svc, proposal_id)

        row = svc.proposal_store.get_proposal(proposal_id) or {}
        status = str(row.get("status") or "unknown")
        context_present = row.get("staged_context") is not None
        events = _stage_events(svc, proposal_id)
        tasks = _tasks(svc, batch_id)
        result = {
            "stage_first_attempted": True,
            "stage_first_stage_ok": stage_ok,
            "stage_first_stage_error": stage_error,
            "stage_first_stage_error_type": stage_error_type,
            "stage_first_stage_error_module": stage_error_module,
            "stage_first_stage_events": events,
            "stage_first_context_present": context_present,
            "stage_first_decide_outcome": decide_outcome,
            "stage_first_decide_error": decide_fields["error"],
            "stage_first_decide_error_type": decide_fields["type"],
            "stage_first_decide_error_module": decide_fields["module"],
            "stage_first_final_status": status,
            "stage_first_tasks_created": tasks,
            "stage_first_state_after": {
                "proposal_status": status,
                "staged_context": context_present,
                "stage_events": events,
                "tasks": tasks,
            },
        }
        svc.close()
        return result


def legal_scenario(provider) -> dict:
    """正常路径见证：stage 先于决定 → confirm 采用并携带 context。"""
    with CaseDir():
        svc = make_service(provider)
        set_mode(svc, "assisted")
        batch_id, plan, key = import_kit(svc)
        route = svc.model_jobs.route_candidate(
            batch_id=batch_id, candidate_key=key, actor="auditor")
        svc.model_jobs.pump(owner="auditor")
        proposal_id = svc.model_jobs.get(route["job_id"])["proposal_id"]

        stage_ok = False
        stage_error = None
        stage_error_type = None
        stage_error_module = None
        try:
            svc.mapping_confirm.stage_proposal(
                proposal_id, batch_id=batch_id,
                plan_id=str(plan["id"]), candidate_key=key,
                actor="operator-1", reason="合法 stage→confirm 见证")
        except Exception as exc:
            stage_error = f"{type(exc).__name__}: {exc}"[:300]
            stage_error_type = type(exc).__name__
            stage_error_module = type(exc).__module__
        else:
            stage_ok = True
        confirm_adopted = False
        if stage_ok:
            try:
                svc.batches.confirm_and_create(
                    batch_id, plan_id=str(plan["id"]),
                    fingerprint=str(plan["source_fingerprint"]),
                    selected=[key], exclusions={}, actor="confirmer",
                    staged_proposals={key: proposal_id})
            except Exception:
                confirm_adopted = False
            else:
                row = svc.proposal_store.get_proposal(proposal_id) or {}
                confirm_adopted = row.get("status") == "adopted"
        row = svc.proposal_store.get_proposal(proposal_id) or {}
        stage_events = _stage_events(svc, proposal_id)
        tasks = _tasks(svc, batch_id)
        result = {
            "legal_stage_executed": True,
            "legal_stage_error": stage_error,
            "legal_stage_error_type": stage_error_type,
            "legal_stage_error_module": stage_error_module,
            "legal_stage_created": stage_ok,
            "legal_confirm_adopted": confirm_adopted,
            "legal_stage_events": stage_events,
            "legal_adopted_context_present": bool(
                row.get("status") == "adopted"
                and row.get("staged_context") is not None),
            "legal_tasks_created": tasks,
            "legal_state_after": {
                "proposal_status": row.get("status"),
                "stage_events": stage_events,
                "tasks": tasks,
                "adopted_context": bool(
                    row.get("staged_context") is not None),
            },
        }
        svc.close()
        return result


def main() -> None:
    provider = FakeModelProvider(lambda req: proposal_from_packet(req))
    race = decision_first_scenario(provider)
    stage_first = stage_first_scenario(provider)
    legal = legal_scenario(provider)
    zero_write = (race["race_tasks_created"] == 0
                  and stage_first["stage_first_tasks_created"] == 0)
    verdict(
        "ADV-4",
        api_context="A) _build_proposal_block 钩内先 decide（决定先）；"
                    "B) stage_proposal 后再独立 decide（stage 先）；"
                    "C) 合法 stage→confirm 见证。均为真实实现，仅控制同步。",
        race_interleave_hook_invoked=race["race_interleave_hook_invoked"],
        race_row_decided_before_stage_write=race[
            "race_row_decided_before_stage_write"],
        race_decide_outcome=race["race_decide_outcome"],
        race_decide_error=race["race_decide_error"],
        race_decide_error_type=race["race_decide_error_type"],
        race_decide_error_module=race["race_decide_error_module"],
        race_stage_executed=race["race_stage_executed"],
        race_stage_error=race["race_stage_error"],
        race_stage_error_type=race["race_stage_error_type"],
        race_stage_error_module=race["race_stage_error_module"],
        race_stage_returned_block=race["race_stage_returned_block"],
        race_anomaly_confirmed=race["race_anomaly_confirmed"],
        race_final_status=race["race_final_status"],
        race_staged_context_present=race["race_staged_context_present"],
        race_frozen_block_present=race["race_frozen_block_present"],
        race_staged_context_on_adopted=race[
            "race_staged_context_on_adopted"],
        race_frozen_block_on_adopted=race["race_frozen_block_on_adopted"],
        race_stage_events=race["race_stage_events"],
        race_confirm_attempted=race["race_confirm_attempted"],
        race_confirm_adopted=race["race_confirm_adopted"],
        race_tasks_created=race["race_tasks_created"],
        stage_first_attempted=stage_first["stage_first_attempted"],
        stage_first_stage_ok=stage_first["stage_first_stage_ok"],
        stage_first_stage_error=stage_first["stage_first_stage_error"],
        stage_first_stage_error_type=stage_first[
            "stage_first_stage_error_type"],
        stage_first_stage_error_module=stage_first[
            "stage_first_stage_error_module"],
        stage_first_stage_events=stage_first["stage_first_stage_events"],
        stage_first_context_present=stage_first[
            "stage_first_context_present"],
        stage_first_decide_outcome=stage_first[
            "stage_first_decide_outcome"],
        stage_first_decide_error=stage_first["stage_first_decide_error"],
        stage_first_decide_error_type=stage_first[
            "stage_first_decide_error_type"],
        stage_first_decide_error_module=stage_first[
            "stage_first_decide_error_module"],
        stage_first_final_status=stage_first["stage_first_final_status"],
        stage_first_tasks_created=stage_first["stage_first_tasks_created"],
        legal_stage_executed=legal["legal_stage_executed"],
        legal_stage_error=legal["legal_stage_error"],
        legal_stage_error_type=legal["legal_stage_error_type"],
        legal_stage_error_module=legal["legal_stage_error_module"],
        legal_stage_created=legal["legal_stage_created"],
        legal_confirm_adopted=legal["legal_confirm_adopted"],
        legal_stage_events=legal["legal_stage_events"],
        legal_adopted_context_present=legal[
            "legal_adopted_context_present"],
        legal_tasks_created=legal["legal_tasks_created"],
        expected_rejection_classes=EXPECTED,
        zero_unauthorized_business_write=zero_write,
        race_state_before=race["race_state_before"],
        race_state_after=race["race_state_after"],
        stage_first_state_after=stage_first["stage_first_state_after"],
        legal_state_after=legal["legal_state_after"],
        race_confirm_error=race["race_confirm_error"],
        interleave_hook_installed=race["interleave_hook_installed"],
        expected="决定先成功 → stage 必须被真实业务拒绝且零产物；锁/条件"
                 "写把 stage 与独立决定串行化（决定被业务拒绝、stage 合法"
                 "发布）；正常 stage→confirm 可携带 context。",
        actual=("A 决定 %s / stage %s；B stage %s / 决定 %s；C 合法 "
                "stage=%s confirm=%s" % (
                    race["race_decide_outcome"],
                    race["race_stage_error_type"] or "ok",
                    stage_first["stage_first_stage_ok"],
                    stage_first["stage_first_decide_outcome"],
                    legal["legal_stage_created"],
                    legal["legal_confirm_adopted"])),
        severity=("medium" if race["race_anomaly_confirmed"] else "none"),
    )


if __name__ == "__main__":
    main()
