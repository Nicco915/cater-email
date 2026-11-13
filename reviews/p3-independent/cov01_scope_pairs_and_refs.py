"""COV 覆盖/对抗核对：协调者点名的票域焦点在本 base commit 的实测结论
（用于「明确覆盖/限制」，避免以测试数量宣称正确）。

COV-1 同文件异 region / 跨资产 sheet 笛卡尔积
  - 1a 单元级（无业务 mock）：假 bundle 双 source 同名 sheet，
    候选只授权 shaA → 断言 shaB 的 region 不进票域（成对授权）。
  - 1b 应用级：双 sheet 工作簿（SentinelA/SentinelB），服务端推导
    票域 → minimize packet 与 provider 调用中均无 SentinelB。

COV-2 直接 evidence/question/link 引用绕范围（票域=工作区域，TicketB
  在 bundle 中但不在票域——用收窄候选复现「同文件异票 region」边界）
  - 2a 顶层 evidence_refs / 问题 evidence_refs 指向 TicketB 真实
    evidence_id → 端到端 complete 期闭包校验拒绝（零登记）。
  - 2b identity_link / exclusion 的 region 指向 TicketB（complete
    期闭包不查这两类）→ record 期 TRUSTED_SCOPE 拒绝（零登记）。
    同时用 validate_mapping 直接演示该防线对两类引用的覆盖。

限制（写入报告，不算 P3 缺陷）：P2 preview 剖析器把检测到的所有
sheet（含无法识别的 sheet）都写进候选 regions —— 若一票工作簿夹带
别票 sheet 且剖析器都识别出来，服务端票域会一并授权；真正的同文件
异票隔离依赖 intake 候选归属（P2 范围）。P3 的成对授权/闭包/票域
验证在授权给定后未见绕过。
"""
from __future__ import annotations

import copy
import json
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (CaseDir, head, import_kit, make_service,
                     proposal_from_packet, set_mode, verdict)

from cater.core.mapping import authorized_ticket_scope, validate_mapping
from cater.core.model.minimize import (minimize_bundle, packet_closure)
from cater.core.model.output import check_evidence_closure
from cater.core.model.provider import FakeModelProvider

SENTINEL_A = "COV-SENTINEL-SHEET-A"
SENTINEL_B = "COV-SENTINEL-SHEET-B"


def import_kit_two_sheet(service):
    """kit 票 + 同文件 TicketB sheet（哨兵）；返回 (batch_id, plan, key,
    oos, narrow_candidate)：oos 为 TicketB 真实 reg_/ev_ id，
    narrow_candidate 为收窄掉 TicketB 授权的候选副本（同文件异票模拟）。"""
    import io as _io

    import openpyxl
    from helpers import make_mail
    from test_mapping_freeze import kit_workbook_bytes

    wb = openpyxl.load_workbook(_io.BytesIO(kit_workbook_bytes()))
    wb["Invoice"].cell(12, 20, SENTINEL_A)
    ws_b = wb.create_sheet("TicketB")
    ws_b.cell(1, 1, SENTINEL_B)
    buf = _io.BytesIO()
    wb.save(buf)
    mail = make_mail(sender="tester@example.com", subject="双sheet配件票",
                     text="见附件配件发票与箱单。",
                     attachments=(("two.xlsx", buf.getvalue()),))
    result = service.batches.import_eml_bytes(
        mail, filename="two.eml", actor="auditor")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    key = result["preview"]["candidates"][0]["candidate_id"]
    candidate = next(c for c in
                     json.loads(str(plan["preview_json"]))["candidates"]
                     if str(c.get("candidate_id")) == key)
    narrow = copy.deepcopy(candidate)
    for ref in narrow.get("source_refs") or []:
        ref["regions"] = [r for r in ref.get("regions") or []
                          if r.get("sheet") != "TicketB"]
    return batch_id, plan, key, candidate, narrow


def oos_refs(service, batch_id, plan, key, narrow):
    """按收窄候选推导票域，取 TicketB（票域外）真实 reg_/ev_ id。"""
    resolved = service.model_jobs.authorized_scope_for_candidate(
        batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key)
    bundle = resolved["bundle"]
    scope = authorized_ticket_scope(bundle, narrow)
    oos = {}
    for region in bundle.regions:
        if region.region_id in set(scope.get("region_ids") or []):
            continue
        if (region.locator or {}).get("sheet") == "TicketB":
            oos = {"region_id": region.region_id,
                   "source_id": region.source_id,
                   "evidence_id": region.cells[0].evidence_id}
    return bundle, scope, oos


