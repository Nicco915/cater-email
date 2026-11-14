"""冻结映射快照端到端测试（P2.6，全合成数据）。

流程：kit 工作簿（整机发票+箱单+配件页）导入单票批次 → 启用规则模板
staging 出冻结映射块（提案登记 pending，服务端保存验证证据/冻结块/资产
清单）→ 确认建票只接受 staged 提案 ID（客户端自制块没有入口），确认
事务内复核绑定并原子采用 → 发布 schema=2 快照（单一可信根，trusted_hash
覆盖 mapping 块）→ build_confirmed_request 以内存态携带 mapping → 核心
执行期重提证据/重验证/重算摘要复核并留痕。

负向：draft 规则不得 staging、类别不符不得 staging、未选入候选的 staged
提案/已决定提案/别票提案/历史不完整 stage 记录/stage 后规则停用或 pin
漂移一律显式拒绝且零写入；摘要篡改/profile pin 漂移/来源替换一律显式
拒绝；伪装 v1（schema=1 带 mapping）拒绝。
"""
from __future__ import annotations

import io
import json
from pathlib import Path

import openpyxl
import pytest

from cater.app.confirmed_input import build_confirmed_request
from cater.app.errors import ValidationError
from cater.app.mapping_confirm import MappingConfirmationError
from cater.app.registry import current_pins
from cater.core.api import ConfirmedInputError, process_job
from cater.core.mapping import FrozenMappingError, validate_frozen_block_structure
from cater.core.mapping.frozen import compute_mapping_digest

from helpers import make_mail

DESTINATION = {"name": "测试国", "alpha3": "TST"}

KIT_INVOICE_NO = "SYN-KITINV-001"
KIT_ORDER_CODE = "SYN-QM-001"
KIT_MSO = "SYNKM1"
KIT_SERIAL = "SYNKSN0001"
KIT_SETS = 3
KIT_PACKAGES = 2
KIT_BASE_GROSS = "100"
KIT_TARE = "10"
KIT_FEE = 10

# (part_code, hs, coo, qty_per_set, unit_price, unit_weight, name, spec)
KIT_PARTS = (
    ("SYN-P001", "8414809090", "US", 2, "10.50", "1.5",
     "合成品名一", "1|0|合成"),
    ("SYN-P002", "8414809090", "US", 1, "4.25", "2.0",
     "合成品名二", "1|0|合成"),
)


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


def _write_kit_invoice(ws, *, alt_part_code: bool = False,
                       alt_description: bool = False,
                       alt_numeric_columns: bool = False,
                       allocated: bool = False,
                       fake_total_last: bool = False,
                       parts: tuple = KIT_PARTS) -> dict:
    """写发票页；allocated=True 时追加费用行 + kit_allocated_final_v1
    无标题 M/N/O/P 公式链（列 13-16，M=L/L总×fee、N=J+M、
    O=ROUND(N/H,2)、P=H×O），返回需注入的公式缓存值 {单元格: 文本}。"""
    ws["G6"] = f"INVOICE NO.: {KIT_INVOICE_NO}\n\nPRICE EFF DATE: NOV 03, 2026"
    headers = [
        "Health Care Kit No", "CHN HS Code", "COO", "Part Code",
        None, "Qty/SET", "SET QTY", "Qty", "Unit Price", "T'Price",
    ]
    for col, value in enumerate(headers, 1):
        ws.cell(10, col, value)
    if alt_part_code:
        # 第二合法身份列（文本取值，与 Part Code 列不同）：身份分歧反例。
        # "Item No" 是注册别名（item no），不与 kit part_code 别名碰撞。
        ws.cell(10, 15, "Item No")
    if alt_description:
        # 第二合法品名列（注册别名 description）：不同合法列映射正例。
        ws.cell(10, 5, "Description")
    ws["I11"] = "IN USD"
    ws["K11"] = "单件净重"
    ws["L11"] = "总净重"
    ws["Q11"] = "HS"
    ws["R11"] = "中文品名"
    ws["S11"] = "申报要素"

    from decimal import Decimal, ROUND_HALF_UP

    cached: dict[str, str] = {}
    row_nets: list[Decimal] = []
    row = 12
    amount_total = Decimal("0")
    net_total = Decimal("0")
    for index, (part_code, hs, coo, qty_per_set, unit_price, unit_weight,
                name, spec) in enumerate(parts):
        qty = Decimal(qty_per_set) * KIT_SETS
        price = Decimal(unit_price)
        amount = price * qty
        net = Decimal(unit_weight) * qty
        row_nets.append(net)
        ws.cell(row, 1, "SYN-KIT-001")
        ws.cell(row, 2, hs)
        ws.cell(row, 3, coo)
        ws.cell(row, 4, part_code)
        if fake_total_last and index == len(parts) - 1:
            # E.4 NEG-2 合成结构：末行品名以 TOTAL 开头、数量列为非数值
            # 文本，且之后无真实合计行——该行必须是明细（被保留并阻断），
            # 绝不得被 TOTAL 分类吞掉。
            ws.cell(row, 5, f"TOTAL SYNTHETIC SEAL KIT {part_code}")
            ws.cell(row, 8, "ON REQUEST")
        else:
            ws.cell(row, 5, f"SYN-ALT-DESC {part_code}" if alt_description
                    else "SYNTHETIC DESCRIPTION")
            ws.cell(row, 8, int(qty))
        ws.cell(row, 6, qty_per_set)
        ws.cell(row, 7, KIT_SETS)
        ws.cell(row, 9, float(price))
        ws.cell(row, 10, float(amount))
        ws.cell(row, 11, float(Decimal(unit_weight)))
        ws.cell(row, 12, float(net))
        ws.cell(row, 17, hs)
        ws.cell(row, 18, name)
        ws.cell(row, 19, spec)
        if alt_part_code:
            ws.cell(row, 15, f"{part_code}-ALT{index}")
        if alt_numeric_columns:
            # 无表头数值列（仅按列索引可被规则引用）：
            # 20=数量+1（只改数量）；21=金额+1（只改金额）；
            # 22=净重+0.5（只改净重）；23=单价×2 与 24=金额×2
            # （行间自洽但 Σ金额=2×TOTAL，违反已确认总量锚点）。
            ws.cell(row, 20, int(qty) + 1)
            ws.cell(row, 21, float(amount + 1))
            ws.cell(row, 22, float(net + Decimal("0.5")))
            ws.cell(row, 23, float(price * 2))
            ws.cell(row, 24, float(amount * 2))
        amount_total += amount
        net_total += net
        row += 1

    fee_row = None
    if allocated:
        fee_row = row
        ws.cell(row, 1, "APPLY TO CUTOMS CHARGE")
        ws.cell(row, 8, 1)
        ws.cell(row, 9, float(KIT_FEE))
        ws.cell(row, 10, float(KIT_FEE))
        amount_total += Decimal(KIT_FEE)
        row += 1
    total_row = row
    if not fake_total_last:
        ws.cell(row, 1, "TOTAL AMOUNT (IN WORDS): SAY SYNTHETIC US DOLLARS")
        ws.cell(row, 10, float(amount_total))
        ws.cell(row, 12, float(net_total))

    if allocated:
        # 测试侧按已批准口径独立重算缓存值（绝不复用被测实现）。
        fee = Decimal(KIT_FEE)
        for index, net in enumerate(row_nets):
            r = 12 + index
            m = fee * net / net_total
            n = Decimal(str(parts[index][4])) * (Decimal(parts[index][3])
                                                 * KIT_SETS) + m
            o = (n / (Decimal(parts[index][3]) * KIT_SETS)) \
                .quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            p_total = (Decimal(parts[index][3]) * KIT_SETS) * o
            ws.cell(r, 13, f"=L{r}/L${total_row}*$J${fee_row}")
            ws.cell(r, 14, f"=J{r}+M{r}")
            ws.cell(r, 15, f"=ROUND(N{r}/H{r},2)")
            ws.cell(r, 16, f"=H{r}*O{r}")
            cached[f"M{r}"] = str(m)
            cached[f"N{r}"] = str(n)
            cached[f"O{r}"] = str(o)
            cached[f"P{r}"] = str(p_total)
    return cached


