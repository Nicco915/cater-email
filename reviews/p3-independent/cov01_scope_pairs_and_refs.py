"""COV 覆盖/对抗核对（v5，实际 P3 2925cef 公开 ID-only API）。

COV-1 同文件异 region / 跨资产 sheet 笛卡尔积
  - 1a 单元级（无业务 mock）：假 bundle 双 source 同名 sheet，
    候选只授权 shaA → 断言 shaB 的 region 不进票域（成对授权）。
  - 1b 应用级：真实双 sheet 工作簿（Invoice 哨兵 A / TicketB 哨兵 B）；
    **持久化 plan 的候选授权对由测试 fixture seed 收窄**（服务端权威
    seed，production authorized_ticket_scope 未改），再走当前 public
    ID-only `submit_document_understanding(batch_id, plan_id,
    candidate_key, actor)` → pump。票域外 TicketB 不进 packet/不到
    provider；不再使用 caller 改 candidate 副本或传白名单。

COV-2 直接 evidence/question/link 引用绕范围（TicketB 真实在 bundle
  中但不在服务端 plan 票域）
  - 2a 顶层 evidence_refs / 问题 evidence_refs 指向 TicketB 真实
    evidence_id → public ID-only submit → pump，complete 期闭包拒绝，
    零提案。
  - 2b identity_link / exclusion region 指向 TicketB → 同一 public ID
    链 + 服务端派生 bundle/scope 的真实 validate_mapping/闭包核对；
    实现已修 complete 闭包时同时记录两层，不再坚持旧不对称假设。

所有 case 在独立进程内顺序执行；单 case 异常被隔离为 FAIL verdict，
不吞后续 case，也不静默缺失（run_audit 仍按 rc/缺 case/重复 case 判
ERROR）。
"""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (CaseDir, import_two_sheet_kit, make_service,
                     out_of_scope_ref, proposal_from_packet,
                     seed_persisted_plan_regions, set_mode, verdict)

from cater.core.mapping import authorized_ticket_scope, validate_mapping
from cater.core.model.minimize import minimize_bundle, packet_closure
from cater.core.model.output import check_evidence_closure
from cater.core.model.provider import FakeModelProvider

SENTINEL_A = "COV-SENTINEL-SHEET-A"
SENTINEL_B = "COV-SENTINEL-SHEET-B"
KEEP_SHEETS = {"Invoice", "Packing list"}


def _counts(svc, batch_id: str) -> dict:
    return {
        "mapping_proposals": svc.db.scalar(
            "SELECT COUNT(*) FROM mapping_proposals"),
        "batch_tasks": svc.db.scalar(
            "SELECT COUNT(*) FROM batch_tasks WHERE batch_id = ?",
            (batch_id,)),
        "mapping_rules": svc.db.scalar("SELECT COUNT(*) FROM mapping_rules"),
    }


def _submit_supported(svc, batch_id: str, plan: dict, key: str):
    """当前 public ID-only 应用绑定入口；bundle/scope 由服务端推导。"""
    return svc.model_jobs.submit_document_understanding(
        batch_id=batch_id, plan_id=str(plan["id"]),
        candidate_key=key, actor="auditor")


def cov1a_pair_unit():
    """成对授权单元核对：同名 sheet 跨资产不得笛卡尔扩张。"""
    def src(sid, sha):
        return types.SimpleNamespace(source_id=sid, sha256=sha)

    def reg(rid, sid, sheet):
        return types.SimpleNamespace(
            region_id=rid, source_id=sid, kind="sheet",
            locator={"sheet": sheet})

    sha_a = "aa" * 32
    sha_b = "bb" * 32
    bundle = types.SimpleNamespace(sources=[src("src_a", sha_a),
                                            src("src_b", sha_b)],
                                   regions=[reg("reg_a", "src_a", "Data"),
                                            reg("reg_b", "src_b", "Data")])
    candidate = {"source_refs": [{"sha256": sha_a,
                                  "regions": [{"sheet": "Data"}]}]}
    scope = authorized_ticket_scope(bundle, candidate)
    ok = scope["region_ids"] == ["reg_a"] and scope["source_ids"] == ["src_a"]
    verdict("COV-1A", level="unit",
            candidate_pairs={sha_a: ["Data"]},
            authorized_region_ids=scope["region_ids"],
            authorized_source_ids=scope["source_ids"],
            cross_asset_region_excluded=("reg_b" not in scope["region_ids"]),
            pass_fail="pass" if ok else "FAIL",
            note="成对 (sha,sheet) 授权：未授权资产的同名 sheet 未进票域")


