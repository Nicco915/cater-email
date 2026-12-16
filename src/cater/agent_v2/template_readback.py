"""Reopen a written template workbook and bind it to a delivery digest.

``write_output`` replaces only the target worksheet part (see
``ooxml_writer.rewrite_sheet``). Every other zip entry, including
``[Content_Types].xml`` and ``xl/calcChain.xml`` when the template has one,
must stay byte-identical. This module checks that contract plus row shape,
leading zeros, numeric precision, template invariants, and the machine pair.
"""

from __future__ import annotations

import hashlib
import re
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Optional

import openpyxl
from openpyxl.utils import get_column_letter

from cater.core.numbertext import MAX_DP_PRICE, MAX_DP_QTY, MAX_DP_WEIGHT
from cater.core.ooxml_writer import sheet_path
from cater.core.template_writer import (
    ALL_SPECS,
    MACHINE_COMM_SPEC,
    MACHINE_MATERIALS_SPEC,
    PARTS_LEDGER_SPEC,
)

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_FORMULA_ERROR_RE = re.compile(r"#(?:REF!|DIV/0!|VALUE!|NAME\?|N/A|NUM!)")
_PRICE_FIELDS = frozenset({"unit_price", "machine_price"})
_WEIGHT_FIELDS = frozenset({"net_weight", "gross_weight", "unit_net_weight", "second_ratio"})
_QTY_FIELDS = frozenset({"qty", "packages", "legal_ratio"})
_MATERIALS_CONSTANTS = {
    "decl_unit": "台",
    "goods_type": "成品",
    "enterprise_unit": "台",
    "legal_ratio": Decimal("1"),
    "currency": "USD",
    "coo": "CHN",
}


@dataclass
class ReadbackIssue:
    """One readback finding. ``severity`` is ``blocking`` or ``warning``."""

    code: str
    severity: str
    location: str
    message: str
    expected: Any = None
    actual: Any = None

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "location": self.location,
            "message": self.message,
            "expected": _jsonish(self.expected),
            "actual": _jsonish(self.actual),
        }


@dataclass
class ReadbackReport:
    """Full post-write check of one template output."""

    ok: bool
    spec_key: str
    output_path: str
    output_sha256: Optional[str]
    template_sha256: Optional[str]
    declaration_digest: Optional[str]
    review_digest: Optional[str]
    row_count: int
    computed_totals: dict
    blocking_issues: list
    warnings: list
    checked_items: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "spec_key": self.spec_key,
            "output_path": self.output_path,
            "output_sha256": self.output_sha256,
            "template_sha256": self.template_sha256,
            "declaration_digest": self.declaration_digest,
            "review_digest": self.review_digest,
            "row_count": self.row_count,
            "computed_totals": _jsonish(self.computed_totals),
            "blocking_issues": [issue.to_dict() for issue in self.blocking_issues],
            "warnings": [issue.to_dict() for issue in self.warnings],
            "checked_items": list(self.checked_items),
        }