def _inject_cached_values(path, sheet_title: str,
                          cached: dict[str, str]) -> None:
    """把公式缓存值注入 xlsx（openpyxl 不能同时保存公式与缓存值）。

    与 tests/core/test_kit_confirmed.py 的同名助手同构：真实 Excel 由
    Excel 计算并写入 <v> 缓存；合成 fixture 用相同的 xlsx 结构
    （<c><f/><v/></c>）补写，data_only 读取即可拿到缓存值。
    """
    import zipfile
    import xml.etree.ElementTree as ET

    ns_main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ns_rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    with zipfile.ZipFile(path) as zf:
        payload = {name: zf.read(name) for name in zf.namelist()}
    rel_targets = {rel.get("Id"): rel.get("Target")
                   for rel in ET.fromstring(
                       payload["xl/_rels/workbook.xml.rels"])}
    sheet_target = None
    sheets = ET.fromstring(payload["xl/workbook.xml"]).find(
        f"{{{ns_main}}}sheets")
    for sheet in sheets:
        if sheet.get("name") == sheet_title:
            target = rel_targets[sheet.get(f"{{{ns_rel}}}id")].lstrip("/")
            sheet_target = target if target.startswith("xl/") \
                else "xl/" + target
            break
    assert sheet_target, f"sheet {sheet_title!r} not found in workbook"
    xml_text = payload[sheet_target].decode("utf-8")
    import re as _re
    for ref, value in cached.items():
        pattern = _re.compile(
            r'(<c r="' + ref + r'"[^>]*>)(<f[^>]*>.*?</f>)'
            r'(?:<v\s*/>|<v></v>)?(</c>)')
        xml_text, count = pattern.subn(
            lambda m: m.group(1) + m.group(2) + f"<v>{value}</v>" + m.group(3),
            xml_text)
        assert count == 1, f"缓存注入失败：{ref}"
    payload[sheet_target] = xml_text.encode("utf-8")
    import io as _io
    buffer = _io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in payload.items():
            zf.writestr(name, data)
    Path(path).write_bytes(buffer.getvalue())


def _write_kit_packing(ws, *, parts: tuple = KIT_PARTS) -> None:
    from decimal import Decimal

    headers = [
        "KIT", "PO", "Order Code", "MSO", "Machine Model",
        "Machine Serial No", "QTY", "Packages", None, "Dimension", "Weight",
    ]
    for col, value in enumerate(headers, 1):
        ws.cell(8, col, value)
    ws.cell(9, 1, "SYN-KIT-001")
    ws.cell(9, 2, "SYN-PO-0001")
    ws.cell(9, 3, KIT_ORDER_CODE)
    ws.cell(9, 4, KIT_MSO)
    ws.cell(9, 5, "922F")
    ws.cell(9, 6, KIT_SERIAL)
    ws.cell(9, 7, KIT_SETS)
    ws.cell(9, 8, KIT_PACKAGES)
    ws.cell(9, 11, float(Decimal(KIT_BASE_GROSS)))

    ws.cell(10, 1, "TARE WEIGHT")
    ws.cell(10, 11, float(Decimal(KIT_TARE)))
    gross = Decimal(KIT_BASE_GROSS) + Decimal(KIT_TARE)
    ws.cell(11, 1, "TOTAL")
    ws.cell(11, 7, KIT_SETS)
    ws.cell(11, 8, KIT_PACKAGES)
    ws.cell(11, 11, float(gross))

    row = 13
    ws.cell(row, 1, "Every kit list is as below:")
    row += 1
    lower_headers = [
        "Kit No", "Machine Model", "Event/ part description", "CHN HS Code",
        "COO", "Part Code", None, "QTY/SET", "SET QTY", "TOTAL QTY",
        "NET WEIGHT",
    ]
    for col, value in enumerate(lower_headers, 1):
        ws.cell(row, col, value)
    row += 1
    qty_total = Decimal("0")
    net_total = Decimal("0")
    for part_code, hs, coo, qty_per_set, unit_price, unit_weight, name, \
            spec in parts:
        qty = Decimal(qty_per_set) * KIT_SETS
        net = Decimal(unit_weight) * qty
        ws.cell(row, 1, "SYN-KIT-001")
        ws.cell(row, 2, "922F")
        ws.cell(row, 3, "Maintenance 500H")
        ws.cell(row, 4, hs)
        ws.cell(row, 5, coo)
        ws.cell(row, 6, part_code)
        ws.cell(row, 8, qty_per_set)
        ws.cell(row, 9, KIT_SETS)
        ws.cell(row, 10, int(qty))
        ws.cell(row, 11, float(net))
        qty_total += qty
        net_total += net
        row += 1
    ws.cell(row, 1, "TOTAL")
    ws.cell(row, 10, float(qty_total))
    ws.cell(row, 11, float(net_total))


