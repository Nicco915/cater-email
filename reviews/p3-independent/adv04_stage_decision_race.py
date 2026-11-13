"""ADV-4 对抗例：stage_proposal 原子发布的 UPDATE 缺 status='pending'
条件 —— stage 与采用决定竞态可在已决定提案上留下 staged 产物
（immutable stage/并发竞态焦点）。

代码定位（mapping_confirm.py stage_proposal）：
    UPDATE mapping_proposals
       SET staged_context_json=?, frozen_block_json=?, ...
     WHERE proposal_id=? AND staged_context_json IS NULL
  —— 没有 ``AND status='pending'``；同方法前文的 pending 检查在
  读阶段，块构建（重提源+全量重验证）耗时窗口内提案可被并发决定。

可达条件：两个并发动作竞争同一提案——
  A: mapping_confirm.stage_proposal(...)（块构建后原子发布）
  B: proposal_store.decide_proposal(..., adopt=...)（ADV-3 所示公共
     面，或 confirm 事务内的决定）
时序：A 读提案=pending → B 决定提交（adopted）→ A 的 UPDATE 仍命中
（staged_context 仍为 NULL）→ adopted 提案携带 staged_context +
frozen_block + stage 审计事件。

本脚本用受控交错（钩住 _build_proposal_block，在其内部先完成 B）
确定性复现时序；不 mock 任何业务验证器，块构建/UPDATE 均为真实实现。

预期：UPDATE 带 status='pending' 条件（rowcount=0 → 拒绝/幂等路径），
或决定后 stage 显式拒绝；staged 产物绝不落在非 pending 提案上。
实际：adopted 提案获得 staged_context/frozen_block/stage 事件；
合法 confirm --staged 被「已处于 adopted」阻断（与 ADV-3 叠加成
可用性破坏）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (CaseDir, import_kit, make_service,
                     proposal_from_packet, set_mode, verdict)

from cater.app.mapping_confirm import MappingConfirmationService
from cater.core.model.provider import FakeModelProvider


def main() -> None:
    provider = FakeModelProvider(lambda req: proposal_from_packet(req))
    with CaseDir():
        svc = make_service(provider)
        set_mode(svc, "assisted")
        batch_id, plan, key = import_kit(svc)
        route = svc.model_jobs.route_candidate(
            batch_id=batch_id, candidate_key=key, actor="auditor")
        svc.model_jobs.pump(owner="auditor")
        proposal_id = svc.model_jobs.get(route["job_id"])["proposal_id"]

        original = MappingConfirmationService._build_proposal_block
        interleaved: dict[str, str] = {}

        def hooked(self, proposal, batch_id_, candidate, scope,
                   job_id, fingerprint, actor):
            # 受控交错：在 stage 的读阶段与原子 UPDATE 之间完成并发决定。
            decided = self.proposal_store.decide_proposal(
                proposal_id=str(proposal["proposal_id"]), adopt=True,
                actor="racing-decider", reason="与 stage 并发的决定")
            interleaved["status_at_hook"] = decided["status"]
            return original(self, proposal, batch_id_, candidate, scope,
                            job_id, fingerprint, actor)

        MappingConfirmationService._build_proposal_block = hooked
        stage_error = None
        staged = None
        try:
            staged = svc.mapping_confirm.stage_proposal(
                proposal_id, batch_id=batch_id,
                plan_id=str(plan["id"]), candidate_key=key,
                actor="operator-1", reason="与决定并发竞争")
        except Exception as exc:
            stage_error = f"{type(exc).__name__}: {exc}"[:300]
        finally:
            MappingConfirmationService._build_proposal_block = original

        row = svc.proposal_store.get_proposal(proposal_id)
        anomalous = bool(
            staged and row["status"] == "adopted"
            and row.get("staged_context") and row.get("frozen_block"))
        confirm_after = None
        try:
            svc.batches.confirm_and_create(
                batch_id, plan_id=str(plan["id"]),
                fingerprint=str(plan["source_fingerprint"]),
                selected=[key], exclusions={}, actor="confirmer",
                staged_proposals={key: proposal_id})
        except Exception as exc:
            confirm_after = f"{type(exc).__name__}: {exc}"[:200]

        verdict(
            "ADV-4",
            reachable="stage_proposal 与 decide_proposal 并发（同一提案）；"
                      "本脚本用 _build_proposal_block 钩内先行决定的受控"
                      "交错确定性复现（UPDATE 条件缺 status 守卫）",
            interleaving=interleaved,
            stage_error=stage_error,
            final_status=row["status"],
            staged_context_on_adopted=bool(row.get("staged_context")),
            frozen_block_on_adopted=bool(row.get("frozen_block")),
            stage_events=svc.db.scalar(
                "SELECT COUNT(*) FROM mapping_stage_events WHERE "
                "proposal_id = ? AND action = 'stage'", (proposal_id,)),
            anomaly_confirmed=anomalous,
            legit_confirm_blocked=confirm_after,
            expected="staged 产物只落在 pending 提案；决定后 stage 显式拒绝",
            actual=("adopted 提案携带 staged_context/frozen_block/stage "
                    "事件；合法 confirm 被阻断" if anomalous else "未复现"),
            severity="medium" if anomalous else "none",
            zero_unauthorized_business_write=(
                svc.db.scalar("SELECT COUNT(*) FROM batch_tasks WHERE "
                              "batch_id = ?", (batch_id,)) == 0),
        )
        svc.close()


if __name__ == "__main__":
    main()
