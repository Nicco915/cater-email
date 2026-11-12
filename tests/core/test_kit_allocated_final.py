"""kit_allocated_final_v1 最终申报价（费用分摊）策略测试（P2 返工）。

覆盖（全合成数据，真实公式链驱动）：
- 正例：无标题 M/N/O/P 辅助列按受限公式链定位（M=L/L总×fee、N=J+M、
  O=ROUND(N/数量,2)、P=数量×O），逐行公式依赖图 + 函数形式 + 数值
  口径全部通过 → 记录采用最终申报单价（ledger H 写最终单价），原 I/J
  与 M/N/O/P 全部留痕，舍入差保留绝不强平；
- 语义定位：重排/绝对引用按语义识别（不按列字母/书写顺序）；
- 反例：常数列不构成公式证据、未知函数、公式缓存缺失、坏引用、跨表
  引用、任意比例、多匹配列、数值与公式口径不符（含总额巧合、费用
  重复计入、分摊合计不符、每套数量口径）一律显式阻断；
- split_preview（首轮识别）与正式解析共用同一公式链定位器：已识别
  最终申报价列不得触发 AMOUNT_VARIANTS，原始/最终金额事实与舍入差
  同时留痕；常数辅助列仍按 AMOUNT_VARIANTS 显式报差异。
"""
from __future__ import annotations

import copy
from decimal import Decimal

import openpyxl

from cater.core.numbertext import to_decimal
from cater.core.split_preview import _profile_workbook

from test_kit_confirmed import (DEFAULT_PARTS, INVOICE_SHEET, _blocking,
                                _canonical_final, _codes, _identity,
                                _inject_cached_values, _parse,
                                build_kit_workbook, _candidate,
                                _default_regions)


def _business_records(result) -> dict:
    """从解析结果的标准记录提取 原I/J、最终O/P、分摊费用（Decimal 或 None）。"""
    def dec(field):
        if field is None or field.value is None:
            return None
        return to_decimal(field.value)

    out = {}
    for record in result.records:
        out[record.part_code] = {
            name: dec(record.fields.get(name))
            for name in ("unit_price", "total_price",
                         "original_unit_price", "original_line_total",
                         "final_unit_price", "final_line_total",
                         "fee_allocated", "amended_line_total")
        }
    return out


def _build(tmp_path, *, final, parts=None, **kwargs):
    path = build_kit_workbook(
        tmp_path / "allocated.xlsx", parts=parts, final=final, **kwargs)
    identity = _identity("CQLTEST261101ABC", msos=("MSOA",),
                         serials=("SN00001",))
    cand = _candidate([path], identity,
                      {path: _default_regions()})
    return _parse(path, cand)


def _good() -> dict:
    return _canonical_final(DEFAULT_PARTS)


def _cached_map(final: dict) -> dict:
    """spec → 单元格缓存值映射（保存后注入 xlsx）。"""
    cached: dict[str, str] = {}
    for index, values in enumerate(final.get("cached") or []):
        r = 12 + index
        for key, col in (("m", "M"), ("n", "N"), ("o", "O"), ("p", "P")):
            if key in values and final["rows"][index].get(key) is not None:
                cached[f"{col}{r}"] = values[key]
    for key, col in (("m", "M"), ("p", "P")):
        spec = (final.get("total") or {}).get(key)
        if spec is not None:
            cached[f"{col}{final['total_row']}"] = spec[1]
    return cached


# 基准算式（DEFAULT_PARTS, fee=10, L_total=36.0，测试侧独立重算）：
#   P100: qty=12, J=337.32, M=10×10.8/36=3.00 -> N=340.32,
#         O=ROUND(340.32/12,2)=28.36(精确), P=12×28.36=340.32
#   B200: qty=120, J=150.00, M=10×25.2/36=7.00 -> N=157.00,
#         O=ROUND(157/120,2)=1.31, P=120×1.31=157.20（舍入差 +0.20 保留）
#   ΣJ+fee=497.32 == TOTAL 行；ΣP=497.52；ΣM=10.00 == fee


