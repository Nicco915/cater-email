"""Validate a sourced parts standard before calling the core writer."""
import re
from decimal import Decimal, ROUND_HALF_UP

from openpyxl.utils.cell import coordinate_to_tuple

from cater.core.api import process_standard
from cater.core.models import Issue
from cater.core.numbertext import to_decimal

from .checker import check_invoice_lines, invoice_difference
from .recipes import _fallback_price_adjustments, _merged_price_rows

CENT = Decimal("0.01")
# 两位小数申报单价乘回数量后的最大允许舍入残差（美元）
MAX_2DP_TOTAL_RESIDUAL = Decimal("0.05")
_UNIT_QTY_RE = re.compile(
    r"^\s*(\d+)\s*(?:UNITS?|SETS?|PKGS?|PACKAGES?|台|件|箱)\s*$", re.I)


def _machine_qty(value):
    """Parse a machine weight-group quantity, allowing a trailing unit word (e.g. '2 UNITS')."""
    count = to_decimal(value)
    if count is not None:
        return count
    if isinstance(value, str):
        match = _UNIT_QTY_RE.match(value)
        if match:
            return Decimal(match.group(1))
    return None


class StandardRejected(ValueError):
    """A submitted standard document failed verification deterministically.

    Unlike a transient processing error, re-running the same ticket against
    the same sources fails identically, so callers must freeze the ticket
    with the reason instead of retrying it every cycle. Subclasses
    ``ValueError`` for backwards compatibility with existing callers.
    """

    def __init__(self, message, *, code=None, field=None, source=None, observed=None):
        super().__init__(message)
        self.code = code
        self.field = field
        self.source = source
        self.observed = observed


class StandardCheckFailed(ValueError):
    """Deterministic check failure carrying field, source location and kernel observation."""

    def __init__(self, code, field, message, *, source=None, observed=None):
        super().__init__(message)
        self.code = code
        self.field = field
        self.source = source
        self.observed = observed


def process_parts_standard(task_id, parsed, destination, output_dir, *, invoice,
                           coverage, invoice_total_cell, confirmations=(),
                           detail_sheet=None, allow_rounding_residual=False):
    """Use the same records for checking and output.

    Confirmations come from the task log. Coverage and total locations describe
    the invoice region selected for the ticket. When ``allow_rounding_residual``
    is set (Care Kit 2-decimal declaration), line amounts are recomputed from
    ``qty * unit_price`` and a cent-level residual against the visible invoice
    total is accepted without parking on ``INVOICE_DIFFERENCE``.
    """
    detail_sheet = detail_sheet or invoice
    lines = []
    issues = []
    pending = None
    declared_total = Decimal(0)
    amount_column = coverage["amount_column"]
    for record in parsed.records:
        line = {"row": record.row_index}
        for name in ("part_code", "qty", "unit_price"):
            field = record.fields.get(name)
            source = field.source if field else None
            if not source or source.sheet != detail_sheet.title or not source.cell:
                issues.append(Issue(code="MISSING_SOURCE", field=name,
                                    record_key=record.part_code, message="缺少发票单元格来源"))
                continue
            value = record.part_code if name == "part_code" else field.value
            if allow_rounding_residual and name == "unit_price":
                # Check original line arithmetic independently of the declaration.
                value = detail_sheet.cell(*coordinate_to_tuple(source.cell)).value
            line[name] = {"cell": source.cell, "value": value}
        source_amount = detail_sheet.cell(*coordinate_to_tuple(f"{amount_column}{record.row_index}"))
        line["amount"] = {"cell": source_amount.coordinate, "value": source_amount.value}
        if allow_rounding_residual and {"qty", "unit_price"} <= line.keys():
            qty = to_decimal(line["qty"]["value"])
            price = to_decimal(record.fields["unit_price"].value)
            if qty is None or price is None:
                issues.append(Issue(code="STANDARD_CHECK", record_key=record.part_code,
                                    message=f"invalid declared amount at row {record.row_index}"))
            else:
                declared_total += (qty * price).quantize(CENT, ROUND_HALF_UP)
        lines.append(line)
    if not issues:
        options = {key: coverage[key] for key in ("first", "last", "key_column", "total_cell")}
        issues.extend(Issue(code="STANDARD_CHECK", message=error)
                      for error in check_invoice_lines(detail_sheet, lines, **options))
    if not issues:
        invoice_total = to_decimal(invoice.cell(*coordinate_to_tuple(invoice_total_cell)).value)
        final_total = (declared_total if allow_rounding_residual else
                       detail_sheet.cell(*coordinate_to_tuple(coverage["total_cell"])).value)
        if (allow_rounding_residual and invoice_total is not None
                and abs(declared_total - invoice_total) <= MAX_2DP_TOTAL_RESIDUAL):
            parsed.layout["price_rounding"] = {
                "declared_total": str(declared_total),
                "invoice_total": str(invoice_total.quantize(CENT, ROUND_HALF_UP)),
                "residual": str((declared_total - invoice_total).quantize(CENT, ROUND_HALF_UP)),
            }
        else:
            try:
                pending = invoice_difference(parsed.invoice_no, final_total, invoice_total,
                                             confirmations)
            except ValueError as exc:
                issues.append(Issue(code="MISSING_TOTAL", message=str(exc)))
            else:
                if pending:
                    issues.append(Issue(code="INVOICE_DIFFERENCE", message=str(pending)))
    result = process_standard(task_id, "parts", parsed, destination, output_dir, issues=issues)
    if pending:
        result["invoice_difference"] = pending
    return result


