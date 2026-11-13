"""final_formula 受限公式链定位的确定证明与资源界限测试（P2 二审）。

全部直接驱动 locate_final_chain / parse_formula（与 split_preview、
kit_confirmed 共用的同一可信定位器），合成最小工作簿：
- 反例：两组数值抽样可被骗过的非等价式（协调者复现
  `=J+M+(J-3)*(J-17)`）、跨行借用（行 12/13 公式都引用行 13）、
  交换行、混入无关项、恒零除数（代数不约分、不得掩盖）、嵌套 ROUND；
- 资源界限：科学计数法指数/尾数位数先验（绝不先巨量分配）、ROUND 第二
  参数、token/节点/括号深度、多项式展开/次数预算（展开前检查）、逐值
  求值位长上限；
- 正例：规范链 + 安全重排仍精确定位。
"""
from __future__ import annotations

import time
from typing import Optional

import openpyxl
import pytest

from cater.core.parsing.final_formula import (
    FormulaError, _match_role, _poly_mul, evaluate, locate_final_chain,
    parse_formula)

DETAIL_ROWS = [12, 13]
QTY_COL = 8        # H
PRICE_COL = 10     # J（行总价）
NET_COL = 12       # L
TOTAL_ROW = 15
FEE_CELL = (14, 10)   # J14
KNOWN_COLS = set(range(1, 13)) | {17, 18, 19}

COL_OF = {"M": 13, "N": 14, "O": 15, "P": 16}
ROLE_OF = {"M": "fee_allocated", "N": "amended_line_total",
           "O": "final_unit_price", "P": "final_line_total"}


def _canonical_formulas(row: int) -> dict[int, str]:
    return {
        COL_OF["M"]: f"=L{row}/$L$15*$J$14",
        COL_OF["N"]: f"=J{row}+M{row}",
        COL_OF["O"]: f"=ROUND(N{row}/H{row},2)",
        COL_OF["P"]: f"=H{row}*O{row}",
    }


def _grids(cells: dict[tuple[int, int], str],
           values: Optional[dict[tuple[int, int], float]] = None):
    """构造 (缓存值表, 公式表)：公式单元格给数值缓存 1.0；业务单元格
    （数量/金额/净重/费用/总计，含当前行与锚点行）同样给缓存——真实
    Excel 缓存网格覆盖全部单元格，定位器的实际求值依赖这些值。

    values 可覆盖任意 (row, col) 缓存以构造特定输入（如实际零分母）。"""
    wb_v = openpyxl.Workbook()
    ws_v = wb_v.active
    wb_f = openpyxl.Workbook()
    ws_f = wb_f.active
    filled = set()
    # 公式单元格缓存必须与全 1.0 业务网格的实际求值一致：M=L/L总×fee=1，
    # N=J+M=2，O=ROUND(N/qty,2)=2，P=qty×O=2（定位器第三层会核对）。
    col_cache = {13: 1.0, 14: 2.0, 15: 2.0, 16: 2.0}
    for (row, col), formula in cells.items():
        ws_f.cell(row, col, formula)
        ws_v.cell(row, col, col_cache.get(col, 1.0))
        filled.add((row, col))
    # 业务网格全量缓存（1.0 缺省，可由 values 覆盖）。
    for row in range(11, TOTAL_ROW + 1):
        for col in range(1, 20):
            if (row, col) not in filled:
                ws_v.cell(row, col, 1.0)
    for row, col in (FEE_CELL, (TOTAL_ROW, NET_COL)):
        ws_v.cell(row, col, 1.0)
    for (row, col), value in (values or {}).items():
        ws_v.cell(row, col, value)
    return ws_v, ws_f


def _canonical_grids():
    cells: dict[tuple[int, int], str] = {}
    for row in DETAIL_ROWS:
        for col, formula in _canonical_formulas(row).items():
            cells[(row, col)] = formula
    return _grids(cells)


def _locate(ws_v, ws_f) -> dict:
    return locate_final_chain(
        ws_v=ws_v, ws_f=ws_f, detail_rows=DETAIL_ROWS, qty_col=QTY_COL,
        total_price_col=PRICE_COL, net_weight_col=NET_COL,
        total_row=TOTAL_ROW, fee_cells=[FEE_CELL],
        excluded_cols=set(KNOWN_COLS))


def test_canonical_chain_locates():
    ws_v, ws_f = _canonical_grids()
    result = _locate(ws_v, ws_f)
    assert result["columns"] == {
        "fee_allocated": 13, "amended_line_total": 14,
        "final_unit_price": 15, "final_line_total": 16}
    assert result["missing"] == [] and result["ambiguous"] == []


