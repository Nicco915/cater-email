"""本票窄范围残留审查测试（P2.5，全合成数据）。

覆盖：白名单 occurrence 审查生成新的不可变 plan 版本（原 issue 保留 +
reviewed 元数据）、source_reviews 留痕与事件、未知审批类别/跨票/哈希/
sheet/cell 不符/过期 plan/批次关闭一律拒绝、重复审查拒绝、
TEMPLATE_RESIDUE_ROWS 语义、金额阻断绝不可审查放行，以及确认与执行期
消费（cater.core.residue 共享语义）。
"""
from __future__ import annotations

import json

import pytest

from cater.app.batches import BatchService
from cater.app.errors import ValidationError
from cater.core.residue import (REVIEWABLE_CODES, apply_residue_reviews,
                                approved_residue_occurrences,
                                issue_blocking_after_review,
                                residue_review_meta)

from batchkit import import_two_ticket


def _inject_issue(preview: dict, *, filename: str, code: str,
                  sheet: str, cell: str,
                  blocking: bool = True) -> dict:
    """在预览副本上给持有该附件的候选注入精确来源定位的阻断 issue。"""
    issue = {
        "code": code,
        "record_key": None,
        "field": None,
        "message": f"合成残留：{code} @ {filename}/{sheet}!{cell}",
        "sources": [{"type": "workbook", "filename": filename,
                     "sheet": sheet, "cell": cell}],
        "required_action": "请核对来源",
        "blocking": blocking,
    }
    owner = next(
        c for c in preview["candidates"]
        if any(filename in (r.get("filenames") or [r.get("filename")])
               for r in c.get("source_refs") or []))
    owner["issues"].append(issue)
    preview["batch_ready"] = False
    return issue


def _candidate_binding(service, batch_id, filename):
    """从当前 plan 取持有指定附件的候选键与内容哈希。"""
    batch = service.batches.require_batch(batch_id)
    plan = service.batches.require_plan(str(batch["current_plan_id"]))
    preview = json.loads(str(plan["preview_json"]))
    for cand in preview["candidates"]:
        for ref in cand.get("source_refs") or []:
            if filename in (ref.get("filenames") or [ref.get("filename")]):
                return plan, str(cand["candidate_id"]), str(ref["sha256"])
    raise AssertionError(f"no candidate owns {filename}")


@pytest.fixture
def stale_bl_batch(service, monkeypatch):
    """两票批次，持有 a-invoice.xlsx 的候选带 STALE_BL_INVOICE 残留。"""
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


def _review_args(plan, key, sha, **overrides):
    args = {
        "base_plan_id": str(plan["id"]),
        "code": "STALE_BL_INVOICE",
        "candidate_key": key,
        "source_sha256": sha,
        "sheet": "Invoice",
        "cell": "A1",
        "actor": "operator-review",
        "reason": "旧 BL 页票号残留，人工核对为历史页脚，与本票金额无关",
    }
    args.update(overrides)
    return args


def _candidate(preview: dict, key: str) -> dict:
    return next(c for c in preview["candidates"]
                if str(c.get("candidate_id")) == key)


def test_review_creates_new_plan_version_preserving_facts(
        service, stale_bl_batch):
    batch_id, plan, key, sha = stale_bl_batch
    result = service.source_reviews.apply_review(batch_id,
                                                 **_review_args(plan, key, sha))
    review = result["review"]
    new_plan = result["plan"]
    assert review["approval_type"] == "stale_bl_invoice"
    assert review["plan_version"] == int(plan["version"])
    assert review["fingerprint"] == str(plan["source_fingerprint"])
    assert new_plan["version"] == int(plan["version"]) + 1
    assert new_plan["derived_from"] == str(plan["id"])
    assert str(service.batches.require_batch(batch_id)["current_plan_id"]) \
        == str(new_plan["id"])
    # 新版本：issue 事实保留 + reviewed 元数据，阻断经审查消除
    preview = json.loads(str(new_plan["preview_json"]))
    issue = _candidate(preview, key)["issues"][-1]
    assert issue["code"] == "STALE_BL_INVOICE"
    assert issue["blocking"] is True  # 事实原样保留
    meta = residue_review_meta(issue)
    assert meta is not None and meta["review_id"] == review["id"]
    assert not issue_blocking_after_review(issue)
    # 旧版本不可变：仍阻断、无 reviewed
    old_preview = json.loads(str(plan["preview_json"]))
    old_issue = _candidate(old_preview, key)["issues"][-1]
    assert residue_review_meta(old_issue) is None
    assert issue_blocking_after_review(old_issue)
    # 事件 + 登记表
    actions = [e["action"] for e in service.batches.events(batch_id)]
    assert "source_reviewed" in actions
    assert service.source_reviews.reviews(batch_id)[0]["id"] == review["id"]
    # 审查后确认阻断检查放行该 issue
    from cater.app.batches import issue_effectively_blocking
    assert not issue_effectively_blocking(issue)
    assert issue_effectively_blocking(old_issue)


