"""E.4 NEG-2 返工：伪 TOTAL 吞行的共同判据（Resolver 与覆盖分类共用）。

独立复审发现：3 行明细、末行品名以 TOTAL 开头且 qty 为非数值文本、
之后无真实合计行时，旧实现只产出 2 条记录且 validation 全 check pass
（`_classify_total_row` 只排除**已消费**身份值，而解析在疑似 TOTAL 处
提前截止后末行身份根本不在该集合内——循环自证）。

修复后的共同边界（engine._scan_total_rows，Resolver stop_at=total 截断
与验证器覆盖分类共用）：
- 身份列从**完整可信证据网格**判断：身份列非空且非 total 标签的行是
  明细行，绝不可能是合计行（不依赖已截断的 consumed 集合）；
- 合计角色须结构/语义/数值三重独立依据：total 标签 + 无数量&单价齐全
  的明细形状 + （数量锚点数值 | 某数值等于上方明细/业务行的列累计）；
- 身份列不可定位时 fail closed（不产出合计行，未知行交由覆盖阻断）；
- 未知/歧义行保留并阻断（ROW_COVERAGE / FIELD_TYPES /
  TOTAL_CONSISTENCY），绝不吞行让缺失/非法 qty 检查消失。

本文件覆盖：末行/中间行伪 TOTAL、未见过料号、qty 非数字/缺失、
有/无真实合计、不合法合计锚点、Total 品名/料号正例、身份列为空的
歧义行，以及修复前会吞行的 stop_at=total 解析路径。
"""
from __future__ import annotations

import openpyxl
import pytest

from cater.core.evidence import extract_workbook
from cater.core.mapping import (MappingRejectedError,
                                build_standard_records, validate_mapping)

from test_mapping_validation import SHEET

_HEADERS = ["Health Care Kit No", "CHN HS Code", "COO", "Part Code",
            None, "Qty/SET", "SET QTY", "Qty", "Unit Price", "T'Price"]

_PARTS = (("SYN-A101", "8414.9090", "US", 2, "10.50", "1.5",
           "合成品名一", "1|0|合成"),
          ("SYN-A102", "8414.9090", "US", 1, "4.25", "2.0",
           "合成品名二", "1|0|合成"))


