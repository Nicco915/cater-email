"""阶段 P2 公共服务 CLI 契约测试（全合成数据）。

覆盖：rules 生命周期（create/list/show/enable/disable/supersede，模板
携带单票实例引用即整体拒绝且零写入）、reviews（list/apply 精确
occurrence、重复审查拒绝）、mapping stage（draft 规则拒绝、staging
输出冻结块、proposals 查询）。CLI 只经 AppService 公共服务；actor 由
服务端固定注入 "cli"，命令行不接受伪造 actor/review 字段。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from cater.app.batches import BatchService
from cater.app.cli import main as cli_main

from batchkit import import_two_ticket
from test_mapping_freeze import _rule_template, kit_mail


def _cli(*args: str) -> int:
    return cli_main(list(args))


@pytest.fixture
def stale_bl_batch(service, monkeypatch):
    """两票批次，持有 a-invoice.xlsx 的候选带 STALE_BL_INVOICE 残留。"""
    from test_source_reviews import _candidate_binding, _inject_issue

    original = BatchService._run_inspect

    def patched(self, batch_id, *, assignments=None):
        preview = original(self, batch_id, assignments=assignments)
        _inject_issue(preview, code="STALE_BL_INVOICE",
                      filename="a-invoice.xlsx", sheet="Invoice", cell="A1")
        return preview

    monkeypatch.setattr(BatchService, "_run_inspect", patched)
    batch_id, _ = import_two_ticket(service)
    plan, key, sha = _candidate_binding(service, batch_id, "a-invoice.xlsx")
    return batch_id, plan, key, sha


def _write_template(tmp_path: Path, template: dict) -> str:
    path = tmp_path / "rule-template.json"
    path.write_text(json.dumps(template, ensure_ascii=False),
                    encoding="utf-8")
    return str(path)


def _create_enabled_rule(runtime: str, tmp_path: Path) -> None:
    template = _write_template(tmp_path, _rule_template())
    assert _cli(
        "--runtime", runtime, "rules", "create",
        "--key", "synthetic_parts_v1", "--name", "合成配件规则",
        "--template", template,
        "--applies", json.dumps({"kind": "parts"}),
        "--pins", "parts_invoice_v1",
        "--reason", "P2 合成测试规则",
    ) == 0
    assert _cli(
        "--runtime", runtime, "rules", "enable",
        "--key", "synthetic_parts_v1", "--version", "1",
        "--reason", "审核通过启用",
    ) == 0


def test_rules_lifecycle_cli(service, config, tmp_path, capsys):
    runtime = str(config.paths.runtime_dir)
    _create_enabled_rule(runtime, tmp_path)
    capsys.readouterr()

    assert _cli("--runtime", runtime, "--json", "rules", "list") == 0
    rows = json.loads(capsys.readouterr().out)
    assert [(row["rule_key"], row["version"], row["status"])
            for row in rows] == [("synthetic_parts_v1", 1, "enabled")]

    assert _cli("--runtime", runtime, "--json",
                "rules", "show", "synthetic_parts_v1") == 0
    payload = json.loads(capsys.readouterr().out)
    pins = payload["rule"]["profile_pins"]
    assert set(pins) == {"parts_invoice_v1"}
    assert pins["parts_invoice_v1"]["version"] >= 1
    assert re.fullmatch(r"[0-9a-f]{64}",
                        pins["parts_invoice_v1"]["definition_digest"])
    assert [review["action"] for review in payload["reviews"]] == \
        ["create", "enable"]
    assert all(review["actor"] == "cli" for review in payload["reviews"])

    # 状态机：enabled 不可直接改内容，须以新版本替代；disable 后不可
    # 再 enable（只能 supersede 新版本走审核）。
    assert _cli("--runtime", runtime, "rules", "disable",
                "--key", "synthetic_parts_v1", "--version", "1",
                "--reason", "策略调整停用") == 0
    capsys.readouterr()
    assert _cli("--runtime", runtime, "rules", "enable",
                "--key", "synthetic_parts_v1", "--version", "1",
                "--reason", "试图重新启用") == 1

    template = _write_template(tmp_path, _rule_template())
    assert _cli("--runtime", runtime, "rules", "supersede",
                "--key", "synthetic_parts_v1", "--version", "1",
                "--template", template, "--reason", "替代为新版本") == 0
    capsys.readouterr()
    assert _cli("--runtime", runtime, "--json", "rules", "list") == 0
    rows = json.loads(capsys.readouterr().out)
    assert [(row["version"], row["status"], row["parent"])
            for row in rows] == [(1, "disabled", None),
                                 (2, "draft", "synthetic_parts_v1@1")]


def test_rules_create_rejects_instance_refs(service, config, tmp_path,
                                            capsys):
    runtime = str(config.paths.runtime_dir)
    template = _rule_template()
    template["bundle_id"] = "eb_" + "0" * 24  # 伪造实例引用
    path = _write_template(tmp_path, template)
    assert _cli("--runtime", runtime, "rules", "create",
                "--key", "forbidden_refs", "--name", "非法模板",
                "--template", path, "--reason", "x") == 1
    assert "不允许字段" in capsys.readouterr().err
    # 零写入：注册表仍为空
    assert service.rule_registry.list_rules() == []


def test_reviews_cli(service, config, stale_bl_batch, capsys):
    runtime = str(config.paths.runtime_dir)
    batch_id, plan, key, sha = stale_bl_batch

    assert _cli("--runtime", runtime, "reviews", "apply", batch_id,
                "--code", "STALE_BL_INVOICE",
                "--candidate", key, "--sha256", sha,
                "--sheet", "Invoice", "--cell", "A1",
                "--reason", "旧 BL 页票号残留，人工核对为历史页脚") == 0
    out = capsys.readouterr().out
    assert "已登记审查" in out

    # 当前方案已推进：重复审查同一 occurrence 拒绝（不重复写、不刷版本）
    batch = service.batches.require_batch(batch_id)
    assert str(batch["current_plan_id"]) != str(plan["id"])
    before = len(service.source_reviews.reviews(batch_id))
    assert _cli("--runtime", runtime, "reviews", "apply", batch_id,
                "--code", "STALE_BL_INVOICE",
                "--candidate", key, "--sha256", sha,
                "--sheet", "Invoice", "--cell", "A1",
                "--reason", "重复审查") == 1
    assert len(service.source_reviews.reviews(batch_id)) == before

    assert _cli("--runtime", runtime, "--json",
                "reviews", "list", batch_id) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1
    assert rows[0]["code"] == "STALE_BL_INVOICE"
    assert rows[0]["approval_type"] == "stale_bl_invoice"
    assert rows[0]["actor"] == "cli"
    assert rows[0]["region_sheet"] == "Invoice"
    assert rows[0]["cell"] == "A1"

    # 金额/身份类别不在白名单，参数层面即拒绝（argparse choices 拦截）
    with pytest.raises(SystemExit) as excinfo:
        _cli("--runtime", runtime, "reviews", "apply", batch_id,
             "--code", "INVOICE_SHEET_CONFLICT",
             "--candidate", key, "--sha256", sha,
             "--sheet", "Invoice", "--cell", "A1",
             "--reason", "试图放行金额冲突")
    assert excinfo.value.code == 2
    assert len(service.source_reviews.reviews(batch_id)) == 1


def test_mapping_stage_and_proposals_cli(service, config, tmp_path,
                                         capsys):
    runtime = str(config.paths.runtime_dir)
    eml = tmp_path / "kit.eml"
    eml.write_bytes(kit_mail())
    assert _cli("--runtime", runtime, "import-batch", "--eml", str(eml)) == 0
    capsys.readouterr()
    batch_id = service.batches.list_batches(limit=1)[0]["id"]
    batch = service.batches.require_batch(batch_id)
    preview = json.loads(str(
        service.batches.require_plan(str(batch["current_plan_id"]))
        ["preview_json"]))
    candidate_key = preview["candidates"][0]["candidate_id"]

    # draft 规则不得 staging
    template = _write_template(tmp_path, _rule_template())
    assert _cli("--runtime", runtime, "rules", "create",
                "--key", "synthetic_parts_v1", "--name", "合成配件规则",
                "--template", template,
                "--applies", json.dumps({"kind": "parts"}),
                "--pins", "parts_invoice_v1",
                "--reason", "P2 合成测试规则") == 0
    capsys.readouterr()
    assert _cli("--runtime", runtime, "mapping", "stage", batch_id,
                "--candidate", candidate_key,
                "--rule-key", "synthetic_parts_v1", "--rule-version", "1",
                "--reason", "draft 规则不得 staging") == 1

    assert _cli("--runtime", runtime, "rules", "enable",
                "--key", "synthetic_parts_v1", "--version", "1",
                "--reason", "审核通过启用") == 0
    capsys.readouterr()

    assert _cli("--runtime", runtime, "--json", "mapping", "stage", batch_id,
                "--candidate", candidate_key,
                "--rule-key", "synthetic_parts_v1", "--rule-version", "1",
                "--reason", "staging 冻结映射") == 0
    payload = json.loads(capsys.readouterr().out)
    block = payload["block"]
    assert block["schema_version"] == 2
    assert block["rule"] == {"key": "synthetic_parts_v1", "version": 1}
    assert payload["proposal_id"].startswith("prop_")
    assert payload["mapping_digest"] == block["mapping_digest"]
    assert payload["validation"]["checks"]

    # 提案登记为 pending（建议层，采用/拒绝是独立可信动作）
    assert _cli("--runtime", runtime, "--json",
                "proposals", "--batch", batch_id) == 0
    proposals = json.loads(capsys.readouterr().out)
    assert [row["proposal_id"] for row in proposals] == \
        [payload["proposal_id"]]
    assert proposals[0]["status"] == "pending"
    assert proposals[0]["created_by"] == "cli"

    # 未知规则版本显式拒绝
    assert _cli("--runtime", runtime, "mapping", "stage", batch_id,
                "--candidate", candidate_key,
                "--rule-key", "synthetic_parts_v1", "--rule-version", "9",
                "--reason", "版本不存在") == 1


def test_batch_confirm_cli(service, config, tmp_path, capsys):
    """公共确认入口：选票/排除理由/staged 提案绑定全部经 CLI 进入服务端，
    stale plan/fingerprint 由服务端复核；幂等重复确认返回既有任务。"""
    runtime = str(config.paths.runtime_dir)
    eml = tmp_path / "kit.eml"
    eml.write_bytes(kit_mail())
    assert _cli("--runtime", runtime, "import-batch", "--eml", str(eml)) == 0
    capsys.readouterr()
    batch_id = service.batches.list_batches(limit=1)[0]["id"]
    batch = service.batches.require_batch(batch_id)
    plan = service.batches.require_plan(str(batch["current_plan_id"]))
    preview = json.loads(str(plan["preview_json"]))
    candidate_key = preview["candidates"][0]["candidate_id"]

    _create_enabled_rule(runtime, tmp_path)
    capsys.readouterr()
    assert _cli("--runtime", runtime, "--json", "mapping", "stage", batch_id,
                "--candidate", candidate_key,
                "--rule-key", "synthetic_parts_v1", "--rule-version", "1",
                "--reason", "staging 冻结映射") == 0
    staged = json.loads(capsys.readouterr().out)

    # stale fingerprint 拒绝（零写入）
    assert _cli("--runtime", runtime, "batch-confirm", batch_id,
                "--plan", str(plan["id"]), "--fingerprint", "0" * 64,
                "--select", candidate_key) == 1
    assert "指纹" in capsys.readouterr().err
    assert service.batches.require_batch(batch_id)["status"] == "open"

    # 排除理由为空值拒绝（客户端参数校验，未触碰服务端）
    assert _cli("--runtime", runtime, "batch-confirm", batch_id,
                "--plan", str(plan["id"]),
                "--fingerprint", str(plan["source_fingerprint"]),
                "--select", "cand_other",
                "--exclude", f"{candidate_key}=") == 1
    assert "非空" in capsys.readouterr().err
    assert service.batches.require_batch(batch_id)["status"] == "open"

    # 正式确认：staged 提案随确认原子采用
    assert _cli("--runtime", runtime, "--json", "batch-confirm", batch_id,
                "--plan", str(plan["id"]),
                "--fingerprint", str(plan["source_fingerprint"]),
                "--select", candidate_key,
                "--staged", f"{candidate_key}={staged['proposal_id']}") == 0
    outcome = json.loads(capsys.readouterr().out)
    assert outcome["batch"]["status"] == "materialized"
    assert len(outcome["tasks"]) == 1
    adopted = service.proposal_store.get_proposal(staged["proposal_id"])
    assert adopted["status"] == "adopted"
    assert adopted["decided_by"] == "cli"

    # 幂等重复确认返回既有任务（不报错、不重复建票）
    assert _cli("--runtime", runtime, "--json", "batch-confirm", batch_id,
                "--plan", str(plan["id"]),
                "--fingerprint", str(plan["source_fingerprint"]),
                "--select", candidate_key) == 0
    again = json.loads(capsys.readouterr().out)
    assert again["idempotent"] is True
    assert again["tasks"][0]["task_id"] == outcome["tasks"][0]["task_id"]