def test_reordered_and_absolute_still_locate():
    """安全重排（fee×L/L总、M+J、O×qty、括号）与绝对引用按语义识别。"""
    cells: dict[tuple[int, int], str] = {}
    for row in DETAIL_ROWS:
        cells[(row, 13)] = f"=$J$14*L{row}/L$15"      # fee×L/L总 重排
        cells[(row, 14)] = f"=M{row}+J{row}"          # M+J 重排
        cells[(row, 15)] = f"=ROUND((N{row}/H{row}),2)"  # 括号包装
        cells[(row, 16)] = f"=O{row}*H{row}"          # O×qty 重排
    ws_v, ws_f = _grids(cells)
    result = _locate(ws_v, ws_f)
    assert result["columns"] is not None, result["reasons"]


def test_spotcheck_evasion_rejected():
    """协调者复现：`=J+M+(J-3)*(J-17)` 在旧两组抽样下恰好判等通过；
    精确有理多项式判等必须拒绝（J=10,M=2 时该式=-37≠12）。"""
    cells: dict[tuple[int, int], str] = {}
    for row in DETAIL_ROWS:
        cells[(row, 13)] = f"=L{row}/$L$15*$J$14"
        cells[(row, 14)] = f"=J{row}+M{row}+(J{row}-3)*(J{row}-17)"
        cells[(row, 15)] = f"=ROUND(N{row}/H{row},2)"
        cells[(row, 16)] = f"=H{row}*O{row}"
    ws_v, ws_f = _grids(cells)
    result = _locate(ws_v, ws_f)
    assert result["columns"] is None
    assert "amended_line_total" in result["missing"]
    assert any("精确判等失败" in r for r in result["reasons"])


def test_cross_row_reference_rejected():
    """行 12/13 的四条公式全部引用行 13：行 12 借用行 13 的身份/值。
    row 槽必须绑定当前物理行，locator 必须无法完整定位（四角色全缺）。"""
    cells: dict[tuple[int, int], str] = {}
    for row in DETAIL_ROWS:
        anchor = 13   # 两行都引用行 13（协调者复现结构）
        cells[(row, 13)] = f"=L{anchor}/$L$15*$J$14"
        cells[(row, 14)] = f"=J{anchor}+M{anchor}"
        cells[(row, 15)] = f"=ROUND(N{anchor}/H{anchor},2)"
        cells[(row, 16)] = f"=H{anchor}*O{anchor}"
    ws_v, ws_f = _grids(cells)
    result = _locate(ws_v, ws_f)
    assert result["columns"] is None
    assert set(result["missing"]) == set(ROLE_OF.values()), result


def test_swapped_rows_rejected():
    """行 12 引用行 13、行 13 引用行 12（交换行）同样不得定位。"""
    cells: dict[tuple[int, int], str] = {}
    swap = {12: 13, 13: 12}
    for row in DETAIL_ROWS:
        other = swap[row]
        cells[(row, 13)] = f"=L{other}/$L$15*$J$14"
        cells[(row, 14)] = f"=J{other}+M{other}"
        cells[(row, 15)] = f"=ROUND(N{other}/H{other},2)"
        cells[(row, 16)] = f"=H{other}*O{other}"
    ws_v, ws_f = _grids(cells)
    result = _locate(ws_v, ws_f)
    assert result["columns"] is None


def test_mixed_irrelevant_term_rejected():
    """混入无关项（0×qty 也计引用）：依赖集合 ≠ 角色要求 → 拒绝。"""
    cells: dict[tuple[int, int], str] = {}
    for row in DETAIL_ROWS:
        cells[(row, 13)] = f"=L{row}/$L$15*$J$14"
        cells[(row, 14)] = f"=J{row}+M{row}+0*H{row}"
        cells[(row, 15)] = f"=ROUND(N{row}/H{row},2)"
        cells[(row, 16)] = f"=H{row}*O{row}"
    ws_v, ws_f = _grids(cells)
    result = _locate(ws_v, ws_f)
    assert result["columns"] is None
    assert "amended_line_total" in result["missing"]


def test_zero_divisor_not_hidden_by_simplification():
    """恒零除数在翻译期显式拒绝；多项式不约分，绝不让 0/0 形态蒙混。"""
    cells: dict[tuple[int, int], str] = {}
    for row in DETAIL_ROWS:
        cells[(row, 13)] = f"=L{row}/(L$15-L$15)*$J$14"   # 恒零除数
        cells[(row, 14)] = f"=J{row}+M{row}"
        cells[(row, 15)] = f"=ROUND(N{row}/H{row},2)"
        cells[(row, 16)] = f"=H{row}*O{row}"
    ws_v, ws_f = _grids(cells)
    result = _locate(ws_v, ws_f)
    assert result["columns"] is None
    assert any("恒零除数" in r for r in result["reasons"])