def load_standard(path):
    """Load a versioned standard document from UTF-8 JSON."""
    import json
    from pathlib import Path

    document = json.loads(Path(path).read_text(encoding="utf-8"))
    if (not isinstance(document, dict) or document.get("version") != 1
            or document.get("kind") not in ("parts", "machine")):
        raise ValueError("标准件须声明 version=1 及有效的 kind")
    return document


def read_source_value(entry, workbooks, mail_tables=None, *, field=None):
    """Verify a declared scalar against sources opened by the current task.

    Workbook keys and mail keys are task-local names. Mail positions use
    one-based rows and columns and a zero-based table index.
    """
    from cater.core.models import FieldValue, Source
    from cater.core.numbertext import to_decimal

    source = entry.get("source") if isinstance(entry, dict) else None
    if not isinstance(source, dict):
        raise StandardCheckFailed(
            "SOURCE_LOCATION_INVALID", field, "标准件来源须为含 source 的对象",
            observed={"received": entry})
    filename = source.get("file")
    value = entry.get("value")
    try:
        if source.get("type") == "workbook":
            sheet, cell = source["sheet"], source["cell"]
            row, column = coordinate_to_tuple(cell)
            actual = workbooks[filename][sheet].cell(row, column).value
            location = Source(type="workbook", filename=filename, sheet=sheet, cell=cell)
        elif source.get("type") == "mail_html":
            table, row, column = (int(source[key]) for key in ("table", "row", "column"))
            if table < 0 or row < 1 or column < 1:
                raise ValueError("邮件表格位置超出范围")
            actual = (mail_tables or {})[filename][table][row - 1][column - 1]
            location = Source(type="mail_html", filename=filename, table_index=table,
                              row=row, detail=f"column={column}")
        else:
            raise ValueError(f"未知标准件来源类型：{source.get('type')!r}")
    except StandardCheckFailed:
        raise
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        location_info = {"file": filename}
        if source.get("type") == "mail_html":
            location_info.update(type="mail_html", table=source.get("table"),
                                 row=source.get("row"), column=source.get("column"))
        else:
            location_info.update(sheet=source.get("sheet"), cell=source.get("cell"))
        raise StandardCheckFailed(
            "SOURCE_LOCATION_INVALID", field, f"标准件来源位置无效：{exc}",
            source=location_info, observed={"error": str(exc)}) from exc

    round_dp = entry.get("round_dp")
    adjust_cents = entry.get("adjust_cents", 0)
    if round_dp is not None and round_dp != 2:
        raise StandardCheckFailed(
            "ROUND_DP_INVALID", field, "round_dp 仅支持 2（两位小数申报单价）",
            observed={"round_dp": round_dp})
    if (not isinstance(adjust_cents, int) or isinstance(adjust_cents, bool)
            or abs(adjust_cents) > 100 or (adjust_cents and round_dp != 2)):
        raise StandardCheckFailed(
            "PRICE_ADJUST_INVALID", field, "adjust_cents 须为 ±100 内的整数分，且须配合 round_dp=2",
            observed={"adjust_cents": adjust_cents})
    if actual in (None, ""):
        raise StandardCheckFailed(
            "SOURCE_VALUE_EMPTY", field, f"原件来源为空：{location.to_dict()}",
            source=location.to_dict(), observed={"actual": actual})
    operation = None
    if round_dp == 2:
        if not isinstance(actual, (int, float)) or isinstance(actual, bool):
            raise StandardCheckFailed(
                "ROUND_DP_INVALID", field, "两位小数舍入仅适用于数值单元格",
                source=location.to_dict(), observed={"actual": actual})
        normalized = to_decimal(actual).quantize(CENT, ROUND_HALF_UP)
        if adjust_cents:
            normalized += Decimal(adjust_cents) / Decimal(100)
        if "value" in entry:
            expected = to_decimal(value)
            matched = (expected is not None and expected.is_finite()
                       and expected == normalized)
            if not matched:
                raise StandardCheckFailed(
                    "STANDARD_VALUE_MISMATCH", field,
                    f"标准件值与两位小数申报口径不符：期望 {value!r}，"
                    f"来源 {location.sheet}!{location.cell}={actual!r} 舍入调整为 {normalized}",
                    source=location.to_dict(),
                    observed={"expected": value, "actual": actual, "normalized": str(normalized)})
        operation = {"rule": "round_half_up", "dp": 2, "raw": str(actual)}
        if adjust_cents:
            operation["adjust_cents"] = adjust_cents
        return FieldValue(normalized, normalized, location, operation=operation)
    if isinstance(actual, (int, float)) and not isinstance(actual, bool):
        expected = to_decimal(value)
        matched = expected is not None and expected.is_finite() and expected == to_decimal(actual)
    else:
        matched = isinstance(value, str) and isinstance(actual, str) and value.strip() == actual.strip()
    if "value" in entry and not matched:
        raise StandardCheckFailed(
            "STANDARD_VALUE_MISMATCH", field,
            f"标准件值与原件不符：期望 {value!r}，实际读到 {actual!r}",
            source=location.to_dict(), observed={"expected": value, "actual": actual})
    return FieldValue(actual, actual, location)


