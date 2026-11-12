"""冻结映射快照端到端测试（P2.6，全合成数据）。

流程：kit 工作簿（整机发票+箱单+配件页）导入单票批次 → 启用规则模板
staging 出冻结映射块（提案登记 pending）→ 随确认发布 schema=2 快照
（单一可信根，trusted_hash 覆盖 mapping 块）→ build_confirmed_request
以内存态携带 mapping → 核心执行期重提证据/重验证/重算摘要复核并留痕。

负向：draft 规则不得 staging、冻结块结构非法/对应未选候选不得确认、
摘要篡改/profile pin 漂移/来源替换一律显式拒绝、伪装 v1（schema=1
带 mapping）拒绝。
"""
from __future__ import annotations

import io
import json
from pathlib import Path

import openpyxl
import pytest

from cater.app.errors import ValidationError
from cater.app.mapping_confirm import MappingConfirmationError
from cater.core.api import ConfirmedInputError, process_job
from cater.core.mapping import FrozenMappingError, validate_frozen_block_structure
from cater.core.mapping.frozen import compute_mapping_digest

from helpers import make_mail

DESTINATION = {"name": "测试国", "alpha3": "TST"}


def _machine_references() -> dict:
    return {
        "machines": [{
            "model": "TESTMODEL",
            "english_name": "TEST MODEL",
            "hs_code": "8429401900",
            "product_name": "压路机",
            "declaration": "1|0|synthetic",
            "destination_scope": "default",
        }],
        "countries": [],
        "machine_aliases": {},
    }