def _write_invoice(path, rows, *, words_total=True, extras=()):
    """发票页：表头行 10、次表头行 11、明细自第 12 行起。

    rows: [(part_code, desc, qty_text, price, amount), ...]；
    extras: [(row, col, value), ...] 在明细之后追加写（如伪 TOTAL 行）。
    words_total=True 时末行写真实 words 合计（金额=Σ金额+extras 金额）。
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET
    ws["G6"] = "INVOICE NO.: SYN-INV-NEG2\n\nPRICE EFF DATE: NOV 03, 2026"
    for col, value in enumerate(_HEADERS, 1):
        ws.cell(10, col, value)
    ws["I11"] = "IN USD"
    ws["K11"] = "单件净重"
    ws["L11"] = "总净重"
    ws["Q11"] = "HS"
    ws["R11"] = "中文品名"
    ws["S11"] = "申报要素"
    r = 12
    total = 0.0
    for part_code, desc, qty_text, price, amount in rows:
        ws.cell(r, 1, "SYN-KIT-001")
        ws.cell(r, 2, "8414.9090")
        ws.cell(r, 3, "US")
        ws.cell(r, 4, part_code)
        ws.cell(r, 5, desc)
        ws.cell(r, 6, 1)
        ws.cell(r, 7, 3)
        ws.cell(r, 8, qty_text)
        ws.cell(r, 9, price)
        ws.cell(r, 10, amount)
        total += float(amount)
        r += 1
    for row, col, value in extras:
        ws.cell(row, col, value)
        if isinstance(value, (int, float)) and col == 10:
            total += float(value)
    if words_total:
        ws.cell(r, 1, "TOTAL AMOUNT (IN WORDS): SAY SYNTHETIC US DOLLARS")
        ws.cell(r, 10, round(total, 2))
        ws.cell(r, 12, 15.0)
    wb.save(path)


def _bundle(path):
    return extract_workbook(str(path))


def _proposal(bundle, region, *, profile="parts_invoice_v1",
              rows=None, amount=True, header_row=10,
              qty_col_header="Qty"):
    """after_header + stop_at=total 提案（与公开规则模板实例化一致）。"""
    src = bundle.sources[0].source_id
    rows = rows or {"kind": "after_header", "header_row": header_row,
                    "stop_at": "total"}

    def op(field, column):
        return {"op": "column", "region": region.region_id,
                "column": column, "rows": dict(rows)}

    mappings = [
        {"field": "part_code", "role": "detail",
         "op": op("part_code", {"kind": "header", "text": "Part Code",
                                "header_row": header_row})},
        {"field": "qty", "role": "detail",
         "op": op("qty", {"kind": "header", "text": qty_col_header,
                          "header_row": header_row})},
        {"field": "unit_price", "role": "detail",
         "op": op("unit_price", {"kind": "header", "text": "Unit Price",
                                 "header_row": header_row})},
    ]
    if amount:
        mappings.append({"field": "amount", "role": "detail",
                         "op": op("amount", {"kind": "index", "index": 10})})
    return {
        "schema_version": 1,
        "proposal_id": "mp_total_boundary",
        "bundle_id": bundle.bundle_id,
        "bundle_digest": bundle.digest(),
        "candidate_scope": {"kind": "parts", "source_ids": [src]},
        "region_refs": [region.region_id],
        "profile_refs": [{"name": profile, "params": {}}],
        "field_mappings": mappings,
    }


def _good_row(part_code, qty=6, price=10.5, amount=63.0):
    return (part_code, f"SYNTHETIC DESCRIPTION {part_code}", qty,
            price, amount)


def test_fake_total_last_row_preserved_and_blocked(tmp_path):
    """E.4 NEG-2 复现路径：3 行明细，末行 SYN-A103 品名以 TOTAL 开头、
    数量为非法文本，无真实合计行。修复前只产出 2 条记录且全 check
    pass；现在 3 行全部保留（ROW_COVERAGE 通过、身份解析不再被截断），
    并由 FIELD_TYPES 对非法数量显式阻断，绝不产出标准记录。"""
    path = tmp_path / "neg2_last.xlsx"
    _write_invoice(path, [
        _good_row("SYN-A101"),
        _good_row("SYN-A102", qty=3, price=4.25, amount=12.75),
        ("SYN-A103", "TOTAL SYNTHETIC SEAL KIT SYN-A103", "ON REQUEST",
         5.0, 15.0),
    ], words_total=False)
    bundle = _bundle(path)
    p = _proposal(bundle, bundle.regions[0])
    v = validate_mapping(bundle, p)
    assert v.check("ROW_COVERAGE").status == "pass"
    field_types = v.check("FIELD_TYPES")
    assert field_types.status == "fail"
    assert any(o.get("row") == 14 for o in field_types.observed)
    assert v.blocking
    with pytest.raises(MappingRejectedError):
        build_standard_records(bundle, p)


def test_fake_total_middle_row_preserved_and_blocked(tmp_path):
    """中间行品名以 TOTAL 开头且数量为非法文本（其后仍有正常明细与
    真实合计行）：该行是明细，不得截断后续行；3 行身份全部保留并由
    FIELD_TYPES 阻断。"""
    path = tmp_path / "neg2_mid.xlsx"
    _write_invoice(path, [
        _good_row("SYN-A101"),
        ("SYN-A102", "TOTAL SYNTHETIC SEAL KIT SYN-A102", "ON REQUEST",
         4.25, 12.75),
        _good_row("SYN-A103", qty=3, price=5.0, amount=15.0),
    ], words_total=True)
    bundle = _bundle(path)
    p = _proposal(bundle, bundle.regions[0])
    v = validate_mapping(bundle, p)
    assert v.check("ROW_COVERAGE").status == "pass"
    field_types = v.check("FIELD_TYPES")
    assert field_types.status == "fail"
    assert any(o.get("row") == 13 for o in field_types.observed)
    assert v.blocking


def test_unseen_part_code_fake_total_not_swallowed(tmp_path):
    """伪 TOTAL 行的料号从未在上方出现过（修复前它因此不在 consumed
    集合内而被吞）：身份列从完整可信范围判断，未见过料号同样是明细。"""
    path = tmp_path / "neg2_unseen.xlsx"
    _write_invoice(path, [
        _good_row("SYN-A101"),
        _good_row("SYN-A102", qty=3, price=4.25, amount=12.75),
        ("SYN-Z999", "TOTAL SYNTHETIC SEAL KIT SYN-Z999", None, 5.0, 15.0),
    ], words_total=False)
    bundle = _bundle(path)
    p = _proposal(bundle, bundle.regions[0])
    v = validate_mapping(bundle, p)
    assert v.check("ROW_COVERAGE").status == "pass"
    assert v.check("FIELD_TYPES").status == "fail"  # 数量缺失
    assert v.blocking


def test_real_total_after_three_details_still_passes(tmp_path):
    """正例回归（有真实合计）：3 行正常明细 + words 合计行（金额=
    Σ明细）→ 恰好 3 条记录、全部 check 通过、TOTAL 行正常终结明细块。"""
    path = tmp_path / "pos3_total.xlsx"
    _write_invoice(path, [
        _good_row("SYN-A101"),
        _good_row("SYN-A102", qty=3, price=4.25, amount=12.75),
        _good_row("SYN-A103", qty=3, price=5.0, amount=15.0),
    ], words_total=True)
    bundle = _bundle(path)
    p = _proposal(bundle, bundle.regions[0])
    v = validate_mapping(bundle, p)
    assert not v.blocking, [c.rule_id for c in v.checks if c.status == "fail"]
    out = build_standard_records(bundle, p)
    assert sorted(r["record_key"] for r in out["records"]) == [
        "SYN-A101", "SYN-A102", "SYN-A103"]


def test_total_named_product_with_price_stays_detail(tmp_path):
    """品名/身份以 Total 开头但数量+单价齐全（完整明细形状）：即使走
    stop_at=total 解析路径也不得截断——修复前 Resolver 会在该行提前
    截止；现在该行是明细，2 条记录照常产出并全通过。"""
    path = tmp_path / "total_name.xlsx"
    _write_invoice(path, [
        ("Total Seal Kit", "TOTAL SEAL KIT SYNTHETIC", 6, 10.5, 63.0),
        _good_row("SYN-A102", qty=3, price=4.25, amount=12.75),
    ], words_total=True)
    bundle = _bundle(path)
    p = _proposal(bundle, bundle.regions[0])
    v = validate_mapping(bundle, p)
    assert not v.blocking, [c.rule_id for c in v.checks if c.status == "fail"]
    out = build_standard_records(bundle, p)
    assert sorted(r["record_key"] for r in out["records"]) == [
        "SYN-A102", "Total Seal Kit"]


def test_literal_total_part_code_with_price_stays_detail(tmp_path):
    """料号列字面值为 TOTAL 且数量+单价齐全：是商品行，不得被 TOTAL
    分类吞掉（Total 料号正例）。"""
    path = tmp_path / "total_code.xlsx"
    _write_invoice(path, [
        ("TOTAL", "SYNTHETIC DESCRIPTION TOTAL", 6, 10.5, 63.0),
        _good_row("SYN-A102", qty=3, price=4.25, amount=12.75),
    ], words_total=True)
    bundle = _bundle(path)
    p = _proposal(bundle, bundle.regions[0])
    v = validate_mapping(bundle, p)
    assert not v.blocking, [c.rule_id for c in v.checks if c.status == "fail"]
    out = build_standard_records(bundle, p)
    assert sorted(r["record_key"] for r in out["records"]) == [
        "SYN-A102", "TOTAL"]


def test_fake_total_empty_identity_stray_amount_not_swallowed(tmp_path):
    """身份列为空、品名 TOTAL、数量非法、金额与明细合计不符的歧义行：
    不得吞行为合计（无独立数值依据），也不得放行——ROW_COVERAGE
    显式阻断。"""
    path = tmp_path / "neg2_empty_id.xlsx"
    _write_invoice(path, [_good_row("SYN-A101"),
                          _good_row("SYN-A102", qty=3, price=4.25,
                                    amount=12.75)],
                   words_total=False,
                   extras=[(14, 5, "TOTAL SYNTHETIC SEAL KIT"),
                           (14, 8, "ON REQUEST"), (14, 10, 999.0)])
    bundle = _bundle(path)
    p = _proposal(bundle, bundle.regions[0])
    v = validate_mapping(bundle, p)
    coverage = v.check("ROW_COVERAGE")
    assert coverage.status == "fail"
    assert 14 in (coverage.observed or {}).get(bundle.regions[0].region_id,
                                               [])
    assert v.blocking


def test_qty_mismatch_total_anchor_blocked(tmp_path):
    """不合法合计锚点：真实 TOTAL 形状但数量合计与明细合计不符（99≠5）
    ——仍认定为合计行（数量锚有数值），由 TOTAL_CONSISTENCY 独立核对
    阻断，绝不总额巧合放行。"""
    wb_path = tmp_path / "total_bad.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET
    ws["A7"] = "Part Code"
    ws["B7"] = "Qty"
    ws["C7"] = "Unit Price"
    ws["A8"] = "SYN-A"
    ws["B8"] = 2
    ws["C8"] = 10.5
    ws["A9"] = "SYN-B"
    ws["B9"] = 3
    ws["C9"] = 4.25
    ws["A10"] = "TOTAL"
    ws["B10"] = 99
    wb.save(wb_path)
    bundle = _bundle(wb_path)
    p = _proposal(bundle, bundle.regions[0], header_row=7)
    v = validate_mapping(bundle, p)
    assert v.check("TOTAL_CONSISTENCY").status == "fail"
    assert v.blocking


def test_amount_only_total_matches_sum(tmp_path):
    """金额锚点正例：合计行无数量合计、只有金额合计（金额=Σ明细），
    映射未引用金额列时也能凭同列累计独立确认为合计行。"""
    path = tmp_path / "amount_only_total.xlsx"
    _write_invoice(path, [_good_row("SYN-A101"),
                          _good_row("SYN-A102", qty=3, price=4.25,
                                    amount=12.75)],
                   words_total=True)
    bundle = _bundle(path)
    p = _proposal(bundle, bundle.regions[0], amount=False)
    v = validate_mapping(bundle, p)
    assert not v.blocking, [c.rule_id for c in v.checks if c.status == "fail"]
    out = build_standard_records(bundle, p)
    assert len(out["records"]) == 2