def check_allocated_kit_price(workbook, invoice_no, parsed, coverage, invoice_total_cell):
    """Validate the Care Kit two-sheet layout and select the 2-dp detail sheet.

    Returns ``(detail_sheet, allow_rounding_residual)``. When the supplemental
    sheet already carries merged final prices (no separate customs row, matching
    invoice total), unit_price/qty/part_code must come from that sheet with
    ``round_dp=2``. Otherwise prices fall back to the visible sheet's O/P
    columns, also declared at 2 decimal places.
    """
    for sheet_name in workbook.sheetnames:
        sheet = workbook[sheet_name]
        header = sheet.cell(6, 7).value
        if not isinstance(header, str) or header.splitlines()[0].strip() != f"INVOICE NO.: {invoice_no}":
            continue
        for row in range(12, min(sheet.max_row, 1000) + 1):
            label = str(sheet.cell(row, 1).value or "").strip().upper()
            if label not in {"APPLY TO CUTOMS CHARGE", "APPLY TO CUSTOMS CHARGE"}:
                continue
            total_row = row + 1
            total_label = str(sheet.cell(total_row, 1).value or "").strip().upper()
            if not total_label.startswith("TOTAL AMOUNT") or sheet.cell(total_row, 16).value is None:
                continue
            if parsed.invoice_source.sheet != sheet_name or invoice_total_cell != f"J{total_row}":
                raise ValueError(
                    f"本票有费用分摊，发票号须取 {sheet_name!r}，发票金额取 J{total_row}。")
            if (coverage["first"], coverage["last"], coverage["key_column"]) != (12, row - 1, "D"):
                raise StandardCheckFailed(
                    "COVERAGE_INVALID", "coverage",
                    f"费用分摊明细须覆盖 D12:D{row - 1}")
            for record in parsed.records:
                for field, column in (("part_code", "D"), ("qty", "H")):
                    if (record.fields[field].source.cell != f"{column}{record.row_index}"
                            or record.fields[field].operation is not None):
                        raise StandardCheckFailed(
                            "SOURCE_LOCATION_INVALID", field,
                            f"费用分摊明细第 {record.row_index} 行须引用 {column}{record.row_index}")
            for supplemental_name in workbook.sheetnames:
                if supplemental_name == sheet_name:
                    continue
                supplemental = workbook[supplemental_name]
                if (supplemental.cell(6, 7).value != header
                        or [supplemental.cell(11, col).value for col in (13, 14, 15)]
                        != ["HS", "中文品名", "申报要素"]):
                    continue
                for record in parsed.records:
                    for field, column in (("hs_code", "M"), ("product_name", "N"), ("spec", "O")):
                        source = record.fields[field].source
                        if (source.filename != parsed.invoice_source.filename
                                or source.sheet != supplemental_name
                                or source.cell != f"{column}{record.row_index}"
                                or supplemental.cell(record.row_index, 4).value != record.part_code):
                            raise ValueError(
                                f"本票双发票页的 HS、中文品名、申报要素须取 "
                                f"{supplemental_name!r} 的 M/N/O 列，并核对同行料号。")
                merged_total_row = row
                if _merged_price_rows(sheet, supplemental, 12, row - 1):
                    if (coverage["amount_column"] != "J"
                            or coverage["total_cell"] != f"J{merged_total_row}"):
                        raise StandardCheckFailed(
                            "COVERAGE_INVALID", "coverage",
                            f"合并页行金额和合计须引用 J 列及 J{merged_total_row}")
                    if any(record.fields["unit_price"].source.cell != f"I{record.row_index}"
                           for record in parsed.records):
                        raise StandardCheckFailed(
                            "SOURCE_LOCATION_INVALID", "unit_price",
                            f"合并页单价须引用 {supplemental_name!r} 同行 I 列")
                    if any(record.fields["unit_price"].operation is None
                           or record.fields["unit_price"].operation.get("dp") != 2
                           for record in parsed.records):
                        raise ValueError(
                            f"已合并杂费的 {supplemental_name!r} 单价须按 round_dp=2 两位小数申报。")
                    if any(record.fields["unit_price"].operation.get("adjust_cents")
                           for record in parsed.records):
                        raise StandardCheckFailed(
                            "PRICE_ADJUST_INVALID", "unit_price", "已合并杂费的单价仅允许两位小数舍入")
                    return supplemental, True
                break
            if (coverage["amount_column"] != "P" or coverage["total_cell"] != f"P{total_row}"
                    or any(record.fields["unit_price"].source.cell != f"O{record.row_index}"
                           for record in parsed.records)):
                raise ValueError(
                    f"本票有费用分摊，价格须取 {sheet_name!r} 的 O 列和 P 列，"
                    f"最终合计取 P{total_row}，发票金额取 J{total_row}。")
            if any(record.fields["unit_price"].operation is None
                   or record.fields["unit_price"].operation.get("dp") != 2
                   for record in parsed.records):
                raise ValueError(f"{sheet_name!r} 的 O 列单价须按 round_dp=2 两位小数申报。")
            expected_prices = _fallback_price_adjustments(
                sheet, range(12, row), invoice_total_cell)
            if expected_prices is None:
                raise StandardCheckFailed(
                    "MISSING_TOTAL", "invoice_total_cell",
                    f"发票总额或明细数量/单价缺失或无效：{invoice_total_cell}")
            for record in parsed.records:
                field = record.fields["unit_price"]
                expected_value, expected_adjust = expected_prices[record.row_index]
                if field.value != expected_value:
                    raise StandardCheckFailed(
                        "PRICE_ADJUST_INVALID", "unit_price",
                        f"第 {record.row_index} 行单价与确定性调价结果不一致，"
                        "请按 observed 中的 expected_value / expected_adjust_cents 重新提交",
                        observed={"row": record.row_index,
                                  "expected_value": str(expected_value),
                                  "expected_adjust_cents": expected_adjust,
                                  "submitted_value": str(field.value)})
            return sheet, True
    return None, False