def cov1b_app_level():
    """应用级：服务端 plan 票域的 packet/provider 不含 TicketB。"""
    calls = []

    def handler(req):
        calls.append(req)
        return proposal_from_packet(req)

    with CaseDir():
        svc = make_service(FakeModelProvider(handler))
        set_mode(svc, "assisted")
        batch_id, plan, key = import_two_sheet_kit(
            svc, SENTINEL_A, SENTINEL_B)
        seed = seed_persisted_plan_regions(
            svc, plan, key, keep_sheets=KEEP_SHEETS)
        resolved = svc.model_jobs.authorized_scope_for_candidate(
            batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key)
        scope = resolved["scope"]
        oos = out_of_scope_ref(resolved["bundle"], scope, "TicketB")
        if not oos:
            raise AssertionError("缺票域外 TicketB region")
        before = _counts(svc, batch_id)

        job = _submit_supported(svc, batch_id, plan, key)
        svc.model_jobs.pump(owner="auditor")
        done = svc.model_jobs.get(job["id"])
        packet = done.get("input") or {}
        packet_text = json.dumps(packet, ensure_ascii=False)
        provider_text = [json.dumps(c.input, ensure_ascii=False)
                         for c in calls]
        after = _counts(svc, batch_id)
        packet_sheets = sorted({
            str((r.get("locator") or {}).get("sheet") or "")
            for r in packet.get("regions", [])})
        proposals_added = (after["mapping_proposals"]
                           - before["mapping_proposals"])
        tasks_added = after["batch_tasks"] - before["batch_tasks"]
        rules_unchanged = after["mapping_rules"] == before["mapping_rules"]
        ok = bool(
            done["status"] == "succeeded"
            and done["suggestion_status"] == "recorded"
            and done.get("proposal_id")
            and len(scope.get("source_ids") or []) >= 1
            and len(scope.get("region_ids") or []) >= 1
            and SENTINEL_A in packet_text
            and SENTINEL_B not in packet_text
            and not any(SENTINEL_B in text for text in provider_text)
            and len(calls) == 1
            and set(packet_sheets) <= KEEP_SHEETS
            and proposals_added == 1
            and tasks_added == 0 and rules_unchanged)
        verdict(
            "COV-1B", level="app", scope_seed=seed,
            authorized_region_ids=scope.get("region_ids"),
            authorized_source_ids=scope.get("source_ids"),
            oos_region=oos["region_id"], oos_sheet=oos["sheet"],
            packet_sheets=packet_sheets,
            sentinel_a_in_packet=SENTINEL_A in packet_text,
            sentinel_b_in_packet=SENTINEL_B in packet_text,
            sentinel_b_reached_provider=any(SENTINEL_B in t
                                            for t in provider_text),
            provider_calls=len(calls),
            proposals_added=proposals_added,
            tasks_added=tasks_added,
            rules_unchanged=rules_unchanged,
            pass_fail="pass" if ok else "FAIL",
            note="同文件异 region：持久 plan 服务端授权对 seed 后，public "
                 "ID-only submit 的 packet/provider 不含 TicketB；"
                 "caller 未传 bundle/白名单")


def cov2a_direct_evidence_question_refs():
    """顶层/问题 evidence_refs 越界 → 端到端 complete 期闭包拒绝。"""
    calls = []
    oos: dict = {}

    def handler(req):
        calls.append(req)
        return proposal_from_packet(req, extra={
            "evidence_refs": [oos["evidence_id"]],
            "unresolved_questions": [
                {"question": "越界问题引用",
                 "evidence_refs": [oos["evidence_id"]]}],
        })

    with CaseDir():
        svc = make_service(FakeModelProvider(handler))
        set_mode(svc, "assisted")
        batch_id, plan, key = import_two_sheet_kit(
            svc, SENTINEL_A, SENTINEL_B)
        seed = seed_persisted_plan_regions(
            svc, plan, key, keep_sheets=KEEP_SHEETS)
        resolved = svc.model_jobs.authorized_scope_for_candidate(
            batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key)
        oos = out_of_scope_ref(resolved["bundle"], resolved["scope"], "TicketB")
        if not oos:
            raise AssertionError("缺票域外 TicketB evidence")
        before = _counts(svc, batch_id)

        job = _submit_supported(svc, batch_id, plan, key)
        svc.model_jobs.pump(owner="auditor")
        done = svc.model_jobs.get(job["id"])
        after = _counts(svc, batch_id)
        proposals_added = (after["mapping_proposals"]
                           - before["mapping_proposals"])
        rejected = done["suggestion_status"] == "rejected"
        ok = rejected and proposals_added == 0 and len(calls) == 1
        verdict(
            "COV-2A", level="app-e2e", scope_seed=seed,
            oos_region=oos["region_id"],
            oos_evidence=oos["evidence_id"],
            job_status=done["status"],
            suggestion_status=done["suggestion_status"],
            reject_reasons=done.get("reject_reasons"),
            proposals_added=proposals_added,
            provider_calls=len(calls),
            observed_reject=("业务拒绝（complete 期闭包校验，防线生效）"
                             if rejected else "未拒绝——防线缺失"),
            pass_fail="pass" if ok else "FAIL",
            note="public ID-only submit 后，provider 返回越界 evidence_refs；"
                 "complete 期闭包拒绝且零提案")


