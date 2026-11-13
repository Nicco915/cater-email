"""kit_allocated_final_v1 最终申报价列的受限公式证据定位（绝不 eval 任意公式）。

真实用户确认布局中 M/N/O/P 辅助列没有表头标题，不能按别名定位；本模块
按受限公式文法解析公式串，用语义依赖图定位四个角色列并要求**可证明的**
函数形式等价（重排/绝对引用按语义识别，绝不固定字母）：

- M（分摊费用）  = L_r / L_total × fee（行净重/总净重×费用单元格）
- N（ amended 行总价）= J_r + M_r
- O（最终申报单价） = ROUND(N_r / qty_r, 2)
- P（最终申报金额） = qty_r × O_r

判等是确定的精确证明而非数值抽样：公式被翻译成 slot 变量上的有理函数
（分子/分母为多变量多项式，Fraction 系数），与角色规范式交叉相乘后做
多项式恒等比较。多项式单项式数量/次数预算在每次展开与交叉相乘**之前**
检查，超限即拒绝；代数展开不做约分，恒零除数在翻译期显式拒绝，绝不
让约分掩盖原表达式的零分母。两组数值抽样不构成等价证明，已移除。

恒等之外还须**在实际可信输入上有定义**：定位器对受限 AST 用实际缓存
值做有预算的确定求值（中间结果位长受限），逐个原表达式分母检查非零，
并把求值结果与该公式单元格自身的缓存按申报金额精度比较。引用值缺失/
非有限、实际零分母（如 =(J+M)*(J-10)/(J-10) 在 J=10 时）、缓存伪造/
不一致都显式阻断——约分后的规范式等价不构成证据；缺值绝不补 0。

受限文法（以外一律拒绝）：数字字面量（位数/指数先界后解析）、A1 引用
（允许 $ 绝对/混合引用）、+ - * /、括号、一元正负号、ROUND(expr, 整数)。
跨表引用（!）、区域、其它函数、字符串、定义名称一律拒绝；ROUND 只允许
作为最终申报单价列的整体包装，嵌套 ROUND 无法证明即阻断。

定位确定性：每个角色列在**全部**明细行上逐行匹配（结构 + 精确证明两层：
依赖集合恰好等于角色要求、每个 row 槽必须引用**当前物理行**——total/
fee 引用必须是唯一可信的已定位总计/费用单元格），恰好一列命中才认定；
0 列（缺失）或多列（歧义/多匹配）都显式返回，由调用方阻断，绝不猜测取
一。常数单元格不构成公式证据（常数列不会被认定为任何角色）；公式缓存
缺失、未知函数、坏引用、跨表引用都给出显式原因。split_preview（首轮识
别）与正式解析共用本定位器，保证初检与确认口径一致；逐行缓存值重算由
kit_confirmed 独立执行（两层证据都保留）。
"""
from __future__ import annotations

import re
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
from typing import Any, Optional

# 角色名（对外语义；列位置绝不固定）
ROLE_FEE = "fee_allocated"            # M
ROLE_AMENDED = "amended_line_total"   # N
ROLE_UNIT = "final_unit_price"        # O
ROLE_LINE = "final_line_total"        # P
ROLES = (ROLE_FEE, ROLE_AMENDED, ROLE_UNIT, ROLE_LINE)

MAX_FORMULA_LEN = 500
# 资源界限（解析/证明前检查，绝不先巨量分配再拒绝）：
MAX_TOKENS = 256            # 公式 token 数上限
MAX_AST_NODES = 512         # AST 节点数上限
MAX_PAREN_DEPTH = 64        # 括号嵌套深度上限
MAX_LITERAL_CHARS = 24      # 数字字面量文本长度上限（尾数+指数整体）
MAX_LITERAL_DIGITS = 18     # 尾数有效位数上限
LITERAL_EXP_MIN = -50       # 字面量指数界限（与既有数值边界一致）
LITERAL_EXP_MAX = 15
ROUND_DIGITS_MAX = 9        # ROUND 第二参数上限（纯整数字面量）
_POLY_BUDGET = 4096         # 多项式单项式数量预算（展开/交叉相乘前检查）
_POLY_DEGREE = 64           # 单项总次数上限
_EVAL_BITLIMIT = 8192       # 逐值求值中间结果分子/分母位长上限