def test_review_rejects_unknown_or_non_whitelisted_code(
        service, stale_bl_batch):
    batch_id, plan, key, sha = stale_bl_batch
    with pytest.raises(ValidationError, match="金额/身份冲突"):
        service.source_reviews.apply_review(
            batch_id, **_review_args(plan, key, sha, code="AMOUNT_MISMATCH"))
    with pytest.raises(ValidationError, match="未知或不允许"):
        service.source_reviews.apply_review(
            batch_id, **_review_args(plan, key, sha, code="STALE_BL_INVOICE "))


def test_review_rejects_binding_mismatches(service, stale_bl_batch):
    batch_id, plan, key, sha = stale_bl_batch
    other_sha = "a" * 64
    with pytest.raises(ValidationError):
        service.source_reviews.apply_review(
            batch_id, **_review_args(plan, key, sha,
                                     source_sha256=other_sha))
    with pytest.raises(ValidationError):
        service.source_reviews.apply_review(
            batch_id, **_review_args(plan, key, sha, sheet="Packing list"))
    with pytest.raises(ValidationError, match="不存在可审查"):
        service.source_reviews.apply_review(
            batch_id, **_review_args(plan, key, sha, cell="B9"))
    # 跨候选审查：occurrence 属于持有 a-invoice.xlsx 的候选，不能审到其他候选
    batch = service.batches.require_batch(batch_id)
    preview = json.loads(str(plan["preview_json"]))
    key_b = next(str(c["candidate_id"]) for c in preview["candidates"]
                 if str(c["candidate_id"]) != key)
    with pytest.raises(ValidationError):
        service.source_reviews.apply_review(
            batch_id, **_review_args(plan, key_b, sha))
    # 来源哈希格式
    with pytest.raises(ValidationError):
        service.source_reviews.apply_review(
            batch_id, **_review_args(plan, key, sha, source_sha256="xyz"))
    # 已确认建票的批次不能补授权
    assert batch["status"] == "open"


def test_review_rejects_stale_plan_and_requires_actor(service,
                                                      stale_bl_batch):
    batch_id, plan, key, sha = stale_bl_batch
    with pytest.raises(ValidationError, match="actor"):
        service.source_reviews.apply_review(
            batch_id, **_review_args(plan, key, sha, actor=""))
    with pytest.raises(ValidationError, match="理由"):
        service.source_reviews.apply_review(
            batch_id, **_review_args(plan, key, sha, reason="  "))
    # 不存在的 plan
    with pytest.raises(KeyError):
        service.source_reviews.apply_review(
            batch_id, **_review_args(plan, key, sha,
                                     base_plan_id="plan_missing"))
    # 制造新版本后旧 plan 过期
    first = service.source_reviews.apply_review(batch_id,
                                                **_review_args(plan, key, sha))
    with pytest.raises(ValidationError, match="过期"):
        service.source_reviews.apply_review(
            batch_id, **_review_args(plan, key, sha))
    # 新 plan 上同一 occurrence 已审查，重复审查拒绝
    new_plan = first["plan"]
    with pytest.raises(ValidationError, match="不存在可审查"):
        service.source_reviews.apply_review(batch_id,
                                            **_review_args(new_plan, key, sha))


def test_review_rejects_tampered_asset(service, stale_bl_batch):
    """审查登记在确认锁内重算实际资产文件哈希：内容被篡改即整体拒绝，
    零写入（绝不只信 preview 里的来源引用）。"""
    from pathlib import Path

    batch_id, plan, key, sha = stale_bl_batch
    row = service.db.fetchone(
        "SELECT path FROM batch_assets WHERE batch_id = ? AND sha256 = ?",
        (batch_id, sha))
    path = Path(str(row["path"]))
    path.write_bytes(path.read_bytes() + b"tampered")
    before = len(service.source_reviews.reviews(batch_id))
    with pytest.raises(ValidationError, match="篡改"):
        service.source_reviews.apply_review(batch_id,
                                            **_review_args(plan, key, sha))
    assert len(service.source_reviews.reviews(batch_id)) == before
    batch = service.batches.require_batch(batch_id)
    assert str(batch["current_plan_id"]) == str(plan["id"])


