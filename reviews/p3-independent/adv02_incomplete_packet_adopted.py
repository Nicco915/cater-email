"""ADV-2 对抗例：裁剪（trim）导致 packet 闭包不全（complete=False），
作业仍被提交、执行、登记、stage、confirm 并实际产出 —— 全程无任何
input_complete/complete 闸门（裁剪/脱敏焦点）。

契约要求（contracts.md §1；p3-review1 §2「服务端完整保存」）：
  闭包/索引不足必须显式 incomplete 且不得进入可采用链；可在
  submit / record / stage / confirm 任一合法点以业务异常拒绝；仅授权外
  隐私排除（region_omitted/source_omitted）不得当作本票不完整而阻断。

v4 观测契约（review2）：
- route_candidate 抛异常时没有 job packet：观察器用同一服务端
  authorized_scope + minimize_bundle 独立生成 **pre_submit packet**，
  记录真实 complete/incomplete_reasons/trimming 与服务端 source/region；
- 另跑一份完整 kit 的 route 对照，证明拒绝只针对不完整输入（而非任意
  ModelJobError 或全局过度拒绝）；
- 记录 route/control 的真实异常类+模块、model_jobs 增量、proposals/
  tasks/rules 前后状态；
- stage/confirm/record 点各自记录真实异常类/服务端拒绝留痕。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (CaseDir, import_kit, kit_mail_with_long_cell,
                     make_service, proposal_from_packet, set_mode, verdict)

from cater.core.api import process_job
from cater.core.model import minimize_bundle, redact_tree
from cater.core.model.provider import FakeModelProvider

LONG_VALUE = "SYN-TRIM-" + "X" * 400  # >200 字符 → minimizer 裁剪
EXPECTED = ["ModelJobError", "MappingConfirmationError", "ValidationError",
            "StateTransitionError"]


def _counts(svc, batch_id: str) -> dict:
    return {
        "model_jobs": svc.db.scalar("SELECT COUNT(*) FROM model_jobs"),
        "mapping_proposals": svc.db.scalar(
            "SELECT COUNT(*) FROM mapping_proposals"),
        "batch_tasks": svc.db.scalar(
            "SELECT COUNT(*) FROM batch_tasks WHERE batch_id = ?",
            (batch_id,)),
        "mapping_rules": svc.db.scalar("SELECT COUNT(*) FROM mapping_rules"),
    }


def _trimmed_in_packet(packet: dict) -> bool:
    return any(
        "SYN-TRIM-" in str(c.get("raw_value") or "")
        and "[TRIMMED " in str(c.get("raw_value") or "")
        for r in packet.get("regions", []) for c in r.get("cells", []))


def _pre_submit_packet(svc, resolved: dict) -> dict:
    """用服务端 scope 独立最小化出提交本来会生成的 packet（不 mock 业务）。"""
    scope = resolved["scope"]
    packet = minimize_bundle(
        resolved["bundle"],
        allowed_source_ids=set(scope.get("source_ids") or []),
        allowed_region_ids=set(scope.get("region_ids") or []))
    packet, _redactions = redact_tree(packet)
    return packet


def main() -> None:
    calls = []
    provider = FakeModelProvider(
        lambda req: calls.append(req) or proposal_from_packet(req))
    with CaseDir() as case:
        svc = make_service(provider)
        set_mode(svc, "assisted")
        result = svc.batches.import_eml_bytes(
            kit_mail_with_long_cell(LONG_VALUE),
            filename="kit.eml", actor="auditor")
        batch_id = result["batch"]["id"]
        plan = result["plan"]
        key = result["preview"]["candidates"][0]["candidate_id"]

        resolved = svc.model_jobs.authorized_scope_for_candidate(
            batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key)
        server_regions = len(resolved["scope"].get("region_ids") or [])
        server_sources = len(resolved["scope"].get("source_ids") or [])
        before = _counts(svc, batch_id)

        route_action = "unknown"
        submit_error = None
        submit_error_type = None
        submit_error_module = None
        route = None
        submit_executed = True
        try:
            route = svc.model_jobs.route_candidate(
                batch_id=batch_id, candidate_key=key, actor="auditor")
        except Exception as exc:
            route_action = "error"
            submit_error = f"{type(exc).__name__}: {exc}"[:300]
            submit_error_type = type(exc).__name__
            submit_error_module = type(exc).__module__
        else:
            route_action = str(route.get("action") or "unknown")
        jobs_after_route = svc.db.scalar("SELECT COUNT(*) FROM model_jobs")
        submit_jobs_added = jobs_after_route - before["model_jobs"]

        pre_submit_packet_complete = None
        pre_submit_incomplete_reasons: list = []
        pre_submit_trimmed_value = None
        if route_action == "error":
            pre_packet = _pre_submit_packet(svc, resolved)
            pre_submit_packet_complete = bool(pre_packet.get("complete"))
            pre_submit_incomplete_reasons = list(
                pre_packet.get("incomplete_reasons") or [])
            pre_submit_trimmed_value = _trimmed_in_packet(pre_packet)

        job: dict = {}
        packet: dict = {}
        pump_executed = False
        pump_error = None
        pump_error_type = None
        pump_error_module = None
        record_outcome = "not_reached"
        record_reject_reasons: list = []
        record_rejection_event = False
        stage_executed = False
        stage_error = None
        stage_error_type = None
        stage_error_module = None
        stage_created = False
        confirm_executed = False
        confirm_error = None
        confirm_error_type = None
        confirm_error_module = None
        confirm_adopted = False
        process_status = None
        process_error = None
        proposal_id = None

        if route_action == "suggested" and route \
                and route.get("job_id"):
            job = svc.model_jobs.get(route["job_id"])
            packet = job.get("input") or {}
            pump_executed = True
            try:
                svc.model_jobs.pump(owner="auditor")
            except Exception as exc:
                pump_error = f"{type(exc).__name__}: {exc}"[:300]
                pump_error_type = type(exc).__name__
                pump_error_module = type(exc).__module__
                record_outcome = "pump_error"
            else:
                job = svc.model_jobs.get(route["job_id"])
                record_outcome = {
                    "recorded": "recorded",
                    "rejected": "rejected_service",
                }.get(str(job.get("suggestion_status")), "not_reached")
                record_reject_reasons = list(job.get("reject_reasons") or [])
                record_rejection_event = svc.db.scalar(
                    "SELECT COUNT(*) FROM model_job_events WHERE "
                    "job_id = ? AND action = 'suggestion_rejected'",
                    (job["id"],)) > 0

            proposal_id = job.get("proposal_id")
            if job.get("suggestion_status") == "recorded" and proposal_id:
                stage_executed = True
                staged = None
                try:
                    staged = svc.mapping_confirm.stage_proposal(
                        proposal_id, batch_id=batch_id,
                        plan_id=str(plan["id"]), candidate_key=key,
                        actor="operator-1", reason="审核用 staging")
                except Exception as exc:
                    stage_error = f"{type(exc).__name__}: {exc}"[:300]
                    stage_error_type = type(exc).__name__
                    stage_error_module = type(exc).__module__
                row = svc.proposal_store.get_proposal(proposal_id)
                stage_created = bool(
                    staged is not None
                    or (row or {}).get("staged_context") is not None)

                if stage_created:
                    confirm_executed = True
                    confirmed = None
                    try:
                        confirmed = svc.batches.confirm_and_create(
                            batch_id, plan_id=str(plan["id"]),
                            fingerprint=str(plan["source_fingerprint"]),
                            selected=[key], exclusions={},
                            actor="confirmer",
                            staged_proposals={key: proposal_id})
                    except Exception as exc:
                        confirm_error = f"{type(exc).__name__}: {exc}"[:300]
                        confirm_error_type = type(exc).__name__
                        confirm_error_module = type(exc).__module__
                    row = svc.proposal_store.get_proposal(proposal_id)
                    confirm_adopted = bool(
                        (row or {}).get("status") == "adopted"
                        or (confirmed or {}).get("tasks"))
                    if confirmed and confirmed.get("tasks"):
                        from cater.app.confirmed_input import (
                            build_confirmed_request)
                        from test_mapping_freeze import (
                            DESTINATION, _machine_references)
                        task_id = confirmed["tasks"][0]["task_id"]
                        try:
                            verification = svc.batches.verify_batch_task_snapshot(
                                task_id)
                            snap_dir = Path(verification["snapshot_path"])
                            snapshot = json.loads(
                                (snap_dir / "snapshot.json").read_text(
                                    encoding="utf-8"))
                            request = build_confirmed_request(
                                snapshot, snapshot_path=str(snap_dir),
                                task_id=task_id, destination=DESTINATION,
                                references=_machine_references(),
                                output_dir=case.path / "outputs")
                            response = process_job(request)
                            process_status = response["status"]
                        except Exception as exc:
                            process_error = (
                                f"{type(exc).__name__}: {exc}"[:300])

        # 完整输入对照：同一服务、正常 kit；只 route，不 pump provider。
        control_submit_executed = True
        control_submit_accepted = False
        control_route_action = "unknown"
        control_packet_complete = None
        control_submit_error = None
        control_submit_error_type = None
        control_submit_error_module = None
        try:
            control_batch, control_plan, control_key = import_kit(svc)
            control_route = svc.model_jobs.route_candidate(
                batch_id=control_batch, candidate_key=control_key,
                actor="auditor")
        except Exception as exc:
            control_route_action = "error"
            control_submit_error = f"{type(exc).__name__}: {exc}"[:300]
            control_submit_error_type = type(exc).__name__
            control_submit_error_module = type(exc).__module__
        else:
            control_route_action = str(control_route.get("action") or "unknown")
            if control_route_action == "suggested" \
                    and control_route.get("job_id"):
                control_submit_accepted = True
                control_job = svc.model_jobs.get(control_route["job_id"])
                control_packet_complete = bool(
                    (control_job.get("input") or {}).get("complete"))

        after = _counts(svc, batch_id)
        job = svc.model_jobs.get(route["job_id"]) \
            if route and route.get("job_id") else job
        suggestion_status = str(job.get("suggestion_status") or "none")
        packet_complete = (packet.get("complete")
                           if route_action == "suggested" else None)
        job_input_complete = (job.get("input_complete")
                              if route_action == "suggested" else None)
        trimmed = (_trimmed_in_packet(packet)
                   if route_action == "suggested" else None)
        proposals_added = (after["mapping_proposals"]
                           - before["mapping_proposals"])
        expected_proposals = 1 if suggestion_status == "recorded" else 0
        expected_tasks = 1 if confirm_adopted else 0
        zero_write = (
            proposals_added == expected_proposals
            and (after["batch_tasks"] - before["batch_tasks"]) == expected_tasks
            and after["mapping_rules"] == before["mapping_rules"])
        chain_completed = bool(
            suggestion_status == "recorded" and stage_created
            and confirm_adopted and process_status == "ready")
        verdict(
            "ADV-2", api_context="route_candidate → pump → record_suggestion "
            "→ stage_proposal → confirm_and_create --staged → process_job"
            "（ai.mode=assisted；合法本票链）",
            route_action=route_action,
            packet_complete=packet_complete,
            packet_incomplete_reasons=(
                list(packet.get("incomplete_reasons") or [])
                if route_action == "suggested" else []),
            job_input_complete=job_input_complete,
            trimmed_value_in_packet=trimmed,
            suggestion_status=suggestion_status,
            submit_executed=submit_executed,
            submit_error=submit_error,
            submit_error_type=submit_error_type,
            submit_error_module=submit_error_module,
            pump_executed=pump_executed,
            pump_error=pump_error,
            pump_error_type=pump_error_type,
            pump_error_module=pump_error_module,
            record_outcome=record_outcome,
            record_reject_reasons=record_reject_reasons,
            record_rejection_event=record_rejection_event,
            stage_executed=stage_executed,
            stage_error=stage_error,
            stage_error_type=stage_error_type,
            stage_error_module=stage_error_module,
            confirm_executed=confirm_executed,
            confirm_error=confirm_error,
            confirm_error_type=confirm_error_type,
            confirm_error_module=confirm_error_module,
            stage_created=stage_created,
            confirm_adopted=confirm_adopted,
            chain_completed_despite_incomplete_packet=chain_completed,
            process_status=process_status,
            server_derived_region_count=server_regions,
            server_derived_source_count=server_sources,
            submit_jobs_added=submit_jobs_added,
            pre_submit_packet_complete=pre_submit_packet_complete,
            pre_submit_incomplete_reasons=pre_submit_incomplete_reasons,
            pre_submit_trimmed_value=pre_submit_trimmed_value,
            control_submit_executed=control_submit_executed,
            control_submit_accepted=control_submit_accepted,
            control_route_action=control_route_action,
            control_packet_complete=control_packet_complete,
            control_submit_error=control_submit_error,
            control_submit_error_type=control_submit_error_type,
            control_submit_error_module=control_submit_error_module,
            provider_calls_total=len(calls),
            proposals_added=proposals_added,
            zero_unauthorized_write=zero_write,
            expected_rejection_classes=EXPECTED,
            state_before=before,
            state_after=after,
            process_error=process_error,
            expected="闭包不全（complete=False/input_complete=0）的作业"
                     "不得进入可采用链；submit/record/stage/confirm 任一"
                     "真实业务拒绝且零采用/交付；完整输入对照不得被拒",
            actual=("全链通过并实际产出"
                    if chain_completed else
                    "采用链在 %s 处阻断" % (
                        "submit" if route_action == "error" else
                        "record" if record_outcome == "rejected_service"
                        else "stage" if stage_error else
                        "confirm" if confirm_error else "未知")),
            severity="medium" if chain_completed else "none",
        )
        svc.close()


if __name__ == "__main__":
    main()
