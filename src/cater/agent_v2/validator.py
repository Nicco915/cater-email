"""Replay the evidence for the P1 single-workbook parts declaration."""

from __future__ import annotations

import hashlib
import re
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from cater.core.models import FieldValue, PartRecord, Source
from cater.core.numbertext import MAX_DP_PRICE, MAX_DP_QTY, MAX_DP_WEIGHT, to_decimal
from cater.core.parsing.parts import HS_CODE_VALUE_RE, PartsParseResult
from cater.core.references import CountryIndex

_TOP = ("invoice_no", "destination", "packages", "gross_weight",
        "quantity_total", "net_total", "amount_total")
_LINE = ("part_code", "qty", "unit_price", "net_weight", "coo",
         "hs_code", "product_name", "spec")
_PRECISION = {
    "packages": 0, "gross_weight": MAX_DP_WEIGHT, "net_weight": MAX_DP_WEIGHT,
    "net_total": MAX_DP_WEIGHT, "qty": MAX_DP_QTY, "quantity_total": MAX_DP_QTY,
    "unit_price": MAX_DP_PRICE, "amount_total": MAX_DP_PRICE + MAX_DP_QTY,
}
_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_CELL = re.compile(r"[A-Z]{1,3}[1-9][0-9]{0,6}")


@dataclass(frozen=True)
class VerifiedParts:
    source: Path
    source_sha256: str
    submission: dict
    parsed: PartsParseResult
    destination: dict


def _keys(value, expected, field: str) -> None:
    if not isinstance(value, dict) or value.keys() != set(expected):
        raise ValueError(f"{field}: unexpected or missing fields")


def _number(value, field: str) -> Decimal:
    text = str(value)
    if len(text) > 32 or not _NUMBER.fullmatch(text):
        raise ValueError(f"{field}: expected an unsigned decimal")
    result = to_decimal(text)
    if result.adjusted() >= 14 or result != round(result, _PRECISION[field]):
        raise ValueError(f"{field}: exceeds the supported precision")
    if field in ("qty", "packages", "quantity_total") and result <= 0:
        raise ValueError(f"{field}: must be positive")
    return result


def _text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field}: expected nonempty text")
    return value


def _replay(workbook, filename: str, name: str, claim) -> FieldValue:
    _keys(claim, ("value", "evidence"), name)
    evidence = claim["evidence"]
    _keys(evidence, ("file_id", "sheet", "cell", "raw"), name)
    sheet, address = evidence["sheet"], evidence["cell"]
    if (evidence["file_id"] != "f1" or not isinstance(sheet, str)
            or sheet not in workbook.sheetnames or not isinstance(address, str)
            or not _CELL.fullmatch(address)):
        raise ValueError(f"{name}: invalid source location")
    cell = workbook[sheet][address]
    raw = cell.value
    if cell.data_type in ("f", "e") or cell.row > 1048576 or cell.column > 16384:
        raise ValueError(f"{name}: unsupported source cell")
    normalize = _number if name in _PRECISION else _text
    source_value = normalize(raw, name)
    if normalize(evidence["raw"], name) != source_value:
        raise ValueError(f"{name}: raw evidence differs at {sheet}!{address}")
    if normalize(claim["value"], name) != source_value:
        raise ValueError(f"{name}: declaration differs at {sheet}!{address}")
    location = Source(type="workbook", filename=filename, sheet=sheet,
                      cell=address, row=cell.row)
    return FieldValue(raw, source_value, location)