def test_template_residue_rows_code_semantics(service, monkeypatch):
    """TEMPLATE_RESIDUE_ROWS 同样走 occurrence 绑定审查（P2.5 必覆盖）。"""
    original = BatchService._run_inspect

    def patched(self, batch_id, *, assignments=None):
        preview = original(self, batch_id, assignments=assignments)
        _inject_issue(preview, code="TEMPLATE_RESIDUE_ROWS",
                      filename="a-invoice.xlsx", sheet="Invoice", cell="C33")
        return preview

    monkeypatch.setattr(BatchService, "_run_inspect", patched)
    batch_id, _ = import_two_ticket(service)
    plan, key, sha = _candidate_binding(service, batch_id, "a-invoice.xlsx")
    assert REVIEWABLE_CODES["TEMPLATE_RESIDUE_ROWS"] == "template_residue_rows"
    outcome = service.source_reviews.apply_review(
        batch_id, base_plan_id=str(plan["id"]), code="TEMPLATE_RESIDUE_ROWS",
        candidate_key=key, source_sha256=sha, sheet="Invoice", cell="C33",
        actor="op", reason="模板尾行残留，确认为非业务行")
    assert outcome["review"]["approval_type"] == "template_residue_rows"
    new_preview = json.loads(str(outcome["plan"]["preview_json"]))
    issue = _candidate(new_preview, key)["issues"][-1]
    assert not issue_blocking_after_review(issue)


def test_amount_conflict_cannot_be_reviewed_away(service, monkeypatch):
    """金额阻断 issue 即使用伪造的 reviewed 元数据也绝不放行。"""
    original = BatchService._run_inspect

    def patched(self, batch_id, *, assignments=None):
        preview = original(self, batch_id, assignments=assignments)
        issue = _inject_issue(preview, code="AMOUNT_MISMATCH",
                              filename="a-invoice.xlsx", sheet="Invoice",
                              cell="G6")
        # 模拟伪造 reviewed 元数据（模型/请求注入）
        issue["reviewed"] = [{
            "review_id": "srev_forged", "code": "AMOUNT_MISMATCH",
            "approval_type": "stale_bl_invoice", "sheet": "Invoice",
            "cell": "G6", "actor": "model", "reason": "auto",
        }]
        return preview

    monkeypatch.setattr(BatchService, "_run_inspect", patched)
    batch_id, _ = import_two_ticket(service)
    plan, key, sha = _candidate_binding(service, batch_id, "a-invoice.xlsx")
    with pytest.raises(ValidationError, match="不允许的审查类别"):
        service.source_reviews.apply_review(
            batch_id, base_plan_id=str(plan["id"]), code="AMOUNT_MISMATCH",
            candidate_key=key, source_sha256=sha, sheet="Invoice", cell="G6",
            actor="op", reason="试图放行金额冲突")
    # 共享语义：伪造元数据对非白名单 code 无效
    preview = json.loads(str(plan["preview_json"]))
    forged = _candidate(preview, key)["issues"][-1]
    assert residue_review_meta(forged) is None
    assert issue_blocking_after_review(forged)


def test_execution_residue_semantics_shared(service):
    """执行期再生阻断按已确认候选的 occurrence 精确消除；金额阻断不动。
    审查必须绑定本票候选与实际资产内容哈希，缺任一绑定即无效。"""
    sha_a = "a" * 64
    candidate = {
        "candidate_id": "cand_1",
        "source_refs": [{"filename": "a.xlsx", "sha256": sha_a}],
        "issues": [
            {"code": "STALE_BL_INVOICE", "blocking": True,
             "sources": [{"filename": "a.xlsx", "sheet": "Invoice",
                          "cell": "A1"}],
             "reviewed": [{
                 "review_id": "srev_1", "code": "STALE_BL_INVOICE",
                 "approval_type": "stale_bl_invoice",
                 "filename": "a.xlsx", "sheet": "Invoice", "cell": "A1",
                 "candidate_key": "cand_1", "source_sha256": sha_a,
                 "actor": "op", "created_at": "2026-11-12T00:00:00Z"}]},
        ]
    }
    approved = approved_residue_occurrences(candidate)
    assert len(approved) == 1 and approved[0]["cell"] == "A1"
    # 执行期再生的同 occurrence 阻断被消除，事实保留
    regenerated = [
        {"code": "STALE_BL_INVOICE", "blocking": True,
         "sources": [{"filename": "a.xlsx", "sheet": "Invoice",
                      "cell": "A1"}]},
        {"code": "AMOUNT_MISMATCH", "blocking": True,
         "sources": [{"filename": "a.xlsx", "sheet": "Invoice",
                      "cell": "G6"}]},
    ]
    cleared = apply_residue_reviews(regenerated, candidate)
    assert len(cleared) == 1
    assert regenerated[0]["blocking"] is False
    assert regenerated[0]["residue_review_id"] == "srev_1"
    assert regenerated[1]["blocking"] is True  # 金额阻断绝不受影响
    # 不同 cell 的残留不被误消（精确 occurrence 绑定）
    other = [{"code": "STALE_BL_INVOICE", "blocking": True,
              "sources": [{"filename": "a.xlsx", "sheet": "Invoice",
                           "cell": "A2"}]}]
    assert apply_residue_reviews(other, candidate) == []
    assert other[0]["blocking"] is True