def test_nested_round_rejected():
    """嵌套 ROUND 无法证明 → 明确阻断。"""
    cells: dict[tuple[int, int], str] = {}
    for row in DETAIL_ROWS:
        cells[(row, 13)] = f"=L{row}/$L$15*$J$14"
        cells[(row, 14)] = f"=J{row}+M{row}"
        cells[(row, 15)] = f"=ROUND(ROUND(N{row}/H{row},4),2)"
        cells[(row, 16)] = f"=H{row}*O{row}"
    ws_v, ws_f = _grids(cells)
    result = _locate(ws_v, ws_f)
    assert result["columns"] is None
    assert any("ROUND" in r for r in result["reasons"])


# ---------------------------------------------------------------------------
# 资源界限（先验后构造，绝不先巨量分配再拒绝）
# ---------------------------------------------------------------------------

def test_literal_exponent_bounds():
    parse_formula("=1e15")       # 上界内
    parse_formula("=1e-50")      # 下界内
    for text in ("=1e100", "=1e-51", "=1e999999999", "=9.9e16"):
        with pytest.raises(FormulaError):
            parse_formula(text)


def test_literal_mantissa_bounds():
    parse_formula("=123456789012345678")        # 18 位
    with pytest.raises(FormulaError):
        parse_formula("=1234567890123456789")   # 19 位


def test_huge_literal_rejected_fast():
    """超大指数字面量必须在常数时间内拒绝（先验，绝不先构造巨大整数）。"""
    start = time.perf_counter()
    with pytest.raises(FormulaError):
        parse_formula("=1e999999999")
    elapsed = time.perf_counter() - start
    assert elapsed < 0.5, f"拒绝耗时异常：{elapsed:.3f}s"


def test_round_digits_literal_bounded():
    parse_formula("=ROUND(A1/B1,2)")
    for text in ("=ROUND(A1/B1,10)", "=ROUND(A1/B1,1e2)",
                 "=ROUND(A1/B1,1e999999999)", "=ROUND(A1/B1,-1)"):
        with pytest.raises(FormulaError):
            parse_formula(text)


def test_token_node_depth_limits():
    with pytest.raises(FormulaError):
        parse_formula("=" + "+1" * 200)                      # token 超限
    with pytest.raises(FormulaError):
        parse_formula("=1" + "+A1" * 300)                    # 节点超限
    with pytest.raises(FormulaError):
        parse_formula("=" + "(" * 70 + "1" + ")" * 70)       # 括号深度超限
    parse_formula("=" + "(" * 60 + "1" + ")" * 60)           # 60 层内合法


def test_poly_budget_checked_before_expansion():
    """展开前预算检查：13 个不同二项因子相乘 = 8192 项 > 预算，乘法前
    即拒绝（第 13 次乘法前 len(result)*len(factor)=4096*2>4096）。"""
    result = {tuple([0] * 13): 1}   # 常数 1（0 次单项式）
    for index in range(13):
        factor = {tuple([0] * 13): 1}
        exps = [0] * 13
        exps[index] = 1
        factor[tuple(exps)] = 1
        if index < 12:
            result = _poly_mul(result, factor)
        else:
            with pytest.raises(FormulaError):
                _poly_mul(result, factor)


def test_poly_degree_checked_before_expansion():
    """次数预算在展开前检查：33+33=66 > 64 直接拒绝。"""
    factor = {(1, 0): 1}                       # x（次数 1）
    power = {(33, 0): 1}                       # x^33
    with pytest.raises(FormulaError):
        _poly_mul(power, power)


def test_eval_bitlimit():
    """逐值求值中间结果位长超限受控拒绝（不崩溃、不挂死）。"""
    ast = parse_formula("=A1" + "*A1" * 109)
    with pytest.raises(FormulaError):
        evaluate(ast, lambda c, r: 10**24 - 1)
    ast_small = parse_formula("=A1*A1")
    assert evaluate(ast_small, lambda c, r: 3) == 9


def test_match_role_rejects_without_sampling():
    """单元级：旧 spot sets 会判等的非等价式在 _match_role 下失败。"""
    ast = parse_formula("=J12+M12+(J12-3)*(J12-17)")

    def slots(role, col, row, current_row):
        if col == PRICE_COL and row == current_row:
            return "total_price_row"
        if col == COL_OF["M"] and row == current_row:
            return "M_row"
        return None

    ok, why = _match_role(ast, role="amended_line_total", row=12,
                          slots_for_row=slots)
    assert not ok and "精确判等失败" in why


# ---------------------------------------------------------------------------
# 三层证据：原 AST 在实际可信输入上必须有定义且与缓存一致（P2 三审）
# ---------------------------------------------------------------------------

