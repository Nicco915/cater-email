"""kit_allocated_final_v1 最终申报价列的受限公式证据定位（绝不 eval 任意公式）。

真实用户确认布局中 M/N/O/P 辅助列没有表头标题，不能按别名定位；本模块
按受限公式文法解析公式串，用语义依赖图定位四个角色列并逐行核对函数形式
（重排/绝对引用按语义识别，绝不固定字母）：

- M（分摊费用）  = L_r / L_total × fee（行净重/总净重×费用单元格）
- N（ amended 行总价）= J_r + M_r
- O（最终申报单价） = ROUND(N_r / qty_r, 2)
- P（最终申报金额） = qty_r × O_r

受限文法（以外一律拒绝）：数字、A1 引用（允许 $ 绝对/混合引用）、
+ - * /、括号、一元正负号、ROUND(expr, 整数)。跨表引用（!）、区域、
其它函数、字符串、定义名称一律拒绝。

定位确定性：每个角色列在**全部**明细行上逐行匹配（结构 + 语义两层：
依赖集合恰好等于角色要求、函数形式经两组独立赋值 spot-check 与角色
规范式一致），恰好一列命中才认定；0 列（缺失）或多列（歧义/多匹配）
都显式返回，由调用方阻断，绝不猜测取一。常数单元格不构成公式证据
（常数列不会被认定为任何角色）；公式缓存缺失、未知函数、坏引用、
跨表引用都给出显式原因。split_preview（首轮识别）与正式解析共用本
定位器，保证初检与确认口径一致。
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from fractions import Fraction
from typing import Any, Optional

# 角色名（对外语义；列位置绝不固定）
ROLE_FEE = "fee_allocated"            # M
ROLE_AMENDED = "amended_line_total"   # N
ROLE_UNIT = "final_unit_price"        # O
ROLE_LINE = "final_line_total"        # P
ROLES = (ROLE_FEE, ROLE_AMENDED, ROLE_UNIT, ROLE_LINE)

MAX_FORMULA_LEN = 500


class FormulaError(ValueError):
    """公式串不符合受限文法（跨表/未知函数/区域/名称等一律拒绝）。"""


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
            node = ("bin", token[1], node, self._term())

    def _term(self):
        node = self._factor()
        while True:
            token = self._peek()
            if token is None or token not in (("op", "*"), ("op", "/")):
                return node
            self._next()
            node = ("bin", token[1], node, self._factor())

    def _factor(self):
        token = self._next()
        if token == ("op", "-"):
            return ("neg", self._factor())
        if token == ("op", "+"):
            return self._factor()
        if token == ("op", "("):
            node = self._expr()
            closing = self._next()
            if closing != ("op", ")"):
                raise FormulaError("括号不配对")
            return node
        if token[0] == "num":
            return ("num", Fraction(token[1]))
        if token[0] == "ref":
            col, row = a1_to_coords(token[1])
            return ("ref", col, row)
        if token[0] == "func":
            name = token[1][:-1].strip().upper()
            if name != "ROUND":
                raise FormulaError(f"未知函数 {name}（仅允许 ROUND）")
            inner = self._expr()
            comma = self._next()
            if comma != ("op", ","):
                raise FormulaError("ROUND 需要两个参数")
            digits_token = self._next()
            if digits_token[0] != "num":
                raise FormulaError("ROUND 的第二参数必须是整数常量")
            digits_text = Fraction(digits_token[1])
            if digits_text.denominator != 1 or not 0 <= digits_text < 10:
                raise FormulaError("ROUND 的第二参数必须是 0..9 的整数")
            closing = self._next()
            if closing != ("op", ")"):
                raise FormulaError("ROUND 括号不配对")
            return ("round", inner, int(digits_text))
        raise FormulaError(f"公式含受限文法以外的记号：{token[1]!r}")


def parse_formula(text: Any) -> tuple:
    """解析公式串为 AST；跨表/区域/未知函数/名称等一律 FormulaError。"""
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


def _eval_fraction(node, lookup) -> Fraction:
    kind = node[0]
    if kind == "num":
        return node[1]
    if kind == "ref":
        return lookup(node[1], node[2])
    if kind == "neg":
        return -_eval_fraction(node[1], lookup)
    if kind == "bin":
        left = _eval_fraction(node[2], lookup)
        right = _eval_fraction(node[3], lookup)
        if node[1] == "+":
            return left + right
        if node[1] == "-":
            return left - right
        if node[1] == "*":
            return left * right
        if right == 0:
            raise FormulaError("公式含除零")
        return left / right
    if kind == "round":
        value = _eval_fraction(node[1], lookup)
        return _round_fraction(value, node[2])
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
    公式——AST 来自受限文法。"""
    value = _eval_fraction(node, lambda c, r: Fraction(lookup(c, r)))
    return Decimal(value.numerator) / Decimal(value.denominator)