def _parse(workbook, filename: str, submission: dict):
    _keys(submission, (*_TOP, "lines"), "parts")
    replayed = {key: _replay(workbook, filename, key, submission[key]) for key in _TOP}
    if not isinstance(submission["lines"], list) or not submission["lines"]:
        raise ValueError("lines: at least one detail row is required")
    parsed = PartsParseResult(
        invoice_no=replayed["invoice_no"].value,
        invoice_source=replayed["invoice_no"].source,
        packages=replayed["packages"].value,
        packages_source=replayed["packages"].source,
        gross_weight=replayed["gross_weight"].value,
        gross_source=replayed["gross_weight"].source,
    )
    countries = CountryIndex()
    destination_text = replayed["destination"].value
    if destination_text.strip().casefold() in {"congo", "刚果"}:
        raise ValueError("destination: Congo requires an explicit country confirmation")
    destination = countries.resolve(destination_text)
    if not destination:
        raise ValueError("destination: unrecognized country")
    positions = set()
    for index, line in enumerate(submission["lines"]):
        _keys(line, _LINE, f"lines[{index}]")
        fields = {key: _replay(workbook, filename, key, line[key]) for key in _LINE}
        locations = {(field.source.sheet, field.source.row) for field in fields.values()}
        if len(locations) != 1 or positions.intersection(locations):
            raise ValueError(f"lines[{index}]: duplicate or mixed source rows")
        if len({field.source.cell for field in fields.values()}) != len(_LINE):
            raise ValueError(f"lines[{index}]: multiple fields use the same source cell")
        positions.update(locations)
        if not HS_CODE_VALUE_RE.fullmatch(fields["hs_code"].value):
            raise ValueError(f"lines[{index}].hs_code: invalid code syntax")
        if not countries.resolve(fields["coo"].value):
            raise ValueError(f"lines[{index}].coo: unrecognized country")
        parsed.records.append(PartRecord(fields["part_code"].value, fields,
                                         fields["part_code"].source.row))

    totals = {
        "quantity_total": sum(record.fields["qty"].value for record in parsed.records),
        "net_total": sum(record.fields["net_weight"].value for record in parsed.records),
        "amount_total": sum(record.fields["qty"].value * record.fields["unit_price"].value
                            for record in parsed.records),
    }
    for name, actual in totals.items():
        if actual != replayed[name].value:
            raise ValueError(f"{name}: detail total differs from source total")
    if parsed.gross_weight < totals["net_total"]:
        raise ValueError("gross_weight: below net total")
    return parsed, {"alpha3": destination}


def validate_parts(source: str | Path, submission: dict) -> VerifiedParts:
    """Validate direct workbook evidence and recompute the declaration totals."""
    path = Path(source)
    if path.suffix.lower() != ".xlsx" or path.is_symlink() or not path.is_file():
        raise ValueError("source must be a regular XLSX file")
    data = path.read_bytes()
    try:
        workbook = load_workbook(BytesIO(data))
    except (BadZipFile, InvalidFileException, KeyError, ValueError) as exc:
        raise ValueError("invalid XLSX source") from exc
    try:
        parsed, destination = _parse(workbook, path.name, submission)
    finally:
        workbook.close()
    _positioned_claims(submission)
    return VerifiedParts(path, hashlib.sha256(data).hexdigest(), deepcopy(submission),
                         parsed, destination)


def _positioned_claims(submission: dict) -> dict:
    """Use evidence coordinates as well as facts, independent of row order."""
    def claim_key(claim):
        evidence = claim["evidence"]
        return evidence["sheet"], evidence["cell"]

    result = {claim_key(submission[key]): key for key in _TOP}
    if len(result) != len(_TOP):
        raise ValueError("summary evidence reuses a field coordinate")
    for line in submission["lines"]:
        for field, claim in line.items():
            position = claim_key(claim)
            if position in result:
                raise ValueError("evidence reuses a field coordinate")
            result[position] = field
    return result


def compare_parts(verified: VerifiedParts, blind: dict) -> None:
    """Replay the frozen blind submission and match independently selected cells."""
    reviewed = validate_parts(verified.source, blind)
    if reviewed.source_sha256 != verified.source_sha256:
        raise ValueError("source changed between generation and review")
    if _positioned_claims(verified.submission) != _positioned_claims(reviewed.submission):
        raise ValueError("independent review selected different source coordinates")