class FormulaError(ValueError):
    """公式串不符合受限文法/超出资源界限（跨表/未知函数/区域/名称/
    字面量越界/展开超限等一律拒绝）。"""


# ---------------------------------------------------------------------------
# 受限文法：分词 + 递归下降
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(
    r"""\s*(?:
      (?P<num>(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)
    | (?P<func>[A-Za-z][A-Za-z0-9_.]*\s*\()
    | (?P<ref>\$?[A-Za-z]{1,3}\$?[0-9]{1,7})(?![A-Za-z0-9_(])
    | (?P<op>[-+*/(),])
    )""",
    re.VERBOSE,
)

_LITERAL_FULL_RE = re.compile(
    r"^(?P<int>[0-9]*)(?P<frac>\.[0-9]*)?(?P<exp>[eE][+-]?[0-9]+)?$")
_ROUND_DIGITS_RE = re.compile(r"^[0-9]{1,2}$")


def _checked_literal(text: str) -> Fraction:
    """数字字面量先界限后构造 Fraction（位数/指数/长度先验，绝不先
    分配巨大整数再拒绝）。"""
    if len(text) > MAX_LITERAL_CHARS:
        raise FormulaError("数字字面量过长，拒绝解析")
    match = _LITERAL_FULL_RE.match(text)
    if match is None:
        raise FormulaError(f"非法数字字面量：{text!r}")
    int_part = match.group("int") or ""
    frac_part = (match.group("frac") or "").lstrip(".")
    exp_part = match.group("exp")
    digits = int_part + frac_part
    if not int_part and not frac_part:
        raise FormulaError(f"非法数字字面量：{text!r}")
    significant = digits.lstrip("0")
    if not significant:
        return Fraction(0)
    if len(significant) > MAX_LITERAL_DIGITS:
        raise FormulaError("数字字面量精度过高，拒绝解析")
    exp_value = 0
    if exp_part:
        exp_text = exp_part.lstrip("eE")
        sign = 1
        if exp_text.startswith(("+", "-")):
            sign = -1 if exp_text[0] == "-" else 1
            exp_text = exp_text[1:]
        if len(exp_text) > 8:
            raise FormulaError("数字字面量指数越界，拒绝解析")
        exp_value = sign * int(exp_text)
    if not LITERAL_EXP_MIN <= exp_value <= LITERAL_EXP_MAX:
        raise FormulaError("数字字面量指数越界，拒绝解析")
    value = Fraction(int(significant))
    scale = len(frac_part) - exp_value
    if scale >= 0:
        if scale > 80:  # 指数界限保证 ≤ 80，双保险
            raise FormulaError("数字字面量指数越界，拒绝解析")
        return value / Fraction(10) ** scale
    if -scale > 80:
        raise FormulaError("数字字面量指数越界，拒绝解析")
    return value * Fraction(10) ** (-scale)


def _tokenize(text: str) -> list[tuple[str, str]]:
    if len(text) > MAX_FORMULA_LEN:
        raise FormulaError("公式过长，拒绝解析")
    tokens: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        match = _TOKEN_RE.match(text, pos)
        if match is None:
            if text[pos].isspace():
                pos += 1
                continue
            raise FormulaError(f"公式含受限文法以外的字符：{text[pos]!r}")
        pos = match.end()
        for kind in ("num", "func", "ref", "op"):
            value = match.group(kind)
            if value is not None:
                tokens.append((kind, value.strip()))
                break
    if len(tokens) > MAX_TOKENS:
        raise FormulaError("公式记号过多，拒绝解析")
    return tokens


