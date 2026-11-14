"""ADV-4 对抗例：stage_proposal 原子发布的 UPDATE 缺 status='pending'
条件 —— stage 与采用决定竞态可在已决定提案上留下 staged 产物
（immutable stage/并发竞态焦点）。

代码定位（mapping_confirm.py stage_proposal）：
    UPDATE mapping_proposals
       SET staged_context_json=?, frozen_block_json=?, ...
     WHERE proposal_id=? AND staged_context_json IS NULL
  —— 没有 ``AND status='pending'``；同方法前文的 pending 检查在
  读阶段，块构建（重提源+全量重验证）耗时窗口内提案可被并发决定。

本脚本用受控交错（钩住 _build_proposal_block，在其内部先完成采用
决定）确定性复现时序；不 mock 任何业务验证器，块构建/UPDATE 均为真实
实现。另在独立服务上跑合法 stage→confirm 见证，证明正常路径未被误伤。

v3 观测契约：记录交错钩是否真实触发、决定是否先于 stage 写、stage 的
真实异常类+模块、终态/产物/事件/任务，以及合法路径的 stage/confirm/
context/事件/任务事实。仅 anomaly=False 不再算通过。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (CaseDir, import_kit, make_service,
                     proposal_from_packet, set_mode, verdict)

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


def race_scenario(provider) -> dict:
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
        invoked = {"count": 0}
        decided_before = {"ok": False}

        def hooked(self, proposal, batch_id_, candidate, scope,
                   job_id, fingerprint, actor):
            # 受控交错：在 stage 的读阶段与原子 UPDATE 之间完成并发决定。
            invoked["count"] += 1
            decided = self.proposal_store.decide_proposal(
                proposal_id=str(proposal["proposal_id"]), adopt=True,
                actor="racing-decider", reason="与 stage 并发的决定")
            decided_before["ok"] = decided.get("status") == "adopted"
            return original(self, proposal, batch_id_, candidate, scope,
                            job_id, fingerprint, actor)

        hook_installed = callable(original)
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

        race_confirm_adopted = False
        race_confirm_error = None
        try:
            confirmed = svc.batches.confirm_and_create(
                batch_id, plan_id=str(plan["id"]),
                fingerprint=str(plan["source_fingerprint"]),
                selected=[key], exclusions={}, actor="confirmer",
                staged_proposals={key: proposal_id})
        except Exception as exc:
            race_confirm_error = f"{type(exc).__name__}: {exc}"[:300]
        else:
            race_confirm_adopted = bool((confirmed or {}).get("tasks"))
        race_tasks_created = _tasks(svc, batch_id)
        result = {
            "race_interleave_hook_invoked": invoked["count"] > 0,
            "race_row_decided_before_stage_write": decided_before["ok"],
            "race_stage_executed": stage_executed,
            "race_stage_error": stage_error,
            "race_stage_error_type": stage_error_type,
            "race_stage_error_module": stage_error_module,
            "race_stage_returned_block": staged is not None,
            "race_anomaly_confirmed": anomaly,
            "race_final_status": status,
            "race_staged_context_on_adopted": staged_context,
            "race_frozen_block_on_adopted": frozen_block,
            "race_stage_events": stage_events,
            "race_confirm_adopted": race_confirm_adopted,
            "race_tasks_created": race_tasks_created,
            "expected_rejection_classes": EXPECTED,
            "zero_unauthorized_business_write": race_tasks_created == 0,
            "race_state_before": before,
            "race_state_after": {
                "proposal_status": status,
                "staged_context": staged_context,
                "frozen_block": frozen_block,
                "stage_events": stage_events,
                "tasks": race_tasks_created,
            },
            "race_confirm_error": race_confirm_error,
            "interleave_hook_installed": hook_installed,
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
    race = race_scenario(provider)
    legal = legal_scenario(provider)
    verdict(
        "ADV-4",
        api_context="stage_proposal 与 decide_proposal 并发（同一提案）；"
                    "钩 _build_proposal_block 在 UPDATE 前完成决定（受控"
                    "交错，不 mock 业务验证器）；另跑合法 stage→confirm",
        race_interleave_hook_invoked=race["race_interleave_hook_invoked"],
        race_row_decided_before_stage_write=race[
            "race_row_decided_before_stage_write"],
        race_stage_executed=race["race_stage_executed"],
        race_stage_error=race["race_stage_error"],
        race_stage_error_type=race["race_stage_error_type"],
        race_stage_error_module=race["race_stage_error_module"],
        race_stage_returned_block=race["race_stage_returned_block"],
        race_anomaly_confirmed=race["race_anomaly_confirmed"],
        race_final_status=race["race_final_status"],
        race_staged_context_on_adopted=race[
            "race_staged_context_on_adopted"],
        race_frozen_block_on_adopted=race["race_frozen_block_on_adopted"],
        race_stage_events=race["race_stage_events"],
        race_confirm_adopted=race["race_confirm_adopted"],
        race_tasks_created=race["race_tasks_created"],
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
        expected_rejection_classes=race["expected_rejection_classes"],
        zero_unauthorized_business_write=race[
            "zero_unauthorized_business_write"],
        race_state_before=race["race_state_before"],
        race_state_after=race["race_state_after"],
        legal_state_after=legal["legal_state_after"],
        expected="staged 产物只落在 pending 提案；决定后 stage 须给真实"
                 "业务拒绝且零产物；合法 stage→confirm 仍可用",
        actual=("adopted 提案携带 staged_context/frozen_block/stage 事件"
                if race["race_anomaly_confirmed"] else
                f"竞态终态 {race['race_final_status']}，stage 异常 "
                f"{race['race_stage_error_type'] or '无'}，合法路径 "
                f"stage={legal['legal_stage_created']} "
                f"confirm={legal['legal_confirm_adopted']}"),
        severity="medium" if race["race_anomaly_confirmed"] else "none",
    )


if __name__ == "__main__":
    main()
