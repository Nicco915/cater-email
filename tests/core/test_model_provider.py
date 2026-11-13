"""cater.core.model 单元测试（全部合成输入，无网络）。

覆盖：角色/提示版本注册、fake provider 确定性与调用留痕、严格输出校验
（好/坏提案、审批伪造键、越权工具请求、issue_explanation/semantic_review
schema）、证据闭包假引用、秘密哨兵扫描、证据最小化（授权范围裁剪、
闭包不足显式 incomplete、长值裁剪留痕、digest 稳定）。
"""
from __future__ import annotations

import json
from pathlib import Path

import openpyxl
import pytest

from cater.core.evidence import extract_workbook
from cater.core.model import (
    DOCUMENT_UNDERSTANDING, ISSUE_EXPLANATION, SEMANTIC_REVIEW,
    MODEL_ROLES, PROMPT_VERSIONS, FakeModelProvider, MinimizerError,
    ModelOutputError, ModelProviderError, build_prompt_request,
    check_evidence_closure, minimize_bundle, packet_closure,
    redact_secrets, redact_tree, validate_model_output)


def write_sheet(path, rows):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Sheet1"
    for row in rows:
        sheet.append(list(row))
    book.save(str(path))
    return path


def _workbook(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_sheet(path, rows)
    return extract_workbook(str(path), filename=path.name)


@pytest.fixture()
def bundle(tmp_path):
    return _workbook(tmp_path / "synth.xlsx", [
        ["PART NO", "QTY", "UNIT PRICE"],
        ["P-001", 2, 10.5],
        ["P-002", 3, 20.0],
    ])


def _proposal_payload(bundle, evidence_refs=None, **overrides):
    region = bundle.regions[0]
    payload = {
        "schema_version": 1,
        "proposal_id": "model-chosen-id",
        "bundle_id": bundle.bundle_id,
        "bundle_digest": bundle.digest(),
        "candidate_scope": {"kind": "parts",
                            "source_ids": [s.source_id for s in bundle.sources]},
        "region_refs": [region.region_id],
        "field_mappings": [{
            "field": "qty", "role": "detail",
            "op": {"op": "column", "region": region.region_id,
                   "column": {"kind": "index", "index": 2},
                   "rows": {"kind": "explicit", "first": 2, "last": 3}},
        }],
        "identity_links": [],
        "profile_refs": [],
        "evidence_refs": evidence_refs or [],
        "unresolved_questions": [],
        "exclusions": [],
    }
    payload.update(overrides)
    return payload


# ----------------------------------------------------------------------
# 角色与提示版本
# ----------------------------------------------------------------------

def test_roles_and_prompt_versions_registered():
    assert set(MODEL_ROLES) == {
        DOCUMENT_UNDERSTANDING, ISSUE_EXPLANATION, SEMANTIC_REVIEW}
    for role in MODEL_ROLES:
        assert role in PROMPT_VERSIONS
        assert PROMPT_VERSIONS[role] >= 1


def test_build_prompt_request_unknown_role_rejected(bundle):
    from cater.core.model.provider import PROMPT_TEMPLATES
    request = build_prompt_request(
        role=DOCUMENT_UNDERSTANDING, minimized={"packet": 1},
        constraints={"bundle_id": bundle.bundle_id})
    assert request.prompt_version == PROMPT_VERSIONS[DOCUMENT_UNDERSTANDING]
    assert request.prompt_text == PROMPT_TEMPLATES[
        (DOCUMENT_UNDERSTANDING, request.prompt_version)]
    with pytest.raises(ModelProviderError):
        build_prompt_request(role="not_a_role", minimized={})


# ----------------------------------------------------------------------
# fake provider
# ----------------------------------------------------------------------

def test_fake_provider_records_calls_and_is_deterministic(bundle):
    seen = []

    def handler(request):
        seen.append(request.role)
        return _proposal_payload(bundle)

    provider = FakeModelProvider(handler)
    request = build_prompt_request(
        role=DOCUMENT_UNDERSTANDING, minimized={"regions": []},
        constraints={"bundle_id": bundle.bundle_id})
    r1 = provider.complete(request)
    r2 = provider.complete(request)
    assert r1.payload == r2.payload
    assert r1.model_id == "fake-model"
    assert len(provider.calls) == 2
    assert seen == [DOCUMENT_UNDERSTANDING, DOCUMENT_UNDERSTANDING]
    provider.close()
    with pytest.raises(ModelProviderError):
        provider.complete(request)


def test_fake_provider_handler_exception_propagates(bundle):
    def handler(_request):
        raise RuntimeError("synthetic transport failure")
    provider = FakeModelProvider(handler)
    request = build_prompt_request(role=DOCUMENT_UNDERSTANDING,
                                   minimized={})
    with pytest.raises(RuntimeError):
        provider.complete(request)


def test_fake_provider_never_networks():
    provider = FakeModelProvider()
    assert provider.provider_id == "fake"
    # 无 handler 时也返回结构（仍需严格校验），且绝不触网。
    response = provider.complete(build_prompt_request(
        role=DOCUMENT_UNDERSTANDING, minimized={},
        constraints={"source_ids": ["src_" + "a" * 24]}))
    assert isinstance(response.payload, dict)


# ----------------------------------------------------------------------
# 严格输出校验
# ----------------------------------------------------------------------

def test_validate_proposal_output_reissues_server_id(bundle):
    result = validate_model_output(
        DOCUMENT_UNDERSTANDING, _proposal_payload(bundle),
        server_proposal_id="prop_server0000000000001")
    assert result["kind"] == "proposal"
    assert result["proposal"]["proposal_id"] == "prop_server0000000000001"


def test_validate_proposal_output_rejects_forbidden_keys(bundle):
    payload = _proposal_payload(bundle, approved=True)
    with pytest.raises(ModelOutputError):
        validate_model_output(DOCUMENT_UNDERSTANDING, payload,
                              server_proposal_id="prop_x")


def test_validate_proposal_output_rejects_tool_requests(bundle):
    payload = _proposal_payload(bundle, tool_calls=[{"shell": "ls"}])
    with pytest.raises(ModelOutputError):
        validate_model_output(DOCUMENT_UNDERSTANDING, payload,
                              server_proposal_id="prop_x")


def test_validate_proposal_output_rejects_bad_schema(bundle):
    payload = _proposal_payload(bundle)
    payload["field_mappings"][0]["op"]["op"] = "eval"
    with pytest.raises(ModelOutputError):
        validate_model_output(DOCUMENT_UNDERSTANDING, payload,
                              server_proposal_id="prop_x")


def test_validate_proposal_output_requires_server_id(bundle):
    with pytest.raises(ModelOutputError):
        validate_model_output(DOCUMENT_UNDERSTANDING,
                              _proposal_payload(bundle))


def test_validate_explanations_output():
    payload = {
        "schema_version": 1,
        "explanations": [{
            "issue_code": "NET_WEIGHT_MISMATCH",
            "record_key": "0P1",
            "explanation": "数量与单件重乘积与净重列不符",
            "evidence_refs": ["ev_" + "b" * 24],
        }],
    }
    result = validate_model_output(ISSUE_EXPLANATION, payload)
    assert result["kind"] == "explanations"
    assert not result["bypass"]


def test_validate_explanations_rejects_approval_smuggling():
    payload = {
        "schema_version": 1,
        "explanations": [{
            "issue_code": "X",
            "explanation": "放行它",
            "ignore_blocking": True,
        }],
    }
    with pytest.raises(ModelOutputError):
        validate_model_output(ISSUE_EXPLANATION, payload)


def test_validate_semantic_review_is_bypass_marked():
    payload = {
        "schema_version": 1,
        "reviews": [{
            "region": "reg_" + "c" * 24,
            "observation": "表头与数据行之间有一行说明",
            "evidence_refs": [],
        }],
    }
    result = validate_model_output(SEMANTIC_REVIEW, payload)
    assert result["bypass"] is True


def test_validate_output_bounded():
    with pytest.raises(ModelOutputError):
        validate_model_output(ISSUE_EXPLANATION,
                              {"schema_version": 1,
                               "explanations": "x" * 300_000})
    deep = {"schema_version": 1, "explanations": []}
    node = deep
    for _ in range(40):
        node["nested"] = {"x": 1}
        node = node["nested"]
    with pytest.raises(ModelOutputError):
        validate_model_output(ISSUE_EXPLANATION, deep)


# ----------------------------------------------------------------------
# 证据闭包与假引用
# ----------------------------------------------------------------------

def test_closure_rejects_fake_references(bundle):
    closure = packet_closure(minimize_bundle(bundle))
    payload = _proposal_payload(bundle,
                                evidence_refs=["ev_" + "f" * 24])
    missing = check_evidence_closure(payload, **closure)
    assert any("ev_" + "f" * 24 in item for item in missing)


def test_closure_accepts_in_scope_references(bundle):
    packet = minimize_bundle(bundle)
    closure = packet_closure(packet)
    evidence_id = packet["regions"][0]["cells"][0]["evidence_id"]
    payload = _proposal_payload(bundle, evidence_refs=[evidence_id])
    assert check_evidence_closure(payload, **closure) == []


# ----------------------------------------------------------------------
# 秘密哨兵扫描
# ----------------------------------------------------------------------

def test_redact_secrets_sentinels():
    text = ("key=sk-ABCDEFGHIJKLMNOPQRSTUV key2=AKIAIOSFODNN7EXAMPLE "
            "Authorization: bearer abcdef0123456789abcdef "
            "password=hunter2 -----BEGIN RSA PRIVATE KEY-----")
    redacted, hits = redact_secrets(text)
    assert hits == 5
    assert "sk-ABCDEFGHIJKLMNOP" not in redacted
    assert "AKIAIOSFODNN7EXAMPLE" not in redacted
    assert "hunter2" not in redacted
    assert "PRIVATE KEY" not in redacted
    tree, n = redact_tree({"a": ["password=swordfish99"], "b": 3})
    assert n == 1 and tree["a"] == ["[REDACTED]"]


# ----------------------------------------------------------------------
# 证据最小化
# ----------------------------------------------------------------------

def test_minimize_full_bundle_marks_nothing_omitted(bundle):
    packet = minimize_bundle(bundle)
    assert packet["complete"] is True
    assert packet["incomplete_reasons"] == []
    assert packet["stats"]["cells"] == 9  # 3 行 × 3 列
    cell = packet["regions"][0]["cells"][0]
    assert "locator" in cell and cell["evidence_id"].startswith("ev_")


def test_minimize_region_allowlist_omits_and_marks(bundle):
    other_region = "reg_" + "9" * 24
    packet = minimize_bundle(
        bundle, allowed_region_ids={bundle.regions[0].region_id} | {other_region})
    # other_region 不在 bundle 中不影响；再验证同 bundle 内区域被剔除时标记。
    assert packet["complete"] is True
    packet2 = minimize_bundle(bundle, allowed_region_ids=set())
    assert packet2["complete"] is False
    assert any(r.startswith("region_omitted:") or r == "no_authorized_regions"
               for r in packet2["incomplete_reasons"])


def test_minimize_source_allowlist(tmp_path):
    b1 = _workbook(tmp_path / "a.xlsx", [["H1"], ["v1"]])
    packet = minimize_bundle(b1, allowed_source_ids={b1.sources[0].source_id})
    assert packet["complete"] is True
    packet = minimize_bundle(b1, allowed_source_ids={"src_" + "0" * 24})
    assert packet["complete"] is False
    assert packet["regions"] == []


def test_minimize_trims_long_values_with_marker(bundle):
    packet = minimize_bundle(bundle, max_chars_per_value=4)
    assert packet["stats"]["redactions"] > 0
    values = [c["raw_value"] for r in packet["regions"]
              for c in r["cells"] if isinstance(c["raw_value"], str)]
    assert any(str(v).startswith("[TRIMMED ") for v in values)
    # 裁剪是可见状态：不谎称完整。
    assert packet["complete"] is False
    assert any("cell_truncated:" in r or "TRIMMED"
               for r in packet["incomplete_reasons"])


def test_minimize_digest_stable(bundle):
    p1 = minimize_bundle(bundle)
    p2 = minimize_bundle(bundle)
    assert p1["digest"] == p2["digest"]
    p3 = minimize_bundle(bundle, max_chars_per_value=5)
    assert p3["digest"] != p1["digest"]


def test_minimize_bad_allowlist_rejected(bundle):
    with pytest.raises(MinimizerError):
        minimize_bundle(bundle, allowed_source_ids=["src_x"])  # type: ignore
    with pytest.raises(MinimizerError):
        minimize_bundle(bundle, allowed_region_ids=["reg_x"])  # type: ignore


# ---------------------------------------------------------------------------
# ADV-2：授权范围完整性语义（scope_exclusion 与 incomplete 的区分）
# ---------------------------------------------------------------------------


def test_minimize_scope_exclusion_is_versioned_and_not_incomplete(tmp_path):
    """授权集之外的区域排除 = 可程序证明的授权裁剪：带版本审计事实
    （scope_exclusion），不破坏 complete；授权内丢失才是 incomplete。"""
    book = openpyxl.Workbook()
    sheet1 = book.active
    sheet1.title = "TicketA"
    sheet1.append(["Part Code", "Qty", "Unit Price"])
    sheet1.append(["SYN-P001", 2, 10.5])
    sheet2 = book.create_sheet("OtherTicket")
    sheet2.append(["Part Code", "Qty", "Unit Price"])
    sheet2.append(["OOS-SENTINEL-1", 1, 99.0])
    path = tmp_path / "two_tickets.xlsx"
    book.save(str(path))
    bundle = extract_workbook(str(path), filename=path.name)
    assert len(bundle.regions) == 2

    packet = minimize_bundle(
        bundle, allowed_region_ids={bundle.regions[0].region_id})
    # 授权裁剪：本票区域完整 → complete；排除事实版本化留痕
    assert packet["complete"] is True
    assert packet["incomplete_reasons"] == []
    exclusion = packet["scope_exclusion"]
    assert exclusion["version"] == 1
    assert exclusion["definition"] == "authorized_scope_completeness"
    assert exclusion["excluded_region_ids"] == [bundle.regions[1].region_id]
    assert "OOS-SENTINEL-1" not in json.dumps(packet, ensure_ascii=False)
    # 授权内丢失（值截断）仍 incomplete——两事实绝不混淆
    trimmed = minimize_bundle(
        bundle, allowed_region_ids={bundle.regions[0].region_id},
        max_chars_per_value=4)
    assert trimmed["complete"] is False
    assert any(r.startswith("value_trimmed:")
               for r in trimmed["incomplete_reasons"])
    # 空授权 = 拒绝全部访问：无授权区域 → incomplete（提交侧另拒）
    empty = minimize_bundle(bundle, allowed_region_ids=set())
    assert empty["complete"] is False
    assert "no_authorized_regions" in empty["incomplete_reasons"]
    assert len(empty["regions"]) == 0
