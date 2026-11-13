"""ADV-3 对抗例：finalize_proposal 是公开采用旁路 —— 无 stage、无
票域复核、无 ai.mode 闸，可直接把模型登记的 pending 提案标记为
adopted（提案确认权威焦点，协调者四直接复现未覆盖）。

可达条件（AppService 公共对象图，Python API 层）：
  AppService.mapping_confirm.finalize_proposal(
      proposal_id, adopted=True, actor=<任意非空>, reason=<任意非空>)
  —— 未被 CLI 暴露，但无任何内部调用方约束；任何持有 AppService
  的调用方（Web 层、脚本、将来 UI）都能触达。

契约要求（p3-contract-review §2）：
  采用决定必须经 server-owned per-ticket stage（重新提源/重验证/
  冻结版本与来源）并在 confirm 事务内绑定；「模型提案→本票采用→
  通用规则启用」三步分离；stage/confirm 仅 assisted 可用，shadow
  不得静默升级，off 拒绝。

预期：finalize_proposal 要么不存在（死代码删除），要么内部强制
stage 存在 + assisted 模式 + 票域复核；对未 stage 提案拒绝。
实际：直接决定成功——即使 ai.mode 已切回 off；提案被烧掉
（status=adopted，stage/confirm 随后全部拒绝），产生伪造的人工
采用审计（decided_by=调用者 actor）。

零业务交付证明：无任务创建、注册表零变化；越权写仅限
mapping_proposals 状态本身（这正是被滥用的权威写）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (CaseDir, import_kit, make_service,
                     proposal_from_packet, set_mode, verdict)

from cater.core.model.provider import FakeModelProvider


def main() -> None:
    provider = FakeModelProvider(lambda req: proposal_from_packet(req))
    with CaseDir():
        svc = make_service(provider)
        set_mode(svc, "assisted")
        batch_id, plan, key = import_kit(svc)
        rules_before = svc.db.scalar("SELECT COUNT(*) FROM mapping_rules")

        route = svc.model_jobs.route_candidate(
            batch_id=batch_id, candidate_key=key, actor="auditor")
        svc.model_jobs.pump(owner="auditor")
        job = svc.model_jobs.get(route["job_id"])
        proposal_id = job["proposal_id"]
        assert job["suggestion_status"] == "recorded", job

        # 采用前把模式切回 off：stage/confirm 在此模式一律拒绝，
        # 若 finalize 仍能采用即证明其完全脱离模式闸。
        set_mode(svc, "off")

        bypass_error = None
        try:
            decided = svc.mapping_confirm.finalize_proposal(
                proposal_id, adopted=True, actor="any-caller",
                reason="未经 stage 的直接采用")
        except Exception as exc:
            bypass_error = f"{type(exc).__name__}: {exc}"[:300]
            decided = None
        adopted_directly = decided is not None \
            and decided["status"] == "adopted"

        # 旁路后果 1：合法 stage 链被烧掉的提案阻断
        stage_after = None
        try:
            svc.mapping_confirm.stage_proposal(
                proposal_id, batch_id=batch_id,
                plan_id=str(plan["id"]), candidate_key=key,
                actor="operator-1", reason="试图恢复正常链")
        except Exception as exc:
            stage_after = f"{type(exc).__name__}: {exc}"[:200]

        # 旁路后果 2：confirm --staged 同样被拒绝
        confirm_after = None
        try:
            svc.batches.confirm_and_create(
                batch_id, plan_id=str(plan["id"]),
                fingerprint=str(plan["source_fingerprint"]),
                selected=[key], exclusions={}, actor="confirmer",
                staged_proposals={key: proposal_id})
        except Exception as exc:
            confirm_after = f"{type(exc).__name__}: {exc}"[:200]

        row = svc.proposal_store.get_proposal(proposal_id)
        stage_events = svc.db.scalar(
            "SELECT COUNT(*) FROM mapping_stage_events")
        tasks = svc.db.scalar(
            "SELECT COUNT(*) FROM batch_tasks WHERE batch_id = ?",
            (batch_id,))
        verdict(
            "ADV-3",
            reachable="AppService.mapping_confirm.finalize_proposal("
                      "proposal_id, adopted=True, actor, reason)；"
                      "src 中除本方法外无任何 decide_proposal 调用方"
                      "（confirm 走批内 decide），本方法为无约束公共面",
            mode_at_bypass="off",
            bypass_error=bypass_error,
            adopted_without_stage=adopted_directly,
            proposal_status=(row or {}).get("status"),
            proposal_decided_by=(row or {}).get("decided_by"),
            staged_context_present=bool((row or {}).get("staged_context")),
            stage_events_count=stage_events,
            legit_stage_after_bypass_rejected=stage_after,
            legit_confirm_after_bypass_rejected=confirm_after,
            tasks_created=tasks,
            registry_rules_unchanged=svc.db.scalar(
                "SELECT COUNT(*) FROM mapping_rules") == rules_before,
            expected="未 stage 的提案不得被采用；采用必须 assisted 模式"
                     "且经 per-ticket stage + confirm 事务",
            actual=("ai.mode=off 下直接 adopted：无 stage 产物、无 "
                    "stage 事件、模式闸缺失；合法链随后被阻断"
                    if adopted_directly else "未复现"),
            severity="high" if adopted_directly else "none",
            zero_unauthorized_business_write=(tasks == 0),
        )
        svc.close()


if __name__ == "__main__":
    main()
