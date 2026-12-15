"""Convert a recognized single-machine template into the normal Lite standard."""
import json
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from openpyxl.utils.cell import coordinate_to_tuple

from cater.core.numbertext import to_decimal

CENT = Decimal("0.01")


def _2dp(value):
    decimal = to_decimal(value)
    return decimal.quantize(CENT, ROUND_HALF_UP) if decimal is not None else None


def read_machine_recipe(recipe, workbooks, mail_tables, *, answer_id):
    """Return a fresh standard only on an unambiguous structural and identity match."""
    if len(workbooks) != 1:
        return None
    filename, workbook = next(iter(workbooks.items()))
    invoice_name, packing_name = recipe["invoice_sheet"], recipe["packing_sheet"]
    if not {invoice_name, packing_name}.issubset(workbook.sheetnames):
        return None
    invoice, packing = workbook[invoice_name], workbook[packing_name]
    for sheet, row, headers in (
            (invoice, recipe["machine_header_row"], recipe["machine_headers"]),
            (packing, recipe["packing_header_row"], recipe["packing_headers"])):
        if [sheet.cell(row, c).value for c in range(1, len(headers) + 1)] != headers:
            return None

    def value(sheet, cell):
        return sheet.cell(*coordinate_to_tuple(cell)).value

    label, separator, number = str(value(invoice, recipe["invoice_number"])).split("\n")[0].partition(":")
    if not separator or label.strip().upper() != "INVOICE NO." or not number.strip():
        return None
    number = number.strip()
    serial = value(invoice, recipe["invoice_fields"]["loader"])
    mso = value(invoice, recipe["invoice_fields"]["mso"])
    net = to_decimal(value(packing, recipe["weight_fields"]["net"]))
    gross = to_decimal(value(packing, recipe["weight_fields"]["gross"]))
    total = recipe["packing_total_row"]
    machine_end = str(invoice.cell(recipe["machine_header_row"] + 2, 1).value or "")
    if (not serial or not mso or not machine_end.startswith("MANUFACTURE DATE")
            or to_decimal(value(invoice, recipe["invoice_qty"])) != 1
            or to_decimal(value(packing, recipe["weight_fields"]["qty"])) != 1
            or packing.cell(total, 1).value != "TOTAL" or to_decimal(packing.cell(total, 3).value) != 1
            or net is None or gross is None or net <= 0 or gross < net
            or net != to_decimal(packing.cell(total, 4).value)
            or gross != to_decimal(packing.cell(total, 5).value)):
        return None

    matches = []
    columns = recipe["mail_fields"]
    for file, tables in mail_tables.items():
        for index, table in enumerate(tables):
            if not table or table[0] != recipe["mail_headers"]:
                continue
            for row_number, row in enumerate(table[1:], 2):
                if len(row) < len(table[0]):
                    continue
                if (row[columns["invoice_no"] - 1], row[columns["serial_number"] - 1],
                    row[columns["mso"] - 1]) == (number, serial, mso):
                    matches.append((file, index, row_number))
    if len(matches) != 1:
        return None
    mail_file, table_index, row_number = matches[0]

    def reference(sheet, cell):
        return {"source": dict(type="workbook", file=filename, sheet=sheet, cell=cell)}

    fields = {key: reference(invoice_name, cell) for key, cell in recipe["invoice_fields"].items()}
    mail = {key: {"source": dict(type="mail_html", file=mail_file, table=table_index,
                                 row=row_number, column=column)} for key, column in columns.items()}
    weights = {key: reference(packing_name, cell) for key, cell in recipe["weight_fields"].items()}
    weights["msos"] = [fields["mso"]]
    return dict(version=1, kind="machine", invoice_no=reference(invoice_name, recipe["invoice_number"]),
                destination_answer=answer_id, records=[dict(invoice_fields=fields, mail_fields=mail)],
                weight_groups=[weights])


def _merged_price_rows(invoice, supplement, first, last):
    """True when the hidden sheet already merged customs into 2-dp final prices."""
    if any(str(cell.value or "").strip().upper().startswith(
            ("APPLY TO CUTOMS", "APPLY TO CUSTOMS")) for cell in supplement["A"]):
        return False
    total_label = str(supplement[f"A{last + 1}"].value or "").strip().upper()
    if not total_label.startswith("TOTAL AMOUNT"):
        return False
    visible_total = _2dp(invoice[f"J{last + 2}"].value)
    merged_total = _2dp(supplement[f"J{last + 1}"].value)
    if visible_total is None or merged_total is None or abs(visible_total - merged_total) >= Decimal("0.005"):
        return False
    return all(
        supplement[f"D{row}"].value == invoice[f"D{row}"].value
        and _2dp(supplement[f"H{row}"].value) == _2dp(invoice[f"H{row}"].value)
        and to_decimal(supplement[f"I{row}"].value) is not None
        and to_decimal(supplement[f"J{row}"].value) is not None
        for row in range(first, last + 1))


