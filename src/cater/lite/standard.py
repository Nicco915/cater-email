"""Validate a sourced parts standard before calling the core writer."""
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
        amount = invoice[f"{amount_column}{record.row_index}"]
        line["amount"] = {"cell": amount.coordinate, "value": amount.value}
        lines.append(line)
    if not issues:
        options = {key: coverage[key] for key in ("first", "last", "key_column", "total_cell")}
        issues.extend(Issue(code="STANDARD_CHECK", message=error)
                      for error in check_invoice_lines(invoice, lines, **options))
    if not issues:
        try:
            pending = invoice_difference(parsed.invoice_no, invoice[coverage["total_cell"]].value,
                                         invoice[invoice_total_cell].value, confirmations)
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
    value = entry["value"]
    if source["type"] == "workbook":
        sheet, cell = source["sheet"], source["cell"]
        actual = workbooks[filename][sheet][cell].value
        location = Source(type="workbook", filename=filename, sheet=sheet, cell=cell)
    elif source["type"] == "mail_html":
        table, row, column = (source[key] for key in ("table", "row", "column"))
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
    if not matched:
        raise ValueError(f"标准件值与原件不符：{location.to_dict()}")
    return FieldValue(actual, actual, location)
