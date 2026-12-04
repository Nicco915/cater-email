"""Validate a sourced parts standard before calling the core writer."""
from openpyxl.utils.cell import coordinate_to_tuple

from cater.core.api import process_standard
from cater.core.models import Issue

from .checker import check_invoice_lines, invoice_difference


def process_parts_standard(task_id, parsed, destination, output_dir, *, invoice,
                           coverage, invoice_total_cell, confirmations=()):
    """Use the same records for checking and output.

    Confirmations come from the task log. Coverage and total locations describe
    the invoice region selected for the ticket.
    """
    lines = []
    issues = []
    amount_column = coverage["amount_column"]
    for record in parsed.records:
        line = {"row": record.row_index}
        for name in ("part_code", "qty", "unit_price"):
            field = record.fields.get(name)
            source = field.source if field else None
            if not source or source.sheet != invoice.title or not source.cell:
                issues.append(Issue(code="MISSING_SOURCE", field=name,
                                    record_key=record.part_code, message="缺少发票单元格来源"))
                continue
            line[name] = {"cell": source.cell,
                          "value": record.part_code if name == "part_code" else field.value}
        amount = invoice.cell(*coordinate_to_tuple(f"{amount_column}{record.row_index}"))
        line["amount"] = {"cell": amount.coordinate, "value": amount.value}
        lines.append(line)
    if not issues:
        options = {key: coverage[key] for key in ("first", "last", "key_column", "total_cell")}
        issues.extend(Issue(code="STANDARD_CHECK", message=error)
                      for error in check_invoice_lines(invoice, lines, **options))
    if not issues:
        try:
            pending = invoice_difference(parsed.invoice_no, invoice.cell(*coordinate_to_tuple(coverage["total_cell"])).value,
                                         invoice.cell(*coordinate_to_tuple(invoice_total_cell)).value, confirmations)
        except ValueError as exc:
            issues.append(Issue(code="MISSING_TOTAL", message=str(exc)))
        else:
            if pending:
                issues.append(Issue(code="INVOICE_DIFFERENCE", message=str(pending)))
    return process_standard(task_id, "parts", parsed, destination, output_dir, issues=issues)


def load_standard(path):
    """Load a versioned standard document from UTF-8 JSON."""
    import json
    from pathlib import Path

    document = json.loads(Path(path).read_text(encoding="utf-8"))
    if (not isinstance(document, dict) or document.get("version") != 1
            or document.get("kind") not in ("parts", "machine")):
        raise ValueError("标准件须声明 version=1 及有效的 kind")
    return document


def read_source_value(entry, workbooks, mail_tables=None):
    """Verify a declared scalar against sources opened by the current task.

    Workbook keys and mail keys are task-local names. Mail positions use
    one-based rows and columns and a zero-based table index.
    """
    from cater.core.models import FieldValue, Source
    from cater.core.numbertext import to_decimal

    source = entry["source"]
    filename = source["file"]
    value = entry.get("value")
    if source["type"] == "workbook":
        sheet, cell = source["sheet"], source["cell"]
        row, column = coordinate_to_tuple(cell)
        actual = workbooks[filename][sheet].cell(row, column).value
        location = Source(type="workbook", filename=filename, sheet=sheet, cell=cell)
    elif source["type"] == "mail_html":
        table, row, column = (int(source[key]) for key in ("table", "row", "column"))
        if table < 0 or row < 1 or column < 1:
            raise ValueError("邮件表格位置超出范围")
        actual = (mail_tables or {})[filename][table][row - 1][column - 1]
        location = Source(type="mail_html", filename=filename, table_index=table,
                          row=row, detail=f"column={column}")
    else:
        raise ValueError("未知标准件来源类型")

    if isinstance(actual, (int, float)) and not isinstance(actual, bool):
        expected = to_decimal(value)
        matched = expected is not None and expected.is_finite() and expected == to_decimal(actual)
    else:
        matched = isinstance(value, str) and isinstance(actual, str) and value.strip() == actual.strip()
    if ("value" in entry and not matched) or actual in (None, ""):
        raise ValueError(f"标准件值与原件不符：{location.to_dict()}")
    return FieldValue(actual, actual, location)


