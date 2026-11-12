"""合法映射 → 标准记录适配器（contracts.md §3，阶段 P1.5）。

只有通过全部 blocking 检查的映射才能进入本适配器；适配器在证据束上
重新解析取值（不读提案携带的任何值），产出与既有标准记录同构的 JSON：
``records[].fields[name] = {raw, value, sources[]}``，数值经
:class:`Decimal` 规范化、标识符经 normalize_identifier 保留前导零，
每个字段带来源定位；reconcile 检查（数量×单件重≈总净重）复用既有
tolerance 规则，不引入模型字符串求值。
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

from ..evidence.bundle import EvidenceBundle, load_bundle
from ..numbertext import (MAX_DP_WEIGHT, decimals_close, normalize_identifier,
                          to_decimal)
from .engine import Resolver, ValidationResult, validate_mapping
from .profiles import PROFILE_UNKNOWN, get_profile
from .proposal import parse_proposal

ADAPTER_SCHEMA_VERSION = 1


class MappingRejectedError(ValueError):
    """映射未通过验证（含 blocking 失败），拒绝产出标准记录。"""


def _decimal_text(value: Any) -> Optional[str]:
    d = to_decimal(value)
    return None if d is None else format(d, "f")


def build_standard_records(bundle: Any, proposal_data: dict, *,
                           validation: Optional[ValidationResult] = None) -> dict:
    """映射 + 证据束 → 标准记录 JSON（稳定 API，供后续确认/执行阶段消费）。

    任何 blocking 检查失败即抛 :class:`MappingRejectedError`，绝不绕过
    验证产出记录。
    """
    if isinstance(bundle, dict):
        bundle = load_bundle(bundle)
    if validation is None:
        validation = validate_mapping(bundle, proposal_data)
    if validation.blocking:
        failed = [c.rule_id for c in validation.checks
                  if c.status == "fail" and c.blocking]
        raise MappingRejectedError(
            f"映射未通过验证，拒绝产出标准记录：{failed}")
    proposal = parse_proposal(proposal_data)
    profile = get_profile(proposal.profile_refs[0]["name"]) \
        if proposal.profile_refs else PROFILE_UNKNOWN
    if profile is PROFILE_UNKNOWN:
        raise MappingRejectedError("无已注册 profile，无法适配标准记录")

    resolver = Resolver(bundle)
    resolved: dict[str, list] = {}
    scalar_fields: dict[str, Any] = {}
    for m in proposal.field_mappings:
        op = m["op"]
        if resolver.regions.get(op["region"]) is None:
            resolved[m["field"]] = []
            continue
        if op["op"] == "cell":
            value, _ = resolver.resolve_cell(op["region"], op)
            if m.get("role") == "scalar" and value is not None:
                scalar_fields[m["field"]] = value
                resolved[m["field"]] = []
            else:
                resolved[m["field"]] = [value] if value is not None else []
        else:
            values, _, _first = resolver.resolve_column(op["region"], op)
            resolved[m["field"]] = values

    identity_field = profile["identity_field"]
    identity_values = [i for i in resolved.get(identity_field, [])
                       if i.raw not in (None, "")]
    by_field_row = {
        name: {item.row: item for item in values if item is not None}
        for name, values in resolved.items()
    }
    row_keyed = proposal.identity_strategy == "row_keyed"
    seen_keys: dict[str, int] = {}
    records = []
    issues = []
    for item in identity_values:
        key = normalize_identifier(item.raw)
        if row_keyed and key in seen_keys:
            record_key = f"{key}#row{item.row}"
        else:
            record_key = key
        seen_keys[key] = seen_keys.get(key, 0) + 1
        fields: dict[str, Any] = {}
        for name, cell in scalar_fields.items():
            if name in profile["numeric"]:
                value = _decimal_text(cell.raw)
            else:
                value = str(cell.raw)
            fields[name] = {"raw": cell.raw, "value": value,
                            "sources": [cell.source_dict()]}
        for name, rows in by_field_row.items():
            if name in fields:
                continue
            cell = rows.get(item.row)
            if cell is None or cell.raw in (None, ""):
                continue
            if name in profile["numeric"]:
                value = _decimal_text(cell.raw)
            elif name == identity_field:
                value = normalize_identifier(cell.raw)
            else:
                value = str(cell.raw)
            fields[name] = {"raw": cell.raw, "value": value,
                            "sources": [cell.source_dict()]}
        record = {"record_key": record_key, "row": item.row,
                  "fields": fields}
        # 代码实现的复核：数量×单件重 ≈ 总净重（复用既有 tolerance 规则）
        qty = to_decimal(fields.get("qty", {}).get("value"))
        unit_w = to_decimal(fields.get("unit_weight", {}).get("value"))
        net = to_decimal(fields.get("net_weight", {}).get("value"))
        if qty is not None and unit_w is not None and net is not None and \
                not decimals_close(qty * unit_w, net, MAX_DP_WEIGHT):
            issues.append({
                "code": "NET_WEIGHT_MISMATCH",
                "record_key": record_key,
                "message": f"记录 {record_key} 数量×单件重="
                           f"{format(qty * unit_w, 'f')} 与总净重 "
                           f"{format(net, 'f')} 不符",
                "blocking": True,
                "sources": [fields[n]["sources"][0]
                            for n in ("qty", "unit_weight", "net_weight")],
            })
        records.append(record)

    blocking_issues = [i for i in issues if i.get("blocking")]
    if blocking_issues:
        raise MappingRejectedError(
            "标准记录复核未通过：" +
            "; ".join(f"{i['code']}: {i['message']}" for i in blocking_issues))

    return {
        "schema_version": ADAPTER_SCHEMA_VERSION,
        "adapter": profile["name"],
        "adapter_version": profile["version"],
        "bundle_id": bundle.bundle_id,
        "bundle_digest": bundle.digest(),
        "proposal_id": proposal.proposal_id,
        "result_id": validation.result_id,
        "records": records,
        "issues": issues,
    }