def test_allocated_final_success_writes_final_prices(tmp_path):
    result = _build(tmp_path, final=_good())
    assert _blocking(result) == []
    allocated = result.layout["kit_invoice"]["allocated_final"]
    assert allocated["policy"] == "kit_allocated_final_v1"
    assert allocated["policy_version"] == 1
    assert allocated["qty_semantics"] == "total_qty"
    # 无标题辅助列按公式链定位（绝不固定字母，但本布局恰好是 M/N/O/P）
    assert allocated["columns"] == {
        "amended_line_total": "N", "fee_allocated": "M",
        "final_line_total": "P", "final_unit_price": "O"}
    # 原总额 / 费用 / 最终总额 / 舍入差全部留痕（绝不强平 ΣP=ΣJ+fee）
    assert Decimal(allocated["original_total"]) == Decimal("487.32")
    assert Decimal(allocated["fee_total"]) == Decimal("10")
    assert Decimal(allocated["final_total"]) == Decimal("497.52")
    assert Decimal(allocated["rounding_difference"]) == Decimal("0.20")
    assert allocated["rounding_mode"] == "ROUND_HALF_UP(2)"
    # 记录字段：unit_price 已切换为最终申报单价；原值与 M/N 全部留痕
    by_code = _business_records(result)
    p100 = by_code["SYN-P100"]
    assert Decimal(p100["unit_price"]) == Decimal("28.36")
    assert Decimal(p100["original_unit_price"]) == Decimal("28.11")
    assert Decimal(p100["original_line_total"]) == Decimal("337.32")
    assert Decimal(p100["final_line_total"]) == Decimal("340.32")
    assert Decimal(p100["fee_allocated"]) == Decimal("3.00")
    assert Decimal(p100["amended_line_total"]) == Decimal("340.32")
    b200 = by_code["SYN-B200"]
    assert Decimal(b200["unit_price"]) == Decimal("1.31")
    assert Decimal(b200["original_unit_price"]) == Decimal("1.25")
    assert Decimal(b200["fee_allocated"]) == Decimal("7.00")
    # 三条策略 check 全部通过
    rules = {(c["rule"], c["result"]) for c in result.layout["checks"]}
    assert ("KIT_ALLOCATED_FINAL", "pass") in rules
    assert ("KIT_ALLOCATED_FEE_ONCE", "pass") in rules
    assert ("KIT_ALLOCATED_FINAL_TOTAL", "pass") in rules


def test_untitled_columns_no_header_match(tmp_path):
    """M/N/O/P 完全没有表头标题：公式链定位不受别名表影响。"""
    final = _good()
    path = build_kit_workbook(tmp_path / "untitled.xlsx", final=final)
    wb = openpyxl.load_workbook(path)
    ws = wb[INVOICE_SHEET]
    for col in (13, 14, 15, 16):
        assert ws.cell(10, col).value is None
        assert ws.cell(11, col).value is None
    result = _build_from(path)
    assert _blocking(result) == []
    assert result.layout["kit_invoice"]["allocated_final"] is not None


def _build_from(path):
    identity = _identity("CQLTEST261101ABC", msos=("MSOA",),
                         serials=("SN00001",))
    cand = _candidate([path], identity, {path: _default_regions()})
    return _parse(path, cand)


def test_reordered_and_absolute_refs_recognized(tmp_path):
    """重排运算数与绝对/混合引用按语义识别（绝不按书写形式/列字母）。"""
    final = _good()
    final["rows"][0]["m"] = "=$J$14*L12/L$15"   # fee×L/L总 重排
    final["rows"][1]["m"] = "=$J$14*L13/L$15"
    final["rows"][0]["n"] = "=M12+J12"          # M+J 重排
    final["rows"][1]["n"] = "=M13+J13"
    final["rows"][0]["p"] = "=O12*H12"          # O×qty 重排
    final["rows"][1]["p"] = "=O13*H13"
    result = _build(tmp_path, final=final)
    assert _blocking(result) == []
    allocated = result.layout["kit_invoice"]["allocated_final"]
    assert Decimal(allocated["final_total"]) == Decimal("497.52")


def test_constants_are_not_formula_evidence(tmp_path):
    """常数列（值全对也不构成公式证据）→ 显式阻断，记录保持原 I/J。"""
    const = {
        "rows": [{"m": 3.00, "n": 340.32, "o": 28.36, "p": 340.32},
                 {"m": 7.00, "n": 157.00, "o": 1.31, "p": 157.20}],
        "cached": [],
        "total": {"p": ("=SUM(P12:P13)", "497.52")},
        "total_row": 15,
    }
    result = _build(tmp_path, final=const)
    blocking = _blocking(result)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT" for i in blocking)
    by_code = _business_records(result)
    assert Decimal(by_code["SYN-P100"]["unit_price"]) == Decimal("28.11")
    assert result.layout["kit_invoice"]["allocated_final"] is None