def kit_workbook_bytes(*, alt_part_code: bool = False,
                       alt_description: bool = False,
                       alt_numeric_columns: bool = False,
                       allocated: bool = False,
                       fake_total_last: bool = False,
                       parts: tuple = KIT_PARTS) -> bytes:
    """单票配件（kit 结构）工作簿：Health Care Kit 发票页 + 箱单页。

    候选类别为 parts；发票页 D/H/I 列表头同时命中 kit 解析器别名与
    parts_invoice_v1 profile 注册别名（模板语义表头定位两层复核）。
    alt_part_code 增加第二合法身份列（文本取值，身份分歧反例）；
    alt_description 给 Description 列加表头（第二合法品名列正例）；
    alt_numeric_columns 增加无表头数值列 20-24（按列索引映射的反例）；
    allocated 增加费用行与 kit_allocated_final_v1 无标题公式链（含
    注入的公式缓存值）。
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Invoice"
    cached = _write_kit_invoice(
        ws, alt_part_code=alt_part_code, alt_description=alt_description,
        alt_numeric_columns=alt_numeric_columns, allocated=allocated,
        fake_total_last=fake_total_last, parts=parts)
    _write_kit_packing(wb.create_sheet("Packing list"), parts=parts)
    buffer = io.BytesIO()
    wb.save(buffer)
    if not cached:
        return buffer.getvalue()
    # 公式缓存值必须在保存后注入（openpyxl 不能同时写公式与缓存）。
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as fh:
        fh.write(buffer.getvalue())
        tmp_path = Path(fh.name)
    try:
        _inject_cached_values(tmp_path, "Invoice", cached)
        return tmp_path.read_bytes()
    finally:
        tmp_path.unlink(missing_ok=True)


def kit_mail(*, alt_part_code: bool = False, alt_description: bool = False,
             alt_numeric_columns: bool = False, allocated: bool = False,
             fake_total_last: bool = False,
             parts: tuple = KIT_PARTS) -> bytes:
    return make_mail(
        sender="tester@example.com",
        subject="配件发票",
        text="见附件配件发票与箱单。",
        html="<html><body><p>一套配件票，请见附件。</p></body></html>",
        attachments=(("kit.xlsx", kit_workbook_bytes(
            alt_part_code=alt_part_code, alt_description=alt_description,
            alt_numeric_columns=alt_numeric_columns, allocated=allocated,
            fake_total_last=fake_total_last, parts=parts)),),
    )


def _header_op(text: str) -> dict:
    return {"op": "column",
            "column": {"kind": "header", "text": text},
            "rows": {"kind": "after_header", "stop_at": "total"}}


def _index_op(index: int) -> dict:
    return {"op": "column",
            "column": {"kind": "index", "index": int(index)},
            "rows": {"kind": "after_header", "stop_at": "total"}}


def _rule_from_mappings(header_map: dict[str, str],
                        index_map: dict[str, int], *,
                        identity_strategy: str | None = None,
                        profile: str = "parts_invoice_v1") -> dict:
    """按 字段→表头文本 / 字段→列索引 构造规则模板（合成测试用）。"""
    field_mappings = []
    for field in ("part_code", "qty", "unit_price", "amount", "net_weight",
                  "unit_weight", "hs_code", "product_name", "coo", "spec"):
        if field in index_map:
            op = _index_op(index_map[field])
        elif field in header_map:
            op = _header_op(header_map[field])
        else:
            continue
        field_mappings.append({"field": field, "role": "detail", "op": op})
    template = {
        "schema_version": 1,
        "candidate_scope_kind": "parts",
        "profile_refs": [profile],
        "field_mappings": field_mappings,
    }
    if identity_strategy:
        template["identity_strategy"] = identity_strategy
    return template


def _rule_template(*, unit_price_text: str = "Unit Price",
                   unit_price_index: int | None = None,
                   part_code_text: str = "Part Code",
                   product_name_text: str | None = None,
                   index_mappings: dict[str, int] | None = None,
                   identity_strategy: str | None = None,
                   profile: str = "parts_invoice_v1"):
    header_map = {"part_code": part_code_text, "qty": "Qty"}
    index_map = dict(index_mappings or {})
    if unit_price_index is not None:
        index_map["unit_price"] = unit_price_index
    else:
        header_map["unit_price"] = unit_price_text
    if product_name_text:
        header_map["product_name"] = product_name_text
    return _rule_from_mappings(header_map, index_map,
                               identity_strategy=identity_strategy,
                               profile=profile)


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
        applies_to={"kind": "parts", "profile": "parts_invoice_v1"},
        profile_pins=current_pins(["parts_invoice_v1"]),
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
        mapping_template=_rule_template(),
        profile_pins=current_pins(["parts_invoice_v1"]),
        actor="operator-1", role="operator",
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


def test_stage_rejects_cross_kind_rule(service):
    """候选类别与规则模板范围/适用类别不符 → staging 拒绝（绝不能拿
    machine 区域的映射规则给 parts 候选确认）。"""
    result = service.batches.import_eml_bytes(
        kit_mail(), filename="kit.eml", actor="tester")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    key = result["preview"]["candidates"][0]["candidate_id"]
    assert result["preview"]["candidates"][0]["kind"] == "parts"

    # 模板声明的 candidate_scope_kind 与候选类别不符 → 拒绝
    machine_template = _rule_template()
    machine_template["candidate_scope_kind"] = "machine"
    service.rule_registry.create_rule(
        rule_key="machine_scope_v1", name="整机区域规则",
        mapping_template=machine_template,
        applies_to={"kind": "machine", "profile": "parts_invoice_v1"},
        profile_pins=current_pins(["parts_invoice_v1"]),
        actor="operator-1", role="operator", reason="跨类别反例登记")
    service.rule_registry.review_rule(
        rule_key="machine_scope_v1", version=1, action="enable",
        actor="reviewer-1", role="reviewer", reason="合成测试源通过")
    with pytest.raises(MappingConfirmationError, match="candidate_scope_kind"):
        service.mapping_confirm.stage(
            batch_id, plan_id=str(plan["id"]), candidate_key=key,
            rule_key="machine_scope_v1", rule_version=1,
            actor="operator-1", reason="machine 模板范围不得用于 parts 候选")

    # applies_to.kind 与候选不符同样拒绝（模板范围未声明具体类别时）
    template = _rule_template()
    template["candidate_scope_kind"] = "unknown"
    service.rule_registry.create_rule(
        rule_key="kind_mismatch_v1", name="类别不符规则",
        mapping_template=template,
        applies_to={"kind": "machine", "profile": "parts_invoice_v1"},
        profile_pins=current_pins(["parts_invoice_v1"]),
        actor="operator-1", role="operator", reason="类别反例登记")
    service.rule_registry.review_rule(
        rule_key="kind_mismatch_v1", version=1, action="enable",
        actor="reviewer-1", role="reviewer", reason="合成测试源通过")
    with pytest.raises(MappingConfirmationError, match="不适用于本候选"):
        service.mapping_confirm.stage(
            batch_id, plan_id=str(plan["id"]), candidate_key=key,
            rule_key="kind_mismatch_v1", rule_version=1,
            actor="operator-1", reason="类别不符不得 staging")


def test_stage_rejects_unmet_conditions(service):
    """applies_to.conditions 声明的条件在候选可信上下文中缺失 → 不匹配
    （绝不因“调用方没传条件”或“碰巧缺键”而放行）；AND 语义。"""
    result = service.batches.import_eml_bytes(
        kit_mail(), filename="kit.eml", actor="tester")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    key = result["preview"]["candidates"][0]["candidate_id"]

    def _rule(rule_key, conditions):
        service.rule_registry.create_rule(
            rule_key=rule_key, name=f"条件规则 {rule_key}",
            mapping_template=_rule_template(),
            applies_to={"kind": "parts", "profile": "parts_invoice_v1",
                        "conditions": conditions},
            profile_pins=current_pins(["parts_invoice_v1"]),
            actor="operator-1", role="operator", reason="条件规则登记")
        service.rule_registry.review_rule(
            rule_key=rule_key, version=1, action="enable",
            actor="reviewer-1", role="reviewer", reason="合成测试源通过")

    # 条件满足（mso 来自候选可信身份）→ staging 通过
    _rule("mso_hit_v1", {"mso": KIT_MSO})
    staged = service.mapping_confirm.stage(
        batch_id, plan_id=str(plan["id"]), candidate_key=key,
        rule_key="mso_hit_v1", rule_version=1,
        actor="operator-1", reason="条件满足 staging")
    assert staged["block"]["rule"] == {"key": "mso_hit_v1", "version": 1}

    # 组合条件 AND：全部满足才匹配
    _rule("mso_serial_hit_v1", {"mso": KIT_MSO, "serial": KIT_SERIAL})
    service.mapping_confirm.stage(
        batch_id, plan_id=str(plan["id"]), candidate_key=key,
        rule_key="mso_serial_hit_v1", rule_version=1,
        actor="operator-1", reason="组合条件满足 staging")

    # 条件值不符 → 拒绝
    _rule("mso_miss_v1", {"mso": "WRONG-MSO"})
    with pytest.raises(MappingConfirmationError, match="不适用于本候选"):
        service.mapping_confirm.stage(
            batch_id, plan_id=str(plan["id"]), candidate_key=key,
            rule_key="mso_miss_v1", rule_version=1,
            actor="operator-1", reason="条件不符不得 staging")

    # 组合条件部分不符（AND 语义）→ 拒绝
    _rule("mso_serial_miss_v1", {"mso": KIT_MSO, "serial": "WRONG"})
    with pytest.raises(MappingConfirmationError, match="不适用于本候选"):
        service.mapping_confirm.stage(
            batch_id, plan_id=str(plan["id"]), candidate_key=key,
            rule_key="mso_serial_miss_v1", rule_version=1,
            actor="operator-1", reason="部分不符不得 staging")

    # 候选上下文缺条件键（候选没有该事实）→ 同样拒绝而非放行
    _rule("missing_fact_v1", {"mso": KIT_MSO, "dealer": "SYN-DEALER"})
    with pytest.raises(MappingConfirmationError, match="不适用于本候选"):
        service.mapping_confirm.stage(
            batch_id, plan_id=str(plan["id"]), candidate_key=key,
            rule_key="missing_fact_v1", rule_version=1,
            actor="operator-1", reason="缺条件不得 staging")


def test_confirm_publishes_schema2_snapshot_with_mapping(service,
                                                         staged_batch):
    batch_id, plan, key, staged = staged_batch
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="confirmer",
        staged_proposals={key: staged["proposal_id"]})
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
    # 提案随确认事务原子采用（独立可信动作，决定人/理由落库审计）：
    # 绝不出现“已建票但提案仍 pending”或“已采用但未建票”。
    adopted = service.proposal_store.get_proposal(staged["proposal_id"])
    assert adopted["status"] == "adopted"
    assert adopted["decided_by"] == "confirmer"
    assert adopted["decision_reason"]


def test_confirm_rejects_bad_staged_bindings(service, staged_batch):
    batch_id, plan, key, staged = staged_batch

    def _confirm(staged_proposals):
        return service.batches.confirm_and_create(
            batch_id, plan_id=str(plan["id"]),
            fingerprint=str(plan["source_fingerprint"]),
            selected=[key], exclusions={}, actor="confirmer",
            staged_proposals=staged_proposals)

    # 未选入候选的 staged 提案
    with pytest.raises(ValidationError, match="未选入"):
        _confirm({"cand_other": staged["proposal_id"]})
    # 客户端自制冻结块没有入口（mapping_blocks 参数已移除）
    with pytest.raises(TypeError):
        service.batches.confirm_and_create(
            batch_id, plan_id=str(plan["id"]),
            fingerprint=str(plan["source_fingerprint"]),
            selected=[key], exclusions={}, actor="confirmer",
            mapping_blocks={key: staged["block"]})
    # 历史不完整 stage 记录（缺服务端冻结块）→ 显式拒绝并要求重新
    # staging，绝不伪造验证
    service.db.execute(
        "UPDATE mapping_proposals SET frozen_block_json = NULL"
        " WHERE proposal_id = ?", (staged["proposal_id"],))
    with pytest.raises(ValidationError, match="重新 staging"):
        _confirm({key: staged["proposal_id"]})
    # 结构非法的冻结块（服务端记录被篡改出未知字段）→ 显式拒绝
    bad = dict(staged["block"])
    bad["evil"] = True
    service.db.execute(
        "UPDATE mapping_proposals SET frozen_block_json = ?"
        " WHERE proposal_id = ?",
        (json.dumps(bad, ensure_ascii=False), staged["proposal_id"]))
    with pytest.raises(ValidationError, match="冻结块结构非法"):
        _confirm({key: staged["proposal_id"]})
    # schema 版本伪造在结构校验层即拒绝
    bad2 = dict(staged["block"])
    bad2["schema_version"] = 1
    with pytest.raises((ValidationError, FrozenMappingError)):
        validate_frozen_block_structure(bad2)
    # 以上拒绝全部零写入：批次仍 open、无任务、提案仍 pending
    assert service.batches.require_batch(batch_id)["status"] == "open"
    assert service.batches.batch_tasks(batch_id) == []
    assert service.proposal_store.get_proposal(
        staged["proposal_id"])["status"] == "pending"


def test_confirm_rejects_decided_proposal(service, staged_batch):
    """已被拒绝的提案不得随确认采用（决定是不可逆可信动作）。"""
    batch_id, plan, key, staged = staged_batch
    rejected = service.mapping_confirm.finalize_proposal(
        staged["proposal_id"], adopted=False, actor="reviewer-1",
        reason="方案调整，本票不用该映射")
    assert rejected["status"] == "rejected"
    assert rejected["decision_reason"] == "方案调整，本票不用该映射"
    with pytest.raises(ValidationError, match="已处于 rejected"):
        service.batches.confirm_and_create(
            batch_id, plan_id=str(plan["id"]),
            fingerprint=str(plan["source_fingerprint"]),
            selected=[key], exclusions={}, actor="confirmer",
            staged_proposals={key: staged["proposal_id"]})
    assert service.batches.batch_tasks(batch_id) == []


def test_confirm_rejects_rule_disabled_after_stage(service, staged_batch):
    """stage 之后规则被停用：未确认 staging 显式拒绝（既不静默套新规则
    也不静默过期），零写入；已确认任务的重试不受后续停用影响由
    test_rule_update_after_confirm_does_not_affect_replay 覆盖。"""
    batch_id, plan, key, staged = staged_batch
    service.rule_registry.review_rule(
        rule_key="kit_parts_v1", version=1, action="disable",
        actor="reviewer-1", role="reviewer", reason="stage 后策略调整停用")
    with pytest.raises(ValidationError, match="重新 staging"):
        service.batches.confirm_and_create(
            batch_id, plan_id=str(plan["id"]),
            fingerprint=str(plan["source_fingerprint"]),
            selected=[key], exclusions={}, actor="confirmer",
            staged_proposals={key: staged["proposal_id"]})
    assert service.batches.require_batch(batch_id)["status"] == "open"
    assert service.batches.batch_tasks(batch_id) == []
    assert service.proposal_store.get_proposal(
        staged["proposal_id"])["status"] == "pending"


def test_confirm_rejects_pin_drift(service, staged_batch, monkeypatch):
    """stage 之后 profile 代码定义漂移（版本或语义摘要变化）：确认时
    pins 复核显式拒绝，绝不带漂移 pin 建票。"""
    import copy

    from cater.core.mapping import get_profile
    from cater.core.mapping import profiles as profiles_mod

    batch_id, plan, key, staged = staged_batch
    bumped = copy.deepcopy(get_profile("parts_invoice_v1"))
    bumped["version"] += 1
    monkeypatch.setitem(profiles_mod.PROFILES, "parts_invoice_v1", bumped)
    with pytest.raises(ValidationError, match="漂移|替代"):
        service.batches.confirm_and_create(
            batch_id, plan_id=str(plan["id"]),
            fingerprint=str(plan["source_fingerprint"]),
            selected=[key], exclusions={}, actor="confirmer",
            staged_proposals={key: staged["proposal_id"]})
    assert service.batches.batch_tasks(batch_id) == []
    assert service.proposal_store.get_proposal(
        staged["proposal_id"])["status"] == "pending"


def test_confirm_rejects_cross_batch_proposal(service, staged_batch):
    """别票提案绝不采用（提案与批次/方案/候选三重绑定）。"""
    batch_id, plan, key, staged = staged_batch
    # 把提案改绑到别票批次即触发绑定复核拒绝（正常路径无法产生此形态）。
    service.db.execute(
        "UPDATE mapping_proposals SET batch_id = ? WHERE proposal_id = ?",
        ("batch_nonexistent", staged["proposal_id"]))
    with pytest.raises(ValidationError, match="不绑定"):
        service.batches.confirm_and_create(
            batch_id, plan_id=str(plan["id"]),
            fingerprint=str(plan["source_fingerprint"]),
            selected=[key], exclusions={}, actor="confirmer",
            staged_proposals={key: staged["proposal_id"]})
    assert service.batches.batch_tasks(batch_id) == []


def test_confirmed_request_carries_mapping_and_core_replays(
        service, staged_batch, tmp_path):
    from cater.app.confirmed_input import build_confirmed_request

    batch_id, plan, key, staged = staged_batch
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="confirmer",
        staged_proposals={key: staged["proposal_id"]})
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
        staged_proposals={key: staged["proposal_id"]})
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
        staged_proposals={key: staged["proposal_id"]})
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
        staged_proposals={key: staged["proposal_id"]})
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


# ---------------------------------------------------------------------------
# 执行消费（P2 返工）：冻结映射重放记录必须实际驱动业务输出
# ---------------------------------------------------------------------------

def _stage_alt_rule(service, batch_id, plan, key, *, rule_key,
                    unit_price_text="Unit Price", unit_price_index=None,
                    part_code_text="Part Code", product_name_text=None,
                    index_mappings=None, identity_strategy=None, mail=None,
                    profile="parts_invoice_v1"):
    """导入合成票 + 启用规则 + staging（可指定映射到不同的合法列）。
    profile=parts_invoice_kit_v1 用于受控费用行（allocated）版式。"""
    if mail is not None:
        result = service.batches.import_eml_bytes(
            mail, filename="kit-alt.eml", actor="tester")
        batch_id = result["batch"]["id"]
        plan = result["plan"]
        key = result["preview"]["candidates"][0]["candidate_id"]
    service.rule_registry.create_rule(
        rule_key=rule_key, name=f"映射规则 {rule_key}",
        mapping_template=_rule_template(
            unit_price_text=unit_price_text,
            unit_price_index=unit_price_index,
            part_code_text=part_code_text,
            product_name_text=product_name_text,
            index_mappings=index_mappings,
            identity_strategy=identity_strategy,
            profile=profile),
        applies_to={"kind": "parts", "profile": profile},
        profile_pins=current_pins([profile]),
        test_source={"fixture": "tests/app/test_mapping_freeze.py"},
        actor="operator-1", role="operator", reason="执行消费反例登记")
    service.rule_registry.review_rule(
        rule_key=rule_key, version=1, action="enable",
        actor="reviewer-1", role="reviewer", reason="合成测试源通过")
    staged = service.mapping_confirm.stage(
        batch_id, plan_id=str(plan["id"]), candidate_key=key,
        rule_key=rule_key, rule_version=1,
        actor="operator-1", reason="执行消费 staging")
    return batch_id, plan, key, staged


def _confirm_and_payload(service, batch_id, plan, key, staged):
    outcome = service.batches.confirm_and_create(
        batch_id, plan_id=str(plan["id"]),
        fingerprint=str(plan["source_fingerprint"]),
        selected=[key], exclusions={}, actor="confirmer",
        staged_proposals={key: staged["proposal_id"]})
    task_id = outcome["tasks"][0]["task_id"]
    verification = service.batches.verify_batch_task_snapshot(task_id)
    snap_dir = Path(verification["snapshot_path"])
    payload = json.loads((snap_dir / "snapshot.json").read_text(
        encoding="utf-8"))
    return task_id, snap_dir, payload


def _run_confirmed(service, tmp_path, *, staged, batch_id, plan, key,
                   overrides=None):
    task_id, snap_dir, payload = _confirm_and_payload(
        service, batch_id, plan, key, staged)
    out_dir = tmp_path / "outputs"
    request = build_confirmed_request(
        payload, snapshot_path=str(snap_dir), task_id=task_id,
        destination=DESTINATION, references=_machine_references(),
        output_dir=out_dir)
    for override in overrides or []:
        request["overrides"].append(dict(override))
    return process_job(request), out_dir


def test_mapped_records_drive_output_e2e(service, tmp_path):
    """合成 e2e（公开入口 -> 实际 Excel 内容）：映射指向不同的**合法**
    列——product_name 映射到 Description 列（注册别名，取值与中文品名
    列不同且满足原字段质量要求），unit_price/qty/身份照常。所有交叉核对
    仍成立 → ready；台账品名列必须采用冻结映射列值（可见采用），
    provenance 追溯到映射来源单元格；未映射数值字段仍由已确认解析器
    取值（H 列单价=原单价），且覆盖后生效值经 effective_checks 全部
    重新核对通过。"""
    from decimal import Decimal

    batch_id, plan, key, staged = _stage_alt_rule(
        service, None, None, None, rule_key="kit_alt_desc_v1",
        product_name_text="Description",
        mail=kit_mail(alt_description=True))

    response, out_dir = _run_confirmed(
        service, tmp_path, staged=staged, batch_id=batch_id, plan=plan,
        key=key)
    assert response["status"] == "ready", response["issues"]

    marker = response["layout"]["mapping_confirmation"]
    assert marker["verified"] is True
    assert marker["records_consumed"] == len(KIT_PARTS)
    assert "product_name" in marker["fields_consumed"]
    effective = {(c["rule"], c["record_key"]): c["result"]
                 for c in marker["effective_checks"]}
    assert effective and all(r == "pass" for r in effective.values()), \
        [c for c in marker["effective_checks"] if c["result"] != "pass"]

    # 重开最终交付文件：台账品名列（U）采用冻结映射列（Description）。
    ledger = out_dir / "出口台账表体.xlsx"
    assert ledger.is_file()
    wb = openpyxl.load_workbook(ledger)
    ws = wb["导入模板"]
    for idx, part in enumerate(KIT_PARTS):
        assert ws.cell(6 + idx, 21).value == f"SYN-ALT-DESC {part[0]}"
        # 未映射数值字段回退已确认解析：单价 = 原单价（绝不“写出不同
        # 数值”冒充语义正确）
        assert abs(Decimal(str(ws.cell(6 + idx, 8).value))
                   - Decimal(part[4])) < Decimal("1e-9")
    # 数量 = qty_per_set × sets（回退解析值）
    assert float(ws.cell(6, 4).value) == KIT_PARTS[0][3] * KIT_SETS
    wb.close()

    # 映射取值 provenance 追溯到 Description 列（E 列明细行）
    provenance = response["provenance"]
    mapped_srcs = [
        p for p in provenance
        if p.get("record_key") == "SYN-P001" and p.get("field") == "product_name"
    ]
    assert mapped_srcs, "映射取值的 provenance 缺失"
    assert str((mapped_srcs[0].get("source") or {}).get("cell") or "") \
        .startswith("E"), "映射取值未追溯到重放来源单元格"
    assert mapped_srcs[0]["value"] == "SYN-ALT-DESC SYN-P001"


def test_mapped_amount_column_as_unit_price_blocks(service, tmp_path):
    """P2 二审阻断反例（保留原错误场景，必须阻断）：把 J 列 T'Price
    行金额误映射为 unit_price —— SYN-P001 原单价 10.50×6=63.00 被当成
    单价导出是错误业务结果。生效值核对（单价×数量=行金额等）必须拦截：
    不 ready、无交付文件。"""
    batch_id, plan, key, staged = _stage_alt_rule(
        service, None, None, None, rule_key="kit_amount_price_v1",
        unit_price_index=10, mail=kit_mail())

    response, out_dir = _run_confirmed(
        service, tmp_path, staged=staged, batch_id=batch_id, plan=plan,
        key=key)
    assert response["status"] != "ready"
    codes = [i["code"] for i in response["issues"]]
    assert "MAPPED_RECORD_CHECK_FAILED" in codes
    marker = response["layout"]["mapping_confirmation"]
    failed = [c for c in marker["effective_checks"] if c["result"] == "fail"]
    assert any(c["rule"] == "MAPPED_AMOUNT_ROW" for c in failed)
    # 绝不允许产生可交付文件
    assert not (out_dir / "出口台账表体.xlsx").exists()


def test_mapped_qty_only_change_blocks(service, tmp_path):
    """只改数量（映射到 数量+1 的无表头列）：行算术/每套×套数/数量守恒
    全部失效 → 阻断，无交付文件。"""
    batch_id, plan, key, staged = _stage_alt_rule(
        service, None, None, None, rule_key="kit_qty_alt_v1",
        index_mappings={"qty": 20}, mail=kit_mail(alt_numeric_columns=True))

    response, out_dir = _run_confirmed(
        service, tmp_path, staged=staged, batch_id=batch_id, plan=plan,
        key=key)
    assert response["status"] != "ready"
    assert "MAPPED_RECORD_CHECK_FAILED" in [i["code"]
                                            for i in response["issues"]]
    marker = response["layout"]["mapping_confirmation"]
    failed_rules = {c["rule"] for c in marker["effective_checks"]
                    if c["result"] == "fail"}
    assert "MAPPED_QTY_ROW" in failed_rules or \
        "MAPPED_INVOICE_QTY_CONSERVED" in failed_rules
    assert not (out_dir / "出口台账表体.xlsx").exists()


def test_mapped_net_weight_only_change_blocks(service, tmp_path):
    """只改行净重（映射到 净重+0.5 的无表头列）：单件净重×数量与净重
    合计/箱单锚点失效 → 阻断。"""
    batch_id, plan, key, staged = _stage_alt_rule(
        service, None, None, None, rule_key="kit_net_alt_v1",
        index_mappings={"net_weight": 22},
        mail=kit_mail(alt_numeric_columns=True))

    response, out_dir = _run_confirmed(
        service, tmp_path, staged=staged, batch_id=batch_id, plan=plan,
        key=key)
    assert response["status"] != "ready"
    assert "MAPPED_RECORD_CHECK_FAILED" in [i["code"]
                                            for i in response["issues"]]
    marker = response["layout"]["mapping_confirmation"]
    failed_rules = {c["rule"] for c in marker["effective_checks"]
                    if c["result"] == "fail"}
    assert "MAPPED_WEIGHT_ROW" in failed_rules or \
        "MAPPED_INVOICE_NET_TOTAL" in failed_rules
    assert not (out_dir / "出口台账表体.xlsx").exists()


def test_mapped_self_consistent_pair_violating_total_blocks(
        service, tmp_path):
    """多字段自洽但违反已确认总量：单价×2 与金额×2 行间完全自洽
    （2p×q=2pq），但 Σ金额=2×TOTAL ≠ 发票 TOTAL 行 → 总量锚点核对
    必须阻断（绝不能放行自平衡假账）。"""
    batch_id, plan, key, staged = _stage_alt_rule(
        service, None, None, None, rule_key="kit_double_pair_v1",
        index_mappings={"unit_price": 23, "amount": 24},
        mail=kit_mail(alt_numeric_columns=True))

    response, out_dir = _run_confirmed(
        service, tmp_path, staged=staged, batch_id=batch_id, plan=plan,
        key=key)
    assert response["status"] != "ready"
    assert "MAPPED_RECORD_CHECK_FAILED" in [i["code"]
                                            for i in response["issues"]]
    marker = response["layout"]["mapping_confirmation"]
    failed_rules = {c["rule"] for c in marker["effective_checks"]
                    if c["result"] == "fail"}
    assert "MAPPED_INVOICE_AMOUNT_TOTAL" in failed_rules
    # 行间自洽：金额行核对必须仍然通过（只有总量锚点拦截）
    amount_rows = [c for c in marker["effective_checks"]
                   if c["rule"] == "MAPPED_AMOUNT_ROW"]
    assert amount_rows and all(c["result"] == "pass" for c in amount_rows)
    assert not (out_dir / "出口台账表体.xlsx").exists()


def test_mapped_duplicate_part_code_rows_preserved(service, tmp_path):
    """P1 row_keyed 承诺：同料号不同物理行（数量/单价/属性不同）分别
    映射、分别输出并溯源，绝不按料号 dict 合并或拒绝。"""
    from decimal import Decimal

    parts = KIT_PARTS + (("SYN-P001", "8414809090", "US", 3, "7.75",
                          "0.5", "合成品名三", "1|1|合成"),)
    batch_id, plan, key, staged = _stage_alt_rule(
        service, None, None, None, rule_key="kit_dup_row_v1",
        identity_strategy="row_keyed",
        mail=kit_mail(parts=parts))

    response, out_dir = _run_confirmed(
        service, tmp_path, staged=staged, batch_id=batch_id, plan=plan,
        key=key)
    assert response["status"] == "ready", response["issues"]
    marker = response["layout"]["mapping_confirmation"]
    assert marker["records_consumed"] == 3

    ledger = out_dir / "出口台账表体.xlsx"
    assert ledger.is_file()
    wb = openpyxl.load_workbook(ledger)
    ws = wb["导入模板"]
    # 两行 SYN-P001 各自保留独立数量/单价（6×10.50 与 9×7.75）
    assert ws.cell(6, 2).value == "SYN-P001"
    assert float(ws.cell(6, 4).value) == 6
    assert abs(Decimal(str(ws.cell(6, 8).value)) - Decimal("10.50")) \
        < Decimal("1e-9")
    assert ws.cell(8, 2).value == "SYN-P001"
    assert float(ws.cell(8, 4).value) == 9
    assert abs(Decimal(str(ws.cell(8, 8).value)) - Decimal("7.75")) \
        < Decimal("1e-9")
    wb.close()
    # 两行单价 provenance 分别追溯到各自物理行单元格
    cells = {str((p.get("source") or {}).get("cell"))
             for p in response["provenance"]
             if p.get("field") == "unit_price" and p.get("record_key")
             == "SYN-P001"}
    assert {"I12", "I14"} <= cells


# allocated（费用行版式）+ 冻结映射的公开 e2e：费用行经受控
# parts_invoice_kit_v1 profile 的角色核算进入覆盖账本（P2 三审架构决定），
# 不再被 ROW_COVERAGE 判为未归属行；生效核对反例另在
# tests/core/test_mapped_execution_checks.py 覆盖同一消费/核对边界。


def test_mapped_allocated_final_policy_rechecked(service, tmp_path):
    """冻结映射 + 已批准最终价策略并存（公开 staging→confirm→process_job
    →重开实际台账）：生效值核对按冻结策略重算 allocated 链（单价字段归
    策略持有、J=N−M、O=ROUND(N/数量,2)、P=数量×O、行分摊 fee 一次、
    费用行被覆盖账本归属并参与 ΣJ+费用=TOTAL 锚点），全部通过 → ready，
    台账 H 写最终申报单价（非原价）、I 留空；授权舍入差保留，绝不强平。"""
    from decimal import Decimal

    batch_id, plan, key, staged = _stage_alt_rule(
        service, None, None, None, rule_key="kit_alloc_map_v1",
        unit_price_index=15,  # 映射最终申报单价列（O）——与策略口径一致
        mail=kit_mail(allocated=True), profile="parts_invoice_kit_v1",
        index_mappings={"amount": 10})
    response, out_dir = _run_confirmed(
        service, tmp_path, staged=staged, batch_id=batch_id, plan=plan,
        key=key)
    assert response["status"] == "ready", response["issues"]
    allocated = response["layout"]["kit_invoice"]["allocated_final"]
    assert allocated and allocated["policy"] == "kit_allocated_final_v1"
    marker = response["layout"]["mapping_confirmation"]
    # 受控费用行被覆盖账本归属并有来源证据（fee_rows 随行输出）
    assert len(marker.get("fee_rows") or []) == 1
    assert marker["fee_rows"][0]["amount"]
    checks = {(c["rule"], c["record_key"]): c["result"]
              for c in marker["effective_checks"]}
    for rule in ("MAPPED_ALLOCATED_PRICE", "MAPPED_ALLOCATED_J",
                 "MAPPED_ALLOCATED_O", "MAPPED_ALLOCATED_P",
                 "MAPPED_ALLOCATED_M", "MAPPED_ALLOCATED_FEE_ONCE",
                 "MAPPED_INVOICE_AMOUNT_TOTAL"):
        rows = [r for (rl, r) in checks if rl == rule]
        assert rows, f"缺核对项 {rule}"
        assert all(checks[(rule, r)] == "pass" for r in rows), \
            f"{rule} 未全部通过"
    # 授权舍入差留痕（ΣP ≠ ΣJ+费用 是策略事实，不被强平也不被否定）
    assert allocated.get("rounding_difference") is not None

    ledger = out_dir / "出口台账表体.xlsx"
    assert ledger.is_file()
    wb = openpyxl.load_workbook(ledger)
    ws = wb["导入模板"]
    # 台账单价列采用已批准最终申报单价（策略持有的口径），总价列留空
    assert abs(Decimal(str(ws.cell(6, 8).value))
               - Decimal(allocated["rows"][12]["final_unit_price"])) \
        < Decimal("1e-9")
    assert abs(Decimal(str(ws.cell(7, 8).value))
               - Decimal(allocated["rows"][13]["final_unit_price"])) \
        < Decimal("1e-9")
    assert ws.cell(6, 9).value in (None, "")
    wb.close()


def test_mapped_allocated_price_override_blocks(service, tmp_path):
    """禁止 overlay 回原价却保留 allocated 通过标记：最终价策略启用时
    把 unit_price 映射回原单价列 → 生效单价 ≠ 已批准最终申报单价，必须
    阻断且无交付文件（公开链，非私有模拟）。"""
    batch_id, plan, key, staged = _stage_alt_rule(
        service, None, None, None, rule_key="kit_alloc_back_v1",
        unit_price_index=9, mail=kit_mail(allocated=True),
        profile="parts_invoice_kit_v1",
        index_mappings={"amount": 10})
    response, out_dir = _run_confirmed(
        service, tmp_path, staged=staged, batch_id=batch_id, plan=plan,
        key=key)
    assert response["status"] != "ready"
    assert "MAPPED_RECORD_CHECK_FAILED" in [i["code"]
                                            for i in response["issues"]]
    marker = response["layout"]["mapping_confirmation"]
    failed_rules = {c["rule"] for c in marker["effective_checks"]
                    if c["result"] == "fail"}
    assert "MAPPED_ALLOCATED_PRICE" in failed_rules
    assert not (out_dir / "出口台账表体.xlsx").exists()


def test_core_rejects_mapped_identity_divergence(service, tmp_path):
    """映射身份列与已确认解析明细身份不一致（映射指向别的合法身份列）
    -> 执行期逐物理行身份核对必须整体技术拒绝（绝不给旧解析结果盖已验
    证章）。"""
    from cater.app.confirmed_input import build_confirmed_request

    batch_id, plan, key, staged = _stage_alt_rule(
        service, None, None, None, rule_key="kit_alt_code_v1",
        part_code_text="Item No", mail=kit_mail(alt_part_code=True))
    # staging 本身可通过（适配器只按映射自洽校验）…
    assert staged["block"]["mapping_digest"]
    task_id, snap_dir, payload = _confirm_and_payload(
        service, batch_id, plan, key, staged)
    request = build_confirmed_request(
        payload, snapshot_path=str(snap_dir), task_id=task_id,
        destination=DESTINATION, references=_machine_references(),
        output_dir=tmp_path / "outputs")
    # …但执行期身份核对必须拒绝
    with pytest.raises(ConfirmedInputError, match="不一致，拒绝执行"):
        process_job(request)
    assert not list((tmp_path / "outputs").glob("*.xlsx")) or \
        not any((tmp_path / "outputs").iterdir())


def test_machine_candidate_with_mapping_rejected(service, staged_batch,
                                                 tmp_path):
    """整机候选携带冻结映射：执行期显式拒绝（整机映射 profile 未实现，
    绝不退回旧整机解析器假交付）。"""
    import shutil
    from cater.app.confirmed_input import build_confirmed_request

    batch_id, plan, key, staged = staged_batch
    task_id, snap_dir, payload = _confirm_and_payload(
        service, batch_id, plan, key, staged)
    # 制造整机候选形态（正常流程不可能产生：staging 按候选类别阻断；
    # 此处直接验证核心防线的显式拒绝而非假交付）。快照副本整体拷贝后
    # 改类别，保持 payload 与文件一致（builder 的防 TOCTOU 绑定不变）。
    copy_dir = tmp_path / "snap-copy"
    shutil.copytree(snap_dir, copy_dir)
    payload["candidate"]["kind"] = "machine"
    for asset in payload["assets"]:
        asset["path"] = str(copy_dir / Path(str(asset["path"])).name)
    (copy_dir / "snapshot.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    request = build_confirmed_request(
        payload, snapshot_path=str(copy_dir), task_id=task_id,
        destination=DESTINATION, references=_machine_references(),
        output_dir=tmp_path / "outputs")
    with pytest.raises(ConfirmedInputError, match="整机候选携带冻结映射"):
        process_job(request)


# ---------------------------------------------------------------------------
# P2 三审 A：最终生效值核对必须位于全部变更之后（映射覆盖 → 人工修正
# override → writer 之前），同一最终记录集驱动 checks 与 Excel
# ---------------------------------------------------------------------------

def test_mapped_override_unit_price_blocks(service, tmp_path):
    """协调者复现：公开 staging/confirm/process_job 链上给 SYN-P001
    加 unit_price override=999 → 最终核对（行算术/合计锚点）必须失败：
    阻断、无交付文件，绝不残留“effective_checks 全 pass 但台账 H=999"。"""
    batch_id, plan, key, staged = _stage_alt_rule(
        service, None, None, None, rule_key="kit_ov_price_v1",
        mail=kit_mail())
    response, out_dir = _run_confirmed(
        service, tmp_path, staged=staged, batch_id=batch_id, plan=plan,
        key=key, overrides=[{"record_key": "SYN-P001",
                             "field": "unit_price", "value": "999"}])
    assert response["status"] != "ready"
    assert "MAPPED_RECORD_CHECK_FAILED" in [i["code"]
                                            for i in response["issues"]]
    marker = response["layout"]["mapping_confirmation"]
    failed_rules = {c["rule"] for c in marker["effective_checks"]
                    if c["result"] == "fail"}
    # 999×数量 ≠ 行金额，且 Σ 金额 ≠ TOTAL 锚点：核对针对的是最终值
    # 行算术按最终单价重算失败（999×数量≠行金额）；Σ金额锚点未被
    # 单价改动触碰仍成立——但行级阻断已足够拒绝交付。
    assert "MAPPED_AMOUNT_ROW" in failed_rules
    assert not (out_dir / "出口台账表体.xlsx").exists()


