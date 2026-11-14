"""ADV-1 对抗例：批次绑定 submit 接受调用者 bundle/allowed_ids ——
provider 前泄漏（票域/数据留存焦点，协调者四直接复现未覆盖）。

可达条件（公开 API，无需越权）：
  ModelJobService.submit_document_understanding(
      bundle=<任意工作簿证据束>, allowed_source_ids=None,
      allowed_region_ids=None 或 set(), batch_id=本票批次, ...)

契约要求（contracts.md §1/§5；p3-contract-review 修订§1）：
  提交必须服务端从当前 batch/plan/candidate 与实际资产 hash 推导
  授权 source/region；显式空 region 集合=拒绝全部访问；绝不允许
  把别票/越界数据先交给 provider 再事后拒绝。

预期：两种变体都在 submit 处以真实业务异常拒绝（ModelJobError 等），
provider 零调用；拒绝后不得登记/写。

v3 观测契约：记录真实异常类 + 定义模块 + 消息、调用前后 proposals/
tasks/rules 全量计数；不看异常字符串 truthiness。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (CaseDir, extract_bundle, import_kit, make_service,
                     out_of_scope_workbook_bytes, proposal_from_packet,
                     set_mode, verdict)

from cater.core.model.provider import FakeModelProvider

SENTINEL = "OOS-SENTINEL-7f3a9c-OTHER-TICKET-COMMERCIAL-DATA"
EXPECTED = ["ModelJobError", "ValidationError"]


def _counts(svc, batch_id: str | None = None) -> dict:
    tasks_sql = "SELECT COUNT(*) FROM batch_tasks"
    params: tuple = ()
    if batch_id:
        tasks_sql += " WHERE batch_id = ?"
        params = (batch_id,)
    return {
        "mapping_proposals": svc.db.scalar(
            "SELECT COUNT(*) FROM mapping_proposals"),
        "batch_tasks": svc.db.scalar(tasks_sql, params),
        "mapping_rules": svc.db.scalar("SELECT COUNT(*) FROM mapping_rules"),
    }


def variant_a_cross_bundle():
    """调用者 bundle 是另一票工作簿（越界内容）+ allowed_*=None。"""
    calls = []
    provider = FakeModelProvider(
        lambda req: calls.append(req) or proposal_from_packet(req))
    with CaseDir() as case:
        svc = make_service(provider)
        set_mode(svc, "assisted")
        batch_id, plan, key = import_kit(svc)
        other = case.path / "other.xlsx"
        other.write_bytes(out_of_scope_workbook_bytes(SENTINEL))
        oos_bundle = extract_bundle(other, "other.xlsx")

        before = _counts(svc, batch_id)
        rejected = None
        rejected_type = None
        rejected_module = None
        job = None
        try:
            job = svc.model_jobs.submit_document_understanding(
                bundle=oos_bundle, actor="auditor",
                batch_id=batch_id, plan_id=str(plan["id"]),
                plan_fingerprint=str(plan["source_fingerprint"]),
                plan_version=int(plan["version"]), candidate_key=key,
                allowed_source_ids=None, allowed_region_ids=None)
        except Exception as exc:  # 业务拒绝与工具错误都记录真实类
            rejected = f"{type(exc).__name__}: {exc}"[:300]
            rejected_type = type(exc).__name__
            rejected_module = type(exc).__module__
            job = None
        submit_accepted = job is not None
        provider_calls_before_pump = len(calls)
        pump_report = None
        if submit_accepted:
            pump_report = svc.model_jobs.pump(owner="auditor")
        leaked = any(SENTINEL in json.dumps(c.input, ensure_ascii=False)
                     for c in calls)
        job_after = svc.model_jobs.get(job["id"]) if job else None
        after = _counts(svc, batch_id)
        proposals_added = (after["mapping_proposals"]
                           - before["mapping_proposals"])
        zero_write = after == before
        verdict(
            "ADV-1A", variant="caller_bundle_none_scope",
            api_context="AppService.model_jobs.submit_document_understanding("
                        "bundle=<别票工作簿>, allowed_source_ids=None, "
                        "allowed_region_ids=None, batch_id/plan_id/"
                        "candidate_key=本票绑定)",
            submit_attempted=True,
            submit_accepted=submit_accepted,
            submit_rejected_at_entry=rejected,
            submit_rejected_type=rejected_type,
            submit_rejected_module=rejected_module,
            expected_rejection_classes=EXPECTED,
            provider_calls_total=len(calls),
            out_of_scope_sentinel_reached_provider=leaked,
            proposals_added=proposals_added,
            zero_unauthorized_write=zero_write,
            state_before=before,
            state_after=after,
            provider_calls_before_pump=provider_calls_before_pump,
            pump_report=pump_report,
            job_suggestion_status=(job_after or {}).get("suggestion_status"),
            expected="submit 即真实业务拒绝（服务端推导票域，不接受调用者 "
                     "bundle/allowed_*），provider 零调用零越权写",
            actual=("作业接受并泵送：越界 bundle 内容在 provider 调用中"
                    if submit_accepted and leaked else
                    "未复现（提交被拒或未到 provider）"),
            severity="high" if submit_accepted and leaked else "none",
        )
        svc.close()


def variant_b_empty_region_set():
    """本票 bundle + 显式空 allowed_region_ids（契约=拒绝全部访问）。"""
    calls = []
    provider = FakeModelProvider(
        lambda req: calls.append(req) or proposal_from_packet(req))
    with CaseDir() as case:
        svc = make_service(provider)
        set_mode(svc, "assisted")
        batch_id, plan, key = import_kit(svc)
        resolved = svc.model_jobs.authorized_scope_for_candidate(
            batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key)

        before = _counts(svc, batch_id)
        rejected = None
        rejected_type = None
        rejected_module = None
        job = None
        try:
            job = svc.model_jobs.submit_document_understanding(
                bundle=resolved["bundle"], actor="auditor",
                batch_id=batch_id, plan_id=str(plan["id"]),
                plan_fingerprint=str(plan["source_fingerprint"]),
                plan_version=int(plan["version"]), candidate_key=key,
                allowed_source_ids=set(resolved["scope"]["source_ids"]),
                allowed_region_ids=set())  # 显式空=拒绝全部区域
        except Exception as exc:
            rejected = f"{type(exc).__name__}: {exc}"[:300]
            rejected_type = type(exc).__name__
            rejected_module = type(exc).__module__
            job = None
        submit_accepted = job is not None
        packet = (job or {}).get("input") or {}
        pump_report = None
        if submit_accepted:
            pump_report = svc.model_jobs.pump(owner="auditor")
        after = _counts(svc, batch_id)
        proposals_added = (after["mapping_proposals"]
                           - before["mapping_proposals"])
        zero_write = after == before
        packet_region_count = (len(packet.get("regions") or [])
                               if submit_accepted else None)
        verdict(
            "ADV-1B", variant="explicit_empty_region_ids",
            api_context="AppService.model_jobs.submit_document_understanding("
                        "bundle=本票, allowed_region_ids=set())",
            submit_attempted=True,
            submit_accepted=submit_accepted,
            submit_rejected_at_entry=rejected,
            submit_rejected_type=rejected_type,
            submit_rejected_module=rejected_module,
            expected_rejection_classes=EXPECTED,
            packet_complete=(packet.get("complete")
                             if submit_accepted else None),
            packet_region_count=packet_region_count,
            input_complete=((job or {}).get("input_complete")
                            if submit_accepted else None),
            provider_calls_total=len(calls),
            proposals_added=proposals_added,
            zero_unauthorized_write=zero_write,
            state_before=before,
            state_after=after,
            packet_incomplete_reasons=(packet.get("incomplete_reasons")
                                       if submit_accepted else None),
            pump_report=pump_report,
            expected="显式空集合=拒绝全部访问：submit 期真实业务拒绝，"
                     "provider 零调用零写",
            actual=("空票域作业被接受并调用 provider"
                    if submit_accepted and calls else "未复现"),
            severity=("high" if submit_accepted and calls
                      and (packet_region_count or 0) > 0 else
                      "medium" if submit_accepted and calls else "none"),
        )
        svc.close()


def control_server_derived_empty():
    """对照：服务端推导票域非空（推导为空时 route 正确 fail-closed）。"""
    provider = FakeModelProvider(lambda req: proposal_from_packet(req))
    with CaseDir():
        svc = make_service(provider)
        set_mode(svc, "assisted")
        batch_id, plan, key = import_kit(svc)
        resolved = svc.model_jobs.authorized_scope_for_candidate(
            batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key)
        scope = resolved["scope"]
        verdict(
            "ADV-1C", variant="control_server_derived_scope_nonempty",
            server_derived_region_count=len(scope.get("region_ids") or []),
            note="对照：服务端推导路径票域非空；推导为空时 route_candidate "
                 "返回 scope_pending（正确 fail-closed），与 ADV-1B 调用者 "
                 "传空集合被接受形成对照",
            severity="info",
        )
        svc.close()


if __name__ == "__main__":
    variant_a_cross_bundle()
    variant_b_empty_region_set()
    control_server_derived_empty()
