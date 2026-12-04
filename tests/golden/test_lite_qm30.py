from pathlib import Path

from openpyxl import load_workbook

from cater.lite.checker import check_invoice_lines


def test_qm30_final_amount_and_source_checks():
    path = next(Path("input/邮件研究").glob("*/1435/*_QM30_*.xlsx"))
    book = load_workbook(path, data_only=True)
    try:
        sheet = book["Invoice "]
        lines = []
        for row in range(12, 27):
            line = {"row": row}
            for field, column in dict(part_code="D", qty="H", unit_price="O", amount="P").items():
                cell = sheet[f"{column}{row}"]
                line[field] = {"value": cell.value, "cell": cell.coordinate}
            lines.append(line)

        def check(records, anchor="P28"):
            return check_invoice_lines(sheet, records, first=12, last=26,
                                       key_column="D", total_cell=anchor)

        assert check(lines) == []
        assert check(lines, "J28")
        assert check(lines[1:])
        assert check(lines + lines[:1])
        lines[0]["qty"]["value"] += 1
        assert check(lines)
    finally:
        book.close()


def test_invoice_difference_requires_matching_ticket_and_amounts():
    from cater.lite.checker import invoice_difference

    ticket = "CQLALB261103KHCB"
    pending = invoice_difference(ticket, "8289.96", "8289.14", [])
    assert pending["difference"] == "0.82"
    event = dict(pending, type="invoice_difference_confirmed", channel="feishu", reply_id="Q3-reply")
    assert invoice_difference(ticket, "8289.96", "8289.14", [event]) is None
    assert invoice_difference("another-ticket", "8289.96", "8289.14", [event])
    assert invoice_difference(ticket, "8290.96", "8290.14", [event])
    assert invoice_difference(ticket, "8289.14", "8289.14", []) is None
