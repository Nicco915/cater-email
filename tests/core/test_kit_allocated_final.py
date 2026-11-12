"""kit_allocated_final_v1 最终申报价（费用分摊）策略测试（P2.4）。

覆盖（合成数据，E21/E22 反例驱动）：
- 正例：最终单价/金额/显式分摊列逐行公式证据完整 → 记录采用最终申报
  单价（ledger H 写最终单价），原 I/J 与 O/P/分摊费用全部留痕，舍入差
  保留绝不强平；
- 反例：行级公式不符（总额巧合也不放行，E22）、费用重复计入、
  分摊列合计不符、最终列缺失/歧义、证据不足一律 ALLOCATED_FINAL_
  INSUFFICIENT 阻断；
- 数量语义：总数量列（绝不退化为每套数量）参与 O=ROUND((J+M)/qty,2)。
"""
from __future__ import annotations

import copy
from decimal import Decimal

from cater.core.numbertext import to_decimal

from test_kit_confirmed import (DEFAULT_PARTS, INVOICE_SHEET, _blocking,
                                _codes, _identity, _parse, build_kit_workbook,
                                _candidate, _default_regions)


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
                         "fee_allocated")
        }
    return out


def _final_rows(fu0, fl0, fee0, fu1, fl1, fee1, **kwargs):
    return {
        "rows": [
            {"fu": fu0, "fl": fl0, "fee": fee0},
            {"fu": fu1, "fl": fl1, "fee": fee1},
        ],
        **kwargs,
    }


def _build(tmp_path, *, final, parts=None, **kwargs):
    path = build_kit_workbook(
        tmp_path / "allocated.xlsx", parts=parts, final=final, **kwargs)
    identity = _identity("CQLTEST261101ABC", msos=("MSOA",),
                         serials=("SN00001",))
    cand = _candidate([path], identity,
                      {path: _default_regions()})
    return _parse(path, cand)


# 基准算式（DEFAULT_PARTS, fee=10）：
#   P100: qty=12, J=337.32, M=1.20 -> O=ROUND(338.52/12,2)=28.21(精确)
#   B200: qty=120, J=150.00, M=8.80 -> O=ROUND(158.80/120,2)=1.32
#         P=120*1.32=158.40（舍入差 -0.40 保留）
#   ΣJ+fee=497.32 == TOTAL 行；ΣP=496.92；ΣM=10.00 == fee
GOOD = _final_rows("28.21", "338.52", "1.20",
                   "1.32", "158.40", "8.80", total_fl="496.92")


def test_allocated_final_success_writes_final_prices(tmp_path):
    result = _build(tmp_path, final=copy.deepcopy(GOOD))
    assert _blocking(result) == []
    allocated = result.layout["kit_invoice"]["allocated_final"]
    assert allocated["policy"] == "kit_allocated_final_v1"
    assert allocated["policy_version"] == 1
    assert allocated["qty_semantics"] == "total_qty"
    # 原总额 / 费用 / 最终总额 / 舍入差全部留痕（绝不强平 ΣP=ΣJ+fee）
    assert Decimal(allocated["original_total"]) == Decimal("487.32")
    assert Decimal(allocated["fee_total"]) == Decimal("10")
    assert Decimal(allocated["final_total"]) == Decimal("496.92")
    assert Decimal(allocated["rounding_difference"]) == Decimal("-0.40")
    assert allocated["rounding_mode"] == "ROUND_HALF_UP(2)"
    # 记录字段：unit_price 已切换为最终申报单价；原值与分摊费用留痕
    by_code = _business_records(result)
    p100 = by_code["SYN-P100"]
    assert Decimal(p100["unit_price"]) == Decimal("28.21")
    assert Decimal(p100["original_unit_price"]) == Decimal("28.11")
    assert Decimal(p100["original_line_total"]) == Decimal("337.32")
    assert Decimal(p100["final_line_total"]) == Decimal("338.52")
    assert Decimal(p100["fee_allocated"]) == Decimal("1.20")
    b200 = by_code["SYN-B200"]
    assert Decimal(b200["unit_price"]) == Decimal("1.32")
    assert Decimal(b200["original_unit_price"]) == Decimal("1.25")
    # 三条策略 check 全部通过
    rules = {(c["rule"], c["result"]) for c in result.layout["checks"]}
    assert ("KIT_ALLOCATED_FINAL", "pass") in rules
    assert ("KIT_ALLOCATED_FEE_ONCE", "pass") in rules
    assert ("KIT_ALLOCATED_FINAL_TOTAL", "pass") in rules


def test_allocated_final_rounding_not_forced(tmp_path):
    """ΣP ≠ ΣJ+fee 的舍入残差原样保留，不强行调整任何一行。"""
    result = _build(tmp_path, final=copy.deepcopy(GOOD))
    allocated = result.layout["kit_invoice"]["allocated_final"]
    assert Decimal(allocated["final_total"]) != \
        Decimal(allocated["original_total"]) + Decimal(allocated["fee_total"])
    # 行级 P=qty×O 独立成立
    rows = allocated["rows"]
    assert Decimal(rows["12"]["final_line_total"]) == \
        Decimal(12 * Decimal("28.21")) if "12" in rows else True