def _validated_records(document):
    """Validate record containers before field access; report the exact index."""
    records = document.get("records")
    if not isinstance(records, list) or not records:
        raise StandardCheckFailed(
            "DOCUMENT_STRUCTURE_INVALID", "records", "标准件 records 须为非空数组",
            observed={"received_type": type(records).__name__})
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise StandardCheckFailed(
                "DOCUMENT_STRUCTURE_INVALID", f"records[{index}]",
                f"第 {index} 条明细须为对象，实际为 {type(record).__name__}",
                observed={"record_index": index, "received_type": type(record).__name__})
        row = record.get("row")
        if document.get("kind") == "parts" and (
                not isinstance(row, int) or isinstance(row, bool) or row < 1):
            raise StandardCheckFailed(
                "DOCUMENT_STRUCTURE_INVALID", f"records[{index}].row",
                f"第 {index} 条明细 row 须为正整数",
                observed={"record_index": index, "row": row})
        if document.get("kind") == "machine":
            row = record.get("row", index)  # 整机配方明细可无 row 字段，用序号定位
        if document.get("kind") == "parts" and not isinstance(record.get("fields"), dict):
            raise StandardCheckFailed(
                "DOCUMENT_STRUCTURE_INVALID", f"records[{index}].fields",
                f"第 {index} 条明细 fields 须为对象",
                observed={"record_index": index})
        if document.get("kind") == "machine":
            for key in ("invoice_fields", "mail_fields"):
                if not isinstance(record.get(key), dict):
                    raise StandardCheckFailed(
                        "DOCUMENT_STRUCTURE_INVALID", f"records[{index}].{key}",
                        f"第 {index} 条明细 {key} 须为对象",
                        observed={"record_index": index})
    return records


