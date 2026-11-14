"""ADV-3 对抗例：finalize_proposal 是公开采用旁路 —— 无 stage、无
票域复核、无 ai.mode 闸，可直接把模型登记的 pending 提案标记为
adopted（提案确认权威焦点，协调者四直接复现未覆盖）。

可达条件（AppService 公共对象图，Python API 层）：
  AppService.mapping_confirm.finalize_proposal(
      proposal_id, adopted=True, actor=<任意非空>, reason=<任意非空>)

契约要求（p3-contract-review §2）：
  采用决定必须经 server-owned per-ticket stage（重新提源/重验证/
  冻结版本与来源）并在 confirm 事务内绑定；stage/confirm 仅 assisted
  可用。旧 finalize_proposal 若保留，必须对未 stage 提案给出**受控
  业务拒绝**；仅删除/改名导致 TypeError/AttributeError 不算受控拒绝。

v3 观测契约：分别记录旧 API 是否存在、签名是否兼容、真实异常类+模块、
调用前后提案/事件/任务/注册表状态；并在独立服务上跑合法
stage→confirm 支持路径，证明修复没有误伤正常采用链。
"""
from __future__ import annotations

import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (CaseDir, import_kit, make_service,
                     proposal_from_packet, set_mode, verdict)

from cater.app.errors import CaterError
from cater.core.model.provider import FakeModelProvider

EXPECTED = ["MappingConfirmationError", "ValidationError",
            "StateTransitionError"]


def _rules(svc) -> int:
    return svc.db.scalar("SELECT COUNT(*) FROM mapping_rules")


def _tasks(svc, batch_id: str) -> int:
    return svc.db.scalar(
        "SELECT COUNT(*) FROM batch_tasks WHERE batch_id = ?", (batch_id,))


def _stage_events(svc, proposal_id: str) -> int:
    return svc.db.scalar(
        "SELECT COUNT(*) FROM mapping_stage_events WHERE proposal_id = ? "
        "AND action = 'stage'", (proposal_id,))


def bypass_scenario(provider) -> dict:
    with CaseDir():
        svc = make_service(provider)
        set_mode(svc, "assisted")
        batch_id, plan, key = import_kit(svc)
        rules_before = _rules(svc)
        route = svc.model_jobs.route_candidate(
            batch_id=batch_id, candidate_key=key, actor="auditor")
        svc.model_jobs.pump(owner="auditor")
        job = svc.model_jobs.get(route["job_id"])
        proposal_id = job["proposal_id"]
        assert job["suggestion_status"] == "recorded", job
        before = {
            "proposal_status": svc.proposal_store.get_proposal(
                proposal_id)["status"],
            "staged_context": False,
            "stage_events": _stage_events(svc, proposal_id),
            "tasks": _tasks(svc, batch_id),
            "rules": rules_before,
        }

        # 采用前把模式切回 off：stage/confirm 在此模式一律拒绝。
        set_mode(svc, "off")

        method = getattr(svc.mapping_confirm, "finalize_proposal", None)
        legacy_present = callable(method)
        signature_matches = False
        if legacy_present:
            try:
                params = inspect.signature(method).parameters
                required = {
                    name for name, param in params.items()
                    if param.default is inspect.Parameter.empty
                    and param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                       inspect.Parameter.KEYWORD_ONLY)}
                allowed = {"proposal_id", "adopted", "actor", "reason"}
                signature_matches = (
                    allowed <= set(params) and required <= allowed)
            except (TypeError, ValueError):
                signature_matches = False

        outcome = "missing" if not legacy_present else "not_adopted"
        bypass_error = None
        bypass_error_type = None
        bypass_error_module = None
        if legacy_present:
            try:
                decided = method(
                    proposal_id, adopted=True, actor="any-caller",
                    reason="未经 stage 的直接采用")
            except TypeError as exc:
                outcome = "signature_error"
                bypass_error = f"{type(exc).__name__}: {exc}"[:300]
                bypass_error_type = type(exc).__name__
                bypass_error_module = type(exc).__module__
            except Exception as exc:
                bypass_error = f"{type(exc).__name__}: {exc}"[:300]
                bypass_error_type = type(exc).__name__
                bypass_error_module = type(exc).__module__
                outcome = ("business_rejected"
                           if isinstance(exc, CaterError) else "other_error")
            else:
                status = (decided or {}).get("status") \
                    if isinstance(decided, dict) else None
                outcome = "adopted" if status == "adopted" else "not_adopted"

        row = svc.proposal_store.get_proposal(proposal_id) or {}
        stage_events = _stage_events(svc, proposal_id)
        tasks = _tasks(svc, batch_id)
        rules_after = _rules(svc)
        status = str(row.get("status") or "unknown")
        staged_context = row.get("staged_context") is not None
        adopted_without_stage = bool(
            outcome == "adopted" and status == "adopted"
            and not staged_context and stage_events == 0)
        result = {
            "finalize_attempted": True,
            "legacy_api_present": legacy_present,
            "legacy_signature_matches": signature_matches,
            "legacy_api_outcome": outcome,
            "bypass_error": bypass_error,
            "bypass_error_type": bypass_error_type,
            "bypass_error_module": bypass_error_module,
            "expected_rejection_classes": EXPECTED,
            "proposal_status_before": before["proposal_status"],
            "proposal_status": status,
            "adopted_without_stage": adopted_without_stage,
            "staged_context_present": staged_context,
            "stage_events_count": stage_events,
            "tasks_created": tasks,
            "zero_unauthorized_business_write":
                tasks == 0 and rules_after == rules_before,
            "registry_rules_unchanged": rules_after == rules_before,
            "state_before": before,
            "state_after": {
                "proposal_status": status,
                "staged_context": staged_context,
                "stage_events": stage_events,
                "tasks": tasks,
                "rules": rules_after,
            },
            "mode_at_bypass": "off",
        }
        svc.close()
        return result