def test_unknown_function_blocked(tmp_path):
    """未知函数（仅允许 ROUND）不构成证据 → 阻断。"""
    final = _good()
    final["rows"][0]["o"] = "=CEILING(N12/H12,2)"
    final["rows"][1]["o"] = "=CEILING(N13/H13,2)"
    result = _build(tmp_path, final=final)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))


def test_no_cache_blocked(tmp_path):
    """公式缓存缺失 → 证据不足阻断（绝不把公式串当数值证明）。"""
    final = _good()
    final["cached"] = [{}, {}]
    result = _build(tmp_path, final=final)
    blocking = _blocking(result)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT" for i in blocking)
    assert result.layout["kit_invoice"]["allocated_final"] is None


def test_bad_refs_blocked(tmp_path):
    """引用错单元格（依赖图不符：把费用锚到明细行）→ 阻断。"""
    final = _good()
    final["rows"][0]["m"] = "=L12/L$15*$J$13"   # J13 是明细行不是费用行
    final["rows"][1]["m"] = "=L13/L$15*$J$13"
    result = _build(tmp_path, final=final)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))


def test_cross_sheet_formula_blocked(tmp_path):
    """公式跨表引用（!）→ 受限文法直接拒绝，证据不足阻断。"""
    final = _good()
    final["rows"][0]["m"] = "='Packing list'!L12/L$15*$J$14"
    final["rows"][1]["m"] = "='Packing list'!L13/L$15*$J$14"
    result = _build(tmp_path, final=final)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))
    assert result.layout["kit_invoice"]["allocated_final"] is None


def test_arbitrary_ratio_blocked(tmp_path):
    """任意比例（L/L总 缺费用因子）不满足角色依赖 → 阻断。"""
    final = _good()
    final["rows"][0]["m"] = "=L12/L$15"
    final["rows"][1]["m"] = "=L13/L$15"
    result = _build(tmp_path, final=final)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))


def test_duplicate_chain_column_blocked(tmp_path):
    """同一角色出现两列公式链（多匹配）→ 结构阻断，不猜测取一列。"""
    final = _good()
    path = build_kit_workbook(tmp_path / "amb.xlsx", final=final)
    # openpyxl 重存会丢公式缓存：补一列重复 M 角色后统一重新注入
    wb = openpyxl.load_workbook(path)
    ws = wb[INVOICE_SHEET]
    ws["T12"] = "=L12/L$15*$J$14"
    ws["T13"] = "=L13/L$15*$J$14"
    wb.save(path)
    cached = _cached_map(final)
    cached["T12"] = "3"
    cached["T13"] = "7"
    _inject_cached_values(path, INVOICE_SHEET, cached)
    result = _build_from(path)
    assert "FINAL_PRICE_COLUMNS_AMBIGUOUS" in _codes(result)


def test_cached_values_must_match_formula_semantics(tmp_path):
    """公式结构完整但缓存值口径错误（O 写成旧的拍脑袋值）→ 数值复核阻断。"""
    final = _good()
    final["cached"][0]["o"] = "28.21"   # ≠ ROUND(340.32/12,2)=28.36
    result = _build(tmp_path, final=final)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))


def test_coincidental_total_still_blocked(tmp_path):
    """ΣP 与 ΣJ+fee 巧合相等但行级口径不符 → 阻断，绝不按总额放行。"""
    final = _good()
    # P 列缓存改成使 ΣP=497.32==TOTAL 的值，但 ≠qty×O
    final["cached"][1]["p"] = "156.80"   # ΣP=497.00... 仍≠120×1.31
    final["cached"][0]["p"] = "340.52"
    final["total"]["p"] = ("=SUM(P12:P13)", "497.32")
    result = _build(tmp_path, final=final)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))
    by_code = _business_records(result)
    assert Decimal(by_code["SYN-B200"]["unit_price"]) == Decimal("1.25")


