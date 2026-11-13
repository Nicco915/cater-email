"""合法映射 → 标准记录适配器（contracts.md §3，阶段 P1.5）。

只有通过全部 blocking 检查的映射才能进入本适配器；适配器对实际的
bundle+proposal **总是重新校验**——调用方传入的 ValidationResult
不是审批凭据（伪造 digest/空 checks/跨 bundle 复用/改映射同
proposal_id 都不能绕过复核）。

取值在证据束上重新解析（不读提案携带的任何值），产出与既有标准记录
同构的 JSON：``records[].fields[name] = {raw, value, sources[]}``，
数值经 :func:`parse_finite_decimal` 规范化（NaN/Infinity/极端量级
统一拒绝），标识符经 normalize_identifier 保留前导零，每个字段带来源
定位；reconcile 检查（数量×单件重≈总净重）复用既有 tolerance 规则。

受控费用行角色（parts_invoice_kit_v1，adapter schema v2）：验证器在
可信边界内逐行判定的费用行以 ``fee_rows`` 输出（row/label/amount/
来源证据）——费用行有归属、参与合计与 fee-once 核对，但绝不产出为
商品记录；未声明 fee_row_role 的 profile 该列表恒为空。

行身份（E 防线）：
- 同一区域的字段按完整物理行身份 ``(region_id, row)`` 结合，绝不允许
  跨 sheet/region 只按行号拼接；
- 跨区域字段必须经 identity_links 形成确定的一对一 join（按规范化
  身份保序配对），无 link 或配对不一致即拒绝；
- ``record_key`` 是展示键：重复料号按 ``料号#rowN`` 区分，若与既有
  键碰撞则自动加后缀；不可变物理行身份在 ``row_id``
  （source+region+row）中。
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

from ..evidence.bundle import EvidenceBundle, load_bundle
from ..numbertext import MAX_DP_WEIGHT, decimals_close, normalize_identifier
from .engine import (NUMERIC_MAX_ABS, Resolver, ValidationResult,
                     parse_finite_decimal, validate_mapping)
from .profiles import PROFILE_UNKNOWN, get_profile
from .proposal import parse_proposal

ADAPTER_SCHEMA_VERSION = 2  # v2: 受控费用行角色 fee_rows 输出


class MappingRejectedError(ValueError):
    """映射未通过验证（含 blocking 失败），拒绝产出标准记录。"""


def _decimal_text(value: Any) -> Optional[str]:
    d = parse_finite_decimal(value)
    return None if d is None else format(d, "f")


def _resolve_all(resolver: Resolver, proposal):
    """按映射解析全部字段；返回值携带完整物理行身份。

    合计截断（stop_at=total）与验证器覆盖分类共用 _scan_total_rows 的
    结构锚（身份列/锚点来自提案映射在完整证据网格上的定位），保证
    build_standard_records 与 validate_mapping 对同一提案得出同一
    明细边界（E.4 NEG-2：不得以已截断的解析结果自证覆盖完整）。
    """
    from .engine import _identity_field, _total_stop_contexts
    stop_contexts = _total_stop_contexts(
        proposal, resolver, _identity_field(proposal))
    resolved: dict[str, list] = {}
    for m in proposal.field_mappings:
        op = m["op"]
        if resolver.regions.get(op["region"]) is None:
            resolved[m["field"]] = []
            continue
        if op["op"] == "cell":
            value, _ = resolver.resolve_cell(op["region"], op)
            resolved[m["field"]] = [value] if value is not None else []
        else:
            values, _, _first = resolver.resolve_column(
                op["region"], op,
                stop_context=stop_contexts.get(op["region"]))
            resolved[m["field"]] = values
    return resolved


def _build_link_queues(proposal, resolved, identity_field):
    """从 identity_links 构造跨区域配对队列。

    只接受“一侧是身份字段”的 link：另一侧即外键身份（如补充表自己的
    料号列）。返回 (queues, ambiguous)：
    ``queues`` 为 ``{foreign_region_id: {norm_id: [row, ...]}}``——
    每个身份值在对方区域按行序对应物理行；跨区域字段从配对行取值，
    形成确定的一对一 join（不按相同行号默认拼接）。
    ``ambiguous`` 为含重复身份值的对方区域列表：重复多重性不能建立
    确定一对一语义（顺序相反/属性不同的重复 ID 禁止按桶内行序推断
    关联），必须拒绝或提供经验证的唯一复合键。
    """
    queues: dict[str, dict] = {}
    ambiguous: list = []
    for link in proposal.identity_links:
        left, right = link["left"], link["right"]
        if left["field"] == identity_field:
            id_side, other = left, right
        elif right["field"] == identity_field:
            id_side, other = right, left
        else:
            continue  # 与身份无关的 link 不用于记录结合
        queue: dict[str, list] = {}
        for i in resolved.get(other["field"]) or []:
            if i.region_id != other["region"] or i.raw in (None, ""):
                continue
            queue.setdefault(normalize_identifier(i.raw), []).append(i.row)
        duplicates = sorted(k for k, rows in queue.items()
                            if len(rows) > 1)
        if duplicates:
            ambiguous.append({"region": other["region"],
                              "duplicates": duplicates})
        queues[other["region"]] = queue
    return queues, ambiguous


def build_standard_records(bundle: Any, proposal_data: dict, *,
                           validation: Optional[ValidationResult] = None,
                           trusted_scope: Optional[dict] = None) -> dict:
    """映射 + 证据束 → 标准记录 JSON（稳定 API，供后续阶段消费）。

    ``validation`` 是非权威提示：无论传入什么，都对实际的
    bundle+proposal 重新校验；任何 blocking 失败即抛
    :class:`MappingRejectedError`，绝不绕过验证产出记录。

    ``trusted_scope`` 是可信调用方（应用层）允许的票域来源集合
    （``{"source_ids": [...]}``）。P1 独立测试中可省略；应用接线前
    必须由可信调用方提供，模型自行声明/扩大的 candidate_scope
    不构成授权。
    """
    if isinstance(bundle, dict):
        bundle = load_bundle(bundle)
    # B 防线：调用方传入的 ValidationResult 不能作为审批凭据——总是
    # 对实际 bundle+proposal 重新校验（空 checks/跨 bundle/同
    # proposal_id 改映射/伪造 digest 全部在此失效）。
    validation = validate_mapping(bundle, proposal_data,
                                  trusted_scope=trusted_scope)
    if validation.blocking:
        failed = [c.rule_id for c in validation.checks
                  if c.status == "fail" and c.blocking]
        raise MappingRejectedError(
            f"映射未通过验证，拒绝产出标准记录：{failed}")
    proposal = parse_proposal(proposal_data)
    if proposal.unresolved_questions:
        raise MappingRejectedError(
            "提案仍有未解决问题（unresolved_questions），不具备可执行"
            "资格；可展示为建议，不能产出标准记录")
    if len(proposal.profile_refs) != 1:
        raise MappingRejectedError(
            "可执行映射必须恰好引用一个已注册 profile")
    profile = get_profile(proposal.profile_refs[0]["name"])
    if profile is PROFILE_UNKNOWN:
        raise MappingRejectedError("无已注册 profile，无法适配标准记录")
    extra_params = sorted(
        set(proposal.profile_refs[0].get("params") or [])
        - set(profile.get("params_allowed", [])))
    if extra_params:
        raise MappingRejectedError(
            f"profile 参数不受控：{extra_params}")

    resolver = Resolver(bundle)
    resolved = _resolve_all(resolver, proposal)
    identity_field = profile["identity_field"]
    identity_values = [i for i in resolved.get(identity_field, [])
                       if i.raw not in (None, "")]
    id_region_ids = {i.region_id for i in identity_values}
    link_queues, link_ambiguous = _build_link_queues(
        proposal, resolved, identity_field)
    if link_ambiguous:
        raise MappingRejectedError(
            "identity_link 对方区域存在重复身份值，join 不确定"
            f"（禁止按桶内行序推断关联）：{link_ambiguous}")
    if link_queues:
        id_counts: dict[str, int] = {}
        for i in identity_values:
            nid = normalize_identifier(i.raw)
            id_counts[nid] = id_counts.get(nid, 0) + 1
        dup_ids = sorted(k for k, n in id_counts.items() if n > 1)
        if dup_ids:
            raise MappingRejectedError(
                "身份列存在重复值时不能执行跨区域 join（重复多重性不构成"
                f"确定一对一语义）：{dup_ids}")

    # 同区域字段按完整物理行身份 (region_id, row) 结合
    by_field_key: dict[str, dict] = {
        name: {i.key: i for i in values if i}
        for name, values in resolved.items()
    }
    # 跨区域字段必须经 identity_links 结合；无 link 即拒绝
    for name, values in resolved.items():
        if name == identity_field:
            continue
        for i in values:
            if i and i.region_id not in id_region_ids and \
                    i.region_id not in link_queues:
                raise MappingRejectedError(
                    f"字段 {name!r} 来自区域 {i.region_id}，与身份区域"
                    "不同且未声明 identity_link：禁止按相同行号默认拼接")

    # link 配对：每个身份值在对方区域按行序消费一个物理行；
    # 消费后剩余的行 = 对方表多出/身份不符，拒绝
    link_state: dict[str, dict] = {
        region: {k: list(v) for k, v in queue.items()}
        for region, queue in link_queues.items()}
    leftover_links = {
        region: sum(len(v) for v in q.values())
        for region, q in link_state.items()}
    field_region = {m["field"]: m["op"]["region"]
                    for m in proposal.field_mappings}

    row_keyed = proposal.identity_strategy == "row_keyed"
    used_keys: set = set()
    records = []
    issues = []
    for item in identity_values:
        key = normalize_identifier(item.raw)
        record_key = key
        if row_keyed and record_key in used_keys:
            candidate = f"{key}#row{item.row}"
            # 展示键碰撞防线：料号本身含 "#rowN" 时不得互相覆盖
            while candidate in used_keys:
                candidate += "_"
            record_key = candidate
        elif record_key in used_keys:
            candidate = f"{key}#row{item.row}"
            while candidate in used_keys:
                candidate += "_"
            record_key = candidate
        used_keys.add(record_key)
        region = resolver.regions[item.region_id]
        row_id = f"{region.source_id}|{item.region_id}|{item.row}"

        fields: dict[str, Any] = {
            identity_field: {"raw": item.raw,
                             "value": normalize_identifier(item.raw),
                             "sources": [item.source_dict()]},
        }
        # 标量映射：单独校验（finite/合理量级）后广播到全部记录
        for m in proposal.field_mappings:
            if m.get("role") != "scalar" or m["op"]["op"] != "cell":
                continue
            name = m["field"]
            value, _ = resolver.resolve_cell(m["op"]["region"], m["op"])
            if value is None or value.raw in (None, ""):
                continue
            if name in profile["numeric"]:
                if parse_finite_decimal(value.raw) is None:
                    issues.append({
                        "code": "SCALAR_NUMERIC_INVALID",
                        "record_key": record_key, "field": name,
                        "message": f"标量字段 {name} 取值不可交付"
                                   f"（非 finite/超量级）：{value.raw!r}",
                        "blocking": True,
                        "sources": [value.source_dict()]})
                    continue
                text = _decimal_text(value.raw)
            else:
                text = str(value.raw)
            fields[name] = {"raw": value.raw, "value": text,
                            "sources": [value.source_dict()]}
        foreign_row: Optional[int] = None
        foreign_region: Optional[str] = None
        if item.region_id in link_state:
            pass  # 身份值自身所在区域即身份区域，无需外键配对
        elif link_state:
            nid = normalize_identifier(item.raw)
            matches = [region for region, queue in link_state.items()
                       if queue.get(nid)]
            if len(matches) > 1:
                issues.append({
                    "code": "LINK_AMBIGUOUS_REGION",
                    "record_key": record_key,
                    "message": f"身份 {item.raw!r} 在多个 link 对方区域"
                               f"出现（{matches}）：多区域 join 首版不"
                               "支持猜测，全部 link 必须被显式消费",
                    "blocking": True,
                    "sources": [item.source_dict()]})
            elif not matches:
                issues.append({
                    "code": "LINK_MISSING_PAIR",
                    "record_key": record_key,
                    "message": f"记录 {record_key} 的身份 {item.raw!r} 在 "
                               "identity_link 对方区域没有可配对行：join "
                               "不确定，禁止按行号默认拼接",
                    "blocking": True,
                    "sources": [item.source_dict()]})
            else:
                foreign_region = matches[0]
                foreign_row = link_state[foreign_region][nid].pop(0)
                leftover_links[foreign_region] -= 1
        for name, key_map in by_field_key.items():
            if name in fields or name == identity_field:
                continue
            if foreign_row is not None and \
                    field_region.get(name) == foreign_region:
                # 跨区域字段：取对方区域配对行的同名字段
                cell = key_map.get((foreign_region, foreign_row))
            else:
                cell = key_map.get(item.key)
            if cell is None or cell.raw in (None, ""):
                continue
            if name in profile["numeric"]:
                if parse_finite_decimal(cell.raw) is None:
                    issues.append({
                        "code": "NUMERIC_INVALID",
                        "record_key": record_key, "field": name,
                        "message": f"记录 {record_key} 字段 {name} 取值"
                                   f"不可交付（NaN/Infinity/超量级/非数）："
                                   f"{cell.raw!r}",
                        "blocking": True,
                        "sources": [cell.source_dict()]})
                    continue
                value = _decimal_text(cell.raw)
            elif name == identity_field:
                value = normalize_identifier(cell.raw)
            else:
                value = str(cell.raw)
            fields[name] = {"raw": cell.raw, "value": value,
                            "sources": [cell.source_dict()]}
        record = {"record_key": record_key, "row_id": row_id,
                  "row": item.row, "fields": fields}
        # 逐行必填（与标量广播分开：必填来自明细列，缺失即阻断）
        for name in profile["required"]:
            if name in fields:
                continue
            if name not in fields:
                issues.append({
                    "code": "REQUIRED_FIELD_MISSING",
                    "record_key": record_key, "field": name,
                    "message": f"记录 {record_key} 缺少必填字段 {name}"
                               f"（第 {item.row} 行原始值为空，不得以"
                               "blank 跳过）",
                    "blocking": True,
                    "sources": [item.source_dict()]})
        qty = parse_finite_decimal(fields.get("qty", {}).get("raw"))
        unit_w = parse_finite_decimal(fields.get("unit_weight", {}).get("raw"))
        net = parse_finite_decimal(fields.get("net_weight", {}).get("raw"))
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

    # link 剩余未配对的值 = 对方表多出/身份不符的行，拒绝
    for lk, count in leftover_links.items():
        if count > 0:
            issues.append({
                "code": "LINK_LEFTOVER_VALUES",
                "field": lk[0], "region": lk[1],
                "message": f"identity_link 字段 {lk[0]!r} 在区域 {lk[1]} "
                           f"有 {count} 个值未能与身份行配对",
                "blocking": True, "sources": []})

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
        "trusted_scope_enforced": trusted_scope is not None,
        "records": records,
        # 受控费用行（仅 fee_row_role profile 非空）：验证器在可信边界内
        # 的判定结果随行输出，执行期绑定本票已确认费用事实逐项核对。
        "fee_rows": list(validation.fee_rows or []),
        "issues": issues,
    }