def apply_destination_normalization(document, answers):
    """Verify a model's quote-anchored destination normalization against the raw reply.

    The model may paraphrase a colloquial destination reply only by quoting a
    literal substring of that reply and supplying its ISO alpha-3 code, which
    the kernel re-resolves against ``CountryIndex``. Ambiguous replies (e.g.
    "刚果") cannot be uniquely resolved and must go through clarification.
    """
    answer_id = document.get("destination_answer")
    destination = (answers or {}).get(answer_id)
    if not destination:
        raise StandardCheckFailed("MISSING_DESTINATION", "destination_answer",
                                  "缺少目的国答复", observed={"answer_id": answer_id})
    normalized = document.get("destination_normalized")
    if normalized is None:
        return destination
    if not isinstance(normalized, dict):
        raise StandardCheckFailed(
            "DESTINATION_NORMALIZED_INVALID", "destination_normalized",
            "destination_normalized 须为含 quote/alpha3 的对象")
    quote = str(normalized.get("quote") or "").strip()
    alpha3 = str(normalized.get("alpha3") or "").strip().upper()
    raw = str(destination.get("raw") or "")
    if not quote or quote not in raw:
        raise StandardCheckFailed(
            "DESTINATION_QUOTE_NOT_IN_REPLY", "destination_normalized",
            f"意译片段 {quote!r} 未在业务原话 {raw!r} 中出现",
            observed={"quote": quote, "raw": raw})
    from cater.core.references import CountryIndex
    countries = CountryIndex()
    resolved = countries.resolve(quote)
    if not resolved or resolved != alpha3:
        raise StandardCheckFailed(
            "DESTINATION_NORMALIZED_MISMATCH", "destination_normalized",
            f"意译代码 {alpha3!r} 与原话片段 {quote!r} 的国家映射 {resolved!r} 不一致",
            observed={"quote": quote, "alpha3": alpha3, "resolved": resolved})
    canonical = (countries.name_of(resolved)
                 or str(normalized.get("name") or "").strip() or quote)
    updated = {**destination, "alpha3": resolved, "name": canonical}
    if answers is not None:
        answers[answer_id] = updated
    return updated


