"""映射规则注册表与提案存储测试（P2.1/P2.2，全合成数据）。

覆盖：模板严格校验（禁实例引用/审批键）、版本不可变与 parent 链、
draft/enabled/disabled 生命周期审核留痕、程序匹配（0/多匹配语义、
缺条件不匹配、rejects AND 语义）、profile pin 必须冻结当前代码实际
定义（空 pins/版本漂移/摘要漂移一律拒绝），以及提案登记/决定的伪造
防线（采用只认服务端保存的验证证据，并发双决定 rowcount 阻断）。
"""
from __future__ import annotations

import io

import openpyxl
import pytest

from cater.app.errors import ValidationError
from cater.app.registry import RuleTemplateError, current_pins, rule_applies
from cater.core.evidence import extract_workbook
from cater.core.mapping import get_profile, profile_definition_digest, \
    validate_mapping


def _template(**overrides) -> dict:
    template = {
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
    template.update(overrides)
    return template


def _create(service, **kwargs):
    kwargs.setdefault("rule_key", "parts_std_v1")
    kwargs.setdefault("name", "标准配件发票")
    kwargs.setdefault("mapping_template", _template())
    kwargs.setdefault("applies_to", {"kind": "parts",
                                     "profile": "parts_invoice_v1"})
    kwargs.setdefault("profile_pins", current_pins(["parts_invoice_v1"]))
    kwargs.setdefault("actor", "operator-1")
    kwargs.setdefault("role", "operator")
    kwargs.setdefault("reason", "首版登记")
    return service.rule_registry.create_rule(**kwargs)


# ---------------------------------------------------------------------------
# 模板严格校验
# ---------------------------------------------------------------------------

def test_template_with_instance_refs_rejected(service):
    for forbidden in ("bundle_id", "bundle_digest", "region_refs",
                      "evidence_refs"):
        with pytest.raises(RuleTemplateError):
            _create(service, mapping_template=_template(**{forbidden: "x"}))
    # 审批伪造键绝不属于模板
    for forbidden in ("approved", "ready", "ignore_blocking",
                      "value_override", "review"):
        with pytest.raises(RuleTemplateError):
            _create(service, mapping_template=_template(**{forbidden: True}))


def test_template_structure_validation(service):
    with pytest.raises(RuleTemplateError):
        _create(service, mapping_template=_template(schema_version=2))
    with pytest.raises(RuleTemplateError):
        _create(service, mapping_template=_template(candidate_scope_kind="x"))
    # header 列定位不得携带实例坐标 header_row
    bad = _template()
    bad["field_mappings"][0]["op"]["column"]["header_row"] = 7
    with pytest.raises(RuleTemplateError):
        _create(service, mapping_template=bad)
    # rows 只允许 explicit / after_header
    bad2 = _template()
    bad2["field_mappings"][0]["op"]["rows"] = {"kind": "weird"}
    with pytest.raises(RuleTemplateError):
        _create(service, mapping_template=bad2)


def test_meta_requires_real_actor_and_reason(service):
    with pytest.raises(ValidationError):
        _create(service, actor="")
    with pytest.raises(ValidationError):
        _create(service, rule_key="9bad")


# ---------------------------------------------------------------------------
# 生命周期：不可变版本 + parent 链 + 审核留痕
# ---------------------------------------------------------------------------

def test_create_enable_disable_lifecycle_audited(service):
    rule = _create(service)
    assert rule["status"] == "draft"
    assert rule["version"] == 1

    enabled = service.rule_registry.review_rule(
        rule_key="parts_std_v1", version=1, action="enable",
        actor="reviewer-1", role="reviewer", reason="测试源通过")
    assert enabled["status"] == "enabled"
    # 重复 enable / 错误方向一律拒绝
    with pytest.raises(ValidationError):
        service.rule_registry.review_rule(
            rule_key="parts_std_v1", version=1, action="enable",
            actor="r", role="reviewer", reason="again")
    with pytest.raises(ValidationError):
        service.rule_registry.review_rule(
            rule_key="parts_std_v1", version=1, action="disable",
            actor="", role="reviewer", reason="no actor")
    disabled = service.rule_registry.review_rule(
        rule_key="parts_std_v1", version=1, action="disable",
        actor="reviewer-2", role="reviewer", reason="停用演练")
    assert disabled["status"] == "disabled"
    with pytest.raises(ValidationError):
        service.rule_registry.review_rule(
            rule_key="parts_std_v1", version=1, action="disable",
            actor="r", role="reviewer", reason="again")
    # 审核审计完整留痕
    reviews = service.rule_registry.reviews("parts_std_v1", 1)
    assert [r["action"] for r in reviews] == ["create", "enable", "disable"]
    assert all(r["actor"] for r in reviews)


def test_supersede_keeps_old_version_immutable(service):
    _create(service)
    template_v2 = _template()
    template_v2["field_mappings"].append(
        {"field": "net_weight", "role": "detail",
         "op": {"op": "column", "column": {"kind": "index", "index": 4},
                "rows": {"kind": "after_header", "stop_at": "total"}}})
    v2 = service.rule_registry.supersede_rule(
        rule_key="parts_std_v1", base_version=1,
        mapping_template=template_v2, actor="operator-2", role="operator",
        reason="增加净重列")
    assert v2["version"] == 2
    assert v2["status"] == "draft"  # 新版本必须重新审核
    assert v2["parent_key"] == "parts_std_v1"
    assert v2["parent_version"] == 1
    # 旧版本内容原样保留（不可原地改）
    v1 = service.rule_registry.require_rule("parts_std_v1", 1)
    assert len(v1["mapping_template"]["field_mappings"]) == 3
    assert v1["created_by"] == "operator-1"
    reviews = service.rule_registry.reviews("parts_std_v1", 2)
    assert [r["action"] for r in reviews] == ["supersede"]


# ---------------------------------------------------------------------------
# 程序匹配：0/多匹配均返回集合，由调用方阻断
# ---------------------------------------------------------------------------

def test_match_rules_filters_and_multi_match(service):
    _create(service)
    _create(service, rule_key="parts_wide_v1", name="宽适用",
            applies_to={"kind": "parts"})
    assert service.rule_registry.match_rules() == []  # draft 不参与匹配
    service.rule_registry.review_rule(
        rule_key="parts_std_v1", version=1, action="enable",
        actor="r", role="reviewer", reason="ok")
    service.rule_registry.review_rule(
        rule_key="parts_wide_v1", version=1, action="enable",
        actor="r", role="reviewer", reason="ok")
    matched = service.rule_registry.match_rules(kind="parts",
                                                profile="parts_invoice_v1")
    assert {r["rule_key"] for r in matched} == {"parts_std_v1", "parts_wide_v1"}
    # 多匹配必须被调用方识别（返回集合而非任取其一）
    assert len(service.rule_registry.match_rules(
        kind="parts", profile="parts_invoice_v1")) == 2
    # 声明了 applies_to.profile 的规则在 profile 未知时不匹配（缺条件
    # 即不匹配，绝不“碰巧命中”）
    assert {r["rule_key"] for r in service.rule_registry.match_rules(
        kind="parts")} == {"parts_wide_v1"}
    # kind 过滤
    assert service.rule_registry.match_rules(kind="machine") == []
    # rejects 生效
    _create(service, rule_key="parts_no_x", name="排除条件",
            applies_to={"kind": "parts"},
            rejects=[{"conditions": {"dealer": "X"}}])
    service.rule_registry.review_rule(
        rule_key="parts_no_x", version=1, action="enable",
        actor="r", role="reviewer", reason="ok")
    both = service.rule_registry.match_rules(
        kind="parts", conditions={"dealer": "X"})
    assert "parts_no_x" not in {r["rule_key"] for r in both}
    kept = service.rule_registry.match_rules(
        kind="parts", conditions={"dealer": "Y"})
    assert "parts_no_x" in {r["rule_key"] for r in kept}


def test_profile_pins_must_freeze_current_definition(service):
    """创建/替代时必须为全部 profile_ref 冻结当前代码实际定义：
    空 pins、缺 pin、pin 未实现 profile、版本/摘要与当前代码不符一律
    拒绝——绝不接受空 pins（stage 会静默换版本）或凭旧摘要冒充。"""
    # 空 pins 拒绝
    with pytest.raises(ValidationError, match="缺少 profile 的 pin"):
        _create(service, profile_pins={})
    with pytest.raises(ValidationError, match="缺少 profile 的 pin"):
        _create(service, profile_pins=None)
    # pin 结构非法
    with pytest.raises(ValidationError):
        _create(service, profile_pins={"parts_invoice_v1": 2})
    with pytest.raises(ValidationError):
        _create(service, profile_pins={
            "parts_invoice_v1": {"version": 0,
                                 "definition_digest": "0" * 64}})
    # 版本与当前代码不符
    profile = get_profile("parts_invoice_v1")
    digest = profile_definition_digest(profile)
    with pytest.raises(ValidationError, match="版本"):
        _create(service, profile_pins={
            "parts_invoice_v1": {"version": profile["version"] + 1,
                                 "definition_digest": digest}})
    # 摘要与当前代码定义不符
    with pytest.raises(ValidationError, match="定义摘要"):
        _create(service, profile_pins={
            "parts_invoice_v1": {"version": profile["version"],
                                 "definition_digest": "0" * 64}})
    # pin 未实现的 profile
    with pytest.raises(ValidationError, match="未实现"):
        _create(service, profile_pins={
            "parts_invoice_v1": {"version": profile["version"],
                                 "definition_digest": digest},
            "parts_unknown_v9": {"version": 1,
                                 "definition_digest": digest}})
    # 合法 pin：冻结当前实际定义
    rule = _create(service, profile_pins={
        "parts_invoice_v1": {"version": profile["version"],
                             "definition_digest": digest}})
    assert rule["profile_pins"] == {
        "parts_invoice_v1": {"version": profile["version"],
                             "definition_digest": digest}}


def test_enable_rejects_pin_drift(service, monkeypatch):
    """enable 前复核 pin 仍是当前代码定义：版本漂移/定义漂移即拒绝，
    必须显式以新版本替代，绝不带漂移 pin 启用。"""
    import copy

    from cater.core.mapping import profiles as profiles_mod

    _create(service)
    bumped = copy.deepcopy(get_profile("parts_invoice_v1"))
    bumped["version"] += 1
    monkeypatch.setitem(profiles_mod.PROFILES, "parts_invoice_v1", bumped)
    with pytest.raises(ValidationError, match="漂移|替代"):
        service.rule_registry.review_rule(
            rule_key="parts_std_v1", version=1, action="enable",
            actor="reviewer-1", role="reviewer", reason="漂移后启用")
    monkeypatch.undo()

    _create(service, rule_key="parts_std_v2", name="摘要漂移反例")
    mutated = copy.deepcopy(get_profile("parts_invoice_v1"))
    mutated["header_aliases"] = dict(mutated["header_aliases"])
    mutated["header_aliases"]["qty"] = ["qty", "数量", "改动别名"]
    monkeypatch.setitem(profiles_mod.PROFILES, "parts_invoice_v1", mutated)
    with pytest.raises(ValidationError, match="摘要|替代"):
        service.rule_registry.review_rule(
            rule_key="parts_std_v2", version=1, action="enable",
            actor="reviewer-1", role="reviewer", reason="摘要漂移后启用")


def test_rule_applies_strict_condition_semantics(service):
    """rule_applies 单一严格语义：声明的条件缺键即不匹配（AND），
    rejects 全部键命中才拒绝（AND）。"""
    _create(service, applies_to={
        "kind": "parts", "profile": "parts_invoice_v1",
        "conditions": {"dealer": "D1", "mso": "M1"}})
    rule = service.rule_registry.require_rule("parts_std_v1", 1)
    base = dict(kind="parts", profile="parts_invoice_v1")
    # 条件齐全且相等 → 适用
    assert rule_applies(rule, conditions={"dealer": "D1", "mso": "M1"},
                        **base) is None
    # 缺条件键 → 不匹配（绝不因“调用方没传条件”放行）
    assert rule_applies(rule, conditions={"dealer": "D1"}, **base) is not None
    assert rule_applies(rule, conditions=None, **base) is not None
    # 条件值不符 → 不匹配
    assert rule_applies(
        rule, conditions={"dealer": "D1", "mso": "M2"},
        **base) is not None
    # kind/profile 声明必须一致
    assert rule_applies(rule, kind="machine", profile="parts_invoice_v1",
                        conditions={"dealer": "D1", "mso": "M1"}) is not None
    # rejects：全部键命中才拒绝
    _create(service, rule_key="parts_rej_v1", name="拒绝条件",
            applies_to={"kind": "parts"},
            rejects=[{"conditions": {"dealer": "X", "mso": "M9"}}])
    rej = service.rule_registry.require_rule("parts_rej_v1", 1)
    assert rule_applies(rej, kind="parts", profile=None,
                        conditions={"dealer": "X"}) is None  # 部分命中不拒绝
    assert rule_applies(rej, kind="parts", profile=None,
                        conditions={"dealer": "X", "mso": "M9"}) is not None


# ---------------------------------------------------------------------------
# 提案存储：解析防线 + 决定独立性
# ---------------------------------------------------------------------------

def _bundle_and_proposal(tmp_path):
    path = tmp_path / "prop.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "CI"
    ws["A7"] = "Part Code"
    ws["B7"] = "Qty"
    ws["C7"] = "Unit Price"
    ws["A8"] = "0P1"
    ws["B8"] = 2
    ws["C8"] = 10.5
    ws["A9"] = "0P2"
    ws["B9"] = 3
    ws["C9"] = 4.25
    buf = io.BytesIO()
    wb.save(buf)
    path.write_bytes(buf.getvalue())
    bundle = extract_workbook(str(path))
    region = bundle.regions[0]
    src = bundle.sources[0].source_id
    proposal = {
        "schema_version": 1,
        "proposal_id": "mp_test915",
        "bundle_id": bundle.bundle_id,
        "bundle_digest": bundle.digest(),
        "candidate_scope": {"kind": "parts", "source_ids": [src]},
        "region_refs": [region.region_id],
        "profile_refs": [{"name": "parts_invoice_v1", "params": {}}],
        "field_mappings": [
            {"field": "part_code", "role": "detail",
             "op": {"op": "column", "region": region.region_id,
                    "column": {"kind": "header", "text": "Part Code",
                               "header_row": 7},
                    "rows": {"kind": "explicit", "first": 8, "last": 9}}},
            {"field": "qty", "role": "detail",
             "op": {"op": "column", "region": region.region_id,
                    "column": {"kind": "index", "index": 2},
                    "rows": {"kind": "explicit", "first": 8, "last": 9}}},
            {"field": "unit_price", "role": "detail",
             "op": {"op": "column", "region": region.region_id,
                    "column": {"kind": "index", "index": 3},
                    "rows": {"kind": "explicit", "first": 8, "last": 9}}},
        ],
    }
    return bundle, proposal


def test_proposal_record_and_decide(service, tmp_path):
    bundle, proposal = _bundle_and_proposal(tmp_path)
    validation = validate_mapping(
        bundle, proposal,
        trusted_scope={"source_ids": proposal["candidate_scope"]["source_ids"],
                       "boundaries": {}}).to_dict()
    # 验证证据在登记时由服务端保存（含完整 checks 与提案摘要）
    recorded = service.proposal_store.record_proposal(
        proposal=proposal, created_by="model-fake-1", validation=validation)
    assert recorded["status"] == "pending"
    assert recorded["validation"]["checks"]
    assert len(recorded["proposal_digest"]) == 64
    # 采用只认服务端保存的验证证据；调用方没有传入 checks 的入口
    adopted = service.proposal_store.decide_proposal(
        proposal_id="mp_test915", adopt=True, actor="operator-1",
        reason="验证通过，人工采用")
    assert adopted["status"] == "adopted"
    assert adopted["decided_by"] == "operator-1"
    assert adopted["decision_reason"] == "验证通过，人工采用"
    # 重复决定拒绝（rowcount 复核 pending，并发双决定绝不二次写入）
    with pytest.raises(ValidationError, match="已被并发决定"):
        service.proposal_store.decide_proposal(
            proposal_id="mp_test915", adopt=False, actor="operator-1",
            reason="again")
    # 决定必须给出可审计理由
    fresh_bundle, fresh_proposal = _bundle_and_proposal(tmp_path)
    fresh_proposal["proposal_id"] = "mp_test916"
    service.proposal_store.record_proposal(
        proposal=fresh_proposal, created_by="model-fake-1",
        validation=validation)
    with pytest.raises(ValidationError, match="理由"):
        service.proposal_store.decide_proposal(
            proposal_id="mp_test916", adopt=False, actor="operator-1",
            reason="  ")


def test_proposal_structurally_invalid_rejected(service):
    with pytest.raises(ValidationError):
        service.proposal_store.record_proposal(
            proposal={"schema_version": 1, "approved": True},
            created_by="model-fake-1")


def test_proposal_adopt_requires_clean_validation(service, tmp_path):
    _, proposal = _bundle_and_proposal(tmp_path)
    # 登记时验证证据不具备采用资格即拒绝（带 blocking 的
    # ValidationResult 根本不能作为服务端证据留存）
    dirty = {"checks": [{"rule_id": "X", "blocking": True, "status": "fail"}]}
    with pytest.raises(ValidationError, match="登记资格"):
        service.proposal_store.record_proposal(
            proposal=proposal, created_by="model-fake-1", validation=dirty)
    # 无 ValidationResult 登记后可以存在，但不得采用
    service.proposal_store.record_proposal(proposal=proposal,
                                           created_by="model-fake-1")
    with pytest.raises(ValidationError, match="验证证据"):
        service.proposal_store.decide_proposal(
            proposal_id="mp_test915", adopt=True, actor="operator-1",
            reason="no validation")
    # 服务端保存的验证证据被篡改（checks 被清空）→ 不得采用
    service.db.execute(
        "UPDATE mapping_proposals SET validation_json = ?"
        " WHERE proposal_id = ?",
        ('{"checks": []}', "mp_test915"))
    with pytest.raises(ValidationError, match="验证证据"):
        service.proposal_store.decide_proposal(
            proposal_id="mp_test915", adopt=True, actor="operator-1",
            reason="tampered validation")
    # 客户端当场传入的任何 checks 不构成采用依据（接口无此参数）
    with pytest.raises(TypeError):
        service.proposal_store.decide_proposal(
            proposal_id="mp_test915", adopt=True, actor="operator-1",
            validation={"checks": [{"rule_id": "X", "status": "pass"}]},
            reason="forged checks")
    # 拒绝无需 validation，理由落库审计
    rejected = service.proposal_store.decide_proposal(
        proposal_id="mp_test915", adopt=False, actor="operator-1",
        reason="映射列位与业务不符")
    assert rejected["status"] == "rejected"
    assert rejected["decision_reason"] == "映射列位与业务不符"
