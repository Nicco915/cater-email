"""Offline M1 replay. Source locations are hand selected, expected values come from golden files."""
from decimal import Decimal
from pathlib import Path

from bs4 import BeautifulSoup
from openpyxl import load_workbook

from cater.core.api import process_standard, import_machine_reference
from cater.core.models import FieldValue, PartRecord, Source, WeightGroup
from cater.core.parsing.mail_html import MailRow
from cater.core.parsing.machine_wb import MachineRow, MachineWorkbookResult
from cater.core.parsing.parts import PartsParseResult
from cater.lite.checker import invoice_difference
from cater.lite.standard import process_parts_standard
from lite_baseline import cells


def workbook_value(path, sheet, coordinate):
    cell = sheet[coordinate]
    return FieldValue(cell.value, cell.value, Source(
        type="workbook", filename=path.name, sheet=sheet.title, cell=coordinate))


def invoice_number(cell):
    return cell.value.splitlines()[0].split(":", 1)[1].strip()


def compare(actual, golden):
    left, right = cells(actual), cells(golden, read_only=False)
    assert left.keys() == right.keys()
    for sheet in left:
        diffs = [key for key in left[sheet].keys() | right[sheet].keys()
                 if left[sheet].get(key) != right[sheet].get(key)]
        assert not diffs, [(sheet, k, left[sheet].get(k), right[sheet].get(k)) for k in diffs[:10]]


def test_qm30_workbook(tmp_path):
    source = next(Path("input/邮件研究").glob("*/1435/*_QM30_*.xlsx"))
    book = load_workbook(source, data_only=True)
    try:
        invoice, supplement, packing = (book[k] for k in ("Invoice ", "Invoice  (2)", "Packing list"))
        parsed = PartsParseResult()
        for row in range(12, 27):
            fields = {}
            for name, column in dict(part_code="D", coo="C", qty="H", unit_price="O",
                                     net_weight="L", hs_code="M", product_name="N", spec="O").items():
                sheet = supplement if name in ("hs_code", "product_name", "spec") else invoice
                fields[name] = workbook_value(source, sheet, f"{column}{row}")
            parsed.records.append(PartRecord(fields["part_code"].value, fields, row))
        gross = workbook_value(source, packing, "K26")
        packages = workbook_value(source, packing, "H26")
        number = workbook_value(source, invoice, "G6")
        parsed.gross_weight, parsed.gross_source = gross.value, gross.source
        parsed.packages, parsed.packages_source = packages.value, packages.source
        parsed.invoice_no, parsed.invoice_source = invoice_number(number), number.source
        def run(confirmations=()):
            return process_parts_standard(
                "QM30", parsed, {"alpha3": "ARE"}, str(tmp_path), invoice=invoice,
                coverage=dict(first=12, last=26, key_column="D", amount_column="P", total_cell="P28"),
                invoice_total_cell="J28", confirmations=confirmations)

        assert run()["issues"][0]["code"] == "INVOICE_DIFFERENCE"
        pending = invoice_difference(parsed.invoice_no, invoice["P28"].value, invoice["J28"].value, [])
        event = dict(pending, type="invoice_difference_confirmed",
                     channel="feishu", reply_id="historical-QM30-fixture")
        record = parsed.records.pop()
        assert run([event])["issues"][0]["code"] == "STANDARD_CHECK"
        parsed.records.append(record)
        qty = record.fields.pop("qty")
        assert run([event])["issues"][0]["code"] == "MISSING_SOURCE"
        record.fields["qty"] = qty
        assert not list(tmp_path.iterdir())
        result = run([event])
    finally:
        book.close()
    assert result["status"] == "ready", result["issues"]
    compare(result["artifacts"][0]["path"], next(Path("output/配件").glob("Agent最小测试*/QM30/*.xlsx")))


def test_machine_workbooks(tmp_path):
    source = next(Path("input/邮件研究").glob("*/1433/*CQLMIT261026M-1--*.xlsx"))
    book = load_workbook(source, data_only=True)
    try:
        invoice, packing = book["Invoice"], book["Packing list"]
        mso = workbook_value(source, invoice, "F19")
        machine = MachineRow(mso.value, *(invoice[f"{c}19"].value for c in "BCDE"), mso.source)
        qty, net, gross = [workbook_value(source, packing, f"{c}9") for c in "CDE"]
        weight = WeightGroup([mso.value], qty.value, Decimal(str(net.value)), Decimal(str(gross.value)),
                             net.source, qty.source, net.source, gross.source)
        number = workbook_value(source, invoice, "E6")
        parsed = MachineWorkbookResult(invoice_rows=[machine], weight_groups=[weight],
                                       invoice_no=invoice_number(number), invoice_source=number.source)
    finally:
        book.close()
    html = source.parent / "body_4.html"
    table = BeautifulSoup(html.read_bytes().decode("utf-8"), "lxml").table
    rows = table.find_all("tr")
    values = [c.get_text(strip=True) for c in rows[1].find_all(["td", "th"])]
    assert values[8] == parsed.invoice_no and values[11] == machine.mso
    columns = dict(order=1, dealer_code=2, material=5, serial_number=6,
                   total_sales_price=7, mso=11, dealer_order=12)
    mail = MailRow({key: values[idx] for key, idx in columns.items()},
                   Source(type="mail_html", filename=html.name, table_index=0, row=2))
    refs = import_machine_reference(str(next(Path("database").glob("*.xlsx"))))
    result = process_standard(parsed.invoice_no, "machine", parsed,
                              {"name": "哈萨克斯坦", "alpha3": "KAZ"}, str(tmp_path),
                              references={"machines": refs}, mail_rows=[mail])
    assert result["status"] == "ready", result["issues"]
    golden = next(Path("output/整机").glob("Agent最小测试*/CQLMIT261026M-1"))
    for artifact in result["artifacts"]:
        compare(artifact["path"], golden / artifact["filename"])