def test_mapped_override_qty_amount_net_weight_block(service, tmp_path):
    """数量/金额/净重 override 同样不能豁免核对：生效值错误即阻断。"""
    cases = [
        ({"record_key": "SYN-P001", "field": "qty", "value": "999"},
         "MAPPED_QTY_ROW"),
        ({"record_key": "SYN-P001", "field": "unit_price",
          "value": "999"}, "MAPPED_AMOUNT_ROW"),
        ({"record_key": "SYN-P001", "field": "net_weight",
          "value": "999"}, "MAPPED_WEIGHT_ROW"),
    ]
    for override, rule in cases:
        batch_id, plan, key, staged = _stage_alt_rule(
            service, None, None, None,
            rule_key=f"kit_ov_{override['field']}_v1", mail=kit_mail())
        response, out_dir = _run_confirmed(
            service, tmp_path, staged=staged, batch_id=batch_id, plan=plan,
            key=key, overrides=[override])
        assert response["status"] != "ready", override
        marker = response["layout"]["mapping_confirmation"]
        failed_rules = {c["rule"] for c in marker["effective_checks"]
                        if c["result"] == "fail"}
        assert rule in failed_rules, (override, failed_rules)
        assert not (out_dir / "出口台账表体.xlsx").exists()


def test_mapped_override_ambiguous_duplicate_part_code(service, tmp_path):
    """重复料号行上的 override 无法唯一定位：OVERRIDE_AMBIGUOUS 阻断，
    绝不 dict 静默覆盖其中一行。"""
    parts = list(KIT_PARTS) + [KIT_PARTS[0]]
    batch_id, plan, key, staged = _stage_alt_rule(
        service, None, None, None, rule_key="kit_dup_ov_v1",
        mail=kit_mail(parts=parts),
        identity_strategy="row_keyed")
    response, out_dir = _run_confirmed(
        service, tmp_path, staged=staged, batch_id=batch_id, plan=plan,
        key=key, overrides=[{"record_key": "SYN-P001",
                             "field": "unit_price", "value": "9.99"}])
    assert response["status"] != "ready"
    assert "OVERRIDE_AMBIGUOUS" in [i["code"] for i in response["issues"]]
    assert not (out_dir / "出口台账表体.xlsx").exists()