def run_standard(path, workbooks, output_dir, *, mail_tables=None, references=None,
                 answers=None, confirmations=()):
    """Resolve a JSON ticket against task-local sources and write via the core."""
    from cater.core.models import PartRecord, WeightGroup
    from cater.core.numbertext import to_decimal
    from cater.core.parsing.machine_wb import MachineRow, MachineWorkbookResult
    from cater.core.parsing.mail_html import MailRow
    from cater.core.parsing.parts import PartsParseResult

    document = load_standard(path)

    def verify(entry, field=None):
        return read_source_value(entry, workbooks, mail_tables, field=field)

    header = verify(document.get("invoice_no"), "invoice_no")
    lines = [line.strip() for line in str(header.value).splitlines() if line.strip()]
    label, sep, invoice_no = lines[0].partition(":") if lines else ("", "", "")
    if header.source.type != "workbook":
        raise StandardCheckFailed(
            "INVOICE_NO_FORMAT", "invoice_no", "发票号来源须为工作簿单元格",
            source=header.source.to_dict())
    if not sep or label.strip().upper() != "INVOICE NO.":
        raise StandardCheckFailed(
            "INVOICE_NO_FORMAT", "invoice_no", "发票号来源缺少 INVOICE NO. 标记",
            source=header.source.to_dict(), observed={"line_1": lines[0] if lines else ""})
    if not invoice_no.strip():
        # 常见版式："INVOICE NO.:\nCQLUIL260812HCB-BEECS\n\nPRICE EFF DATE: ..."
        # 号码独占下一行；跳过 PRICE EFF DATE 等其他带冒号的元数据行
        for extra in lines[1:]:
            if ":" not in extra:
                invoice_no = extra
                break
    if not invoice_no.strip():
        raise StandardCheckFailed(
            "INVOICE_NO_FORMAT", "invoice_no",
            f"已读到标签 {label.strip()!r}，同一行及后续行未解析出发票号",
            source=header.source.to_dict(),
            observed={"line_1_label": label.strip(), "line_1_value": "",
                      "following_lines": lines[1:]})
    invoice_no = invoice_no.strip()
    destination = apply_destination_normalization(document, answers)
    if document["kind"] == "parts":
        invoice_total_cell = document.get("invoice_total_cell")
        if isinstance(invoice_total_cell, dict):
            # 模型有时会把单元格地址也包成工作簿引用对象；统一取 source.cell
            source_obj = invoice_total_cell.get("source")
            if not isinstance(source_obj, dict):
                raise StandardCheckFailed(
                    "TOTAL_CELL_INVALID", "invoice_total_cell",
                    f"invoice_total_cell.source 须为含 cell 的对象：{source_obj!r}",
                    observed={"received": document.get("invoice_total_cell")})
            invoice_total_cell = source_obj.get("cell")
        if not isinstance(invoice_total_cell, str) or not invoice_total_cell.strip():
            raise StandardCheckFailed(
                "TOTAL_CELL_INVALID", "invoice_total_cell",
                f"invoice_total_cell 须为单元格地址字符串：{document.get('invoice_total_cell')!r}",
                observed={"received": document.get("invoice_total_cell")})
        invoice_total_cell = invoice_total_cell.strip()
        gross, packages = (verify(document.get(key), key) for key in ("gross_weight", "packages"))
        parsed = PartsParseResult(invoice_no=invoice_no, invoice_source=header.source,
                                  gross_weight=gross.value, gross_source=gross.source,
                                  packages=packages.value, packages_source=packages.source)
        for record in _validated_records(document):
            fields = {name: verify(entry, f"records[{record['row']}].{name}")
                      for name, entry in record["fields"].items()}
            if any(fields[name].source.filename != header.source.filename
                   for name in ("part_code", "qty", "unit_price")):
                raise StandardCheckFailed(
                    "SOURCE_WORKBOOK_MISMATCH", "records",
                    "配件明细须引用本票发票工作簿",
                    source=header.source.to_dict())
            parsed.records.append(PartRecord(fields["part_code"].value, fields, record["row"]))
        workbook = workbooks[header.source.filename]
        coverage = document.get("coverage")
        if not isinstance(coverage, dict) or any(
                key not in coverage for key in ("first", "last", "key_column", "amount_column", "total_cell")):
            raise StandardCheckFailed(
                "COVERAGE_INVALID", "coverage", "配件 coverage 缺少必要字段",
                observed={"coverage": coverage})
        detail_sheet, allow_residual = check_allocated_kit_price(
            workbook, invoice_no, parsed, coverage, invoice_total_cell)
        return process_parts_standard(
            invoice_no, parsed, destination, output_dir,
            invoice=workbook[header.source.sheet],
            coverage=coverage, invoice_total_cell=invoice_total_cell,
            confirmations=confirmations, detail_sheet=detail_sheet,
            allow_rounding_residual=allow_residual)

    parsed = MachineWorkbookResult(invoice_no=invoice_no, invoice_source=header.source)
    mail_rows = []
    for index, record in enumerate(_validated_records(document)):
        label = record.get("row", index)
        cells = {name: verify(entry, f"records[{label}].invoice_fields.{name}")
                 for name, entry in record["invoice_fields"].items()}
        mail = {name: verify(entry, f"records[{label}].mail_fields.{name}")
                for name, entry in record["mail_fields"].items()}
        if any(f.source.type != "mail_html" for f in mail.values()) or len({
                (f.source.filename, f.source.table_index, f.source.row) for f in mail.values()}) != 1:
            raise ValueError("整机邮件字段须来自同一行")
        if any(field.source.type != "workbook" or field.source.filename != header.source.filename
               for field in cells.values()):
            raise ValueError("整机发票字段须引用本票工作簿")
        if "invoice_no" in mail and mail["invoice_no"].value != invoice_no:
            raise ValueError(f"邮件发票号 {mail['invoice_no'].value!r} 与工作簿 {invoice_no!r} 不一致。邮件无发票号列时省略该字段。")
        if "mso" in cells and cells["mso"].value != mail["mso"].value:
            raise ValueError("邮件 MSO 与工作簿 MSO 不一致")
        if cells["loader"].value != mail["serial_number"].value:
            raise ValueError(f"邮件序列号 {mail['serial_number'].value!r} 与工作簿 {cells['loader'].value!r} 不一致")
        mso = mail["mso"].value
        parsed.invoice_rows.append(MachineRow(
            mso, *(cells[key].value for key in ("model", "loader", "pin", "engine")),
            cells.get("mso", cells["loader"]).source))
        mail_rows.append(MailRow({name: field.value for name, field in mail.items()},
                                 mail["mso"].source))
    weight_groups = document.get("weight_groups")
    if not isinstance(weight_groups, list):
        raise StandardCheckFailed(
            "DOCUMENT_STRUCTURE_INVALID", "weight_groups", "整机 weight_groups 须为数组")
    for group_index, group in enumerate(weight_groups):
        if not isinstance(group, dict) or not isinstance(group.get("msos"), list):
            raise StandardCheckFailed(
                "DOCUMENT_STRUCTURE_INVALID", f"weight_groups[{group_index}]",
                "重量组须为对象且含 msos 数组", observed={"group_index": group_index})
        qty, net, gross = (verify(group.get(key), f"weight_groups[{group_index}].{key}")
                           for key in ("qty", "net", "gross"))
        msos = [verify(entry, f"weight_groups[{group_index}].msos").value for entry in group["msos"]]
        count = _machine_qty(qty.value)
        if not count or count != len(set(msos)) or len(msos) != len(set(msos)):
            raise ValueError(
                f"重量组数量（{qty.value!r}）与 MSO 清单（{len(msos)} 个）不一致")
        parsed.weight_groups.append(WeightGroup(
            msos, int(count), to_decimal(net.value), to_decimal(gross.value),
            net.source, qty.source, net.source, gross.source))
    if {row.mso for row in parsed.invoice_rows} != {
            mso for group in parsed.weight_groups for mso in group.msos}:
        raise ValueError("重量组未覆盖全部整机记录")
    return process_standard(invoice_no, "machine", parsed, destination, output_dir,
                            references=references, mail_rows=mail_rows)
