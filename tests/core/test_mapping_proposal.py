"""映射提案受限 schema：未知字段/操作、审批伪造、类型与边界拒绝。"""
import pytest

from cater.core.mapping import ProposalSchemaError, parse_proposal

BASE = {
    "schema_version": 1,
    "proposal_id": "mp_base",
    "bundle_id": "eb_" + "a" * 24,
    "bundle_digest": "b" * 64,
    "candidate_scope": {"kind": "parts", "source_ids": ["src_" + "c" * 24]},
    "field_mappings": [{
        "field": "part_code", "role": "detail",
        "op": {"op": "column", "region": "reg_" + "d" * 24,
               "column": {"kind": "index", "index": 1},
               "rows": {"kind": "explicit", "first": 3, "last": 9}},
    }],
}


def _valid():
    import copy
    return copy.deepcopy(BASE)


def test_valid_proposal_parses():
    p = parse_proposal(_valid())
    assert p.proposal_id == "mp_base"
    assert p.field_mappings[0]["op"]["op"] == "column"


def test_unknown_top_level_field_rejected():
    data = _valid()
    data["sql"] = "SELECT * FROM records"
    with pytest.raises(ProposalSchemaError, match="未知字段"):
        parse_proposal(data)


def test_unknown_op_rejected_no_arbitrary_expressions():
    data = _valid()
    data["field_mappings"][0]["op"] = {
        "op": "python", "code": "open('/etc/passwd').read()"}
    with pytest.raises(ProposalSchemaError, match="未知操作"):
        parse_proposal(data)


def test_expression_string_column_rejected():
    data = _valid()
    data["field_mappings"][0]["op"]["column"] = {
        "kind": "expression", "expr": "=A1+B1*eval(x)"}
    with pytest.raises(ProposalSchemaError, match="column.kind 未知"):
        parse_proposal(data)


@pytest.mark.parametrize("key", ["approved", "ready", "actor",
                                 "ignore_blocking", "final_output",
                                 "value_override", "review"])
def test_forbidden_approval_keys_rejected(key):
    data = _valid()
    data[key] = True
    with pytest.raises(ProposalSchemaError, match="禁止字段"):
        parse_proposal(data)


def test_unknown_schema_version_rejected():
    data = _valid()
    data["schema_version"] = 2
    with pytest.raises(ProposalSchemaError, match="schema_version"):
        parse_proposal(data)


def test_bool_not_accepted_as_int():
    data = _valid()
    data["field_mappings"][0]["op"]["column"]["index"] = True
    with pytest.raises(ProposalSchemaError, match="index"):
        parse_proposal(data)


def test_row_range_bounds_enforced():
    data = _valid()
    data["field_mappings"][0]["op"]["rows"] = {
        "kind": "explicit", "first": 1, "last": 999_999}
    with pytest.raises(ProposalSchemaError, match="上限"):
        parse_proposal(data)


def test_inverted_row_range_rejected():
    data = _valid()
    data["field_mappings"][0]["op"]["rows"] = {
        "kind": "explicit", "first": 9, "last": 3}
    with pytest.raises(ProposalSchemaError):
        parse_proposal(data)


def test_bad_region_ref_rejected():
    data = _valid()
    data["region_refs"] = ["../../etc/passwd"]
    with pytest.raises(ProposalSchemaError, match="非法引用"):
        parse_proposal(data)


def test_duplicate_field_mapping_rejected():
    data = _valid()
    data["field_mappings"].append(dict(data["field_mappings"][0]))
    with pytest.raises(ProposalSchemaError, match="重复"):
        parse_proposal(data)


def test_confidence_display_only_bounds():
    data = _valid()
    data["confidence"] = 1.5
    with pytest.raises(ProposalSchemaError, match="confidence"):
        parse_proposal(data)
    data = _valid()
    data["confidence"] = True
    with pytest.raises(ProposalSchemaError, match="confidence"):
        parse_proposal(data)
    data = _valid()
    data["confidence"] = 0.7
    assert parse_proposal(data).confidence == 0.7


def test_scope_requires_sources():
    data = _valid()
    data["candidate_scope"]["source_ids"] = []
    with pytest.raises(ProposalSchemaError, match="source_ids"):
        parse_proposal(data)


def test_after_header_stop_at_enum():
    data = _valid()
    data["field_mappings"][0]["op"]["rows"] = {
        "kind": "after_header", "header_row": 2, "stop_at": "subtotal"}
    with pytest.raises(ProposalSchemaError, match="stop_at"):
        parse_proposal(data)


def test_exclusion_structure():
    data = _valid()
    data["exclusions"] = [{"region": "reg_" + "d" * 24, "rows": [5],
                           "reason": "freight line, human declared"}]
    p = parse_proposal(data)
    assert p.exclusions[0]["rows"] == [5]
    data["exclusions"][0]["rows"] = ["5"]
    with pytest.raises(ProposalSchemaError, match="rows"):
        parse_proposal(data)
