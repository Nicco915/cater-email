"""冻结映射生效记录业务核对的 core 级验证（P2 二审）。

经真实 kit 解析器（含 kit_allocated_final_v1 真实公式链与缓存值）得到
parsed 结果后，直接驱动 core 的可信消费/核对边界：

- ``_consume_mapped_parts_records``：按物理行（资产+sheet+row+冻结
  row_id）一一配对，重复料号行（row_keyed）分别保留，缺行/多行/同行
  重复/错 sheet/row_id 与身份单元格行不一致/逐行身份分歧全部技术拒绝；
- ``_verify_effective_parts_records``：对生效值按冻结已批准策略重算
  allocated 链（单价字段归策略持有、J=N−M、O=ROUND(N/数量,2)、
  P=数量×O、行分摊 fee 一次）——覆盖回原价/改数量/改净重必须阻断。

说明（公开路径边界）：kit 最终价版式含费用行（fee row），当前 mapping
stage 的 ROW_COVERAGE 将费用行判为未归属内容行，故“allocated 票 +
映射”暂无法经 app staging 公开路径构造；本文件在 core 可信边界用真实
解析输出直接验证同一消费/核对链路，stage 覆盖语义边界已报告协调者。
"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from cater.core.api import ConfirmedInputError, \
    _consume_mapped_parts_records, _verify_effective_parts_records
from cater.core.models import Issue

from test_kit_confirmed import (DEFAULT_PARTS, _blocking, _canonical_final,
                                _candidate, _default_regions, _identity, _parse,
                                build_kit_workbook)


def _parsed(tmp_path, *, parts=None):
    path = build_kit_workbook(
        tmp_path / "mapped.xlsx", parts=parts,
        final=_canonical_final(parts or DEFAULT_PARTS))
    candidate = _candidate([path], _identity("CQLTEST261101ABC"),
                           {path: _default_regions()})
    return path, _parse(path, candidate)


def _verification(parsed, path, *, mutate=None, fee_mutate=None) -> dict:
    """按解析记录构造同值重放记录（模拟冻结适配器重放输出）。

    mutate(name, record, value) 可改写映射值以构造负例；fee_mutate(amount,
    label) 可改写费用行以构造费用篡改负例；part_code 来源
    定位到真实身份单元格（D 列物理行），sheet/资产与已确认发票页严格一致，
    其余字段来源随行（仅 provenance）。
    """
    sheet = parsed.layout["kit_invoice"]["selected_sheet"]
    records = []
    fields_consumed = set()
    for rec in parsed.records:
        fields = {}
        for name, fv in rec.fields.items():
            value = fv.value
            if mutate is not None:
                value = mutate(name, rec, value)
            adapter_name = "amount" if name == "total_price" else name
            fields[adapter_name] = {
                "raw": value, "value": value,
                "sources": [{"sheet": sheet,
                             "cell": f"Z{rec.row_index}",
                             "evidence_id": f"e-{rec.row_index}-{name}"}],
            }
            fields_consumed.add(adapter_name)
        fields["part_code"]["sources"] = [{
            "sheet": sheet, "cell": f"D{rec.row_index}",
            "evidence_id": f"e-id-{rec.row_index}"}]
        records.append({"row_id": f"src1|reg1|{rec.row_index}",
                        "record_key": rec.part_code, "fields": fields})
    # 受控费用行：与本票已确认费用事实同值重放（真实适配器的输出形态；
    # fee 篡改反例用 fee_mutate 改写）。
    fee_rows = []
    for fee in (parsed.layout["kit_invoice"].get("sheets") or [{}])[0].get(
            "fee_rows") or []:
        amount = fee.get("amount")
        label = fee.get("label")
        if fee_mutate is not None:
            amount, label = fee_mutate(amount, label)
        fee_rows.append({
            "region": "reg1", "row": fee["row"], "label": label,
            "qty": fee.get("qty"), "unit_price": fee.get("unit_price"),
            "amount": amount,
            "sources": [{"sheet": sheet,
                         "cell": f"A{fee['row']}",
                         "evidence_id": f"e-fee-{fee['row']}"},
                        {"sheet": sheet,
                         "cell": f"J{fee['row']}",
                         "evidence_id": f"e-feea-{fee['row']}"}]})
    return {"records": records, "adapter_issues": [],
            "record_count": len(records),
            "fields": sorted(fields_consumed),
            "fee_rows": fee_rows,
            "filename": Path(path).name,
            "profile": {"name": "parts_invoice_kit_v1", "version": 1},
            "source_sha256": "synt-sha-256"}


def _failed_rules(checks) -> set:
    return {c["rule"] for c in checks if c["result"] == "fail"}


def test_effective_checks_pass_with_allocated_policy(tmp_path):
    path, parsed = _parsed(tmp_path)
    assert _blocking(parsed) == []
    assert parsed.layout["kit_invoice"]["allocated_final"]
    verification = _verification(parsed, path)
    _consume_mapped_parts_records(parsed, verification)
    issues: list[Issue] = []
    checks = _verify_effective_parts_records(parsed, issues)
    assert issues == []
    rules = {c["rule"] for c in checks}
    for rule in ("MAPPED_FIELD_SANE", "MAPPED_AMOUNT_ROW",
                 "MAPPED_WEIGHT_ROW", "MAPPED_QTY_ROW",
                 "MAPPED_INVOICE_AMOUNT_TOTAL", "MAPPED_INVOICE_NET_TOTAL",
                 "MAPPED_INVOICE_QTY_CONSERVED",
                 "MAPPED_ALLOCATED_PRICE", "MAPPED_ALLOCATED_J",
                 "MAPPED_ALLOCATED_O", "MAPPED_ALLOCATED_P",
                 "MAPPED_ALLOCATED_M"):
        assert rule in rules, f"缺核对项 {rule}"


def test_allocated_price_override_back_to_original_blocks(tmp_path):
    """最终价策略启用时把单价覆盖回原价：生效单价 ≠ 已批准最终申报单价
    → MAPPED_ALLOCATED_PRICE 阻断（绝不保留 allocated 通过标记）。"""

    def mutate(name, rec, value):
        if name == "unit_price":
            return rec.fields["original_unit_price"].value
        return value

    path, parsed = _parsed(tmp_path)
    verification = _verification(parsed, path, mutate=mutate)
    _consume_mapped_parts_records(parsed, verification)
    issues: list[Issue] = []
    checks = _verify_effective_parts_records(parsed, issues)
    assert "MAPPED_ALLOCATED_PRICE" in _failed_rules(checks)
    assert [i.code for i in issues] == ["MAPPED_RECORD_CHECK_FAILED"]
    assert issues[0].blocking is True


def test_allocated_qty_change_blocks_chain(tmp_path):
    """改数量：O=ROUND(N/数量,2) 与 P=数量×O 按生效数量重算失败 → 阻断。"""

    def mutate(name, rec, value):
        if name == "qty":
            return value + 1
        return value

    path, parsed = _parsed(tmp_path)
    verification = _verification(parsed, path, mutate=mutate)
    _consume_mapped_parts_records(parsed, verification)
    issues: list[Issue] = []
    checks = _verify_effective_parts_records(parsed, issues)
    failed = _failed_rules(checks)
    assert "MAPPED_ALLOCATED_O" in failed
    assert "MAPPED_ALLOCATED_P" in failed
    assert issues and issues[0].code == "MAPPED_RECORD_CHECK_FAILED"


def test_allocated_net_weight_change_blocks_allocation(tmp_path):
    """改行净重：行分摊 M=fee×L_r/L_total 按生效净重重算失败 → 阻断。"""

    def mutate(name, rec, value):
        if name == "net_weight":
            return Decimal(str(value)) + Decimal("0.5")
        return value

    path, parsed = _parsed(tmp_path)
    verification = _verification(parsed, path, mutate=mutate)
    _consume_mapped_parts_records(parsed, verification)
    issues: list[Issue] = []
    checks = _verify_effective_parts_records(parsed, issues)
    assert "MAPPED_ALLOCATED_M" in _failed_rules(checks)
    assert issues and issues[0].code == "MAPPED_RECORD_CHECK_FAILED"


def test_consumption_preserves_duplicate_part_code_rows(tmp_path):
    """P1 row_keyed：同料号不同物理行分别配对/输出，不按料号 dict 拒绝
    或合并。"""
    parts = [dict(p) for p in DEFAULT_PARTS]
    parts.append({**dict(DEFAULT_PARTS[0]), "part_code": "SYN-P100",
                  "qty_per_set": 5, "unit_price": "9.99",
                  "unit_weight": "0.4", "name": "合成滤芯B",
                  "spec": "1|合成申报要素B"})
    path, parsed = _parsed(tmp_path, parts=parts)
    assert _blocking(parsed) == []
    codes = [r.part_code for r in parsed.records]
    assert codes.count("SYN-P100") == 2
    verification = _verification(parsed, path)
    _consume_mapped_parts_records(parsed, verification)
    assert [r.part_code for r in parsed.records] == codes
    # 两行数量各自保留
    qtys = sorted(r.fields["qty"].value for r in parsed.records
                  if r.part_code == "SYN-P100")
    assert qtys == sorted([DEFAULT_PARTS[0]["qty_per_set"] * 3, 5 * 3])


def test_consumption_rejects_duplicate_physical_row(tmp_path):
    path, parsed = _parsed(tmp_path)
    verification = _verification(parsed, path)
    verification["records"].append(dict(verification["records"][0]))
    with pytest.raises(ConfirmedInputError, match="物理行重复"):
        _consume_mapped_parts_records(parsed, verification)


def test_consumption_rejects_missing_and_extra_rows(tmp_path):
    path, parsed = _parsed(tmp_path)
    verification = _verification(parsed, path)
    dropped = verification["records"].pop(1)
    with pytest.raises(ConfirmedInputError, match="不一一对应"):
        _consume_mapped_parts_records(parsed, verification)
    verification = _verification(parsed, path)
    extra_src = dropped["fields"]["part_code"]["sources"][0]
    verification["records"].append(
        {**dropped, "row_id": "src1|reg1|99",
         "fields": {**dropped["fields"],
                    "part_code": {**dropped["fields"]["part_code"],
                                  "value": "SYN-P999",
                                  "sources": [{**extra_src, "cell": "D99",
                                               "evidence_id": "e-x"}]}}})
    with pytest.raises(ConfirmedInputError, match="不一一对应"):
        _consume_mapped_parts_records(parsed, verification)


def test_consumption_rejects_wrong_sheet_and_row_id_mismatch(tmp_path):
    path, parsed = _parsed(tmp_path)
    verification = _verification(parsed, path)
    bad = verification["records"][0]["fields"]["part_code"]
    bad["sources"] = [{**bad["sources"][0], "sheet": "OtherSheet"}]
    with pytest.raises(ConfirmedInputError, match="sheet"):
        _consume_mapped_parts_records(parsed, verification)

    path, parsed = _parsed(tmp_path)
    verification = _verification(parsed, path)
    verification["records"][0]["row_id"] = "src1|reg1|77"
    with pytest.raises(ConfirmedInputError, match="row_id"):
        _consume_mapped_parts_records(parsed, verification)


def test_consumption_rejects_per_row_identity_divergence(tmp_path):
    path, parsed = _parsed(tmp_path)
    verification = _verification(parsed, path)
    bad = verification["records"][1]["fields"]["part_code"]
    bad["value"] = "SYN-P999"
    with pytest.raises(ConfirmedInputError, match="不一致，拒绝执行"):
        _consume_mapped_parts_records(parsed, verification)


def test_consumption_rejects_fee_amount_tampering(tmp_path):
    """费用行金额被映射改写 → 与已确认费用事实不符，整体技术拒绝。"""
    path, parsed = _parsed(tmp_path)
    verification = _verification(
        parsed, path, fee_mutate=lambda amount, label: ("99", label))
    with pytest.raises(ConfirmedInputError, match="费用"):
        _consume_mapped_parts_records(parsed, verification)


def test_consumption_rejects_fee_label_tampering(tmp_path):
    """费用行 label 被映射改写 → 显式拒绝（费用角色不可被映射篡改）。"""
    path, parsed = _parsed(tmp_path)
    verification = _verification(
        parsed, path, fee_mutate=lambda amount, label: (amount, "FAKE"))
    with pytest.raises(ConfirmedInputError, match="费用"):
        _consume_mapped_parts_records(parsed, verification)


def test_consumption_rejects_fee_row_claimed_as_goods(tmp_path):
    """映射把费用行漏报（fee_rows 空）而本票确有费用行 → 拒绝执行。"""
    path, parsed = _parsed(tmp_path)
    verification = _verification(parsed, path)
    verification["fee_rows"] = []
    with pytest.raises(ConfirmedInputError, match="费用行"):
        _consume_mapped_parts_records(parsed, verification)


def test_consumption_rejects_asset_sha_mismatch(tmp_path):
    """资产哈希绑定：重放资产 sha 与已确认快照哈希不一致（同名替换/
    伪造来源）→ 整体技术拒绝，绝不只按文件名认同。"""
    path, parsed = _parsed(tmp_path)
    verification = _verification(parsed, path)
    verification["source_sha256"] = "tampered-sha"
    confirmed = [{"filename": Path(path).name, "sha256": "synt-sha-256"}]
    with pytest.raises(ConfirmedInputError, match="哈希"):
        _consume_mapped_parts_records(
            parsed, verification, confirmed_sources=confirmed)


def test_consumption_requires_asset_sha_binding(tmp_path):
    """重放结果缺少资产哈希绑定 → 拒绝执行（无资产身份证据不认同）。"""
    path, parsed = _parsed(tmp_path)
    verification = _verification(parsed, path)
    del verification["source_sha256"]
    with pytest.raises(ConfirmedInputError, match="source_sha256"):
        _consume_mapped_parts_records(parsed, verification)


def test_kit_policy_pin_enforced(tmp_path):
    """kit profile 执行语义钉：价格策略版本漂移/未启用、费用行非恰好
    一条 → 技术拒绝，绝不降级按原价交付。"""
    from cater.core.api import _enforce_kit_profile_contract

    path, parsed = _parsed(tmp_path)
    verification = _verification(parsed, path)
    # 正例：策略事实与 pin 一致、恰好一条费用行
    _enforce_kit_profile_contract(parsed, verification)

    # 策略版本漂移
    drifted = _parsed(tmp_path)[1]
    bad = drifted.layout["kit_invoice"]["allocated_final"]
    bad["policy_version"] = 99
    with pytest.raises(ConfirmedInputError, match="价格策略"):
        _enforce_kit_profile_contract(drifted, verification)

    # 未启用策略（普通票携带 kit profile 映射）
    plain = _parsed(tmp_path)[1]
    plain.layout["kit_invoice"]["allocated_final"] = None
    with pytest.raises(ConfirmedInputError, match="价格策略"):
        _enforce_kit_profile_contract(plain, verification)

    # 费用行缺失（恰好一条要求）
    nofee = _parsed(tmp_path)[1]
    for sheet in nofee.layout["kit_invoice"]["sheets"]:
        sheet["fee_rows"] = []
    with pytest.raises(ConfirmedInputError, match="恰好一个"):
        _enforce_kit_profile_contract(nofee, verification)

    # 非 kit profile 不受影响
    other = _verification(parsed, path)
    other["profile"] = {"name": "parts_invoice_v1", "version": 2}
    _enforce_kit_profile_contract(parsed, other)