def test_execution_residue_binding_and_multi_source_coverage(service):
    """执行期复核的绑定防线：候选绑定/资产哈希绑定/ occurrence 绑定/
    多来源全覆盖；旧审查绝不移植到新映射或新资产。"""
    sha_a = "a" * 64
    sha_a2 = "b" * 64

    def _candidate(sha=sha_a, candidate_key="cand_1",
                   reviewed_overrides=None, sources=None):
        reviewed = {
            "review_id": "srev_1", "code": "STALE_BL_INVOICE",
            "approval_type": "stale_bl_invoice",
            "filename": "a.xlsx", "sheet": "Invoice", "cell": "A1",
            "candidate_key": candidate_key, "source_sha256": sha_a,
            "actor": "op", "created_at": "2026-11-12T00:00:00Z",
        }
        reviewed.update(reviewed_overrides or {})
        return {
            "candidate_id": "cand_1",
            "source_refs": [{"filename": "a.xlsx", "sha256": sha}],
            "issues": [{
                "code": "STALE_BL_INVOICE", "blocking": True,
                "sources": sources or [
                    {"filename": "a.xlsx", "sheet": "Invoice",
                     "cell": "A1"}],
                "reviewed": [reviewed]}],
        }

    # 缺 source_sha256 绑定的审查元数据无效
    forged = _candidate()
    del forged["issues"][0]["reviewed"][0]["source_sha256"]
    assert residue_review_meta(forged["issues"][0]) is None
    assert approved_residue_occurrences(forged) == []
    # 审查 occurrence 与 issue 自身来源不符（凭空白名单元数据不放行）
    mismatch = _candidate(reviewed_overrides={"cell": "Z9"})
    assert residue_review_meta(mismatch["issues"][0]) is None
    # 审查绑定别票 → 不移植到本票
    cross = _candidate(reviewed_overrides={"candidate_key": "cand_other"})
    assert approved_residue_occurrences(cross) == []
    # 资产内容已变化（同文件名不同哈希）→ 旧审查失效
    replaced = _candidate(sha=sha_a2)
    assert approved_residue_occurrences(replaced) == []

    # 多来源 occurrence：全部精确批准才消除阻断
    two_sources = [
        {"filename": "a.xlsx", "sheet": "Invoice", "cell": "A1"},
        {"filename": "a.xlsx", "sheet": "Invoice", "cell": "A2"},
    ]
    partial = _candidate(sources=two_sources)
    regenerated = [{"code": "STALE_BL_INVOICE", "blocking": True,
                    "sources": two_sources}]
    assert apply_residue_reviews(regenerated, partial) == []
    assert regenerated[0]["blocking"] is True
    both = _candidate(sources=two_sources)
    both["issues"][0]["reviewed"].append({
        "review_id": "srev_2", "code": "STALE_BL_INVOICE",
        "approval_type": "stale_bl_invoice",
        "filename": "a.xlsx", "sheet": "Invoice", "cell": "A2",
        "candidate_key": "cand_1", "source_sha256": sha_a,
        "actor": "op", "created_at": "2026-11-12T00:00:00Z"})
    cleared = apply_residue_reviews(regenerated, both)
    assert {c["cell"] for c in cleared} == {"A1", "A2"}
    assert regenerated[0]["blocking"] is False


def test_review_enables_confirmation(service, stale_bl_batch):
    """残留审查后该候选可正常选入建票；未审查候选不受影响。"""
    batch_id, plan, key, sha = stale_bl_batch
    result = service.source_reviews.apply_review(batch_id,
                                                 **_review_args(plan, key, sha))
    new_plan = result["plan"]
    keys = [c["candidate_id"]
            for c in json.loads(str(new_plan["preview_json"]))["candidates"]]
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=str(new_plan["id"]),
        fingerprint=str(new_plan["source_fingerprint"]),
        selected=keys, exclusions={}, actor="confirmer")
    assert outcome["batch"]["status"] == "materialized"
    assert len(outcome["tasks"]) == 2
    # 已确认建票后批次关闭，审查/确认一律拒绝
    with pytest.raises(ValidationError, match="不允许登记审查"):
        service.source_reviews.apply_review(batch_id,
                                            **_review_args(new_plan, key, sha))
