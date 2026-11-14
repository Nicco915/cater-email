"""ADV-2 对抗例：裁剪（trim）导致 packet 闭包不全（complete=False），
作业仍被提交、执行、登记、stage、confirm 并实际产出 —— 全程无任何
input_complete/complete 闸门（裁剪/脱敏焦点）。

可达条件（公开应用路径）：
  ai.mode=assisted 时 `cater-app ai suggest-mapping` / route_candidate
  对含 >200 字符单元格的本票工作簿正常提交；minimizer 裁剪该值并置
  complete=False + incomplete_reasons；之后 pump → record_suggestion →
  stage_proposal → batch-confirm --staged → process_job。

契约要求（contracts.md §1；p3-review1 §2「服务端完整保存」）：
  闭包/索引不足必须显式 incomplete 且不得进入可采用链；完整性不能由
  截断上下文支撑。可在 submit / record / stage / confirm 任一合法点以
  真实业务异常阻断；仅授权外隐私排除（region_omitted/source_omitted）
  不得当作本票不完整而阻断。

v3 观测契约：记录 submit/pump/stage/confirm 各自真实异常类+模块、
record_suggestion 服务端拒绝留痕（status=rejected + reasons +
suggestion_rejected 事件）、采用/交付事实与前后状态计数。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (CaseDir, kit_mail_with_long_cell, make_service,
                     proposal_from_packet, set_mode, verdict)

from cater.core.api import process_job
from cater.core.model.provider import FakeModelProvider

LONG_VALUE = "SYN-TRIM-" + "X" * 400  # >200 字符 → minimizer 裁剪
EXPECTED = ["ModelJobError", "MappingConfirmationError", "ValidationError",
            "StateTransitionError"]


def _counts(svc, batch_id: str) -> dict:
    return {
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
        before = _counts(svc, batch_id)

        submit_error = None
        submit_error_type = None
        submit_error_module = None
        route = None
        submit_executed = True
        try:
            route = svc.model_jobs.route_candidate(
                batch_id=batch_id, candidate_key=key, actor="auditor")
        except Exception as exc:
            submit_error = f"{type(exc).__name__}: {exc}"[:300]
            submit_error_type = type(exc).__name__
            submit_error_module = type(exc).__module__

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

        if route:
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

        after = _counts(svc, batch_id)
        job = svc.model_jobs.get(route["job_id"]) if route else job
        suggestion_status = str(job.get("suggestion_status") or "none")
        packet_complete = (packet.get("complete")
                           if submit_error is None else None)
        job_input_complete = (job.get("input_complete")
                              if submit_error is None else None)
        trimmed = (_trimmed_in_packet(packet)
                   if submit_error is None else None)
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
            packet_complete=packet_complete,
            packet_incomplete_reasons=(
                list(packet.get("incomplete_reasons") or [])
                if submit_error is None else []),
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
            provider_calls_total=len(calls),
            proposals_added=proposals_added,
            zero_unauthorized_write=zero_write,
            expected_rejection_classes=EXPECTED,
            state_before=before,
            state_after=after,
            process_error=process_error,
            mapping_marker_verified=None,
            expected="闭包不全（complete=False/input_complete=0）的作业"
                     "不得进入可采用链；submit/record/stage/confirm 任一"
                     "真实业务拒绝且零采用/交付",
            actual=("全链通过并实际产出"
                    if chain_completed else
                    "采用链在 %s 处阻断" % (
                        "submit" if submit_error else
                        "record" if record_outcome == "rejected_service"
                        else "stage" if stage_error else
                        "confirm" if confirm_error else "未知")),
            severity="medium" if chain_completed else "none",
        )
        svc.close()


if __name__ == "__main__":
    main()