def test_fee_double_addition_blocked(tmp_path):
    """费用被重复计入（N 按 J+2M 缓存）→ 行级 N=J+M 复核阻断。"""
    final = _good()
    final["cached"][0].update({"n": "343.32", "o": "28.61", "p": "343.32"})
    final["cached"][1].update({"n": "164.00", "o": "1.37", "p": "164.40"})
    final["total"]["p"] = ("=SUM(P12:P13)", "507.72")
    result = _build(tmp_path, final=final)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))


def test_allocated_column_sum_must_match_fee(tmp_path):
    """分摊列合计 ≠ 费用行合计（M 缓存改小）→ 费用重复或漏加，阻断。"""
    final = _good()
    final["cached"][0]["m"] = "2.00"
    result = _build(tmp_path, final=final)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))


def test_missing_final_formula_blocked(tmp_path):
    """O 列公式缺失（空单元格）→ 链不完整，明细未知数值列显式阻断。"""
    final = _good()
    final["rows"][0]["o"] = None
    result = _build(tmp_path, final=final)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))


def test_total_qty_semantics_not_per_set(tmp_path):
    """O=ROUND(N/qty,2) 的数量取语义总数量列：每套数量口径必失败。"""
    final = _good()
    # 若错误地用每套数量：340.32/4=85.08 ≠ 28.36 → 行级数值复核阻断
    final["cached"][0].update({"o": "85.08", "p": "1020.96"})
    final["cached"][1].update({"o": "3.93", "p": "471.60"})
    final["total"]["p"] = ("=SUM(P12:P13)", "1492.56")
    result = _build(tmp_path, final=final)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))


def test_no_fee_rows_blocked(tmp_path):
    """无费用行 → 费用单元格缺失，公式链不完整，显式阻断。"""
    result = _build(tmp_path, final=_good(), fee_amount=None)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))


def test_total_row_chain_cells_checked(tmp_path):
    """合计行 ΣP 单元格与明细 ΣP 不符（自平衡假账）→ 阻断。"""
    final = _good()
    final["total"]["p"] = ("=SUM(P12:P13)", "497.32")   # 写成 ΣJ+fee 强平
    result = _build(tmp_path, final=final)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))


# ---------------------------------------------------------------------------
# split_preview（首轮识别）与正式解析口径一致
# ---------------------------------------------------------------------------


def _preview(path):
    return _profile_workbook(str(path), path.name, {})


def test_split_preview_recognized_final_columns_no_amount_variants(tmp_path):
    """公式链被识别时：AMOUNT_VARIANTS 不得对最终申报价列触发；原始金额
    与最终金额两个事实及舍入差同时留痕。"""
    path = build_kit_workbook(tmp_path / "preview.xlsx", final=_good())
    profile = _preview(path)
    codes = [issue.code for issue in profile.issues]
    assert "AMOUNT_VARIANTS" not in codes
    facts = {name: entries[0].value
             for name, entries in profile.facts.items()}
    assert to_decimal(facts["amount"]) == Decimal("497.32")
    assert to_decimal(facts["final_amount"]) == Decimal("497.52")
    rules = {c["rule"] for c in profile.checks}
    assert "PREVIEW_KIT_ALLOCATED_FINAL" in rules
    region = next(r for r in profile.regions if r.role == "kit_invoice")
    assert region.detail["final_columns"] == {
        "amended_line_total": "N", "fee_allocated": "M",
        "final_line_total": "P", "final_unit_price": "O"}


def test_split_preview_constant_aux_still_flagged(tmp_path):
    """常数辅助列（公式证据不足）在首轮识别仍按 AMOUNT_VARIANTS 显式
    报差异——初检与确认的阻断口径一致。"""
    const = {
        "rows": [{"m": 3.00, "n": 340.32, "o": 28.36, "p": 340.32},
                 {"m": 7.00, "n": 157.00, "o": 1.31, "p": 157.20}],
        "cached": [],
        "total": {"p": ("=SUM(P12:P13)", "497.52")},
        "total_row": 15,
    }
    path = build_kit_workbook(tmp_path / "preview_const.xlsx", final=const)
    profile = _preview(path)
    codes = [issue.code for issue in profile.issues]
    assert "AMOUNT_VARIANTS" in codes
    assert "final_amount" not in profile.facts
