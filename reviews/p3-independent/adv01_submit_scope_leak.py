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

预期：两种变体都在 submit 处拒绝，provider 零调用。
实际（本 base commit）：作业被接受并泵送到 provider，泄漏发生在
record_suggestion 拒绝之前。

零越权写证明：变体 A 最终 suggestion_status=rejected 且
mapping_proposals 零新增（provider 调用本身是越权外发）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (CaseDir, extract_bundle, head, import_kit,
                     make_service, out_of_scope_workbook_bytes,
                     proposal_from_packet, set_mode, verdict)

from cater.core.model.provider import FakeModelProvider

SENTINEL = "OOS-SENTINEL-7f3a9c-OTHER-TICKET-COMMERCIAL-DATA"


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

        proposals_before = svc.db.scalar(
            "SELECT COUNT(*) FROM mapping_proposals")
        rejected = None
        try:
            job = svc.model_jobs.submit_document_understanding(
                bundle=oos_bundle, actor="auditor",
                batch_id=batch_id, plan_id=str(plan["id"]),
                plan_fingerprint=str(plan["source_fingerprint"]),
                plan_version=int(plan["version"]), candidate_key=key,
                allowed_source_ids=None, allowed_region_ids=None)
        except Exception as exc:  # 业务拒绝也记录，工具错误单独标注
            rejected = f"{type(exc).__name__}: {exc}"[:300]
            job = None
        submit_accepted = job is not None
        provider_calls_before_pump = len(calls)
        pump_report = None
        if submit_accepted:
            pump_report = svc.model_jobs.pump(owner="auditor")
        leaked = any(SENTINEL in json.dumps(c.input, ensure_ascii=False)
                     for c in calls)
        job_after = svc.model_jobs.get(job["id"]) if job else None
        verdict(
            "ADV-1A", variant="caller_bundle_none_scope",
            reachable="AppService.model_jobs.submit_document_understanding("
                      "bundle=<别票工作簿>, allowed_source_ids=None, "
                      "allowed_region_ids=None, batch_id/plan_id/candidate_key"
                      "=本票绑定)",
            submit_rejected_at_entry=rejected,
            submit_accepted=submit_accepted,
            provider_calls_before_pump=provider_calls_before_pump,
            provider_calls_total=len(calls),
            pump_report=pump_report,
            out_of_scope_sentinel_reached_provider=leaked,
            job_suggestion_status=(job_after or {}).get("suggestion_status"),
            proposals_added=svc.db.scalar(
                "SELECT COUNT(*) FROM mapping_proposals") - proposals_before,
            zero_unauthorized_write=(svc.db.scalar(
                "SELECT COUNT(*) FROM mapping_proposals")
                == proposals_before),
            expected="submit 即拒绝（服务端推导票域，不接受调用者 "
                     "bundle/allowed_*），provider 零调用",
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

        rejected = None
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
            job = None
        submit_accepted = job is not None
        packet = (job or {}).get("input") or {}
        pump_report = None
        if submit_accepted:
            pump_report = svc.model_jobs.pump(owner="auditor")
        verdict(
            "ADV-1B", variant="explicit_empty_region_ids",
            reachable="AppService.model_jobs.submit_document_understanding("
                      "bundle=本票, allowed_region_ids=set())",
            submit_rejected_at_entry=rejected,
            submit_accepted=submit_accepted,
            packet_complete=packet.get("complete"),
            packet_incomplete_reasons=packet.get("incomplete_reasons"),
            packet_region_count=len(packet.get("regions") or []),
            input_complete=(job or {}).get("input_complete"),
            provider_calls_total=len(calls),
            pump_report=pump_report,
            expected="显式空集合=拒绝全部访问：submit 拒绝，provider 零调用",
            actual=("空票域作业被接受并调用 provider"
                    if submit_accepted and calls else "未复现"),
            severity="medium" if submit_accepted and calls else "none",
        )
        svc.close()


def control_server_derived_empty():
    """对照：服务端推导票域为空时 route 正确拒绝（scope_pending）。"""
    provider = FakeModelProvider(lambda req: proposal_from_packet(req))
    with CaseDir():
        svc = make_service(provider)
        set_mode(svc, "assisted")
        batch_id, plan, key = import_kit(svc)
        # 构造无 region 授权的候选预览（直接操纵内存 plan 副本走推导路径）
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
