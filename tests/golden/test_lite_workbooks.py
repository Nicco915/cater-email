"""Offline M1 replay. Source locations are hand selected, expected values come from golden files."""
import json
from pathlib import Path

from bs4 import BeautifulSoup
from openpyxl import load_workbook
import pytest

from cater.core.api import import_machine_reference
from cater.lite.checker import invoice_difference
from cater.lite.standard import run_standard
from lite_baseline import cells


def workbook_entry(path, sheet, coordinate):
    return {"value": sheet[coordinate].value, "source": {
        "type": "workbook", "file": path.name, "sheet": sheet.title, "cell": coordinate}}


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
        records = []
        for row in range(12, 27):
            fields = {}
            for name, column in dict(part_code="D", coo="C", qty="H", unit_price="I",
                                     net_weight="L", hs_code="M", product_name="N", spec="O").items():
                sheet = supplement
                if name == "unit_price":
                    from decimal import Decimal, ROUND_HALF_UP
                    rounded = Decimal(str(sheet[f"{column}{row}"].value)).quantize(
                        Decimal("0.01"), ROUND_HALF_UP)
                    fields[name] = {"value": str(rounded), "round_dp": 2, "source": {
                        "type": "workbook", "file": source.name,
                        "sheet": sheet.title, "cell": f"{column}{row}"}}
                else:
                    fields[name] = workbook_entry(source, sheet, f"{column}{row}")
            records.append({"row": row, "fields": fields})
        document = dict(version=1, kind="parts", records=records, destination_answer="destination",
                        invoice_no=workbook_entry(source, invoice, "G6"),
                        gross_weight=workbook_entry(source, packing, "K26"),
                        packages=workbook_entry(source, packing, "H26"), invoice_total_cell="J28",
                        coverage=dict(first=12, last=26, key_column="D", amount_column="J", total_cell="J27"))
        payload = tmp_path / "parts-standard.json"

        def run(confirmations=()):
            payload.write_text(json.dumps(document), encoding="utf-8")
            return run_standard(payload, {source.name: book}, str(tmp_path),
                                answers={"destination": {"alpha3": "ARE"}}, confirmations=confirmations)

        original_header = document["invoice_no"]
        document["invoice_no"] = workbook_entry(source, supplement, "G6")
        with pytest.raises(ValueError, match="有费用分摊"):
            run()
        document["invoice_no"] = original_header
        original_spec = records[0]["fields"]["spec"]
        records[0]["fields"]["spec"] = workbook_entry(source, invoice, "S12")
        with pytest.raises(ValueError, match="申报要素须取"):
            run()
        records[0]["fields"]["spec"] = original_spec
        original_price = records[0]["fields"]["unit_price"].copy()
        records[0]["fields"]["unit_price"]["value"] = "999.99"
        with pytest.raises(ValueError, match="两位小数申报口径不符"):
            run()
        records[0]["fields"]["unit_price"] = original_price
        assert run()["status"] == "ready"
        for artifact in tmp_path.glob("*.xlsx"):
            artifact.unlink()  # 清除首次成功产物，验证后续失败不写出半成品
        record = records.pop()
        assert run()["issues"][0]["code"] == "STANDARD_CHECK"
        records.append(record)
        qty = record["fields"]["qty"]
        actual = qty["value"]
        qty["value"] = -1
        with pytest.raises(ValueError, match="与原件不符"):
            run()
        qty["value"] = actual
        assert not list(tmp_path.glob("*.xlsx"))
        result = run()
    finally:
        book.close()
    assert result["status"] == "ready", result["issues"]
    assert result["issues"] == []
    # 除末行两位小数单价（148.98 → 148.91）外，其余单元格与历史黄金表一致
    out_wb = load_workbook(result["artifacts"][0]["path"])
    golden_wb = load_workbook(
        next(Path("output/配件").glob("Agent最小测试*/QM30/*.xlsx")), data_only=False)
    out_ws, gold_ws = out_wb["导入模板"], golden_wb["导入模板"]
    out_ws["H20"] = gold_ws["H20"].value = 148.98
    out_wb.save(tmp_path / "normalized.xlsx")
    golden_wb.save(tmp_path / "golden-normalized.xlsx")
    compare(tmp_path / "normalized.xlsx", tmp_path / "golden-normalized.xlsx")


def test_machine_workbooks(tmp_path):
    source = next(Path("input/邮件研究").glob("*/1433/*CQLMIT261026M-1--*.xlsx"))
    html = source.parent / "body_4.html"
    soup = BeautifulSoup(html.read_text(encoding="utf-8"), "lxml")
    tables = [[[cell.get_text(strip=True) for cell in row.find_all(["td", "th"])]
               for row in table.find_all("tr")] for table in soup.find_all("table")]
    columns = dict(order=1, dealer_code=2, material=5, serial_number=6,
                   total_sales_price=7, invoice_no=8, mso=11, dealer_order=12)
    mail_fields = {key: {"value": tables[0][1][idx], "source": {
        "type": "mail_html", "file": html.name, "table": 0, "row": 2, "column": idx + 1}}
        for key, idx in columns.items()}
    book = load_workbook(source, data_only=True)
    try:
        invoice, packing = book["Invoice"], book["Packing list"]
        fields = {key: workbook_entry(source, invoice, f"{column}19")
                  for key, column in dict(mso="F", model="B", loader="C", pin="D", engine="E").items()}
        weight = {key: workbook_entry(source, packing, f"{column}9")
                  for key, column in dict(qty="C", net="D", gross="E").items()}
        weight["msos"] = [fields["mso"]]
        payload = tmp_path / "machine-standard.json"
        document = dict(version=1, kind="machine", records=[
            dict(invoice_fields=fields, mail_fields=mail_fields)], weight_groups=[weight],
            invoice_no=workbook_entry(source, invoice, "E6"), destination_answer="destination")
        refs = import_machine_reference(str(next(Path("database").glob("*.xlsx"))))

        def run():
            payload.write_text(json.dumps(document), encoding="utf-8")
            return run_standard(payload, {source.name: book}, str(tmp_path),
                                mail_tables={html.name: tables}, references={"machines": refs},
                                answers={"destination": {"name": "哈萨克斯坦", "alpha3": "KAZ"}})

        actual = mail_fields["mso"]["value"]
        mail_fields["mso"]["value"] = "different-mso"
        with pytest.raises(ValueError, match="与原件不符"):
            run()
        assert not list(tmp_path.glob("*.xlsx"))
        mail_fields["mso"]["value"] = actual
        result = run()
        if result["status"] == "ready":
            fields.pop("mso")
            mail_fields.pop("invoice_no")
            weight["msos"] = [mail_fields["mso"]]
            serial_only = run()
            assert serial_only["status"] == "ready", serial_only["issues"]
            assert serial_only["content_hash"] == result["content_hash"]
    finally:
        book.close()
    assert result["status"] == "ready", result["issues"]
    golden = next(Path("output/整机").glob("Agent最小测试*/CQLMIT261026M-1"))
    for artifact in result["artifacts"]:
        compare(artifact["path"], golden / artifact["filename"])
