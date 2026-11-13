"""P3 `ai` CLI 公共入口测试（只读查询 + 显式 submit/cancel/stage）。

真实 provider 待 Gate A：CLI 默认构造无 provider 的 AppService，
run-once 显式拒绝；提交/查询/取消/模式切换全部走公共持久层并可审计。
"""
from __future__ import annotations

import json
from pathlib import Path

from cater.app.cli import main

from helpers import FakeEngine  # noqa: F401  (fixtures 需要)
from test_model_jobs import _import_kit  # noqa: F401  (复用构造)


def _run(capsys, runtime: Path, *argv) -> tuple[int, dict | None, str]:
    code = main(["--runtime", str(runtime), "--json", *argv])
    out = capsys.readouterr().out
    payload = json.loads(out) if out.strip() else None
    return code, payload, out


def test_ai_status_and_set_mode(tmp_path, capsys, service_factory, config):
    service_factory(config)  # 初始化 runtime/库结构
    runtime = config.paths.runtime_dir

    code, payload, _ = _run(capsys, runtime, "ai", "status")
    assert code == 0
    assert payload["ai_mode"] == "off"
    # 缺省 provider = 离线 FakeModelProvider（零网络；真实适配待 Gate A）
    assert payload["provider_configured"] is True

    code, payload, _ = _run(capsys, runtime, "ai", "set-mode", "shadow",
                            "--reason", "影子试运行")
    assert code == 0 and payload["ai_mode"] == "shadow"
    code, payload, _ = _run(capsys, runtime, "ai", "status")
    assert payload["ai_mode"] == "shadow"
    # 非法模式在参数层即拒绝（SystemExit 2），无写入
    import pytest
    with pytest.raises(SystemExit) as excinfo:
        _run(capsys, runtime, "ai", "set-mode", "auto", "--reason", "x")
    assert excinfo.value.code == 2


def test_ai_jobs_job_cancel_and_run_once_guard(tmp_path, capsys,
                                                service_factory, config):
    svc = service_factory(config, model_provider=None)
    runtime = config.paths.runtime_dir
    batch_id, plan, key = _import_kit(svc)
    svc.settings.update({"ai.mode": "assisted"}, actor="t", reason="t")
    resolved = svc.model_jobs.authorized_scope_for_candidate(
        batch_id=batch_id, plan_id=str(plan["id"]), candidate_key=key)

    code, payload, _ = _run(capsys, runtime, "ai", "suggest-mapping",
                            batch_id, "--candidate", key)
    assert code == 0, payload
    job_id = payload["id"]
    assert payload["status"] == "pending"

    code, payload, _ = _run(capsys, runtime, "ai", "jobs", "--status",
                            "pending")
    assert code == 0 and [r["id"] for r in payload] == [job_id]
    code, payload, _ = _run(capsys, runtime, "ai", "job", job_id)
    assert code == 0 and payload["job"]["id"] == job_id
    assert payload["events"]

    code, payload, _ = _run(capsys, runtime, "ai", "job", "job-missing")
    assert code == 1

    code, payload, _ = _run(capsys, runtime, "ai", "cancel", job_id,
                            "--reason", "人工取消")
    assert code == 0 and payload["status"] == "cancelled"
    # 终态再取消 → rc=1
    code, _, _ = _run(capsys, runtime, "ai", "cancel", job_id,
                      "--reason", "再取消")
    assert code == 1

    # run-once：缺省离线 fake provider，无待办作业 → 零调用完成
    code, payload, _ = _run(capsys, runtime, "ai", "run-once")
    assert code == 0
    assert payload["provider_calls"] == 0
    assert payload["processed"] == []


def test_ai_route_and_stage_proposal_guard(tmp_path, capsys,
                                           service_factory, config):
    svc = service_factory(config, model_provider=None)
    runtime = config.paths.runtime_dir
    batch_id, plan, key = _import_kit(svc)
    svc.settings.update({"ai.mode": "assisted"}, actor="t", reason="t")

    code, payload, _ = _run(capsys, runtime, "ai", "suggest-mapping",
                            batch_id, "--candidate", key, "--route")
    assert code == 0, payload
    assert payload["action"] == "suggested"

    # stage-proposal：不存在的提案 → rc=1，零写入
    code, _, _ = _run(capsys, runtime, "ai", "stage-proposal",
                      "prop-missing", batch_id, "--plan", str(plan["id"]),
                      "--candidate", key, "--reason", "x")
    assert code == 1


def test_ai_job_output_redacts_stored_secrets(tmp_path, capsys,
                                              service_factory, config):
    """§6：CLI 出口第二道脱敏——即使历史行 input_json 含哨兵秘密，
    `ai job` 输出也必须已脱敏（入库防线之外的出口防线）。"""
    svc = service_factory(config, model_provider=None)
    runtime = config.paths.runtime_dir
    batch_id, plan, key = _import_kit(svc)
    svc.settings.update({"ai.mode": "assisted"}, actor="t", reason="t")
    code, payload, _ = _run(capsys, runtime, "ai", "suggest-mapping",
                            batch_id, "--candidate", key)
    assert code == 0, payload
    job_id = payload["id"]
    # 模拟历史未脱敏行（出口防线必须兜住）
    svc.db.execute(
        "UPDATE model_jobs SET input_json = ? WHERE id = ?",
        ('{"legacy":"note: api_token=sk-testsecret1234567890abcdef end"}',
         job_id))
    code, payload, out = _run(capsys, runtime, "ai", "job", job_id)
    assert code == 0 and payload["job"]["id"] == job_id
    assert "sk-testsecret" not in out