def test_mapped_legit_override_still_ready(service, tmp_path):
    """合法人工修正（品名文本，不改变任何数值关系）→ 最终核对仍全部
    通过：ready、台账写修正后品名、effective_checks 全 pass（修正值
    与被核值是同一最终记录集）。"""
    batch_id, plan, key, staged = _stage_alt_rule(
        service, None, None, None, rule_key="kit_ov_name_v1",
        mail=kit_mail())
    response, out_dir = _run_confirmed(
        service, tmp_path, staged=staged, batch_id=batch_id, plan=plan,
        key=key, overrides=[{"record_key": "SYN-P001",
                             "field": "product_name",
                             "value": "SYN-CORRECTED NAME"}])
    assert response["status"] == "ready", response["issues"]
    marker = response["layout"]["mapping_confirmation"]
    checks = marker["effective_checks"]
    assert checks and all(c["result"] == "pass" for c in checks)
    ledger = out_dir / "出口台账表体.xlsx"
    assert ledger.is_file()
    wb = openpyxl.load_workbook(ledger)
    ws = wb["导入模板"]
    names = {ws.cell(r, 21).value for r in range(6, 6 + len(KIT_PARTS))}
    assert "SYN-CORRECTED NAME" in names
    wb.close()


def test_kit_profile_without_allocated_policy_rejected(service, tmp_path):
    """kit profile 显式 pin kit_allocated_final_v1 v1：普通（无费用/无
    最终价策略）票携带 kit profile 映射 → staging 可通过（无费用候选），
    但执行期策略钉必须技术拒绝——无效 fee role 绝不降级为未启用策略按
    原价 ready。"""
    batch_id, plan, key, staged = _stage_alt_rule(
        service, None, None, None, rule_key="kit_plain_rej_v1",
        mail=kit_mail(), profile="parts_invoice_kit_v1",
        index_mappings={"amount": 10})
    assert staged["block"]["mapping_digest"]
    with pytest.raises(ConfirmedInputError, match="价格策略"):
        _run_confirmed(service, tmp_path, staged=staged, batch_id=batch_id,
                       plan=plan, key=key)
    assert not (tmp_path / "outputs" / "出口台账表体.xlsx").exists()