def run_standard(path, workbooks, output_dir, *, mail_tables=None, references=None,
                 answers=None, confirmations=()):
    """Resolve a JSON ticket against task-local sources and write via the core."""
    from cater.core.models import PartRecord, WeightGroup
    from cater.core.numbertext import to_decimal
    from cater.core.parsing.machine_wb import MachineRow, MachineWorkbookResult
    from cater.core.parsing.mail_html import MailRow
    from cater.core.parsing.parts import PartsParseResult

    document = load_standard(path)

    def verify(entry):
        return read_source_value(entry, workbooks, mail_tables)

    header = verify(document["invoice_no"])
    label, sep, invoice_no = str(header.value).splitlines()[0].partition(":")
    if header.source.type != "workbook" or not sep or label.strip().upper() != "INVOICE NO." or not invoice_no.strip():
        raise ValueError("发票号来源缺少 INVOICE NO. 标记")
    invoice_no = invoice_no.strip()
    answer_id = document["destination_answer"]
    destination = (answers or {}).get(answer_id)
    if not destination:
        raise ValueError("缺少目的国答复")
    if document["kind"] == "parts":
        gross, packages = (verify(document[key]) for key in ("gross_weight", "packages"))
        parsed = PartsParseResult(invoice_no=invoice_no, invoice_source=header.source,
                                  gross_weight=gross.value, gross_source=gross.source,
                                  packages=packages.value, packages_source=packages.source)
        for record in document["records"]:
            fields = {name: verify(entry) for name, entry in record["fields"].items()}
            if any(fields[name].source.filename != header.source.filename
                   for name in ("part_code", "qty", "unit_price")):
                raise ValueError("配件明细须引用本票发票工作簿")
            parsed.records.append(PartRecord(fields["part_code"].value, fields, record["row"]))
        return process_parts_standard(
            invoice_no, parsed, destination, output_dir,
            invoice=workbooks[header.source.filename][header.source.sheet],
            coverage=document["coverage"], invoice_total_cell=document["invoice_total_cell"],
            confirmations=confirmations)

    parsed = MachineWorkbookResult(invoice_no=invoice_no, invoice_source=header.source)
    mail_rows = []
    for record in document["records"]:
        cells = {name: verify(entry) for name, entry in record["invoice_fields"].items()}
        mail = {name: verify(entry) for name, entry in record["mail_fields"].items()}
        if mail["invoice_no"].value != invoice_no or mail["mso"].value != cells["mso"].value:
            raise ValueError(
                f"邮件发票号 {mail['invoice_no'].value!r}、MSO {mail['mso'].value!r} "
                f"须与工作簿 {invoice_no!r}、{cells['mso'].value!r} 对应。检查邮件行列均从 1 开始。")
        if len({(f.source.filename, f.source.table_index, f.source.row)
                for f in mail.values()}) != 1:
            raise ValueError("整机邮件字段须来自同一行")
        if any(field.source.type != "workbook" or field.source.filename != header.source.filename
               for field in cells.values()):
            raise ValueError("整机发票字段须引用本票工作簿")
        mso = cells["mso"].value
        parsed.invoice_rows.append(MachineRow(
            mso, *(cells[key].value for key in ("model", "loader", "pin", "engine")),
            cells["mso"].source))
        mail_rows.append(MailRow({name: field.value for name, field in mail.items()},
                                 mail["mso"].source))
    for group in document["weight_groups"]:
        qty, net, gross = (verify(group[key]) for key in ("qty", "net", "gross"))
        msos = [verify(entry).value for entry in group["msos"]]
        count = to_decimal(qty.value)
        if not count or count != len(set(msos)) or len(msos) != len(set(msos)):
            raise ValueError("重量组数量与 MSO 清单不一致")
        parsed.weight_groups.append(WeightGroup(
            msos, int(count), to_decimal(net.value), to_decimal(gross.value),
            net.source, qty.source, net.source, gross.source))
    if {row.mso for row in parsed.invoice_rows} != {
            mso for group in parsed.weight_groups for mso in group.msos}:
        raise ValueError("重量组未覆盖全部整机记录")
    return process_standard(invoice_no, "machine", parsed, destination, output_dir,
                            references=references, mail_rows=mail_rows)