def cov1a_pair_unit():
    """成对授权单元核对：同名 sheet 跨资产不得笛卡尔扩张。"""
    from cater.core.mapping import authorized_ticket_scope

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
    """应用级：服务端推导票域的 packet 与 provider 输入不含 TicketB。"""
    calls = []

    def handler(req):
        calls.append(req)
        return proposal_from_packet(req)

    with CaseDir():
        svc = make_service(FakeModelProvider(handler))
        set_mode(svc, "assisted")
        batch_id, plan, key, candidate, narrow = import_kit_two_sheet(svc)
        bundle, scope, oos = oos_refs(svc, batch_id, plan, key, narrow)
        assert oos, "TicketB 未进入证据 bundle"

        job = svc.model_jobs.submit_document_understanding(
            bundle=bundle, actor="auditor",
            batch_id=batch_id, plan_id=str(plan["id"]),
            plan_fingerprint=str(plan["source_fingerprint"]),
            plan_version=int(plan["version"]), candidate_key=key,
            allowed_source_ids=set(scope["source_ids"]),
            allowed_region_ids=set(scope["region_ids"]))
        svc.model_jobs.pump(owner="auditor")
        packet = svc.model_jobs.get(job["id"])["input"]
        packet_text = json.dumps(packet, ensure_ascii=False)
        provider_text = [json.dumps(c.input, ensure_ascii=False)
                         for c in calls]
        verdict("COV-1B", level="app",
                authorized_region_ids=scope["region_ids"],
                oos_region=oos["region_id"],
                packet_sheets=sorted({(r.get("locator") or {}).get("sheet")
                                      for r in packet.get("regions", [])}),
                sentinel_a_in_packet=SENTINEL_A in packet_text,
                sentinel_b_in_packet=SENTINEL_B in packet_text,
                sentinel_b_reached_provider=any(SENTINEL_B in t
                                                for t in provider_text),
                pass_fail="pass" if (SENTINEL_A in packet_text
                                     and SENTINEL_B not in packet_text
                                     and not any(SENTINEL_B in t
                                                 for t in provider_text))
                else "FAIL",
                note="同文件异 region：票域外 sheet 内容未进 packet 也未到 "
                     "provider（P3 授权路径）；候选授权归属本身见限制说明")
        svc.close()


def cov2a_direct_evidence_question_refs():
    """顶层/问题 evidence_refs 越界 → 端到端 complete 期闭包拒绝。"""
    calls = []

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
        batch_id, plan, key, candidate, narrow = import_kit_two_sheet(svc)
        bundle, scope, oos = oos_refs(svc, batch_id, plan, key, narrow)
        assert oos, "缺票域外 TicketB"

        job = svc.model_jobs.submit_document_understanding(
            bundle=bundle, actor="auditor",
            batch_id=batch_id, plan_id=str(plan["id"]),
            plan_fingerprint=str(plan["source_fingerprint"]),
            plan_version=int(plan["version"]), candidate_key=key,
            allowed_source_ids=set(scope["source_ids"]),
            allowed_region_ids=set(scope["region_ids"]))
        svc.model_jobs.pump(owner="auditor")
        job = svc.model_jobs.get(job["id"])
        rejected = job["suggestion_status"] == "rejected"
        verdict("COV-2A", level="app-e2e",
                oos_region=oos["region_id"], oos_evidence=oos["evidence_id"],
                job_status=job["status"],
                suggestion_status=job["suggestion_status"],
                reject_reasons=job.get("reject_reasons"),
                proposals_added=svc.db.scalar(
                    "SELECT COUNT(*) FROM mapping_proposals"),
                observed_reject=("业务拒绝（complete 期闭包校验，防线生效）"
                                 if rejected else "未拒绝——防线缺失"),
                pass_fail="pass" if (rejected and svc.db.scalar(
                    "SELECT COUNT(*) FROM mapping_proposals") == 0)
                else "FAIL")
        svc.close()


def cov2b_link_and_exclusion_regions():
    """identity_link/exclusion region 越界：complete 期不查 → record 期
    TRUSTED_SCOPE 拒绝；并用 validate_mapping 直接演示两类引用覆盖。"""
    with CaseDir():
        svc = make_service(FakeModelProvider(
            lambda req: proposal_from_packet(req)))
        set_mode(svc, "assisted")
        batch_id, plan, key, candidate, narrow = import_kit_two_sheet(svc)
        bundle, scope, oos = oos_refs(svc, batch_id, plan, key, narrow)
        assert oos, "缺票域外 TicketB"

        # complete 期闭包对 link/exclusion region 不查（已知不对称）：
        packet = minimize_bundle(
            bundle, allowed_source_ids=set(scope["source_ids"]),
            allowed_region_ids=set(scope["region_ids"]))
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
        complete_line_misses = check_evidence_closure(
            payload, evidence_ids=closure["evidence_ids"],
            region_ids=closure["region_ids"],
            source_ids=closure["source_ids"])

        # record 期服务端重验证（TRUSTED_SCOPE 覆盖 touched_regions 全部
        # 引用路径 + 派生闭包）：
        result = validate_mapping(bundle, payload, trusted_scope=scope)
        trusted = next(c for c in result.checks if c.rule_id == "TRUSTED_SCOPE")
        record_line_rejects = trusted.status == "fail" and any(
            oos["region_id"] in str(p) for p in (trusted.observed or []))

        verdict("COV-2B", level="service",
                oos_region=oos["region_id"],
                complete_line_catches_link_exclusion=bool(complete_line_misses),
                complete_line_miss_count=len(complete_line_misses),
                record_line_trusted_scope="fail" if record_line_rejects
                else trusted.status,
                record_line_observed=trusted.observed,
                pass_fail="pass" if (not complete_line_misses
                                     and record_line_rejects) else "FAIL",
                note="逐字段闭环：link/exclusion 越界引用被 record 期"
                     " TRUSTED_SCOPE 拒绝（零登记）；complete 期闭包不查"
                     "这两类属纵深防御缺口但无端到端绕过")
        svc.close()


if __name__ == "__main__":
    cov1a_pair_unit()
    cov1b_app_level()
    cov2a_direct_evidence_question_refs()
    cov2b_link_and_exclusion_regions()