def test_public_staging_rejects_fake_total_row_zero_write(service):
    """E.4 NEG-2 公开 staging 链：3 行明细、末行 SYN-A103 品名以 TOTAL
    开头且数量为非数值文本、之后无真实合计行。修复前 staging 通过、
    validation 全 check pass 却只产出 2 条记录（TOTAL 分类吞行，靠
    已截断的 consumed_ids 循环自证）；修复后 staging 显式拒绝（身份列
    从完整可信范围判断，该行是明细并被 FIELD_TYPES 阻断），且零越权
    写入：无提案登记、无任务、批次仍 open。"""
    parts3 = KIT_PARTS + (("SYN-A103", "8503009090", "US", 1, "5.00",
                           "1.0", "合成品名丙", "1|0|合成"),)
    result = service.batches.import_eml_bytes(
        kit_mail(parts=parts3, fake_total_last=True),
        filename="kit-neg2.eml", actor="tester")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    key = result["preview"]["candidates"][0]["candidate_id"]
    service.rule_registry.create_rule(
        rule_key="kit_fake_total_v1", name="映射规则 kit_fake_total_v1",
        mapping_template=_rule_template(),
        applies_to={"kind": "parts", "profile": "parts_invoice_v1"},
        profile_pins=current_pins(["parts_invoice_v1"]),
        test_source={"fixture": "tests/app/test_mapping_freeze.py"},
        actor="operator-1", role="operator", reason="NEG-2 回归登记")
    service.rule_registry.review_rule(
        rule_key="kit_fake_total_v1", version=1, action="enable",
        actor="reviewer-1", role="reviewer", reason="合成测试源通过")
    with pytest.raises(MappingConfirmationError, match="唯一可用映射"):
        service.mapping_confirm.stage(
            batch_id, plan_id=str(plan["id"]), candidate_key=key,
            rule_key="kit_fake_total_v1", rule_version=1,
            actor="operator-1", reason="NEG-2 staging 必须拒绝")
    # 拒绝路径零越权写入：批次仍 open、无任务、无提案登记。
    assert service.batches.require_batch(batch_id)["status"] == "open"
    assert service.batches.batch_tasks(batch_id) == []
    assert service.proposal_store.list_proposals(batch_id=batch_id) == []


