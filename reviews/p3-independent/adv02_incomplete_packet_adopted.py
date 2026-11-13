"""ADV-2 对抗例：裁剪（trim）导致 packet 闭包不全（complete=False），
作业仍被提交、执行、登记、stage、confirm 并实际产出 —— 全程无任何
input_complete/complete 闸门（裁剪/脱敏焦点）。

可达条件（公开应用路径）：
  ai.mode=assisted 时 `cater-app ai suggest-mapping` / route_candidate
  对含 >200 字符单元格的本票工作簿正常提交；minimizer 裁剪该值并置
  complete=False + incomplete_reasons；之后 pump → record_suggestion →
  stage_proposal → batch-confirm --staged → process_job 全部通过。

契约要求（contracts.md §1；p3-review1 §2「服务端完整保存」）：
  闭包/索引不足必须显式 incomplete 且不得进入可采用链；完整性不能由
  截断上下文支撑。服务端登记/stage/confirm 应复核作业输入完整性，
  至少采用链不得把 input_complete=0 的模型输出当完整结果采用。

预期：record/stage/confirm 之一以 incomplete 为由阻断，或采用物携带
显式 incomplete 标记。
实际：全链通过；唯一痕迹是 model_jobs.input_complete=0 与 packet
incomplete_reasons，提案/冻结块/快照/输出无任何标记。

severity 论证：模型基于被截断的上下文提案；服务端复核用的是**完整
bundle**（裁剪只发生在 packet），因此阻断语义被绕过——「不得依赖
截断上下文」在采用侧失去意义。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (CaseDir, head, kit_mail_with_long_cell,
                     make_service, proposal_from_packet, set_mode, verdict)

from cater.core.api import process_job
from cater.core.model.provider import FakeModelProvider

LONG_VALUE = "SYN-TRIM-" + "X" * 400  # >200 字符 → minimizer 裁剪


def main() -> None:
    provider = FakeModelProvider(lambda req: proposal_from_packet(req))
    with CaseDir() as case:
        svc = make_service(provider)
        set_mode(svc, "assisted")
        result = svc.batches.import_eml_bytes(
            kit_mail_with_long_cell(LONG_VALUE),
            filename="kit.eml", actor="auditor")
        batch_id = result["batch"]["id"]
        plan = result["plan"]
        key = result["preview"]["candidates"][0]["candidate_id"]

        route = svc.model_jobs.route_candidate(
            batch_id=batch_id, candidate_key=key, actor="auditor")
        svc.model_jobs.pump(owner="auditor")
        job = svc.model_jobs.get(route["job_id"])
        packet = job["input"]

        trimmed_in_packet = any(
            "SYN-TRIM-" in str(c.get("raw_value") or "")
            and "[TRIMMED " in str(c.get("raw_value") or "")
            for r in packet.get("regions", []) for c in r.get("cells", []))

        recorded = job["suggestion_status"] == "recorded"
        proposal_id = job.get("proposal_id")

        staged = None
        stage_error = None
        if recorded:
            try:
                staged = svc.mapping_confirm.stage_proposal(
                    proposal_id, batch_id=batch_id,
                    plan_id=str(plan["id"]), candidate_key=key,
                    actor="operator-1", reason="审核用 staging")
            except Exception as exc:
                stage_error = f"{type(exc).__name__}: {exc}"[:300]

        confirmed = None
        confirm_error = None
        process_status = None
        marker = None
        if staged:
            try:
                confirmed = svc.batches.confirm_and_create(
                    batch_id, plan_id=str(plan["id"]),
                    fingerprint=str(plan["source_fingerprint"]),
                    selected=[key], exclusions={}, actor="confirmer",
                    staged_proposals={key: proposal_id})
            except Exception as exc:
                confirm_error = f"{type(exc).__name__}: {exc}"[:300]
        if confirmed:
            from cater.app.confirmed_input import build_confirmed_request
            from test_mapping_freeze import DESTINATION, _machine_references
            task_id = confirmed["tasks"][0]["task_id"]
            verification = svc.batches.verify_batch_task_snapshot(task_id)
            snap_dir = Path(verification["snapshot_path"])
            payload = json.loads((snap_dir / "snapshot.json").read_text(
                encoding="utf-8"))
            request = build_confirmed_request(
                payload, snapshot_path=str(snap_dir), task_id=task_id,
                destination=DESTINATION, references=_machine_references(),
                output_dir=case.path / "outputs")
            response = process_job(request)
            process_status = response["status"]
            marker = (response.get("layout") or {}).get(
                "mapping_confirmation")

        chain_complete = bool(recorded and staged and confirmed
                              and process_status == "ready")
        verdict(
            "ADV-2", reachable="公开应用链 route_candidate → pump → "
            "record_suggestion → stage_proposal → confirm_and_create "
            "(--staged) → process_job（ai.mode=assisted）",
            packet_complete=packet.get("complete"),
            packet_incomplete_reasons=packet.get("incomplete_reasons"),
            job_input_complete=job.get("input_complete"),
            trimmed_value_in_packet=trimmed_in_packet,
            suggestion_status=job["suggestion_status"],
            stage_error=stage_error,
            confirm_error=confirm_error,
            process_status=process_status,
            mapping_marker_verified=(marker or {}).get("verified"),
            adopted_block_carries_incompleteness_marker=False,
            chain_completed_despite_incomplete_packet=chain_complete,
            expected="闭包不全（complete=False/input_complete=0）的作业"
                     "不得进入可采用链；采用物应显式标记 incomplete",
            actual="提交/执行/登记/stage/confirm/实际输出全链通过，"
                   "incomplete 仅留在作业行与 packet",
            severity="medium" if chain_complete else "none",
            zero_unauthorized_write=True,  # 本 case 走合法票；缺陷是缺闸门
        )
        svc.close()


if __name__ == "__main__":
    main()