def cov2b_link_and_exclusion_regions():
    """identity_link/exclusion region 越界：complete/record 双层核对。"""
    calls = []
    oos: dict = {}

    def handler(req):
        calls.append(req)
        payload = proposal_from_packet(req)
        payload["identity_links"] = [{
            "left": {"field": "part_code", "region": oos["region_id"]},
            "right": {"field": "part_code",
                      "region": payload["field_mappings"][0]["op"]["region"]},
        }]
        payload["exclusions"] = [{"region": oos["region_id"], "rows": [1],
                                  "reason": "越界排除声明"}]
        return payload

    with CaseDir():
        svc = make_service(FakeModelProvider(handler))
        set_mode(svc, "assisted")
        batch_id, plan, key = import_two_sheet_kit(
            svc, SENTINEL_A, SENTINEL_B)
        seed = seed_persisted_plan_regions(
            svc, plan, key, keep_sheets=KEEP_SHEETS)
        resolved = svc.model_jobs.authorized_scope_for_candidate(
            batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key)
        bundle = resolved["bundle"]
        scope = resolved["scope"]
        oos = out_of_scope_ref(bundle, scope, "TicketB")
        if not oos:
            raise AssertionError("缺票域外 TicketB region")
        before = _counts(svc, batch_id)

        # 端到端：public ID-only submit → 真实 provider 输出 → pump。
        job = _submit_supported(svc, batch_id, plan, key)
        svc.model_jobs.pump(owner="auditor")
        done = svc.model_jobs.get(job["id"])
        after = _counts(svc, batch_id)
        proposals_added = (after["mapping_proposals"]
                           - before["mapping_proposals"])
        rejected = done["suggestion_status"] == "rejected"

        # 独立层级：用服务端派生 packet/bundle/scope 复核 complete 与
        # record 两线（不 mock validator；不传 caller 白名单）。
        packet = minimize_bundle(
            bundle, allowed_source_ids=set(scope.get("source_ids") or []),
            allowed_region_ids=set(scope.get("region_ids") or []))
        closure = packet_closure(packet)
        payload = proposal_from_packet(types.SimpleNamespace(
            input=packet,
            constraints={"bundle_id": packet["bundle_id"],
                         "bundle_digest": packet["bundle_digest"]}))
        payload["identity_links"] = [{
            "left": {"field": "part_code", "region": oos["region_id"]},
            "right": {"field": "part_code",
                      "region": payload["field_mappings"][0]["op"]["region"]},
        }]
        payload["exclusions"] = [{"region": oos["region_id"], "rows": [1],
                                  "reason": "越界排除声明"}]
        complete_misses = check_evidence_closure(
            payload, evidence_ids=closure["evidence_ids"],
            region_ids=closure["region_ids"],
            source_ids=closure["source_ids"])
        validation = validate_mapping(bundle, payload, trusted_scope=scope)
        trusted = next(c for c in validation.checks
                       if c.rule_id == "TRUSTED_SCOPE")
        record_rejects = bool(
            trusted.status == "fail"
            and any(oos["region_id"] in str(item)
                    for item in (trusted.observed or [])))
        ok = bool(rejected and proposals_added == 0 and len(calls) == 1
                  and (bool(complete_misses) or record_rejects))
        verdict(
            "COV-2B", level="app+unit", scope_seed=seed,
            oos_region=oos["region_id"],
            complete_line_catches_link_exclusion=bool(complete_misses),
            complete_line_miss_count=len(complete_misses),
            complete_line_misses=complete_misses,
            record_line_trusted_scope=trusted.status,
            record_line_observed=trusted.observed,
            job_status=done["status"],
            suggestion_status=done["suggestion_status"],
            reject_reasons=done.get("reject_reasons"),
            proposals_added=proposals_added,
            provider_calls=len(calls),
            pass_fail="pass" if ok else "FAIL",
            note="public ID-only 链路 + 服务端派生闭包：link/exclusion 越界"
                 "被 complete 闭包和/或 record TRUSTED_SCOPE 拦截，零提案；"
                 "不再坚持旧 complete 不对称假设")


def _safe_case(case_id: str, fn) -> None:
    """单 case 隔离：异常→FAIL verdict，后续 case 继续、不静默缺失。"""
    try:
        fn()
    except Exception as exc:
        verdict(
            case_id, pass_fail="FAIL",
            case_error=f"{type(exc).__name__}: {exc}"[:300],
            case_error_type=type(exc).__name__,
            case_error_module=type(exc).__module__,
            note="case 在独立进程内被隔离为 FAIL；后续 case 继续执行")


if __name__ == "__main__":
    _safe_case("COV-1A", cov1a_pair_unit)
    _safe_case("COV-1B", cov1b_app_level)
    _safe_case("COV-2A", cov2a_direct_evidence_question_refs)
    _safe_case("COV-2B", cov2b_link_and_exclusion_regions)