def test_public_staging_rejects_amount_mapped_to_unit_price_zero_write(
        service):
    """E.4 终次复核公开 staging 链：amount index 指向 Unit Price 列（与
    unit_price 同列）→ HEADER_BOUNDARY 显式拒绝，金额列不得借声明获得
    聚合权；拒绝路径零越权写入（批次 open、无任务、无提案），也绝不把
    错误提案的 amount 静默换成真实列来“修好”它。"""
    result = service.batches.import_eml_bytes(
        kit_mail(), filename="kit-amount-price.eml", actor="tester")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    key = result["preview"]["candidates"][0]["candidate_id"]
    service.rule_registry.create_rule(
        rule_key="kit_amount_price_conflict_v1",
        name="映射规则 kit_amount_price_conflict_v1",
        mapping_template=_rule_template(index_mappings={"amount": 9}),
        applies_to={"kind": "parts", "profile": "parts_invoice_v1"},
        profile_pins=current_pins(["parts_invoice_v1"]),
        test_source={"fixture": "tests/app/test_mapping_freeze.py"},
        actor="operator-1", role="operator", reason="金额列冲突反例登记")
    service.rule_registry.review_rule(
        rule_key="kit_amount_price_conflict_v1", version=1, action="enable",
        actor="reviewer-1", role="reviewer", reason="合成测试源通过")
    with pytest.raises(MappingConfirmationError, match="唯一可用映射"):
        service.mapping_confirm.stage(
            batch_id, plan_id=str(plan["id"]), candidate_key=key,
            rule_key="kit_amount_price_conflict_v1", rule_version=1,
            actor="operator-1", reason="金额锚冲突 staging 必须拒绝")
    assert service.batches.require_batch(batch_id)["status"] == "open"
    assert service.batches.batch_tasks(batch_id) == []
    assert service.proposal_store.list_proposals(batch_id=batch_id) == []
