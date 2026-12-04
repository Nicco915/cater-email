"""Read source cells and reconcile the detail lines of a parts invoice."""
from decimal import Decimal, ROUND_HALF_UP

from openpyxl.utils.cell import coordinate_to_tuple

from cater.core.numbertext import to_decimal


def check_invoice_lines(sheet, lines, *, first, last, key_column, total_cell):
    """Check one declared invoice region. Return all discrepancies before writing."""
    errors = []
    expected = {r for r in range(first, last + 1)
                if sheet.cell(*coordinate_to_tuple(f"{key_column}{r}")).value not in (None, "")}
    seen = set()
    total = Decimal(0)
    for line in lines:
        row = line["row"]
        if row in seen:
            errors.append(f"duplicate row {row}")
        seen.add(row)
        for field in ("part_code", "qty", "unit_price", "amount"):
            entry = line[field]
            cell = sheet.cell(*coordinate_to_tuple(entry["cell"]))
            if coordinate_to_tuple(cell.coordinate)[0] != row:
                errors.append(f"{field}: wrong row {cell.coordinate}")
            if field == "part_code":
                equal = (cell.coordinate == f"{key_column}{row}" and
                         str(cell.value).strip() == str(entry["value"]).strip())
            else:
                value = to_decimal(entry["value"])
                equal = value is not None and value == to_decimal(cell.value)
            if not equal:
                errors.append(f"{field}: source mismatch at {cell.coordinate}")
        qty, price, amount = (to_decimal(line[k]["value"])
                              for k in ("qty", "unit_price", "amount"))
        if None in (qty, price, amount):
            errors.append(f"invalid number at row {row}")
        else:
            cents = Decimal("0.01")
            if (qty * price).quantize(cents, ROUND_HALF_UP) != amount.quantize(cents, ROUND_HALF_UP):
                errors.append(f"amount mismatch at row {row}")
            total += amount
    if seen != expected:
        errors.append(f"coverage mismatch: {sorted(seen ^ expected)}")
    expected_total = to_decimal(sheet.cell(*coordinate_to_tuple(total_cell)).value)
    if expected_total is None or abs(expected_total - total) >= Decimal("0.005"):
        errors.append(f"total mismatch at {total_cell}")
    return errors


def invoice_difference(ticket, final_total, invoice_total, confirmations):
    """Return an unresolved discrepancy, or None. Confirmations are task-log events."""
    final = to_decimal(final_total)
    invoice = to_decimal(invoice_total)
    if final is None or invoice is None:
        raise ValueError("两个金额均须来自已核对的来源")
    cents = Decimal("0.01")
    final = final.quantize(cents, ROUND_HALF_UP)
    invoice = invoice.quantize(cents, ROUND_HALF_UP)
    if final == invoice:
        return None
    pending = dict(ticket=ticket, currency="USD", final_total=str(final),
                   invoice_total=str(invoice), difference=str(final - invoice))
    for event in confirmations:
        if (event.get("type") == "invoice_difference_confirmed"
                and event.get("channel") == "feishu"
                and event.get("reply_id")
                and all(event.get(key) == value for key, value in pending.items())):
            return None
    return pending
