"""Convert a recognized single-machine template into the normal Lite standard."""
import json
from pathlib import Path

from openpyxl.utils.cell import coordinate_to_tuple

from cater.core.numbertext import to_decimal


def read_machine_recipe(path, workbooks, mail_tables, *, answer_id):
    """Return a fresh standard only on an unambiguous structural and identity match."""
    recipe = json.loads(Path(path).read_text(encoding="utf-8"))
    if recipe["version"] != 1 or recipe["kind"] != "machine":
        raise ValueError("读取配方须为 v1 整机配置")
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
