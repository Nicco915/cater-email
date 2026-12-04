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
