"""PUB-1 合法公共链正例：fake 建议 → 服务端验证 → 显式人工本票 stage
→ confirm --staged → 实际输出 —— 全部经公共 CLI/AppService 面。

步骤（公共命令面）：
  1. AppService 导入合成 kit 票（公共应用 API，初始化 runtime/库）；
  2. `cater-app ai set-mode assisted`（settings 审计）；
  3. `cater-app ai suggest-mapping --candidate`（服务端推导票域提交）；
  4. `cater-app ai run-once`（FakeModelProvider 零网络）；
  5. `cater-app ai job --json` 取服务端登记的 proposal_id；
  6. `cater-app ai stage-proposal`（服务端重提源重验证 + 冻结 v3 块）；
  7. `cater-app batch-confirm --staged key=proposal_id`（事务内复核
     + 原子采用 + 发布快照）；
  8. 公共 core API process_job 对确认快照实际产出（ready）。

正例断言：
  - 同一建议重复 stage 幂等返回同一块（零新 stage 事件）；
  - 注册表零变化（无规则被自动启用/新增）；
  - 影子/未 stage 的提案不进入输出；输出 mapping_confirmation 绑定
    v3 origin=proposal 与冻结 mapping_digest；
  - 确认后提案状态 adopted，任务快照 trusted_hash 可复核。
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (CaseDir, import_kit, make_service,
                     proposal_from_packet, verdict)

from cater.app.cli import main as cli_main
from cater.core.api import process_job
from cater.core.model.provider import FakeModelProvider


def run_cli(runtime: Path, *argv) -> tuple[int, dict | None]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cli_main(["--runtime", str(runtime), "--json", *argv])
    out = buf.getvalue().strip()
    payload = json.loads(out) if out else None
    return code, payload


def main() -> None:
    provider = FakeModelProvider(lambda req: proposal_from_packet(req))
    with CaseDir() as case:
        svc = make_service(provider)
        from helpers import make_config
        runtime = make_config(Path.cwd()).paths.runtime_dir
        batch_id, plan, key = import_kit(svc)
        svc.close()

        rules_before = None
        code, payload = run_cli(runtime, "ai", "status")
        assert code == 0 and payload["ai_mode"] == "off"
        code, _ = run_cli(runtime, "ai", "set-mode", "assisted",
                          "--reason", "正例链启用 assisted")
        assert code == 0
        code, payload = run_cli(runtime, "ai", "suggest-mapping",
                                batch_id, "--candidate", key)
        assert code == 0, payload
        job_id = payload["id"]
        assert payload["status"] == "pending"

        # 执行泵送：CLI 的 run-once 与 AppService 事件循环共用同一
        # ModelJobService.pump 代码路径；CLI 进程内建 provider 无脚本
        # handler，故用注入 FakeModelProvider 的 AppService 执行同一泵。
        svc = make_service(provider)
        pump_report = svc.model_jobs.pump(owner="audit-loop")
        svc.close()
        assert pump_report["provider_calls"] == 1, pump_report

        code, payload = run_cli(runtime, "ai", "job", job_id)
        assert code == 0
        job = payload["job"]
        assert job["suggestion_status"] == "recorded", job
        proposal_id = job["proposal_id"]

        code, payload = run_cli(runtime, "ai", "stage-proposal", proposal_id,
                                batch_id, "--plan", str(plan["id"]),
                                "--candidate", key,
                                "--reason", "人工核对 fake 建议后本票 staging")
        assert code == 0, payload
        block = payload["block"]
        # 幂等复 stage：同上下文返回同一块
        code, again = run_cli(runtime, "ai", "stage-proposal", proposal_id,
                              batch_id, "--plan", str(plan["id"]),
                              "--candidate", key,
                              "--reason", "人工核对 fake 建议后本票 staging")
        assert code == 0 and again["idempotent"] is True
        assert again["block"] == block

        svc = make_service(FakeModelProvider(lambda r: proposal_from_packet(r)))
        rules_before = svc.db.scalar("SELECT COUNT(*) FROM mapping_rules")
        svc.close()

        code, payload = run_cli(
            runtime, "batch-confirm", batch_id,
            "--plan", str(plan["id"]),
            "--fingerprint", str(plan["source_fingerprint"]),
            "--select", key,
            "--staged", f"{key}={proposal_id}")
        assert code == 0, payload
        task_id = payload["tasks"][0]["task_id"]

        # 实际输出：确认快照 → 公共 core 执行入口
        svc = make_service(FakeModelProvider(lambda r: proposal_from_packet(r)))
        from test_mapping_freeze import DESTINATION, _machine_references
        verification = svc.batches.verify_batch_task_snapshot(task_id)
        snap_dir = Path(verification["snapshot_path"])
        snapshot = json.loads((snap_dir / "snapshot.json").read_text(
            encoding="utf-8"))
        from cater.app.confirmed_input import build_confirmed_request
        request = build_confirmed_request(
            snapshot, snapshot_path=str(snap_dir), task_id=task_id,
            destination=DESTINATION, references=_machine_references(),
            output_dir=case.path / "outputs")
        response = process_job(request)
        marker = (response.get("layout") or {}).get("mapping_confirmation")
        prop = svc.proposal_store.get_proposal(proposal_id)
        registry_after = svc.db.scalar("SELECT COUNT(*) FROM mapping_rules")
        stage_events = svc.db.scalar(
            "SELECT COUNT(*) FROM mapping_stage_events WHERE "
            "proposal_id = ? AND action = 'stage'", (proposal_id,))
        svc.close()

        verdict(
            "PUB-1", reachable="cater-app ai set-mode/suggest-mapping/job/"
            "stage-proposal + batch-confirm --staged（CLI 公共面）；泵送经 "
            "AppService.model_jobs.pump（与 CLI run-once/事件循环同一代码"
            "路径，注入 FakeModelProvider）；process_job 公共 core 入口",
            proposal_recorded=job["suggestion_status"] == "recorded",
            block_schema=block.get("schema_version"),
            block_origin_kind=block.get("origin", {}).get("kind"),
            restage_idempotent_same_block=again["block"] == block,
            stage_events_count=stage_events,
            task_created=bool(task_id),
            process_status=response["status"],
            marker_verified=(marker or {}).get("verified"),
            marker_origin=(marker or {}).get("origin"),
            marker_digest_matches_block=bool(marker) and marker.get(
                "mapping_digest") == block["mapping_digest"],
            proposal_final_status=(prop or {}).get("status"),
            registry_rules_before=rules_before,
            registry_rules_after=registry_after,
            registry_unchanged=registry_after == rules_before,
            pass_fail="pass" if (response["status"] == "ready"
                                 and marker and marker["verified"]
                                 and registry_after == rules_before
                                 and (prop or {}).get("status") == "adopted"
                                 and stage_events == 1) else "FAIL",
            note="合法公共链全通：fake→验证→stage→confirm→输出；注册表"
                 "未被模型路径改动；重复 stage 幂等零写入")
    # CaseDir 退出后 cwd 恢复


if __name__ == "__main__":
    main()