# ---------------------------------------------------------------------------
# 语义依赖图定位
# ---------------------------------------------------------------------------

# 角色 → 要求的语义依赖槽（row 上下文由匹配时注入）
_ROLE_DEPS = {
    ROLE_FEE: {"net_weight_row", "net_weight_total", "fee"},
    ROLE_AMENDED: {"total_price_row", "M_row"},
    ROLE_UNIT: {"N_row", "qty_row"},
    ROLE_LINE: {"qty_row", "O_row"},
}

# 两组独立素数赋值：函数形式 spot-check（重排/绝对引用按语义识别，
# 形式不符即拒绝；除法用 Fraction 精确比较，无舍入歧义）。
_SPOT_SETS = (
    (Fraction(2), Fraction(3), Fraction(5), Fraction(7), Fraction(11)),
    (Fraction(13), Fraction(17), Fraction(19), Fraction(23), Fraction(29)),
)


def _canonical(role: str, slots: dict[str, Fraction]) -> Fraction:
    if role == ROLE_FEE:
        return slots["net_weight_row"] / slots["net_weight_total"] \
            * slots["fee"]
    if role == ROLE_AMENDED:
        return slots["total_price_row"] + slots["M_row"]
    if role == ROLE_UNIT:
        return _round_fraction(slots["N_row"] / slots["qty_row"], 2)
    if role == ROLE_LINE:
        return slots["qty_row"] * slots["O_row"]
    raise FormulaError(f"未知角色 {role}")


def _match_role(ast, *, role: str, row: int,
                slots_for_row) -> tuple[bool, str]:
    """单个公式单元格是否匹配角色（结构 + 语义两层）。

    slots_for_row(role, ref_col, ref_row) -> 槽名或 None（未识别引用）。
    """
    slots: dict[tuple[int, int], str] = {}
    for ref_col, ref_row in formula_refs(ast):
        slot = slots_for_row(role, ref_col, ref_row)
        if slot is None:
            return False, f"引用未识别 ({ref_col},{ref_row})"
        slots[(ref_col, ref_row)] = slot
    dep_slots = set(slots.values())
    required = _ROLE_DEPS[role]
    if dep_slots != required:
        return False, f"依赖 {sorted(dep_slots)} ≠ 要求 {sorted(required)}"
    if role == ROLE_UNIT and not (ast[0] == "round" and ast[2] == 2):
        return False, "最终申报单价必须是 ROUND(expr, 2)"
    ordered = sorted(required)
    for spot in _SPOT_SETS:
        assignment = {name: spot[i] for i, name in enumerate(ordered)}
        try:
            actual = _eval_fraction(
                ast, lambda c, r, a=assignment: a[slots[(c, r)]])
            expected = _canonical(role, assignment)
        except (FormulaError, ZeroDivisionError):
            return False, "公式求值失败"
        if actual != expected:
            return False, "函数形式与角色规范式不符"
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

    def _slots(role: str, ref_col: int, ref_row: int) -> Optional[str]:
        if ref_col == net_weight_col and ref_row in detail_rows:
            return "net_weight_row"
        if ref_col == net_weight_col and ref_row == total_row:
            return "net_weight_total"
        if (ref_row, ref_col) == (fee_row, fee_col):
            return "fee"
        if ref_col == total_price_col and ref_row in detail_rows:
            return "total_price_row"
        if ref_col == qty_col and ref_row in detail_rows:
            return "qty_row"
        for other_role, other_col in located.items():
            if ref_col == other_col and ref_row in detail_rows:
                return {"fee_allocated": "M_row",
                        "amended_line_total": "N_row",
                        "final_unit_price": "O_row",
                        "final_line_total": "P_row"}[other_role]
        return None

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
                if ws_v.cell(row, col).value is None:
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
                                      slots_for_row=_slots)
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