def test_actual_zero_divisor_rejected():
    """协调者复现结构：N=(J+M)*(J-10)/(J-10)，实际 J=10、缓存 N=11。

    有理恒等证明约掉 J-10 后通过，但原表达式在实际输入未定义——定位器
    必须按原 AST 求值并逐个分母检查非零，四角色全部无法定位。"""
    cells: dict[tuple[int, int], str] = {}
    for row in DETAIL_ROWS:
        cells[(row, 13)] = f"=L{row}/$L$15*$J$14"
        cells[(row, 14)] = f"=(J{row}+M{row})*(J{row}-10)/(J{row}-10)"
        cells[(row, 15)] = f"=ROUND(N{row}/H{row},2)"
        cells[(row, 16)] = f"=H{row}*O{row}"
    values = {}
    for row in DETAIL_ROWS:
        values[(row, PRICE_COL)] = 10.0     # J_r = 10 → (J-10) 实际为 0
        values[(row, COL_OF["M"])] = 1.0    # M_r = 1
        values[(row, 14)] = 11.0            # 缓存 N=11（看似正确）
    ws_v, ws_f = _grids(cells, values)
    result = _locate(ws_v, ws_f)
    assert result["columns"] is None
    assert "amended_line_total" in result["missing"]
    assert any("除零" in r or "实际求值" in r for r in result["reasons"])


def test_cache_forgery_rejected():
    """公式正确但单元格缓存被伪造（N 缓存 ≠ 实际求值）→ 显式阻断。"""
    cells: dict[tuple[int, int], str] = {}
    for row in DETAIL_ROWS:
        cells[(row, 13)] = f"=L{row}/$L$15*$J$14"
        cells[(row, 14)] = f"=J{row}+M{row}"
        cells[(row, 15)] = f"=ROUND(N{row}/H{row},2)"
        cells[(row, 16)] = f"=H{row}*O{row}"
    values = {}
    for row in DETAIL_ROWS:
        values[(row, 14)] = 999.0           # N 缓存伪造（实际应为 2）
    ws_v, ws_f = _grids(cells, values)
    result = _locate(ws_v, ws_f)
    assert result["columns"] is None
    assert "amended_line_total" in result["missing"]
    assert any("缓存" in r and "不一致" in r for r in result["reasons"])


def test_missing_reference_value_rejected():
    """引用单元格实际值缺失（缓存网格无该值）→ 绝不补 0，显式阻断。"""
    cells: dict[tuple[int, int], str] = {}
    for row in DETAIL_ROWS:
        cells[(row, 13)] = f"=L{row}/$L$15*$J$14"
        cells[(row, 14)] = f"=J{row}+M{row}"
        cells[(row, 15)] = f"=ROUND(N{row}/H{row},2)"
        cells[(row, 16)] = f"=H{row}*O{row}"
    ws_v, ws_f = _grids(cells)
    ws_v.cell(DETAIL_ROWS[0], PRICE_COL).value = None  # J12 实际值缺失
    result = _locate(ws_v, ws_f)
    assert result["columns"] is None
    assert "amended_line_total" in result["missing"]
    assert any("缺失" in r for r in result["reasons"])


def test_varied_actual_values_still_locate():
    """正例：非平凡实际值（净重/费用/数量/金额各不相同）下规范链
    的第三层实际求值与缓存一致，仍精确定位四角色。"""
    from decimal import Decimal as D, ROUND_HALF_UP
    nets = {12: D("2"), 13: D("3")}
    net_total = D("5")
    fee = D("20")
    qtys = {12: D("4"), 13: D("8")}
    prices = {12: D("100"), 13: D("200")}
    ms, ns, os_, ps = {}, {}, {}, {}
    for row in DETAIL_ROWS:
        m = fee * nets[row] / net_total
        n = prices[row] + m
        o = (n / qtys[row]).quantize(D("0.01"), rounding=ROUND_HALF_UP)
        ms[row], ns[row] = m, n
        os_[row], ps[row] = o, qtys[row] * o
    cells: dict[tuple[int, int], str] = {}
    for row in DETAIL_ROWS:
        cells[(row, 13)] = f"=L{row}/$L$15*$J$14"
        cells[(row, 14)] = f"=J{row}+M{row}"
        cells[(row, 15)] = f"=ROUND(N{row}/H{row},2)"
        cells[(row, 16)] = f"=H{row}*O{row}"
    values = {(15, NET_COL): float(net_total), FEE_CELL: float(fee)}
    for row in DETAIL_ROWS:
        values[(row, NET_COL)] = float(nets[row])
        values[(row, QTY_COL)] = float(qtys[row])
        values[(row, PRICE_COL)] = float(prices[row])
        values[(row, 13)] = float(ms[row])
        values[(row, 14)] = float(ns[row])
        values[(row, 15)] = float(os_[row])
        values[(row, 16)] = float(ps[row])
    ws_v, ws_f = _grids(cells, values)
    result = _locate(ws_v, ws_f)
    assert result["columns"] == {
        "fee_allocated": 13, "amended_line_total": 14,
        "final_unit_price": 15, "final_line_total": 16}, result["reasons"]