def _jsonish(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _jsonish(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonish(item) for item in value]
    return value


def _issue(code: str, location: str, message: str, *,
           expected: Any = None, actual: Any = None,
           severity: str = "blocking") -> ReadbackIssue:
    return ReadbackIssue(
        code=code, severity=severity, location=location, message=message,
        expected=expected, actual=actual,
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and _SHA256_RE.fullmatch(value) is not None


def _col_index(letter: str) -> int:
    index = 0
    for char in letter:
        index = index * 26 + (ord(char.upper()) - 64)
    return index


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def _as_decimal(value: Any) -> Optional[Decimal]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return Decimal(text)
        except Exception:
            return None
    return None


def _decimal_places(value: Decimal) -> int:
    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int) or exponent >= 0:
        return 0
    return -exponent


def _max_dp(field_key: str) -> int:
    if field_key in _PRICE_FIELDS:
        return MAX_DP_PRICE
    if field_key in _WEIGHT_FIELDS:
        return MAX_DP_WEIGHT
    return MAX_DP_QTY


def _round_half_up(value: Decimal, places: int) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def _formula_text(cell) -> Optional[str]:
    if cell.data_type == "f":
        return None if cell.value is None else str(cell.value)
    if isinstance(cell.value, str) and cell.value.startswith("="):
        return cell.value
    return None


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _totals_equal(expected: Any, actual: Any) -> bool:
    if expected is None and actual is None:
        return True
    left = _as_decimal(expected)
    right = _as_decimal(actual)
    if left is not None and right is not None:
        return left == right
    return str(expected) == str(actual)


def _error_tokens(blob: bytes) -> list[str]:
    return _FORMULA_ERROR_RE.findall(blob.decode("utf-8", "replace"))


def verify_template_readback(
    output_path: str | Path,
    template_path: str | Path,
    spec_key: str,
    expected_rows: list,
    *,
    expected_totals: dict | None = None,
    declaration_digest: str | None = None,
    review_digest: str | None = None,
    expected_template_sha256: str | None = None,
    require_review_binding: bool = False,
) -> ReadbackReport:
    """Reopen ``output_path`` and verify it against the template and rows.

    A legitimate ``write_output`` file passes: only the target worksheet
    part may differ, and written values must match ``expected_rows``.
    """
    output = Path(output_path)
    template = Path(template_path)
    issues: list[ReadbackIssue] = []
    warnings: list[ReadbackIssue] = []
    checked: list[str] = []
    totals: dict = {}
    row_count = 0
    output_sha = _sha256_file(output) if output.is_file() else None
    template_sha = _sha256_file(template) if template.is_file() else None

    def finish() -> ReadbackReport:
        blocking = [item for item in issues if item.severity == "blocking"]
        return ReadbackReport(
            ok=not blocking,
            spec_key=spec_key,
            output_path=str(output),
            output_sha256=output_sha,
            template_sha256=template_sha,
            declaration_digest=declaration_digest,
            review_digest=review_digest,
            row_count=row_count,
            computed_totals=totals,
            blocking_issues=blocking,
            warnings=warnings + [item for item in issues if item.severity == "warning"],
            checked_items=checked,
        )

    spec = ALL_SPECS.get(spec_key)
    if spec is None:
        issues.append(_issue(
            "UNKNOWN_SPEC", spec_key, f"unknown template spec {spec_key!r}"))
        return finish()
    if not output.is_file():
        issues.append(_issue(
            "OUTPUT_UNREADABLE", str(output), "output workbook is missing"))
    if not template.is_file():
        issues.append(_issue(
            "TEMPLATE_UNREADABLE", str(template), "template workbook is missing"))
    if not output.is_file() or not template.is_file():
        return finish()
    checked.append("sha256")
    if expected_template_sha256 is not None and (
            not _is_sha256(expected_template_sha256)
            or expected_template_sha256.lower() != template_sha):
        issues.append(_issue(
            "TEMPLATE_HASH_MISMATCH", str(template),
            "template sha256 does not match the expected template",
            expected=expected_template_sha256, actual=template_sha,
        ))

    try:
        with zipfile.ZipFile(template) as template_zip, zipfile.ZipFile(output) as output_zip:
            template_parts = {name: template_zip.read(name) for name in template_zip.namelist()}
            output_parts = {name: output_zip.read(name) for name in output_zip.namelist()}
            target_part = sheet_path(template_zip, spec.sheet_name)
    except (zipfile.BadZipFile, OSError, KeyError, Exception) as exc:
        issues.append(_issue(
            "OUTPUT_UNREADABLE", str(output),
            f"workbook is not a readable xlsx package: {exc}"))
        return finish()
    checked.append("ooxml")

    mutated = sorted(set(template_parts) ^ set(output_parts))
    for name, blob in template_parts.items():
        if name == target_part:
            continue
        if name in output_parts and output_parts[name] != blob:
            mutated.append(name)
    if mutated:
        issues.append(_issue(
            "OOXML_PART_MUTATED", ",".join(mutated[:8]),
            "non-target package parts differ from the template",
            actual=mutated[:12],
        ))

    from collections import Counter
    for name, blob in output_parts.items():
        if not (name.startswith("xl/worksheets/") and name.endswith(".xml")):
            continue
        extra = Counter(_error_tokens(blob)) - Counter(_error_tokens(template_parts.get(name, b"")))
        if extra:
            issues.append(_issue(
                "FORMULA_ERROR", name,
                "worksheet contains an Excel formula error token",
                actual=sorted(extra),
            ))

    try:
        output_book = openpyxl.load_workbook(output, data_only=False)
        template_book = openpyxl.load_workbook(template, data_only=False)
    except Exception as exc:
        issues.append(_issue(
            "OUTPUT_UNREADABLE", str(output), f"openpyxl cannot reopen the workbook: {exc}"))
        return finish()
    checked.append("openpyxl")
    try:
        if list(output_book.sheetnames) != list(template_book.sheetnames):
            issues.append(_issue(
                "SHEET_STRUCTURE_CHANGED", "workbook",
                "sheet names or order differ from the template",
                expected=list(template_book.sheetnames),
                actual=list(output_book.sheetnames),
            ))
        if spec.sheet_name not in output_book.sheetnames or spec.sheet_name not in template_book.sheetnames:
            issues.append(_issue(
                "SHEET_STRUCTURE_CHANGED", spec.sheet_name,
                f"target sheet {spec.sheet_name!r} is missing"))
            return finish()

        output_sheet = output_book[spec.sheet_name]
        template_sheet = template_book[spec.sheet_name]
        for sheet_name in template_book.sheetnames:
            if sheet_name == spec.sheet_name or sheet_name not in output_book.sheetnames:
                continue
            if not _sheets_match(template_book[sheet_name], output_book[sheet_name]):
                issues.append(_issue(
                    "OTHER_SHEET_MUTATED", sheet_name,
                    f"non-target sheet {sheet_name!r} differs from the template",
                ))

        _check_headers_and_formulas(
            issues, checked, spec, template_sheet, output_sheet, len(expected_rows or []))
        if not expected_rows:
            issues.append(_issue(
                "ZERO_ROWS", spec.sheet_name, "expected_rows is empty; zero rows are not deliverable"))
        column_map = {field_key: _col_index(letter) for letter, field_key in spec.columns}
        mapped = set(column_map.values())
        max_col = max(
            output_sheet.max_column or 1,
            template_sheet.max_column or 1,
            max(mapped, default=1),
        )
        populated = _populated_rows(output_sheet, spec.data_start_row, max_col)
        row_count = len(populated)
        expected_count = len(expected_rows or [])
        expected_span = list(range(
            spec.data_start_row, spec.data_start_row + expected_count))
        if expected_count and populated != expected_span:
            issues.append(_issue(
                "ROW_COUNT_MISMATCH", spec.sheet_name,
                "populated data rows do not match expected_rows",
                expected=expected_span, actual=populated,
            ))
        elif not expected_count and populated:
            issues.append(_issue(
                "ROW_COUNT_MISMATCH", spec.sheet_name,
                "workbook has data rows but expected_rows is empty",
                expected=[], actual=populated,
            ))
        last_expected = spec.data_start_row + expected_count - 1
        residual = _residual_cells(output_sheet, last_expected, max_col)
        if residual:
            issues.append(_issue(
                "RESIDUAL_DATA_OUTSIDE_RANGE", residual[0],
                "non-empty cells remain below the declared data rows",
                actual=residual[:12],
            ))
        if expected_count:
            _check_unexpected_columns(
                issues, output_sheet, expected_span, mapped, max_col)
            _check_fields(issues, checked, spec, output_sheet, expected_rows, column_map)
            _check_invariants(issues, checked, spec, output_sheet, expected_rows, column_map)
        totals.update(_recompute_totals(spec, output_sheet, expected_count, column_map))
        totals["row_count"] = row_count
        checked.append("totals")
        if expected_totals:
            for key, expected in expected_totals.items():
                actual = totals.get(key)
                if not _totals_equal(expected, actual):
                    issues.append(_issue(
                        "TOTAL_MISMATCH", key,
                        f"recomputed {key} does not match expected_totals",
                        expected=expected, actual=actual,
                    ))
        if require_review_binding and not (
                _is_sha256(declaration_digest) and _is_sha256(review_digest)):
            issues.append(_issue(
                "UNBOUND_DIGEST", spec_key,
                "declaration_digest and review_digest must be SHA-256 hex when review binding is required",
                expected="64-hex", actual={"declaration_digest": declaration_digest,
                                           "review_digest": review_digest},
            ))
        checked.append("digest")
        return finish()
    finally:
        output_book.close()
        template_book.close()


def _sheets_match(template_sheet, output_sheet) -> bool:
    max_row = max(template_sheet.max_row or 1, output_sheet.max_row or 1)
    max_col = max(template_sheet.max_column or 1, output_sheet.max_column or 1)
    for row in range(1, max_row + 1):
        for col in range(1, max_col + 1):
            left = template_sheet.cell(row, col)
            right = output_sheet.cell(row, col)
            if left.value != right.value or _formula_text(left) != _formula_text(right):
                return False
    return True


def _check_headers_and_formulas(issues, checked, spec, template_sheet, output_sheet,
                                expected_count: int) -> None:
    max_col = max(template_sheet.max_column or 1, output_sheet.max_column or 1)
    mapped = {_col_index(letter) for letter, _key in spec.columns}
    data_rows = set(range(spec.data_start_row, spec.data_start_row + expected_count))
    max_row = max(template_sheet.max_row or 1, output_sheet.max_row or 1)
    for row in range(1, spec.protected_rows + 1):
        for col in range(1, max_col + 1):
            left = template_sheet.cell(row, col)
            right = output_sheet.cell(row, col)
            if left.value != right.value:
                issues.append(_issue(
                    "HEADER_MUTATED", right.coordinate,
                    "protected header cell differs from the template",
                    expected=left.value, actual=right.value,
                ))
            if _formula_text(left) != _formula_text(right):
                issues.append(_issue(
                    "FORMULA_MUTATED", right.coordinate,
                    "protected header formula differs from the template",
                    expected=_formula_text(left), actual=_formula_text(right),
                ))
    for row in range(1, max_row + 1):
        for col in range(1, max_col + 1):
            if row in data_rows and col in mapped:
                continue
            left = template_sheet.cell(row, col)
            right = output_sheet.cell(row, col)
            left_formula = _formula_text(left)
            right_formula = _formula_text(right)
            if left_formula != right_formula and (left_formula or right_formula):
                if row <= spec.protected_rows:
                    continue  # already reported above
                issues.append(_issue(
                    "FORMULA_MUTATED", right.coordinate,
                    "a template formula outside the written data cells changed",
                    expected=left_formula, actual=right_formula,
                ))
    checked.append("header")


def _populated_rows(sheet, start: int, max_col: int) -> list[int]:
    last = max(sheet.max_row or start, start)
    found = []
    for row in range(start, last + 1):
        if _row_has_value(sheet, row, max_col):
            found.append(row)
    return found


def _row_has_value(sheet, row: int, max_col: int) -> bool:
    for col in range(1, max_col + 1):
        if not _is_empty(sheet.cell(row, col).value):
            return True
    return False


def _residual_cells(sheet, last_expected: int, max_col: int) -> list[str]:
    found = []
    last = max(sheet.max_row or 1, last_expected + 1)
    for row in range(last_expected + 1, last + 1):
        for col in range(1, max_col + 1):
            value = sheet.cell(row, col).value
            if not _is_empty(value):
                found.append(sheet.cell(row, col).coordinate)
    return found


def _check_unexpected_columns(issues, sheet, rows, mapped: set, max_col: int) -> None:
    for row in rows:
        for col in range(1, max_col + 1):
            if col in mapped:
                continue
            value = sheet.cell(row, col).value
            if not _is_empty(value):
                issues.append(_issue(
                    "UNEXPECTED_COLUMN_VALUE", sheet.cell(row, col).coordinate,
                    "data row has a value in a column the template spec does not write",
                    actual=value,
                ))


def _check_fields(issues, checked, spec, sheet, expected_rows, column_map) -> None:
    for offset, row_data in enumerate(expected_rows):
        row_number = spec.data_start_row + offset
        for _letter, field_key in spec.columns:
            col = column_map[field_key]
            cell = sheet.cell(row_number, col)
            expected = None if row_data is None else row_data.get(field_key)
            if expected == "":
                expected = None
            location = cell.coordinate
            checked.append(f"{spec.key}:{field_key}:{location}")
            if expected is None:
                if not _is_empty(cell.value):
                    issues.append(_issue(
                        "FIELD_VALUE_MISMATCH", location,
                        f"{field_key} should be empty",
                        expected=None, actual=cell.value,
                    ))
                continue
            if field_key in spec.numeric_columns:
                _check_numeric(issues, field_key, cell, expected, location)
            else:
                _check_text(issues, field_key, cell, expected, location)


def _check_text(issues, field_key, cell, expected, location) -> None:
    expected_text = str(expected)
    value = cell.value
    leading_zero = len(expected_text) > 1 and expected_text.startswith("0") and expected_text[1].isdigit()
    numeric = (
        cell.data_type == "n"
        or (isinstance(value, (int, float)) and not isinstance(value, bool))
    )
    if leading_zero and (numeric or not (isinstance(value, str) and value.startswith("0"))):
        issues.append(_issue(
            "LEADING_ZERO_LOST", location,
            f"{field_key} lost a leading zero",
            expected=expected_text, actual=value,
        ))
        return
    if numeric or not (cell.data_type in ("s", "inlineStr") or isinstance(value, str)):
        issues.append(_issue(
            "CELL_TYPE_MISMATCH", location,
            f"{field_key} must be stored as text",
            expected="text", actual=cell.data_type,
        ))
        return
    if str(value) != expected_text:
        issues.append(_issue(
            "FIELD_VALUE_MISMATCH", location,
            f"{field_key} text does not match",
            expected=expected_text, actual=value,
        ))


def _check_numeric(issues, field_key, cell, expected, location) -> None:
    value = cell.value
    numeric = (
        cell.data_type == "n"
        and isinstance(value, (int, float))
        and not isinstance(value, bool)
    )
    if not numeric:
        issues.append(_issue(
            "CELL_TYPE_MISMATCH", location,
            f"{field_key} must be stored as a number",
            expected="n", actual=cell.data_type,
        ))
        return
    actual = _as_decimal(value)
    wanted = _as_decimal(expected)
    if actual is None or wanted is None or actual != wanted:
        issues.append(_issue(
            "FIELD_VALUE_MISMATCH", location,
            f"{field_key} number does not match",
            expected=expected, actual=value,
        ))
    if actual is not None and _decimal_places(actual) > _max_dp(field_key):
        issues.append(_issue(
            "NUMERIC_PRECISION_MISMATCH", location,
            f"{field_key} has more decimal places than the template allows",
            expected=_max_dp(field_key), actual=_decimal_places(actual),
        ))


def _check_invariants(issues, checked, spec, sheet, expected_rows, column_map) -> None:
    if spec.key == "parts_ledger":
        for offset in range(len(expected_rows)):
            row_number = spec.data_start_row + offset
            if offset > 0:
                for key in ("gross_weight", "packages", "invoice_no"):
                    value = sheet.cell(row_number, column_map[key]).value
                    if not _is_empty(value):
                        issues.append(_issue(
                            "PARTS_HEADER_ONLY_FIRST_ROW",
                            sheet.cell(row_number, column_map[key]).coordinate,
                            f"{key} is only filled on the first parts row",
                            actual=value,
                        ))
            order_value = sheet.cell(row_number, column_map["order_no"]).value
            if not _is_empty(order_value):
                issues.append(_issue(
                    "ORDER_NO_NOT_EMPTY",
                    sheet.cell(row_number, column_map["order_no"]).coordinate,
                    "parts order_no must stay empty",
                    actual=order_value,
                ))
        checked.append("parts_invariants")
        return
    if spec.key == "machine_materials":
        for offset in range(len(expected_rows)):
            row_number = spec.data_start_row + offset
            for key, required in _MATERIALS_CONSTANTS.items():
                cell = sheet.cell(row_number, column_map[key])
                if key == "legal_ratio":
                    actual = _as_decimal(cell.value)
                    if actual != required:
                        issues.append(_issue(
                            "FIELD_VALUE_MISMATCH", cell.coordinate,
                            "legal_ratio must be 1",
                            expected="1", actual=cell.value,
                        ))
                elif _cell_text(cell.value) != str(required):
                    issues.append(_issue(
                        "FIELD_VALUE_MISMATCH", cell.coordinate,
                        f"{key} must stay {required}",
                        expected=required, actual=cell.value,
                    ))
            second = _as_decimal(sheet.cell(row_number, column_map["second_ratio"]).value)
            unit = _as_decimal(sheet.cell(row_number, column_map["unit_net_weight"]).value)
            if second != unit:
                issues.append(_issue(
                    "FIELD_VALUE_MISMATCH",
                    sheet.cell(row_number, column_map["second_ratio"]).coordinate,
                    "second_ratio must equal unit_net_weight",
                    expected=unit, actual=second,
                ))
        checked.append("materials_invariants")
        return
    if spec.key == "machine_comm":
        for offset in range(len(expected_rows)):
            row_number = spec.data_start_row + offset
            mso = sheet.cell(row_number, column_map["mso"]).value
            material = sheet.cell(row_number, column_map["material_col"]).value
            if _cell_text(mso) != _cell_text(material):
                issues.append(_issue(
                    "FIELD_VALUE_MISMATCH",
                    sheet.cell(row_number, column_map["material_col"]).coordinate,
                    "machine_comm material column must equal mso",
                    expected=mso, actual=material,
                ))
        checked.append("comm_invariants")


def _recompute_totals(spec, sheet, expected_count: int, column_map) -> dict:
    if expected_count <= 0:
        if spec.key == "parts_ledger":
            return {
                "total_qty": "0",
                "total_net_weight": "0",
                "declared_total": "0",
                "gross_weight": "0",
                "packages": "0",
            }
        if spec.key == "machine_materials":
            return {"total_unit_net_weight": "0"}
        return {"total_machine_price": "0"}

    def cell_decimal(row_number: int, key: str) -> Optional[Decimal]:
        return _as_decimal(sheet.cell(row_number, column_map[key]).value)

    if spec.key == "parts_ledger":
        total_qty = Decimal(0)
        total_net = Decimal(0)
        declared = Decimal(0)
        for offset in range(expected_count):
            row_number = spec.data_start_row + offset
            qty = cell_decimal(row_number, "qty")
            price = cell_decimal(row_number, "unit_price")
            net = cell_decimal(row_number, "net_weight")
            if qty is not None:
                total_qty += qty
            if net is not None:
                total_net += net
            if qty is not None and price is not None:
                declared += _round_half_up(qty * price, 2)
        gross = cell_decimal(spec.data_start_row, "gross_weight") or Decimal(0)
        packages = cell_decimal(spec.data_start_row, "packages") or Decimal(0)
        return {
            "total_qty": _plain(total_qty),
            "total_net_weight": _plain(total_net),
            "declared_total": _plain(declared),
            "gross_weight": _plain(gross),
            "packages": _plain(packages),
        }
    if spec.key == "machine_materials":
        total_net = Decimal(0)
        for offset in range(expected_count):
            row_number = spec.data_start_row + offset
            net = cell_decimal(row_number, "unit_net_weight")
            if net is not None:
                total_net += net
        return {"total_unit_net_weight": _plain(total_net)}
    total_price = Decimal(0)
    for offset in range(expected_count):
        row_number = spec.data_start_row + offset
        price = cell_decimal(row_number, "machine_price")
        if price is not None:
            total_price += price
    return {"total_machine_price": _plain(total_price)}


def _plain(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def verify_machine_pair_readback(materials_report: ReadbackReport,
                                 comm_report: ReadbackReport,
                                 materials_path: str | Path,
                                 comm_path: str | Path) -> list[ReadbackIssue]:
    """Materials ``part_code`` is the MSO and must line up with comm ``(mso, model)``."""
    issues: list[ReadbackIssue] = []
    if materials_report.row_count != comm_report.row_count:
        issues.append(_issue(
            "MACHINE_PAIR_MISMATCH", "row_count",
            "machine_materials and machine_comm row counts differ",
            expected=materials_report.row_count, actual=comm_report.row_count,
        ))
    materials_book = None
    comm_book = None
    try:
        materials_book = openpyxl.load_workbook(materials_path, data_only=False)
        comm_book = openpyxl.load_workbook(comm_path, data_only=False)
        materials_sheet = materials_book[MACHINE_MATERIALS_SPEC.sheet_name]
        comm_sheet = comm_book[MACHINE_COMM_SPEC.sheet_name]
        count = max(materials_report.row_count, comm_report.row_count)
        materials_seq = []
        comm_seq = []
        part_col = _col_index("A")
        material_model_col = _col_index("U")
        mso_col = _col_index("D")
        comm_model_col = _col_index("G")
        for offset in range(count):
            material_row = MACHINE_MATERIALS_SPEC.data_start_row + offset
            comm_row = MACHINE_COMM_SPEC.data_start_row + offset
            materials_seq.append((
                _cell_text(materials_sheet.cell(material_row, part_col).value),
                _cell_text(materials_sheet.cell(material_row, material_model_col).value),
            ))
            comm_seq.append((
                _cell_text(comm_sheet.cell(comm_row, mso_col).value),
                _cell_text(comm_sheet.cell(comm_row, comm_model_col).value),
            ))
        if materials_seq != comm_seq:
            issues.append(_issue(
                "MACHINE_PAIR_MISMATCH", "mso,model",
                "machine_materials and machine_comm (mso, model) sequences differ",
                expected=materials_seq, actual=comm_seq,
            ))
    except Exception as exc:
        issues.append(_issue(
            "MACHINE_PAIR_MISMATCH", "workbook",
            f"cannot reopen the machine pair: {exc}"))
        return issues
    finally:
        if materials_book is not None:
            materials_book.close()
        if comm_book is not None:
            comm_book.close()
    return issues


def build_delivery_manifest(ticket_id: str, input_revision: Any,
                            declaration_digest: str, review_digest: str,
                            reports: list[ReadbackReport]) -> dict:
    """Bind artifact hashes to the declaration and review digests.

    Raises ``ValueError`` when a report is not ok, a digest is not SHA-256,
    or a file changed after its readback.
    """
    if not reports:
        raise ValueError("refusing to build delivery manifest: no readback reports")
    if not _is_sha256(declaration_digest) or not _is_sha256(review_digest):
        raise ValueError(
            "refusing to build delivery manifest: digests must be SHA-256 hex")
    artifacts = []
    for report in reports:
        if not report.ok:
            raise ValueError(
                f"refusing to build delivery manifest: {report.spec_key} readback is not ok")
        if report.declaration_digest not in (None, declaration_digest):
            raise ValueError(
                f"refusing to build delivery manifest: {report.spec_key} declaration_digest differs")
        if report.review_digest not in (None, review_digest):
            raise ValueError(
                f"refusing to build delivery manifest: {report.spec_key} review_digest differs")
        if not report.output_sha256 or not _is_sha256(report.template_sha256 or ""):
            raise ValueError(
                f"refusing to build delivery manifest: {report.spec_key} is missing a hash")
        path = Path(report.output_path)
        if not path.is_file() or _sha256_file(path) != report.output_sha256:
            raise ValueError(
                f"refusing to build delivery manifest: {report.output_path} changed after readback")
        artifacts.append({
            "spec_key": report.spec_key,
            "path": str(path),
            "filename": path.name,
            "sha256": report.output_sha256,
            "template_sha256": report.template_sha256,
            "row_count": report.row_count,
            "declaration_digest": declaration_digest,
            "review_digest": review_digest,
        })
    return {
        "schema_version": 1,
        "ticket_id": ticket_id,
        "input_revision": input_revision,
        "declaration_digest": declaration_digest.lower(),
        "review_digest": review_digest.lower(),
        "artifacts": artifacts,
    }


def verify_delivery_manifest(manifest: dict, *,
                             expected_declaration_digest: str,
                             expected_review_digest: str) -> list[ReadbackIssue]:
    """Re-hash artifacts and refuse a digest or post-readback byte change."""
    issues: list[ReadbackIssue] = []
    declared = str((manifest or {}).get("declaration_digest") or "")
    reviewed = str((manifest or {}).get("review_digest") or "")
    if (declared.lower() != str(expected_declaration_digest or "").lower()
            or reviewed.lower() != str(expected_review_digest or "").lower()
            or not _is_sha256(declared) or not _is_sha256(reviewed)):
        issues.append(_issue(
            "DIGEST_MISMATCH", "manifest",
            "delivery manifest digests do not match the expected declaration and review digests",
            expected={"declaration_digest": expected_declaration_digest,
                      "review_digest": expected_review_digest},
            actual={"declaration_digest": declared, "review_digest": reviewed},
        ))
    for artifact in (manifest or {}).get("artifacts") or []:
        path = Path(str(artifact.get("path") or ""))
        recorded = str(artifact.get("sha256") or "")
        template_sha = str(artifact.get("template_sha256") or "")
        location = str(artifact.get("spec_key") or path)
        if (not path.is_file() or not _is_sha256(recorded) or not _is_sha256(template_sha)
                or _sha256_file(path) != recorded.lower()):
            issues.append(_issue(
                "ARTIFACT_HASH_MISMATCH", location,
                "artifact bytes no longer match the manifest sha256",
                expected=recorded, actual=None if not path.is_file() else _sha256_file(path),
            ))
        if artifact.get("declaration_digest") not in (None, declared):
            issues.append(_issue(
                "DIGEST_MISMATCH", location,
                "artifact declaration_digest does not match the manifest",
                expected=declared, actual=artifact.get("declaration_digest"),
            ))
        if artifact.get("review_digest") not in (None, reviewed):
            issues.append(_issue(
                "DIGEST_MISMATCH", location,
                "artifact review_digest does not match the manifest",
                expected=reviewed, actual=artifact.get("review_digest"),
            ))
    return issues


# Imported specs are part of the public readback surface for pair checks.
__all__ = [
    "ReadbackIssue",
    "ReadbackReport",
    "verify_template_readback",
    "verify_machine_pair_readback",
    "build_delivery_manifest",
    "verify_delivery_manifest",
    "PARTS_LEDGER_SPEC",
    "MACHINE_MATERIALS_SPEC",
    "MACHINE_COMM_SPEC",
]