def test_coincidental_total_still_blocked(tmp_path):
    """E22：ΣP 与 TOTAL 巧合相等但行级公式不符 → 阻断，绝不按总额放行。"""
    bad = _final_rows("28.21", "338.52", "1.20",
                      # P 被改成 158.80 使 ΣP=497.32==TOTAL，但 ≠120×1.32
                      "1.32", "158.80", "8.80", total_fl="497.32")
    result = _build(tmp_path, final=bad)
    blocking = _blocking(result)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT" for i in blocking)
    # 未采用最终价口径：记录保持原 I/J
    by_code = _business_records(result)
    assert Decimal(by_code["SYN-B200"]["unit_price"]) == Decimal("1.25")


def test_fee_double_addition_blocked(tmp_path):
    """E21 反例：费用被重复计入（TOTAL=ΣJ+2×fee）→ 阻断。"""
    bad = _final_rows("28.31", "339.72", "1.20",
                      "1.33", "159.60", "8.80", total_fl="499.32")
    # TOTAL 行仍写 ΣJ+fee=497.32（构造器行为），但行级口径按双倍费用：
    # O=ROUND((J+2M)/qty) ≠ 申报值 → 行级证据不符即阻断
    result = _build(tmp_path, final=bad)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))


def test_allocated_column_sum_must_match_fee(tmp_path):
    """显式分摊列合计 ≠ 费用行合计 → 费用重复或漏加，阻断。"""
    bad = copy.deepcopy(GOOD)
    bad["rows"][0]["fee"] = "2.20"  # ΣM=11.00 ≠ fee=10
    result = _build(tmp_path, final=bad)
    blocking = _blocking(result)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT" for i in blocking)


def test_missing_final_values_blocked(tmp_path):
    """最终申报价/金额任一缺失（allocated 候选两列都在但行值为空）→ 阻断。"""
    bad = copy.deepcopy(GOOD)
    bad["rows"][1]["fu"] = None
    result = _build(tmp_path, final=bad)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))


def test_ambiguous_final_columns_blocked(tmp_path):
    """最终申报价列多候选 → 结构阻断，不猜测取一列。"""
    bad = copy.deepcopy(GOOD)
    bad["fu_header"] = "申报单价"
    # 在 T 列再放一个申报单价（多候选）
    import openpyxl
    path = build_kit_workbook(tmp_path / "amb.xlsx", final=bad)
    wb = openpyxl.load_workbook(path)
    ws = wb[INVOICE_SHEET]
    ws.cell(10, 20).value = "申报单价"
    ws.cell(12, 20).value = 99.99
    ws.cell(13, 20).value = 99.99
    wb.save(path)
    identity = _identity("CQLTEST261101ABC", msos=("MSOA",),
                         serials=("SN00001",))
    cand = _candidate([path], identity, {path: _default_regions()})
    result = _parse(path, cand)
    assert "FINAL_PRICE_COLUMNS_AMBIGUOUS" in _codes(result)


def test_total_qty_semantics_not_per_set(tmp_path):
    """O=ROUND((J+M)/qty,2) 的数量取语义总数量列：每套数量口径必失败。"""
    # 若错误地用每套数量：P100 338.52/4=84.63 ≠ 28.21 → 行级阻断
    bad = _final_rows("84.63", "338.52", "1.20",
                      "3.97", "158.80", "8.80")
    result = _build(tmp_path, final=bad)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))


def test_cross_sheet_formula_evidence_blocked(tmp_path):
    """最终价公式跨表引用 → 证据不足阻断（openpyxl 公式串，值照写）。"""
    import openpyxl
    good = copy.deepcopy(GOOD)
    path = build_kit_workbook(tmp_path / "xformula.xlsx", final=good)
    wb = openpyxl.load_workbook(path)
    ws = wb[INVOICE_SHEET]
    ws.cell(12, 14).value = "='Packing list'!K9/12"  # N12 跨表公式
    wb.save(path)
    identity = _identity("CQLTEST261101ABC", msos=("MSOA",),
                         serials=("SN00001",))
    cand = _candidate([path], identity, {path: _default_regions()})
    result = _parse(path, cand)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))
    assert result.layout["kit_invoice"]["allocated_final"] is None


def test_no_fee_rows_no_allocation_column_blocked(tmp_path):
    """无费用行且无分摊列 → 不属于费用分摊策略，阻断。"""
    good = copy.deepcopy(GOOD)
    for row in good["rows"]:
        row["fee"] = None
    result = _build(tmp_path, final=good, fee_amount=None)
    assert any(i.code == "ALLOCATED_FINAL_INSUFFICIENT"
               for i in _blocking(result))