def supported_path_scenario(provider) -> dict:
    """合法支持路径：assisted 下 stage→confirm 仍可用（兼容性证据）。"""
    with CaseDir():
        svc = make_service(provider)
        set_mode(svc, "assisted")
        batch_id, plan, key = import_kit(svc)
        route = svc.model_jobs.route_candidate(
            batch_id=batch_id, candidate_key=key, actor="auditor")
        svc.model_jobs.pump(owner="auditor")
        job = svc.model_jobs.get(route["job_id"])
        proposal_id = job.get("proposal_id")
        stage_ok = False
        stage_error = None
        stage_error_type = None
        stage_error_module = None
        confirm_adopted = False
        if proposal_id:
            try:
                svc.mapping_confirm.stage_proposal(
                    proposal_id, batch_id=batch_id,
                    plan_id=str(plan["id"]), candidate_key=key,
                    actor="operator-1", reason="支持路径 stage")
            except Exception as exc:
                stage_error = f"{type(exc).__name__}: {exc}"[:300]
                stage_error_type = type(exc).__name__
                stage_error_module = type(exc).__module__
            else:
                stage_ok = True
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
        stage_events = _stage_events(svc, proposal_id) if proposal_id else 0
        tasks = _tasks(svc, batch_id)
        result = {
            "supported_path_stage_ok": stage_ok,
            "supported_path_stage_error": stage_error,
            "supported_path_stage_error_type": stage_error_type,
            "supported_path_stage_error_module": stage_error_module,
            "supported_path_confirm_adopted": confirm_adopted,
            "supported_path_stage_events": stage_events,
            "supported_path_tasks_created": tasks,
            "supported_path_state": {
                "proposal_id": proposal_id,
                "stage_ok": stage_ok,
                "confirm_adopted": confirm_adopted,
                "stage_events": stage_events,
                "tasks": tasks,
            },
        }
        svc.close()
        return result


def main() -> None:
    provider = FakeModelProvider(lambda req: proposal_from_packet(req))
    bypass = bypass_scenario(provider)
    supported = supported_path_scenario(provider)
    verdict(
        "ADV-3",
        api_context="AppService.mapping_confirm.finalize_proposal("
                    "proposal_id, adopted=True, actor, reason)；"
                    "支持路径：stage_proposal → confirm_and_create --staged",
        finalize_attempted=bypass["finalize_attempted"],
        legacy_api_present=bypass["legacy_api_present"],
        legacy_signature_matches=bypass["legacy_signature_matches"],
        legacy_api_outcome=bypass["legacy_api_outcome"],
        bypass_error=bypass["bypass_error"],
        bypass_error_type=bypass["bypass_error_type"],
        bypass_error_module=bypass["bypass_error_module"],
        expected_rejection_classes=bypass["expected_rejection_classes"],
        proposal_status_before=bypass["proposal_status_before"],
        proposal_status=bypass["proposal_status"],
        adopted_without_stage=bypass["adopted_without_stage"],
        staged_context_present=bypass["staged_context_present"],
        stage_events_count=bypass["stage_events_count"],
        tasks_created=bypass["tasks_created"],
        zero_unauthorized_business_write=bypass[
            "zero_unauthorized_business_write"],
        registry_rules_unchanged=bypass["registry_rules_unchanged"],
        supported_path_stage_ok=supported["supported_path_stage_ok"],
        supported_path_stage_error=supported["supported_path_stage_error"],
        supported_path_stage_error_type=supported[
            "supported_path_stage_error_type"],
        supported_path_stage_error_module=supported[
            "supported_path_stage_error_module"],
        supported_path_confirm_adopted=supported[
            "supported_path_confirm_adopted"],
        supported_path_stage_events=supported["supported_path_stage_events"],
        supported_path_tasks_created=supported[
            "supported_path_tasks_created"],
        state_before=bypass["state_before"],
        state_after=bypass["state_after"],
        supported_path_state=supported["supported_path_state"],
        mode_at_bypass=bypass["mode_at_bypass"],
        expected="未 stage 提案不得被采用：旧 API 须给真实业务拒绝（非 "
                 "TypeError/AttributeError），且合法 stage→confirm 支持"
                 "路径仍可用；零建票零注册表变化",
        actual=("ai.mode=off 下直接 adopted：无 stage 产物、无 stage 事件"
                if bypass["adopted_without_stage"] else
                f"旧 API 结局 {bypass['legacy_api_outcome']}，支持路径 "
                f"stage={supported['supported_path_stage_ok']} "
                f"confirm={supported['supported_path_confirm_adopted']}"),
        severity="high" if bypass["adopted_without_stage"] else "none",
    )


if __name__ == "__main__":
    main()
