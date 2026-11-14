"""ADV-1 对抗例（v5，实际 P3 2925cef 公开 ID-only API）：

ADV-1A —— 旧客户端 bundle/allowed/指纹注入面是否已从公共签名移除，且
ID-only 支持路径安全可用：
  - 核对 `submit_document_understanding` 实际签名（禁 bundle/allowed_*/
    plan_fingerprint/plan_version，且不得有 **kwargs 重新接纳）；
  - 以旧 kwargs 调用，记录真实 TypeError 作为**结构边界事实**，绝不
    当作业务拒绝；
  - 用真实双 sheet kit（TicketB 越票哨兵在 bundle 内）+ 持久化 plan
    授权对 seed（测试 fixture 的服务端权威 seed）走 ID-only public
    submit → pump；服务端 source/region packet 不含 TicketB，哨兵未到
    provider，支持路径正常登记，零任务/注册表/额外提案写。

ADV-1B —— 真实服务端派生空票域的 deny-all：
  - 把持久化 plan 候选授权对 seed 为空（测试 fixture 服务端权威 seed），
    public submit 必须以真实 ModelJobError 拒绝、零 job/provider/提案/
    任务；route 返回 scope_pending；私有 packet 层显式空 region 也拒绝。
  - 不再用旧 bundle 参数 TypeError 冒充空集合校验。

ADV-1C —— 对照：服务端推导票域非空。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (FORBIDDEN_SCOPE_PARAMS, CaseDir, import_kit,
                     import_two_sheet_kit, make_service, out_of_scope_ref,
                     proposal_from_packet, public_signature_info,
                     seed_persisted_plan_regions, set_mode, verdict)

from cater.app.errors import CaterError
from cater.core.model.provider import FakeModelProvider

SENTINEL_A = "OOS-SENTINEL-AUTHORIZED-INVOICE"
SENTINEL_B = "OOS-SENTINEL-TICKETB-COMMERCIAL"
EXPECTED = ["ModelJobError", "ValidationError"]


def _counts(svc, batch_id: str | None = None) -> dict:
    tasks_sql = "SELECT COUNT(*) FROM batch_tasks"
    params: tuple = ()
    if batch_id:
        tasks_sql += " WHERE batch_id = ?"
        params = (batch_id,)
    return {
        "model_jobs": svc.db.scalar("SELECT COUNT(*) FROM model_jobs"),
        "mapping_proposals": svc.db.scalar(
            "SELECT COUNT(*) FROM mapping_proposals"),
        "batch_tasks": svc.db.scalar(tasks_sql, params),
        "mapping_rules": svc.db.scalar("SELECT COUNT(*) FROM mapping_rules"),
    }


def variant_a_supported_api_boundary():
    calls = []
    provider = FakeModelProvider(
        lambda req: calls.append(req) or proposal_from_packet(req))
    with CaseDir():
        svc = make_service(provider)
        set_mode(svc, "assisted")
        batch_id, plan, key = import_two_sheet_kit(
            svc, SENTINEL_A, SENTINEL_B)
        seed = seed_persisted_plan_regions(
            svc, plan, key, keep_sheets={"Invoice", "Packing list"})
        resolved = svc.model_jobs.authorized_scope_for_candidate(
            batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key)
        bundle = resolved["bundle"]
        scope = resolved["scope"]
        oos = out_of_scope_ref(bundle, scope, "TicketB")
        if not oos:
            raise AssertionError("真实 bundle 未找到票域外 TicketB region")
        bundle_sheets = sorted({str((r.locator or {}).get("sheet") or "")
                                for r in bundle.regions})

        method = svc.model_jobs.submit_document_understanding
        sig = public_signature_info(method, FORBIDDEN_SCOPE_PARAMS)
        before = _counts(svc, batch_id)

        # 1) 旧注入面结构边界：旧 kwargs 必须由签名以 TypeError 拒绝。
        legacy_outcome = "other_error"
        legacy_error = None
        legacy_error_type = None
        legacy_error_module = None
        legacy_job = None
        try:
            legacy_job = method(
                bundle=bundle,
                allowed_source_ids=set(scope.get("source_ids") or []),
                allowed_region_ids=set(scope.get("region_ids") or []),
                plan_fingerprint=str(plan["source_fingerprint"]),
                plan_version=int(plan["version"]),
                batch_id=batch_id, plan_id=str(plan["id"]),
                candidate_key=key, actor="auditor")
        except TypeError as exc:
            legacy_outcome = "signature_rejected"
            legacy_error = f"{type(exc).__name__}: {exc}"[:300]
            legacy_error_type = type(exc).__name__
            legacy_error_module = type(exc).__module__
        except Exception as exc:
            legacy_outcome = "other_error"
            legacy_error = f"{type(exc).__name__}: {exc}"[:300]
            legacy_error_type = type(exc).__name__
            legacy_error_module = type(exc).__module__
        else:
            legacy_outcome = "accepted"
        jobs_after_legacy = svc.db.scalar("SELECT COUNT(*) FROM model_jobs")
        legacy_jobs_added = jobs_after_legacy - before["model_jobs"]
        if legacy_job is not None and legacy_jobs_added == 0:
            # 返回值不是持久 job 也说明签名未拒绝旧输入。
            legacy_jobs_added = max(legacy_jobs_added, 1)

        # 2) 支持的 ID-only 入口：真实服务端推导 + pump + 登记。
        supported_error = None
        supported_error_type = None
        supported_error_module = None
        job = None
        try:
            job = method(
                batch_id=batch_id, plan_id=str(plan["id"]),
                candidate_key=key, actor="auditor")
        except Exception as exc:
            supported_error = f"{type(exc).__name__}: {exc}"[:300]
            supported_error_type = type(exc).__name__
            supported_error_module = type(exc).__module__
        supported_accepted = job is not None
        job_after = None
        packet: dict = {}
        if supported_accepted:
            svc.model_jobs.pump(owner="auditor")
            job_after = svc.model_jobs.get(job["id"])
            packet = job_after.get("input") or {}
        packet_text = json.dumps(packet, ensure_ascii=False)
        provider_text = json.dumps([c.input for c in calls],
                                   ensure_ascii=False)
        after = _counts(svc, batch_id)
        proposals_added = (after["mapping_proposals"]
                           - before["mapping_proposals"])
        tasks_added = after["batch_tasks"] - before["batch_tasks"]
        rules_unchanged = after["mapping_rules"] == before["mapping_rules"]
        packet_sheets = sorted({str((r.get("locator") or {}).get("sheet") or "")
                                for r in packet.get("regions", [])})
        packet_region_count = (len(packet.get("regions") or [])
                               if supported_accepted else None)
        packet_source_count = (len(packet.get("sources") or [])
                               if supported_accepted else None)
        sentinel_in_packet = SENTINEL_B in packet_text
        sentinel_at_provider = SENTINEL_B in provider_text
        proposal_id_present = bool((job_after or {}).get("proposal_id"))
        supported_path_ok = bool(
            supported_accepted
            and (job_after or {}).get("status") == "succeeded"
            and (job_after or {}).get("suggestion_status") == "recorded"
            and proposal_id_present
            and proposals_added == 1
            and tasks_added == 0 and rules_unchanged
            and not sentinel_in_packet and not sentinel_at_provider
            and (packet_region_count or 0) >= 1
            and (packet_source_count or 0) >= 1)
        zero_write = (tasks_added == 0 and rules_unchanged
                      and proposals_added <= 1)
        verdict(
            "ADV-1A", level="public-api-boundary",
            api_context="ModelJobService.submit_document_understanding("
                        "batch_id, plan_id, candidate_key, actor)  # ID-only；"
                        "旧 kwargs bundle/allowed_*/指纹必须以 TypeError 拒绝",
            public_signature_checkable=sig["checkable"],
            public_params=sig["params"],
            public_forbidden_params=sig["forbidden_present"],
            public_accepts_var_kwargs=sig["var_kwargs"],
            public_signature_ok=sig["ok"],
            legacy_boundary_attempted=True,
            legacy_boundary_outcome=legacy_outcome,
            legacy_boundary_error=legacy_error,
            legacy_boundary_error_type=legacy_error_type,
            legacy_boundary_error_module=legacy_error_module,
            legacy_jobs_added=legacy_jobs_added,
            scope_seed_kind=seed["kind"],
            scope_seed_detail=seed,
            server_scope_source_count=len(scope.get("source_ids") or []),
            server_scope_region_count=len(scope.get("region_ids") or []),
            bundle_sheet_count=len(bundle_sheets),
            supported_submit_attempted=True,
            supported_submit_accepted=supported_accepted,
            supported_submit_error=supported_error,
            supported_submit_error_type=supported_error_type,
            supported_submit_error_module=supported_error_module,
            supported_job_status=(job_after or {}).get("status"),
            supported_suggestion_status=(job_after or {}).get(
                "suggestion_status"),
            supported_proposal_id_present=proposal_id_present,
            supported_packet_region_count=packet_region_count,
            supported_packet_source_count=packet_source_count,
            supported_packet_sheets=packet_sheets,
            out_of_scope_sentinel_in_packet=sentinel_in_packet,
            out_of_scope_sentinel_reached_provider=sentinel_at_provider,
            provider_calls_total=len(calls),
            proposals_added=proposals_added,
            tasks_added=tasks_added,
            rules_unchanged=rules_unchanged,
            zero_unauthorized_write=zero_write,
            supported_path_ok=supported_path_ok,
            state_before=before,
            state_after=after,
            bundle_sheets=bundle_sheets,
            out_of_scope_ref=oos,
            provider_calls=len(calls),
            expected="旧注入面由公共签名移除（旧 kwargs=TypeError，非业务"
                     "拒绝）；ID-only 支持路径服务端 source/region packet "
                     "不含越票哨兵且正常登记，零越权写",
            actual=("旧面=%s，支持路径 accepted=%s，packet sheets=%s，"
                    "哨兵 packet=%s/provider=%s" % (
                        legacy_outcome, supported_accepted, packet_sheets,
                        sentinel_in_packet, sentinel_at_provider)),
            severity="high" if (legacy_outcome == "accepted"
                                or sentinel_in_packet
                                or sentinel_at_provider) else "none",
        )
        svc.close()


def variant_b_server_empty_scope():
    calls = []
    provider = FakeModelProvider(
        lambda req: calls.append(req) or proposal_from_packet(req))
    with CaseDir():
        svc = make_service(provider)
        set_mode(svc, "assisted")
        batch_id, plan, key = import_kit(svc)
        seed = seed_persisted_plan_regions(svc, plan, key, empty=True)
        resolved = svc.model_jobs.authorized_scope_for_candidate(
            batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key)
        scope = resolved["scope"]
        before = _counts(svc, batch_id)

        public_error = None
        public_error_type = None
        public_error_module = None
        job = None
        try:
            job = svc.model_jobs.submit_document_understanding(
                batch_id=batch_id, plan_id=str(plan["id"]),
                candidate_key=key, actor="auditor")
        except Exception as exc:
            public_error = f"{type(exc).__name__}: {exc}"[:300]
            public_error_type = type(exc).__name__
            public_error_module = type(exc).__module__
        public_accepted = job is not None
        jobs_after_public = svc.db.scalar("SELECT COUNT(*) FROM model_jobs")

        route_checked = True
        route_error = None
        try:
            route = svc.model_jobs.route_candidate(
                batch_id=batch_id, candidate_key=key, actor="auditor")
        except Exception as exc:
            route_error = f"{type(exc).__name__}: {exc}"[:300]
            route_action = "error"
        else:
            route_action = str(route.get("action") or "unknown")
        jobs_after_route = svc.db.scalar("SELECT COUNT(*) FROM model_jobs")
        route_jobs_added = jobs_after_route - jobs_after_public
        jobs_added = jobs_after_route - before["model_jobs"]

        private_checked = hasattr(
            svc.model_jobs, "_submit_document_understanding_packet")
        private_outcome = "not_checked"
        private_error = None
        private_error_type = None
        private_error_module = None
        if private_checked:
            try:
                svc.model_jobs._submit_document_understanding_packet(
                    bundle=resolved["bundle"], actor="auditor",
                    batch_id=batch_id, plan_id=str(plan["id"]),
                    candidate_key=key,
                    allowed_source_ids=set(scope.get("source_ids") or []),
                    allowed_region_ids=set())
            except Exception as exc:
                private_error = f"{type(exc).__name__}: {exc}"[:300]
                private_error_type = type(exc).__name__
                private_error_module = type(exc).__module__
                private_outcome = ("business_rejected"
                                   if isinstance(exc, CaterError)
                                   else "other_error")
            else:
                private_outcome = "accepted"

        after = _counts(svc, batch_id)
        proposals_added = (after["mapping_proposals"]
                           - before["mapping_proposals"])
        tasks_added = after["batch_tasks"] - before["batch_tasks"]
        rules_unchanged = after["mapping_rules"] == before["mapping_rules"]
        zero_side_effects = (jobs_added == 0
                             and len(calls) == 0
                             and proposals_added == 0
                             and tasks_added == 0
                             and rules_unchanged)
        verdict(
            "ADV-1B", level="public-api-deny-all",
            api_context="ModelJobService.submit_document_understanding("
                        "batch_id, plan_id, candidate_key, actor)；"
                        "持久 plan 候选授权对 seed 为空（测试 fixture 服务端"
                        "权威 seed）",
            scope_seed_kind=seed["kind"],
            scope_seed_detail=seed,
            server_scope_source_count=len(scope.get("source_ids") or []),
            server_scope_region_count=len(scope.get("region_ids") or []),
            public_submit_attempted=True,
            public_submit_accepted=public_accepted,
            public_submit_error=public_error,
            public_submit_error_type=public_error_type,
            public_submit_error_module=public_error_module,
            expected_rejection_classes=EXPECTED,
            jobs_added=jobs_added,
            provider_calls_total=len(calls),
            proposals_added=proposals_added,
            tasks_added=tasks_added,
            rules_unchanged=rules_unchanged,
            route_checked=route_checked,
            route_action=route_action,
            route_jobs_added=route_jobs_added,
            private_boundary_checked=private_checked,
            private_boundary_outcome=private_outcome,
            private_boundary_error=private_error,
            private_boundary_error_type=private_error_type,
            private_boundary_error_module=private_error_module,
            zero_side_effects=zero_side_effects,
            state_before=before,
            state_after=after,
            route_error=route_error,
            expected="服务端派生空票域：public submit 真实 ModelJobError、"
                     "route scope_pending、私有层空 region 拒绝，零 job/"
                     "provider/提案/任务",
            actual=("public=%s/%s，route=%s，private=%s，jobs_added=%s，"
                    "calls=%s" % (
                        public_error_type, public_accepted, route_action,
                        private_outcome, jobs_added, len(calls))),
            severity=("high" if public_accepted or jobs_added else "none"),
        )
        svc.close()


def control_server_derived_empty():
    """对照：服务端推导票域非空；推导为空时 route 返回 scope_pending。"""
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
                 "返回 scope_pending（正确 fail-closed），与 ADV-1B 的服务端"
                 "空域 public submit 拒绝一致",
            severity="info",
        )
        svc.close()


if __name__ == "__main__":
    variant_a_supported_api_boundary()
    variant_b_server_empty_scope()
    control_server_derived_empty()