def a1_to_coords(ref: str) -> tuple[int, int]:
    """A1 引用（允许 $）→ (col, row) 1 基；列字母 1-3 位、行 1-7 位。"""
    text = ref.replace("$", "").upper()
    letters = 0
    while letters < len(text) and text[letters].isalpha():
        letters += 1
    if not letters or letters == len(text):
        raise FormulaError(f"非法单元格引用：{ref!r}")
    col = 0
    for ch in text[:letters]:
        col = col * 26 + ord(ch) - 64
    row = int(text[letters:])
    if row < 1 or col < 1:
        raise FormulaError(f"非法单元格引用：{ref!r}")
    return col, row


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.pos = 0
        self.nodes = 0
        self.depth = 0

    def _node(self, node) -> Any:
        self.nodes += 1
        if self.nodes > MAX_AST_NODES:
            raise FormulaError("公式过于复杂（节点过多），拒绝解析")
        return node

    def _peek(self) -> Optional[tuple[str, str]]:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _next(self) -> tuple[str, str]:
        token = self._peek()
        if token is None:
            raise FormulaError("公式意外结束")
        self.pos += 1
        return token

    def parse(self):
        node = self._expr()
        if self._peek() is not None:
            raise FormulaError("公式存在多余记号（区域/多余运算一律拒绝）")
        return node

    def _expr(self):
        node = self._term()
        while True:
            token = self._peek()
            if token is None or token != ("op", "+") and token != ("op", "-"):
                return node
            self._next()
            node = self._node(("bin", token[1], node, self._term()))

    def _term(self):
        node = self._factor()
        while True:
            token = self._peek()
            if token is None or token not in (("op", "*"), ("op", "/")):
                return node
            self._next()
            node = self._node(("bin", token[1], node, self._factor()))

    def _factor(self):
        token = self._next()
        if token == ("op", "-"):
            return self._node(("neg", self._factor()))
        if token == ("op", "+"):
            return self._factor()
        if token == ("op", "("):
            self.depth += 1
            if self.depth > MAX_PAREN_DEPTH:
                raise FormulaError("公式括号嵌套过深，拒绝解析")
            node = self._expr()
            closing = self._next()
            self.depth -= 1
            if closing != ("op", ")"):
                raise FormulaError("括号不配对")
            return node
        if token[0] == "num":
            return self._node(("num", _checked_literal(token[1])))
        if token[0] == "ref":
            col, row = a1_to_coords(token[1])
            return self._node(("ref", col, row))
        if token[0] == "func":
            name = token[1][:-1].strip().upper()
            if name != "ROUND":
                raise FormulaError(f"未知函数 {name}（仅允许 ROUND）")
            inner = self._expr()
            comma = self._next()
            if comma != ("op", ","):
                raise FormulaError("ROUND 需要两个参数")
            digits_token = self._next()
            if digits_token[0] != "num" \
                    or not _ROUND_DIGITS_RE.match(digits_token[1]):
                raise FormulaError("ROUND 的第二参数必须是 0..9 的纯整数"
                                   "字面量")
            digits = int(digits_token[1])
            if digits > ROUND_DIGITS_MAX:
                raise FormulaError("ROUND 的第二参数必须是 0..9 的整数")
            closing = self._next()
            if closing != ("op", ")"):
                raise FormulaError("ROUND 括号不配对")
            return self._node(("round", inner, digits))
        raise FormulaError(f"公式含受限文法以外的记号：{token[1]!r}")


def parse_formula(text: Any) -> tuple:
    """解析公式串为 AST；跨表/区域/未知函数/名称/资源越界一律
    FormulaError（受控业务拒绝，绝不抛出未检异常或先巨量分配）。"""
    if not isinstance(text, str) or not text.startswith("="):
        raise FormulaError("不是公式")
    body = text[1:]
    if "!" in body:
        raise FormulaError("公式跨表引用（!），证据不足")
    parser = _Parser(_tokenize(body))
    return parser.parse()


def formula_refs(node) -> list[tuple[int, int]]:
    """AST 中的全部单元格引用（col, row）。"""
    if node[0] == "ref":
        return [(node[1], node[2])]
    if node[0] == "bin":
        return formula_refs(node[2]) + formula_refs(node[3])
    if node[0] == "neg":
        return formula_refs(node[1])
    if node[0] == "round":
        return formula_refs(node[1])
    return []


# ---------------------------------------------------------------------------
# 逐值求值（仅 AST 来自受限文法；中间结果位长受控）
# ---------------------------------------------------------------------------