def kit_workbook_bytes() -> bytes:
    """单票 kit 工作簿：整机发票+箱单（业务身份）+ Parts 配件页。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Invoice"
    ws.cell(1, 1, "INVOICE NO.: INV-KIT-001")
    ws.cell(3, 1, "MODEL")
    ws.cell(3, 2, "MSO#")
    ws.cell(3, 3, "SERIAL#")
    ws.cell(4, 1, "TESTMODEL")
    ws.cell(4, 2, "MSOKIT1")
    ws.cell(4, 3, "SK000001")
    ws.cell(6, 1, "TOTAL AMOUNT (IN WORDS): SAY USD ONLY")
    ws.cell(6, 7, 1000)
    pl = wb.create_sheet("Packing list")
    pl.cell(2, 1, "DESCRIPTION OF GOODS")
    pl.cell(2, 2, "QTY")
    pl.cell(2, 3, "NET WEIGHT (KGS)")
    pl.cell(2, 4, "GROSS WEIGHT (KGS)")
    pl.cell(3, 1, "MACHINE")
    pl.cell(3, 2, 1)
    pl.cell(3, 3, 100)
    pl.cell(3, 4, 110)
    pl.cell(4, 1, "TOTAL")
    pl.cell(4, 2, 1)
    pl.cell(4, 3, 100)
    pl.cell(4, 4, 110)
    ps = wb.create_sheet("Parts")
    ps.cell(7, 1, "Part Code")
    ps.cell(7, 2, "Qty")
    ps.cell(7, 3, "Unit Price")
    ps.cell(8, 1, "0P1")
    ps.cell(8, 2, 2)
    ps.cell(8, 3, 10.5)
    ps.cell(9, 1, "0P2")
    ps.cell(9, 2, 3)
    ps.cell(9, 3, 4.25)
    ps.cell(10, 1, "TOTAL")
    ps.cell(10, 2, 5)
    ps.cell(10, 3, 33.75)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def kit_mail() -> bytes:
    html = (
        "<html><body><table>"
        "<tr><th>Region</th><th>Order</th><th>Dealer Code</th>"
        "<th>Dealer Order</th><th>Material</th><th>MSO</th>"
        "<th>Serial Number</th><th>Total Sales Price</th></tr>"
        "<tr><td>Test</td><td>12345</td><td>SYN-DEALER</td>"
        "<td>SYN-DO-1</td><td>TESTMODEL</td><td>MSOKIT1</td>"
        "<td>SK000001</td><td>1000.0000</td></tr>"
        "</table></body></html>"
    )
    return make_mail(
        sender="tester@example.com",
        subject="kit 发票",
        text="见附件发票与箱单。",
        html=html,
        attachments=(("kit.xlsx", kit_workbook_bytes()),),
    )


def _rule_template():
    return {
        "schema_version": 1,
        "candidate_scope_kind": "parts",
        "profile_refs": ["parts_invoice_v1"],
        "field_mappings": [
            {"field": "part_code", "role": "detail",
             "op": {"op": "column",
                    "column": {"kind": "header", "text": "Part Code"},
                    "rows": {"kind": "after_header", "stop_at": "total"}}},
            {"field": "qty", "role": "detail",
             "op": {"op": "column", "column": {"kind": "index", "index": 2},
                    "rows": {"kind": "after_header", "stop_at": "total"}}},
            {"field": "unit_price", "role": "detail",
             "op": {"op": "column", "column": {"kind": "index", "index": 3},
                    "rows": {"kind": "after_header", "stop_at": "total"}}},
        ],
    }


@pytest.fixture
def staged_batch(service):
    """导入 kit 单票批次 + 启用规则 + staging 冻结映射块。"""
    result = service.batches.import_eml_bytes(
        kit_mail(), filename="kit.eml", actor="tester")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    assert result["preview"]["batch_ready"] is True
    key = result["preview"]["candidates"][0]["candidate_id"]

    service.rule_registry.create_rule(
        rule_key="kit_parts_v1", name="kit 配件页",
        mapping_template=_rule_template(),
        applies_to={"kind": "machine", "profile": "parts_invoice_v1"},
        test_source={"fixture": "tests/app/test_mapping_freeze.py"},
        actor="operator-1", role="operator", reason="kit 票配件页登记")
    service.rule_registry.review_rule(
        rule_key="kit_parts_v1", version=1, action="enable",
        actor="reviewer-1", role="reviewer", reason="合成测试源通过")
    staged = service.mapping_confirm.stage(
        batch_id, plan_id=str(plan["id"]), candidate_key=key,
        rule_key="kit_parts_v1", rule_version=1,
        actor="operator-1", reason="本票配件页映射确认 staging")
    return batch_id, plan, key, staged


def test_stage_builds_frozen_block_and_registers_proposal(
        service, staged_batch):
    _, _, key, staged = staged_batch
    block = staged["block"]
    assert block["schema_version"] == 2
    assert block["rule"] == {"key": "kit_parts_v1", "version": 1}
    assert block["profile"]["name"] == "parts_invoice_v1"
    assert block["trusted_scope"]["boundaries"] == {}
    validate_frozen_block_structure(block)
    # 实例化提案作为 pending 登记（三层分离：提案 ≠ 规则 ≠ 本票确认）
    proposal = service.proposal_store.get_proposal(staged["proposal_id"])
    assert proposal["status"] == "pending"
    assert proposal["candidate_key"] == key
    # validation 快照：无 blocking 失败
    fails = [c for c in staged["validation"]["checks"]
             if c.get("status") == "fail" and c.get("blocking")]
    assert fails == []


def test_stage_requires_enabled_rule(service):
    result = service.batches.import_eml_bytes(
        kit_mail(), filename="kit.eml", actor="tester")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    key = result["preview"]["candidates"][0]["candidate_id"]
    service.rule_registry.create_rule(
        rule_key="kit_parts_draft", name="草稿规则",
        mapping_template=_rule_template(), actor="operator-1", role="operator",
        reason="草稿")
    with pytest.raises(ValidationError, match="enabled"):
        service.mapping_confirm.stage(
            batch_id, plan_id=str(plan["id"]), candidate_key=key,
            rule_key="kit_parts_draft", rule_version=1,
            actor="operator-1", reason="draft 不得 staging")
    with pytest.raises(KeyError):
        service.mapping_confirm.stage(
            batch_id, plan_id=str(plan["id"]), candidate_key=key,
            rule_key="kit_parts_missing", rule_version=1,
            actor="operator-1", reason="不存在规则")


def test_confirm_publishes_schema2_snapshot_with_mapping(service,
                                                         staged_batch):
    batch_id, plan, key, staged = staged_batch
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="confirmer",
        mapping_blocks={key: staged["block"]})
    assert outcome["batch"]["status"] == "materialized"
    task_id = outcome["tasks"][0]["task_id"]
    verification = service.batches.verify_batch_task_snapshot(task_id)
    assert verification["ok"] is True
    snap_dir = Path(verification["snapshot_path"])
    payload = json.loads((snap_dir / "snapshot.json").read_text(
        encoding="utf-8"))
    assert payload["schema"] == 2
    # 单一可信根：mapping 块整体在快照载荷内（无 sidecar 文件）
    assert payload["mapping"]["mapping_digest"] == \
        staged["block"]["mapping_digest"]
    assert not list(snap_dir.glob("*.mapping.json"))
    # 提案随确认采用（独立可信动作）
    adopted = service.mapping_confirm.finalize_proposal(
        staged["proposal_id"], adopted=True, actor="confirmer",
        reason="随确认采用", validation=staged["validation"])
    assert adopted["status"] == "adopted"


def test_confirm_rejects_bad_mapping_blocks(service, staged_batch):
    batch_id, plan, key, staged = staged_batch
    # 未选入候选的映射块
    with pytest.raises(ValidationError, match="未选入"):
        service.batches.confirm_and_create(
            batch_id, plan_id=str(plan["id"]),
            fingerprint=str(plan["source_fingerprint"]),
            selected=[key], exclusions={}, actor="confirmer",
            mapping_blocks={"cand_other": staged["block"]})
    # 结构非法冻结块（未知字段）
    bad = dict(staged["block"])
    bad["evil"] = True
    with pytest.raises(ValidationError, match="冻结映射块结构非法"):
        service.batches.confirm_and_create(
            batch_id, plan_id=str(plan["id"]),
            fingerprint=str(plan["source_fingerprint"]),
            selected=[key], exclusions={}, actor="confirmer",
            mapping_blocks={key: bad})
    # schema 版本伪造
    bad2 = dict(staged["block"])
    bad2["schema_version"] = 1
    with pytest.raises((ValidationError, FrozenMappingError)):
        validate_frozen_block_structure(bad2)


def test_confirmed_request_carries_mapping_and_core_replays(
        service, staged_batch, tmp_path):
    from cater.app.confirmed_input import build_confirmed_request

    batch_id, plan, key, staged = staged_batch
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="confirmer",
        mapping_blocks={key: staged["block"]})
    task_id = outcome["tasks"][0]["task_id"]
    verification = service.batches.verify_batch_task_snapshot(task_id)
    snap_dir = Path(verification["snapshot_path"])
    payload = json.loads((snap_dir / "snapshot.json").read_text(
        encoding="utf-8"))
    out_dir = tmp_path / "outputs"
    request = build_confirmed_request(
        payload, snapshot_path=str(snap_dir), task_id=task_id,
        destination=DESTINATION, references=_machine_references(),
        output_dir=out_dir)
    confirmed = request["confirmed_input"]
    assert confirmed["mapping"]["mapping_digest"] == \
        staged["block"]["mapping_digest"]
    # 输入快照不被修改（mapping 为深拷贝）
    assert "mapping" not in payload["candidate"]
    response = process_job(request)
    assert response["status"] == "ready", response["issues"]
    layout = response.get("layout") or {}
    marker = layout.get("mapping_confirmation")
    assert marker and marker["verified"] is True
    assert marker["trusted_scope_enforced"] is True
    assert marker["mapping_digest"] == staged["block"]["mapping_digest"]
    assert marker["rule"] == {"key": "kit_parts_v1", "version": 1}
    # 物化任务保持执行挂起：本阶段不进入交付
    assert service.tasks.require(task_id)["status"] == "RECEIVED"


def test_core_rejects_digest_tamper_and_profile_drift(
        service, staged_batch, tmp_path, monkeypatch):
    from cater.app.confirmed_input import build_confirmed_request
    from cater.core.mapping import profiles as profiles_mod

    batch_id, plan, key, staged = staged_batch
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="confirmer",
        mapping_blocks={key: staged["block"]})
    task_id = outcome["tasks"][0]["task_id"]
    verification = service.batches.verify_batch_task_snapshot(task_id)
    snap_dir = Path(verification["snapshot_path"])
    payload = json.loads((snap_dir / "snapshot.json").read_text(
        encoding="utf-8"))

    def _request(tmp):
        return build_confirmed_request(
            payload, snapshot_path=str(snap_dir), task_id=task_id,
            destination=DESTINATION, references=_machine_references(),
            output_dir=tmp)

    # 1) mapping_digest 篡改（内存态载荷被改）→ 执行期重算不符拒绝
    tampered = json.loads(json.dumps(payload))
    tampered["mapping"]["mapping_digest"] = "0" * 64
    request = _request(tmp_path / "o1")
    request["confirmed_input"]["mapping"] = tampered["mapping"]
    with pytest.raises(ConfirmedInputError, match="摘要重算不符"):
        process_job(request)

    # 2) profile 版本 pin 漂移 → 显式拒绝（绝不静默用最新版重放）
    import copy
    from cater.core.mapping import get_profile
    bumped = copy.deepcopy(get_profile("parts_invoice_v1"))
    bumped["version"] += 1
    monkeypatch.setitem(profiles_mod.PROFILES, "parts_invoice_v1", bumped)
    with pytest.raises(ConfirmedInputError, match="不一致"):
        process_job(_request(tmp_path / "o2"))
    monkeypatch.undo()

    # 3) profile 语义定义摘要漂移（同版本改定义）→ 显式拒绝
    mutated = copy.deepcopy(get_profile("parts_invoice_v1"))
    mutated["header_aliases"] = dict(mutated["header_aliases"])
    mutated["header_aliases"]["qty"] = ["qty", "数量", "改动别名"]
    monkeypatch.setitem(profiles_mod.PROFILES, "parts_invoice_v1", mutated)
    with pytest.raises(ConfirmedInputError, match="语义定义摘要"):
        process_job(_request(tmp_path / "o3"))


def test_snapshot_tamper_detected(service, staged_batch):
    batch_id, plan, key, staged = staged_batch
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="confirmer",
        mapping_blocks={key: staged["block"]})
    task_id = outcome["tasks"][0]["task_id"]
    verification = service.batches.verify_batch_task_snapshot(task_id)
    snap_file = Path(verification["snapshot_path"]) / "snapshot.json"
    payload = json.loads(snap_file.read_text(encoding="utf-8"))
    # 篡改冻结映射提案的列位（trusted_hash 已覆盖 mapping 块全部字节）
    payload["mapping"]["proposal"]["field_mappings"][0]["op"]["column"] \
        ["text"] = "HACKED"
    snap_file.write_text(json.dumps(payload, ensure_ascii=False),
                         encoding="utf-8")
    after = service.batches.verify_batch_task_snapshot(task_id)
    assert after["ok"] is False


def test_v1_snapshot_without_mapping_still_verifiable(service):
    """既有 schema=1 无映射快照路径不受影响（公开兼容）。"""
    result = service.batches.import_eml_bytes(
        kit_mail(), filename="kit.eml", actor="tester")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    key = result["preview"]["candidates"][0]["candidate_id"]
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="confirmer")
    assert outcome["batch"]["status"] == "materialized"
    task_id = outcome["tasks"][0]["task_id"]
    verification = service.batches.verify_batch_task_snapshot(task_id)
    assert verification["ok"] is True
    payload = json.loads(
        (Path(verification["snapshot_path"]) / "snapshot.json").read_text(
            encoding="utf-8"))
    assert payload["schema"] == 1
    assert "mapping" not in payload


def test_fake_v1_snapshot_with_mapping_rejected(service, staged_batch):
    """伪装 v1（schema=1 却带 mapping 块）一律拒绝。"""
    batch_id, plan, key, staged = staged_batch
    # 直接构造伪装快照验证 _verify_staged_snapshot 的伪装 v1 防线（发布层
    # schema 由 mapping_blocks 决定，正常路径不可能产出此形态）。
    from cater.app.batches import BatchService
    import hashlib
    fake_dir = service.batches._publish_dir(batch_id, "plan_fake", key)
    fake_dir.mkdir(parents=True, exist_ok=False)
    fake = {"schema": 1, "mapping": staged["block"],
            "batch_id": batch_id, "plan_id": str(plan["id"]),
            "plan_version": int(plan["version"]),
            "source_fingerprint": str(plan["source_fingerprint"]),
            "candidate": {"candidate_id": key}, "assets": [], "mail_rows": []}
    (fake_dir / "snapshot.json").write_text(
        json.dumps(fake, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValidationError, match="伪装 v1"):
        service.batches._verify_staged_snapshot(
            batch_id, plan, {"candidate_id": key}, base_dir=fake_dir)


def test_rule_update_after_confirm_does_not_affect_replay(
        service, staged_batch, tmp_path):
    """规则更新不影响旧任务；同票重放（重试）一致（P2 验收）。

    确认后规则库演化（supersede 新版本并启用、旧版本停用），已冻结快照
    的自包含载荷不查注册表：同票两次执行重算摘要一致、业务记录一致。
    """
    from cater.app.confirmed_input import build_confirmed_request

    batch_id, plan, key, staged = staged_batch
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="confirmer",
        mapping_blocks={key: staged["block"]})
    task_id = outcome["tasks"][0]["task_id"]

    # 规则库在确认之后演化：v2 替代 v1 并启用，v1 停用。
    service.rule_registry.supersede_rule(
        rule_key="kit_parts_v1", base_version=1,
        mapping_template=_rule_template(),
        actor="admin-1", role="operator", reason="规则演进（确认后）")
    service.rule_registry.review_rule(
        rule_key="kit_parts_v1", version=2, action="enable",
        actor="reviewer-2", role="reviewer", reason="新版本审核启用")
    service.rule_registry.review_rule(
        rule_key="kit_parts_v1", version=1, action="disable",
        actor="reviewer-2", role="reviewer", reason="旧版本停用")
    # 旧版本内容不可变：仍原样保留
    old = service.rule_registry.require_rule("kit_parts_v1", 1)
    assert old["status"] == "disabled"
    assert old["mapping_template"]["field_mappings"]

    verification = service.batches.verify_batch_task_snapshot(task_id)
    snap_dir = Path(verification["snapshot_path"])
    payload = json.loads((snap_dir / "snapshot.json").read_text(
        encoding="utf-8"))

    def _run(name: str):
        request = build_confirmed_request(
            payload, snapshot_path=str(snap_dir), task_id=task_id,
            destination=DESTINATION, references=_machine_references(),
            output_dir=tmp_path / name)
        response = process_job(request)
        assert response["status"] == "ready", response["issues"]
        return response

    first = _run("retry-a")
    second = _run("retry-b")
    marker_a = first["layout"]["mapping_confirmation"]
    marker_b = second["layout"]["mapping_confirmation"]
    # 两次重放（重试）的映射复核摘要与规则 pin 完全一致（仍 pin v1）
    assert marker_a["mapping_digest"] == marker_b["mapping_digest"] \
        == staged["block"]["mapping_digest"]
    assert marker_a["rule"] == marker_b["rule"] == \
        {"key": "kit_parts_v1", "version": 1}
    # 业务记录逐字段一致（同票重试一致）
    assert first["records"] == second["records"]