def _fallback_price_adjustments(invoice, rows, invoice_total_cell):
    """Keep visible O-column 2-dp prices and nudge by ±0.01 to match invoice total.

    Returns None when the invoice total or any detail price/quantity is missing
    or non-positive, so callers can reject cleanly instead of raising TypeError.
    """
    target_total = _2dp(invoice[invoice_total_cell].value)
    prices = {row: _2dp(invoice[f"O{row}"].value) for row in rows}
    raw_quantities = {row: to_decimal(invoice[f"H{row}"].value) for row in rows}
    if (target_total is None or any(price is None for price in prices.values())
            or any(qty is None or qty <= 0 for qty in raw_quantities.values())):
        return None
    quantities = {row: int(qty) for row, qty in raw_quantities.items()}
    target_cents = int((target_total * 100).to_integral_value())
    residual = target_cents - sum(quantities[row] * int(prices[row] * 100) for row in rows)
    # 优先调整末行；除不尽时按数量从小到大用 ±1 美分单价逐步收敛
    ordered = [rows[-1]] + sorted(rows[:-1], key=lambda row: quantities[row])
    adjustments = {row: 0 for row in rows}
    for row in ordered:
        qty = quantities[row]
        if not residual or qty <= 0:
            continue
        if residual % qty == 0:
            step = residual // qty
            if prices[row] + Decimal(step) / 100 > 0:
                adjustments[row] += step
                prices[row] += Decimal(step) / 100
                residual = 0
                break
        step = int(round(Decimal(residual) / Decimal(qty)))
        if step and prices[row] + Decimal(step) / 100 > 0:
            adjustments[row] += step
            prices[row] += Decimal(step) / 100
            residual -= step * qty
    return {row: (prices[row], adjustments[row]) for row in rows}


def read_parts_recipe(recipe, workbooks, *, answer_id):
    """Match the known dual-invoice Care Kit layout, using this ticket's cells."""
    if len(workbooks) != 1:
        return None
    filename, workbook = next(iter(workbooks.items()))
    roles = {role: recipe[role + "_sheet"] for role in ("invoice", "supplement", "packing")}
    if not set(roles.values()).issubset(workbook.sheetnames):
        return None

    def value(role, address):
        return workbook[roles[role]].cell(*coordinate_to_tuple(address)).value

    for role, headers in recipe["headers"].items():
        if any(value(role, address) != expected for address, expected in headers.items()):
            return None
    number = recipe["invoice_number"]
    header = value("invoice", number)
    if not isinstance(header, str) or not header.startswith("INVOICE NO.:"):
        return None
    if value("supplement", number) != header:
        return None

    def reference(role, cell):
        return {"source": dict(type="workbook", file=filename, sheet=roles[role], cell=cell)}

    packing = workbook[roles["packing"]]
    totals = [row for row in range(9, packing.max_row + 1)
              if value("packing", f"A{row}") == "TOTAL"
              and value("packing", f"I{row}") == "PACKAGES"]
    if len(totals) != 1:
        return None
    total = totals[0]
    invoice, supplement = workbook[roles["invoice"]], workbook[roles["supplement"]]
    coverage = dict(recipe["coverage"])
    first, last = coverage["first"], coverage["last"]
    merged = _merged_price_rows(invoice, supplement, first, last)
    price_role = "supplement" if merged else "invoice"
    price_col = "I" if merged else "O"
    if merged:
        coverage["amount_column"] = "J"
        coverage["total_cell"] = f"J{last + 1}"
    fallback = {} if merged else _fallback_price_adjustments(
        invoice, range(first, last + 1), recipe["invoice_total_cell"])
    if fallback is None:
        return None
    records = []
    for row in range(first, last + 1):
        key_cell = f"{coverage['key_column']}{row}"
        code = value("invoice", key_cell)
        if not code or value("supplement", key_cell) != code:
            return None
        fields = {key: reference("supplement" if merged else role, f"{column}{row}")
                  for role in ("invoice", "supplement")
                  for key, column in recipe[role + "_columns"].items()
                  if key != "unit_price"}
        if merged:
            fields["unit_price"] = reference(price_role, f"{price_col}{row}")
            fields["unit_price"]["round_dp"] = 2
            fields["unit_price"]["value"] = str(_2dp(value(price_role, f"{price_col}{row}")))
        else:
            price, adjust = fallback[row]
            fields["unit_price"] = reference(price_role, f"{price_col}{row}")
            fields["unit_price"]["round_dp"] = 2
            fields["unit_price"]["value"] = str(price)
            if adjust:
                fields["unit_price"]["adjust_cents"] = adjust
        records.append(dict(row=row, fields=fields))
    return dict(version=1, kind="parts", invoice_no=reference("invoice", number),
                destination_answer=answer_id, records=records, coverage=coverage,
                gross_weight=reference("packing", f"K{total}"),
                packages=reference("packing", f"H{total}"),
                invoice_total_cell=recipe["invoice_total_cell"])


def read_recipe(path, workbooks, mail_tables, *, answer_id):
    recipe = json.loads(Path(path).read_text(encoding="utf-8"))
    if recipe["version"] != 1:
        raise ValueError("不支持的读取配方版本")
    if recipe["kind"] == "parts":
        return read_parts_recipe(recipe, workbooks, answer_id=answer_id)
    if recipe["kind"] == "machine":
        return read_machine_recipe(recipe, workbooks, mail_tables, answer_id=answer_id)
    raise ValueError("不支持的读取配方类型")