def _checked_fraction_value(value: Fraction) -> Fraction:
    if value.numerator.bit_length() > _EVAL_BITLIMIT \
            or value.denominator.bit_length() > _EVAL_BITLIMIT:
        raise FormulaError("公式中间结果超出界限，拒绝求值")
    return value


def _eval_fraction(node, lookup) -> Fraction:
    kind = node[0]
    if kind == "num":
        return node[1]
    if kind == "ref":
        return _checked_fraction_value(Fraction(lookup(node[1], node[2])))
    if kind == "neg":
        return _checked_fraction_value(-_eval_fraction(node[1], lookup))
    if kind == "bin":
        left = _eval_fraction(node[2], lookup)
        right = _eval_fraction(node[3], lookup)
        if node[1] == "+":
            return _checked_fraction_value(left + right)
        if node[1] == "-":
            return _checked_fraction_value(left - right)
        if node[1] == "*":
            return _checked_fraction_value(left * right)
        if right == 0:
            raise FormulaError("公式含除零")
        return _checked_fraction_value(left / right)
    if kind == "round":
        value = _eval_fraction(node[1], lookup)
        return _checked_fraction_value(_round_fraction(value, node[2]))
    raise FormulaError("未知 AST 节点")


def _round_fraction(value: Fraction, digits: int) -> Fraction:
    scale = 10 ** digits
    scaled = value * scale
    # ROUND_HALF_UP（与 Excel ROUND 一致；负数向远离零方向）
    if scaled >= 0:
        rounded = (scaled * 2 + 1) // 2
    else:
        rounded = -((-scaled * 2 + 1) // 2)
    return Fraction(rounded, scale)


def evaluate(node, lookup) -> Decimal:
    """以 Decimal 求值（lookup(col,row) -> Decimal）；绝不 eval 任意
    公式——AST 来自受限文法；中间结果位长超限受控拒绝。"""
    value = _eval_fraction(node, lambda c, r: Fraction(lookup(c, r)))
    return Decimal(value.numerator) / Decimal(value.denominator)


# ---------------------------------------------------------------------------
# 语义依赖图定位（精确有理多项式判等，绝不数值抽样）
# ---------------------------------------------------------------------------

# 角色 → 要求的语义依赖槽（row 槽必须绑定当前物理行）
_ROLE_DEPS = {
    ROLE_FEE: {"net_weight_row", "net_weight_total", "fee"},
    ROLE_AMENDED: {"total_price_row", "M_row"},
    ROLE_UNIT: {"N_row", "qty_row"},
    ROLE_LINE: {"qty_row", "O_row"},
}

# 多项式：{指数元组: Fraction 系数}；零多项式为 {}（无单项式）。
Poly = dict


def _poly_var(index: int, nvars: int) -> Poly:
    exps = [0] * nvars
    exps[index] = 1
    return {tuple(exps): Fraction(1)}


def _poly_const(value: Fraction, nvars: int) -> Poly:
    return {tuple([0] * nvars): value} if value != 0 else {}


def _poly_add(a: Poly, b: Poly) -> Poly:
    out = dict(a)
    for exps, coeff in b.items():
        merged = out.get(exps, Fraction(0)) + coeff
        if merged == 0:
            out.pop(exps, None)
        else:
            out[exps] = merged
    return out


def _poly_neg(a: Poly) -> Poly:
    return {exps: -coeff for exps, coeff in a.items()}


def _poly_degree(a: Poly) -> int:
    return max((sum(exps) for exps in a), default=0)


def _poly_mul(a: Poly, b: Poly) -> Poly:
    """多项式乘法；单项式数量/次数预算在展开**之前**检查。"""
    if not a or not b:
        return {}
    if len(a) * len(b) > _POLY_BUDGET:
        raise FormulaError("公式展开超出预算（单项式过多），拒绝证明")
    if _poly_degree(a) + _poly_degree(b) > _POLY_DEGREE:
        raise FormulaError("公式次数超出界限，拒绝证明")
    out: Poly = {}
    for exp_a, coeff_a in a.items():
        for exp_b, coeff_b in b.items():
            exps = tuple(x + y for x, y in zip(exp_a, exp_b))
            merged = out.get(exps, Fraction(0)) + coeff_a * coeff_b
            if merged == 0:
                out.pop(exps, None)
            else:
                out[exps] = merged
    if len(out) > _POLY_BUDGET:
        raise FormulaError("公式展开超出预算（单项式过多），拒绝证明")
    return out


def _ast_rational(node, slot_vars: dict[tuple[int, int], int],
                  nvars: int) -> tuple[Poly, Poly]:
    """AST → slot 变量上的有理函数（分子, 分母）多项式。不做约分：
    恒零除数在翻译期显式拒绝，绝不让代数约分掩盖原表达式的零分母；
    嵌套 ROUND 无法证明即阻断。"""
    one = _poly_const(Fraction(1), nvars)
    kind = node[0]
    if kind == "num":
        return _poly_const(node[1], nvars), one
    if kind == "ref":
        return _poly_var(slot_vars[(node[1], node[2])], nvars), one
    if kind == "neg":
        num, den = _ast_rational(node[1], slot_vars, nvars)
        return _poly_neg(num), den
    if kind == "bin":
        num_a, den_a = _ast_rational(node[2], slot_vars, nvars)
        num_b, den_b = _ast_rational(node[3], slot_vars, nvars)
        if node[1] == "+":
            return _poly_add(_poly_mul(num_a, den_b),
                             _poly_mul(num_b, den_a)), \
                _poly_mul(den_a, den_b)
        if node[1] == "-":
            return _poly_add(_poly_mul(num_a, den_b),
                             _poly_neg(_poly_mul(num_b, den_a))), \
                _poly_mul(den_a, den_b)
        if node[1] == "*":
            return _poly_mul(num_a, num_b), _poly_mul(den_a, den_b)
        if not num_b:
            raise FormulaError("公式含恒零除数（分母表达式恒为 0），拒绝证明")
        return _poly_mul(num_a, den_b), _poly_mul(den_a, num_b)
    if kind == "round":
        raise FormulaError("ROUND 只能作为最终申报单价列的整体包装，"
                           "嵌套/其它位置无法证明，拒绝")
    raise FormulaError("未知 AST 节点")


def _canonical_rational(role: str, var_index: dict[str, int],
                        nvars: int) -> tuple[Poly, Poly]:
    """角色规范式的有理函数（与角色语义一一对应，绝不固定字母）。"""
    one = _poly_const(Fraction(1), nvars)
    var = lambda name: _poly_var(var_index[name], nvars)
    if role == ROLE_FEE:
        # M = L_r / L_total × fee
        return _poly_mul(var("net_weight_row"), var("fee")), \
            var("net_weight_total")
    if role == ROLE_AMENDED:
        # N = J + M
        return _poly_add(var("total_price_row"), var("M_row")), one
    if role == ROLE_UNIT:
        # O 内层 = N / qty（ROUND 包装在结构层要求）
        return var("N_row"), var("qty_row")
    if role == ROLE_LINE:
        # P = qty × O
        return _poly_mul(var("qty_row"), var("O_row")), one
    raise FormulaError(f"未知角色 {role}")


def _match_role(ast, *, role: str, row: int,
                slots_for_row, lookup=None,
                cached: Optional[Any] = None) -> tuple[bool, str]:
    """单个公式单元格是否匹配角色（结构 + 精确证明 + 实际求值三层）。

    slots_for_row(role, ref_col, ref_row, current_row) -> 槽名或 None；
    row 槽必须绑定当前物理行（由调用方在 slots_for_row 内强制）。
    判等为确定性的有理多项式恒等证明（交叉相乘比较，预算在展开前
    检查），不是数值抽样；无法证明即拒绝。

    lookup(col, row) -> Decimal 提供**实际可信来源值**（绝不为 None 补
    0）：恒等通过后再对原 AST（不是约分后的规范式）做位长受限的确定
    求值，逐个原表达式分母检查非零，并把结果与 cached（本公式单元格的
    实际缓存值）按申报金额精度比较。缺值/非有限/实际零分母/缓存不一致
    全部显式拒绝。
    """
    slots: dict[tuple[int, int], str] = {}
    for ref_col, ref_row in formula_refs(ast):
        slot = slots_for_row(role, ref_col, ref_row, row)
        if slot is None:
            return False, f"引用未识别或非当前物理行 ({ref_col},{ref_row})"
        slots[(ref_col, ref_row)] = slot
    dep_slots = set(slots.values())
    required = _ROLE_DEPS[role]
    if dep_slots != required:
        return False, f"依赖 {sorted(dep_slots)} ≠ 要求 {sorted(required)}"
    if role == ROLE_UNIT:
        if not (ast[0] == "round" and ast[2] == 2):
            return False, "最终申报单价必须是 ROUND(expr, 2)"
        expr = ast[1]
    else:
        expr = ast
    var_index = {name: i for i, name in enumerate(sorted(required))}
    slot_vars = {cell: var_index[name] for cell, name in slots.items()}
    try:
        num, den = _ast_rational(expr, slot_vars, len(required))
        canonical_num, canonical_den = _canonical_rational(
            role, var_index, len(required))
        # 交叉相乘前的预算检查（绝不先产生大中间结果）
        if len(num) * len(canonical_den) > _POLY_BUDGET \
                or len(canonical_num) * len(den) > _POLY_BUDGET:
            return False, "判等交叉相乘超出预算"
        left = _poly_mul(num, canonical_den)
        right = _poly_mul(canonical_num, den)
    except FormulaError as exc:
        return False, str(exc)
    if left != right:
        return False, "函数形式与角色规范式精确判等失败"
    if lookup is not None:
        ok, why = _eval_against_cache(ast, lookup, cached, row)
        if not ok:
            return False, why
    return True, ""


def _lookup_fraction(lookup, col: int, row: int) -> Fraction:
    """实际可信来源值 → Fraction；缺失/非有限显式拒绝（绝不补 0）。"""
    from ..numbertext import to_decimal
    value = lookup(col, row)
    decimal = to_decimal(value)
    if decimal is None or not decimal.is_finite():
        raise FormulaError(f"引用单元格 ({col},{row}) 实际值缺失或非有限，"
                           "拒绝求值（缺值绝不补 0）")
    return Fraction(decimal)


def _eval_against_cache(ast, lookup, cached, row: int) -> tuple[bool, str]:
    """原 AST 在实际可信输入上求值：逐个原表达式分母非零，结果与缓存
    按金额相等规则比较（缓存伪造/不一致显式拒绝）。金额相等与
    reconcile._price_equal 同一规则：完全相同或差异小于相对 1e-9
    （Excel 二进制尾差量级），绝不用精度容差掩盖真实差额。"""
    from ..numbertext import to_decimal
    try:
        actual = _eval_fraction(ast, lambda c, r: _lookup_fraction(lookup, c, r))
    except FormulaError as exc:
        return False, f"实际求值失败（原表达式在当前输入未定义）：{exc}"
    except Exception:
        return False, "实际求值发生未检异常（受控拒绝）"
    cached_dec = to_decimal(cached)
    if cached_dec is None or not cached_dec.is_finite():
        return False, "公式单元格缓存缺失/不可解析，无法与实际求值核对"
    actual_dec = Decimal(actual.numerator) / Decimal(actual.denominator)
    equal = actual_dec == cached_dec
    if not equal and actual_dec != 0 and cached_dec != 0:
        limit = max(abs(actual_dec), abs(cached_dec)) * Decimal("1e-9")
        equal = abs(actual_dec - cached_dec) <= limit
    if not equal:
        return False, (f"实际求值 {actual_dec} 与公式缓存 {cached_dec} "
                       "不一致（缓存伪造或公式与值不符）")
    return True, ""


def locate_final_chain(*, ws_v, ws_f, detail_rows: list[int],
                       qty_col: int, total_price_col: int, net_weight_col: int,
                       total_row: int, fee_cells: list[tuple[int, int]],
                       excluded_cols: set) -> dict:
    """按受限公式链定位 M/N/O/P 四角色列（绝不固定字母）。

    - detail_rows：明细行号（含料号的行）；
    - fee_cells：费用单元格 (row, col) 列表（唯一才可用）；
    - excluded_cols：已知语义列（不参与候选）。
    返回 {"columns": {role: col}（仅完整时非 None）, "missing": [...],
    "ambiguous": [...], "reasons": [...]}。
    """
    reasons: list[str] = []
    if not detail_rows:
        return {"columns": None, "missing": list(ROLES), "ambiguous": [],
                "reasons": ["无明细行"]}
    if len(fee_cells) != 1:
        return {"columns": None, "missing": list(ROLES), "ambiguous": [],
                "reasons": [f"费用单元格不唯一（{len(fee_cells)} 个）"]}
    fee_row, fee_col = fee_cells[0]
    max_col = max(ws_v.max_column, ws_f.max_column
                  if hasattr(ws_f, "max_column") else 0)
    candidates = [c for c in range(1, max_col + 1)
                  if c not in excluded_cols]
    located: dict[str, int] = {}
    missing: list[str] = []
    ambiguous: list[str] = []

    def _slots(role: str, ref_col: int, ref_row: int,
               current_row: int) -> Optional[str]:
        # row 槽必须精确绑定当前物理行；total/fee 必须命中唯一可信的
        # 已定位锚点单元格。其它任何行（包括兄弟明细行）一律不识别。
        if ref_col == net_weight_col:
            if ref_row == current_row:
                return "net_weight_row"
            if ref_row == total_row:
                return "net_weight_total"
            return None
        if (ref_row, ref_col) == (fee_row, fee_col):
            return "fee"
        if ref_col == total_price_col and ref_row == current_row:
            return "total_price_row"
        if ref_col == qty_col and ref_row == current_row:
            return "qty_row"
        for other_role, other_col in located.items():
            if ref_col == other_col and ref_row == current_row:
                return {"fee_allocated": "M_row",
                        "amended_line_total": "N_row",
                        "final_unit_price": "O_row",
                        "final_line_total": "P_row"}[other_role]
        return None

    def _value_lookup(col: int, row: int):
        """实际可信来源值（公式单元格的缓存值网格，绝不补 0）。"""
        return ws_v.cell(row, col).value

    for role in ROLES:
        matches: list[int] = []
        role_reasons: list[str] = []
        for col in candidates:
            if col in located.values():
                continue
            all_rows_match = True
            for row in detail_rows:
                formula = ws_f.cell(row, col).value
                if not (isinstance(formula, str)
                        and formula.startswith("=")):
                # 常数/空单元格不构成公式证据
                    all_rows_match = False
                    role_reasons.append(
                        f"{_coord(col, row)}: 非公式单元格（常数不构成"
                        "公式证据）")
                    break
                cached_value = ws_v.cell(row, col).value
                if cached_value is None:
                    all_rows_match = False
                    role_reasons.append(
                        f"{_coord(col, row)}: 公式缓存缺失")
                    break
                try:
                    ast = parse_formula(formula)
                except FormulaError as exc:
                    all_rows_match = False
                    role_reasons.append(f"{_coord(col, row)}: {exc}")
                    break
                ok, why = _match_role(ast, role=role, row=row,
                                      slots_for_row=_slots,
                                      lookup=_value_lookup,
                                      cached=cached_value)
                if not ok:
                    all_rows_match = False
                    role_reasons.append(f"{_coord(col, row)}: {why}")
                    break
            if all_rows_match:
                matches.append(col)
        if len(matches) == 1:
            located[role] = matches[0]
        elif not matches:
            missing.append(role)
            detail = role_reasons[0] if role_reasons else "无候选公式"
            reasons.append(f"{role}: 无命中列（{detail}）")
        else:
            ambiguous.append(role)
            reasons.append(f"{role}: 多匹配列 "
                           f"{[_coord(c, 1)[:-1] for c in matches]}")
    columns = located if not missing and not ambiguous else None
    return {"columns": columns, "missing": missing, "ambiguous": ambiguous,
            "reasons": reasons}


def _coord(col: int, row: int) -> str:
    letters = ""
    while col:
        col, rem = divmod(col - 1, 26)
        letters = chr(65 + rem) + letters
    return f"{letters}{row}"


def round2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


__all__ = [
    "FormulaError", "ROLE_AMENDED", "ROLE_FEE", "ROLE_LINE", "ROLE_UNIT",
    "ROLES", "a1_to_coords", "evaluate", "formula_refs", "locate_final_chain",
    "parse_formula", "round2",
]
