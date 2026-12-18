"""Replay the evidence for the P1 single-workbook parts declaration."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.cell import coordinate_to_tuple
from openpyxl.utils.exceptions import InvalidFileException

from cater.agent_v2 import evidence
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


# ----------------------------------------------------------------------
# P2 multi-source declaration package validation & blind comparison
# ----------------------------------------------------------------------

_PARTS_NUMERIC = frozenset({
    "gross_weight", "packages", "qty", "unit_price", "line_amount", "net_weight",
    "source_invoice_total", "declared_total", "total_qty", "total_net_weight",
})
_MACHINE_NUMERIC = frozenset({
    "total_sales_price", "net_weight", "qty", "gross_weight",
    "machine_count", "total_sales_price", "total_net_weight",
})
_PARTS_ITEM_FIELDS = (
    "part_code", "qty", "unit_price", "line_amount", "net_weight",
    "coo", "hs_code", "product_name", "spec",
)
_MACHINE_FIELDS = (
    "mso", "model", "serial_number", "pin", "engine", "dealer_code",
    "dealer_order", "order", "total_sales_price", "net_weight",
    "hs_code", "product_name", "declaration",
)
_PARTS_HEADER_FIELDS = (
    "invoice_no", "destination", "gross_weight", "packages",
    "summary.source_invoice_total", "summary.declared_total",
    "summary.total_qty", "summary.total_net_weight",
)
_MACHINE_HEADER_FIELDS = (
    "invoice_no", "destination", "summary.machine_count",
    "summary.total_sales_price", "summary.total_net_weight",
)


class DeclarationValidationError(ValueError):
    """Blocking P2 declaration validation failure carrying the full report."""

    def __init__(self, message: str, report: evidence.ValidationReport):
        super().__init__(message)
        self.report = report
        self.codes: list[str] = [issue.code for issue in report.blocking_issues]


@dataclass(frozen=True)
class VerifiedDeclaration:
    business_type: str
    ticket_id: str
    input_revision: Any
    manifest: tuple[dict, ...]
    manifest_digest: str
    declaration: dict
    declaration_digest: str
    report: evidence.ValidationReport
    destination: dict
    standard: Any  # PartsParseResult | MachineWorkbookResult
    mail_rows: tuple
    references: dict
    confirmations: dict
    approved_rules: frozenset[str]


def manifest_digest(manifest: Sequence[Mapping[str, Any]]) -> str:
    """Canonical SHA-256 over sorted (file_id, filename, kind, sha256) tuples."""
    rows = []
    for raw in manifest:
        entry = evidence.ManifestEntry.from_dict(raw)
        rows.append((
            str(entry.file_id),
            str(entry.filename or Path(entry.path).name),
            str(entry.kind),
            str(entry.sha256).lower(),
        ))
    rows.sort()
    blob = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _report_failure(report: evidence.ValidationReport) -> DeclarationValidationError:
    issues = report.blocking_issues
    summary = "; ".join(
        f"{issue.code} at {issue.field_path}: {issue.message}" for issue in issues[:8]
    )
    if len(issues) > 8:
        summary += f"; ... ({len(issues) - 8} more blocking issues)"
    return DeclarationValidationError(summary or "declaration validation failed", report)


def _drop_cascading_weight_coverage_issue(
    report: evidence.ValidationReport, declaration: Mapping[str, Any]
) -> None:
    """evidence skips recording a group's MSOs when qty/net/gross fails checks.

    When the declared MSO union actually matches the machines, the resulting
    union WEIGHT_GROUP_COVERAGE_MISMATCH is a cascade of the field-level error,
    not a real coverage conflict.
    """
    if report.business_type != "machine" or not report.blocking_issues:
        return
    codes = {issue.code for issue in report.blocking_issues}
    if not codes & {"WEIGHT_GROUP_QTY_MISMATCH", "INVALID_NUMBER", "MISSING_WEIGHT_GROUP"}:
        return
    if "WEIGHT_GROUP_COVERAGE_MISMATCH" not in codes:
        return
    machines = declaration.get("machines")
    groups = declaration.get("weight_groups")
    if not isinstance(machines, list) or not isinstance(groups, list):
        return
    machine_msos = {
        str(m["mso"]["value"]).strip()
        for m in machines
        if isinstance(m, Mapping) and isinstance(m.get("mso"), Mapping)
        and m["mso"].get("value") is not None
    }
    grouped_list = [
        str(env["value"]).strip()
        for group in groups if isinstance(group, Mapping)
        for env in (group.get("msos") or [])
        if isinstance(env, Mapping) and env.get("value") is not None
    ]
    if machine_msos and machine_msos == set(grouped_list) and len(grouped_list) == len(set(grouped_list)):
        report.blocking_issues = [
            issue for issue in report.blocking_issues
            if not (issue.code == "WEIGHT_GROUP_COVERAGE_MISMATCH" and issue.field_path == "weight_groups")
        ]


def _missing_required_summary_issues(
    declaration: Mapping[str, Any], business_type: str | None
) -> list[evidence.ValidationIssue]:
    """Catch omitted summary fields that per-key arithmetic checks skip."""
    required = (
        ("source_invoice_total", "declared_total", "total_qty", "total_net_weight")
        if business_type == "parts"
        else ("machine_count", "total_sales_price", "total_net_weight")
        if business_type == "machine"
        else ()
    )
    summary = declaration.get("summary")
    return [
        evidence.ValidationIssue(
            code="MISSING_SUMMARY",
            severity="blocking",
            field_path=f"summary.{key}",
            message=f"summary 缺少必需字段 {key}",
            correctable=True,
        )
        for key in required
        if not isinstance(summary, Mapping) or key not in summary
    ]


def validate_declaration_package(
    declaration: dict,
    manifest: Sequence[Mapping[str, Any]],
    *,
    references: Mapping[str, Any] | None = None,
    confirmations: Mapping[str, dict] | None = None,
    approved_rules: Iterable[str] | None = None,
    allow_hidden_sheets: bool = False,
) -> VerifiedDeclaration:
    """Validate a P2 parts/machine declaration, replay evidence, and build core output."""
    report = evidence.validate_declaration(
        declaration,
        manifest,
        references=references,
        confirmations=confirmations,
        approved_rules=approved_rules,
        allow_hidden_sheets=allow_hidden_sheets,
    )
    if report.ok:
        missing_summary = _missing_required_summary_issues(declaration, report.business_type)
        if missing_summary:
            report.ok = False
            report.blocking_issues.extend(missing_summary)
    if not report.ok:
        _drop_cascading_weight_coverage_issue(report, declaration)
    if not report.ok:
        raise _report_failure(report)

    try:
        source_manifest = evidence.SourceManifest(
            manifest, ticket_id=str(declaration["ticket_id"])
        )
        for file_id in source_manifest.entries:
            source_manifest.checked_path(file_id, str(declaration["ticket_id"]))
    except evidence.ManifestError as exc:
        recheck = evidence.ValidationReport(
            ok=False, ticket_id=declaration.get("ticket_id"),
            input_revision=declaration.get("input_revision"),
            business_type=report.business_type,
            declaration_digest=report.declaration_digest,
            blocking_issues=[evidence.ValidationIssue(
                code=exc.code, severity="blocking", field_path="manifest",
                message=str(exc), expected=getattr(exc, "expected", None),
                actual=getattr(exc, "actual", None),
            )],
        )
        raise _report_failure(recheck) from exc

    btype = str(declaration["business_type"])
    refs = deepcopy(dict(references or {}))
    confs = deepcopy(dict(confirmations or {}))
    rules = frozenset(approved_rules or ())
    if btype == "parts":
        standard = evidence.declaration_to_parts_standard(
            declaration, source_manifest, references=refs,
            confirmations=confs, approved_rules=rules,
        )
        mail_rows: tuple = ()
    else:
        standard, machine_mail_rows = evidence.declaration_to_machine_standard(
            declaration, source_manifest, references=refs,
            confirmations=confs, approved_rules=rules,
        )
        mail_rows = tuple(machine_mail_rows)
    if standard.issues:
        fresh = evidence.validate_declaration(
            declaration, source_manifest, references=refs,
            confirmations=confs, approved_rules=rules,
            allow_hidden_sheets=allow_hidden_sheets,
        )
        if not fresh.ok:
            raise _report_failure(fresh)
        recheck = evidence.ValidationReport(
            ok=False, ticket_id=declaration.get("ticket_id"),
            input_revision=declaration.get("input_revision"),
            business_type=btype, declaration_digest=report.declaration_digest,
            blocking_issues=[evidence.ValidationIssue(
                code=str(issue.code), severity="blocking",
                field_path=str(getattr(issue, "field", "") or ""),
                message=str(issue.message),
            ) for issue in standard.issues],
        )
        raise _report_failure(recheck)

    countries = CountryIndex(refs.get("countries"))
    dest_env = declaration["destination"]
    raw_dest = dest_env.get("value")
    alpha3 = countries.resolve(raw_dest)
    if alpha3 is None and isinstance(raw_dest, str) and countries.known(raw_dest.strip().upper()):
        alpha3 = raw_dest.strip().upper()
    if alpha3 is None:
        recheck = evidence.ValidationReport(
            ok=False, ticket_id=report.ticket_id, input_revision=report.input_revision,
            business_type=btype, declaration_digest=report.declaration_digest,
            blocking_issues=[evidence.ValidationIssue(
                code="UNKNOWN_COUNTRY", field_path="destination",
                message=f"目的国 {raw_dest!r} 无法映射为有效 ISO 三位码",
                actual=raw_dest,
            )],
        )
        raise _report_failure(recheck)
    name = dest_env.get("name") or countries.name_of(alpha3) or alpha3

    normalized_manifest = tuple(
        deepcopy(entry.to_dict()) for entry in source_manifest.entries.values()
    )
    return VerifiedDeclaration(
        business_type=btype,
        ticket_id=str(declaration["ticket_id"]),
        input_revision=declaration["input_revision"],
        manifest=normalized_manifest,
        manifest_digest=manifest_digest(normalized_manifest),
        declaration=deepcopy(declaration),
        declaration_digest=report.declaration_digest,
        report=report,
        destination={"alpha3": alpha3, "name": name},
        standard=standard,
        mail_rows=mail_rows,
        references=refs,
        confirmations=confs,
        approved_rules=rules,
    )


def _canonical_scalar(value: Any, *, numeric: bool = False) -> Any:
    if value is None or isinstance(value, bool):
        return None if value is None else str(value)
    if numeric:
        if isinstance(value, Decimal):
            return value if value.is_finite() else str(value)
        if isinstance(value, (int, float)):
            if isinstance(value, float) and not math.isfinite(value):
                return str(value)
            return Decimal(str(value))
        if isinstance(value, str):
            try:
                parsed = Decimal(value.strip())
                return parsed if parsed.is_finite() else value.strip()
            except InvalidOperation:
                return value.strip()
        return str(value)
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    return value


def _canonical_atom(atom: Any) -> tuple:
    if not isinstance(atom, Mapping):
        return ("<invalid>", repr(atom))
    kind = atom.get("kind")
    if kind == "workbook":
        cell = str(atom.get("cell") or "").strip()
        try:
            row, col = coordinate_to_tuple(cell)
            cell = f"{get_column_letter(col)}{row}"
        except (ValueError, TypeError):
            pass
        return ("workbook", str(atom.get("file_id")), str(atom.get("sheet")), cell)
    if kind in ("mail_html", "eml"):
        return (
            "mail_html", str(atom.get("file_id")),
            atom.get("table_index"), atom.get("row"), atom.get("col"),
        )
    if kind == "confirmation":
        return (
            "confirmation", str(atom.get("question_id")),
            str(atom.get("message_id")), str(atom.get("field")),
        )
    if kind == "reference":
        return (
            "reference", str(atom.get("db_kind")), str(atom.get("match_key")),
            str(atom.get("destination_scope") or ""), str(atom.get("field")),
        )
    if kind == "derived":
        operation = str(atom.get("operation"))
        # Input labels for these operations are descriptive, not operands.
        ignore_names = operation in {"sum", "add", "multiply"}
        inputs = [
            (
                str(inp.get("name")) if isinstance(inp, Mapping) and not ignore_names else "",
                _canonical_scalar(
                    inp.get("value"), numeric=ignore_names,
                ) if isinstance(inp, Mapping) else None,
                _canonical_atoms(inp) if isinstance(inp, Mapping) else (),
            )
            for inp in atom.get("inputs") or []
        ]
        inputs.sort(key=repr)
        return (
            "derived", operation, str(atom.get("rule_version")),
            atom.get("precision", 2), str(atom.get("unit") or ""), tuple(inputs),
        )
    return (str(kind), json.dumps(dict(atom), sort_keys=True, default=str))


def _canonical_atoms(envelope: Any) -> tuple:
    if not isinstance(envelope, Mapping):
        return ()
    atoms = [_canonical_atom(atom) for atom in envelope.get("evidence") or []]
    return tuple(sorted(atoms, key=repr))


def _signature(envelope: Any, *, numeric: bool = False) -> tuple:
    if envelope is None:
        return ("<missing>", ())
    if not isinstance(envelope, Mapping):
        return (_canonical_scalar(envelope, numeric=numeric), ())
    return (
        _canonical_scalar(envelope.get("value"), numeric=numeric),
        _canonical_atoms(envelope),
    )


def _coords_text(coords: Any) -> str:
    parts = []
    for atom in coords:
        kind = atom[0]
        if kind == "workbook":
            parts.append(f"{atom[1]}:{atom[2]}!{atom[3]}")
        elif kind == "mail_html":
            parts.append(f"{atom[1]}:table#{atom[2]}[row={atom[3]},col={atom[4]}]")
        elif kind == "confirmation":
            parts.append(f"confirmation:{atom[1]}/{atom[2]}({atom[3]})")
        elif kind == "reference":
            parts.append(f"reference:{atom[1]}:{atom[2]}:{atom[3]}:{atom[4]}")
        elif kind == "derived":
            parts.append(f"derived:{atom[1]}@{atom[2]}")
        else:
            parts.append(repr(atom))
    return " | ".join(parts) or "<no coordinates>"


def _sig_text(sig: Any) -> str:
    if not isinstance(sig, tuple) or len(sig) != 2:
        return repr(sig)
    return f"{sig[0]!r} @ {_coords_text(sig[1])}"


def _nested(decl: Mapping[str, Any], path: str) -> Any:
    current: Any = decl
    for part in path.split("."):
        if not isinstance(current, Mapping):
            return None
        current = current.get(part)
    return current


_SIGNATURE_EPSILON = Decimal("1e-9")


def _compare_field(diffs: list[str], label: str, left: Any, right: Any) -> None:
    if not (isinstance(left, tuple) and isinstance(right, tuple)
            and len(left) == 2 and len(right) == 2):
        if left != right:
            diffs.append(f"{label}: generator={_sig_text(left)} vs blind={_sig_text(right)}")
        return
    left_val, left_atoms = left
    right_val, right_atoms = right
    if isinstance(left_val, Decimal) and isinstance(right_val, Decimal):
        values_match = abs(left_val - right_val) <= _SIGNATURE_EPSILON
    else:
        values_match = left_val == right_val
    # Extra corroborating atoms for the same fact are allowed, but both sides
    # must share at least one primary source coordinate. Wrong-sheet/row/cell
    # selections have an empty intersection and remain blocked.
    coords_match = (not left_atoms and not right_atoms) or bool(
        set(left_atoms) & set(right_atoms)
    )
    if not (values_match and coords_match):
        diffs.append(f"{label}: generator={_sig_text(left)} vs blind={_sig_text(right)}")


def _compare_mapping(diffs: list[str], label: str, left: dict, right: dict) -> None:
    if left != right:
        diffs.append(
            f"{label}: generator={_sig_text(left)} vs blind={_sig_text(right)}"
        )


def _parts_item_key(declaration: Mapping[str, Any], item: Mapping[str, Any]) -> tuple:
    coverage = declaration.get("coverage") or {}
    sheet = str(coverage.get("sheet") or "")
    row = item.get("source_row")
    if row is None:
        row = tuple(item.get("source_rows") or ())
    elif isinstance(row, list):
        row = tuple(row)
    code = str((item.get("part_code") or {}).get("value") or "").strip()
    return (sheet, row, code)


def _parts_item_signature(item: Mapping[str, Any]) -> dict:
    return {
        field: _signature(item.get(field), numeric=field in _PARTS_NUMERIC)
        for field in _PARTS_ITEM_FIELDS
    }


def _compare_parts_declarations(verified: VerifiedDeclaration, reviewed: VerifiedDeclaration,
                                diffs: list[str]) -> list[str]:
    left, right = verified.declaration, reviewed.declaration
    checked = list(_PARTS_HEADER_FIELDS) + ["coverage.sheet", "items"]
    for path in _PARTS_HEADER_FIELDS:
        numeric = path.rsplit(".", 1)[-1] in _PARTS_NUMERIC
        _compare_field(diffs, path, _signature(_nested(left, path), numeric=numeric),
                       _signature(_nested(right, path), numeric=numeric))
    _compare_mapping(
        diffs, "coverage.sheet",
        (str((left.get("coverage") or {}).get("sheet") or ""), ()),
        (str((right.get("coverage") or {}).get("sheet") or ""), ()),
    )
    if verified.destination.get("alpha3") != reviewed.destination.get("alpha3"):
        diffs.append(
            f"destination.resolved: generator={verified.destination!r} vs blind={reviewed.destination!r}"
        )

    left_items = sorted(
        [(_parts_item_key(left, it), _parts_item_signature(it)) for it in left["items"]],
        key=lambda pair: repr(pair[0]),
    )
    right_items = sorted(
        [(_parts_item_key(right, it), _parts_item_signature(it)) for it in right["items"]],
        key=lambda pair: repr(pair[0]),
    )
    if len(left_items) != len(right_items):
        diffs.append(f"items.count: generator={len(left_items)} vs blind={len(right_items)}")
    for index, (l_item, r_item) in enumerate(zip(left_items, right_items)):
        l_key, l_fields = l_item
        r_key, r_fields = r_item
        if l_key != r_key:
            diffs.append(
                f"items[{index}].key: generator={l_key!r} ({_sig_text(l_fields['part_code'])}) "
                f"vs blind={r_key!r} ({_sig_text(r_fields['part_code'])})"
            )
            continue
        for field in _PARTS_ITEM_FIELDS:
            if l_fields[field] != r_fields[field]:
                diffs.append(
                    f"items[{l_key!r}].{field}: generator={_sig_text(l_fields[field])} "
                    f"vs blind={_sig_text(r_fields[field])}"
                )
    return checked


def _machine_signature(item: Mapping[str, Any]) -> dict:
    return {
        field: _signature(item.get(field), numeric=field in _MACHINE_NUMERIC)
        for field in _MACHINE_FIELDS
    }


def _weight_group_signature(group: Mapping[str, Any]) -> dict:
    msos = sorted(group.get("msos") or [], key=lambda env: str(env.get("value") or ""))
    gross = group.get("gross_weight")
    return {
        "msos": [_signature(env) for env in msos],
        "qty": _signature(group.get("qty"), numeric=True),
        "net_weight": _signature(group.get("net_weight"), numeric=True),
        "gross_weight": _signature(gross, numeric=True) if gross is not None else None,
    }


def _compare_machine_declarations(verified: VerifiedDeclaration, reviewed: VerifiedDeclaration,
                                  diffs: list[str]) -> list[str]:
    left, right = verified.declaration, reviewed.declaration
    checked = list(_MACHINE_HEADER_FIELDS) + ["machines", "weight_groups"]
    for path in _MACHINE_HEADER_FIELDS:
        numeric = path.rsplit(".", 1)[-1] in _MACHINE_NUMERIC
        _compare_field(diffs, path, _signature(_nested(left, path), numeric=numeric),
                       _signature(_nested(right, path), numeric=numeric))
    if verified.destination.get("alpha3") != reviewed.destination.get("alpha3"):
        diffs.append(
            f"destination.resolved: generator={verified.destination!r} vs blind={reviewed.destination!r}"
        )

    left_machines = {str(m["mso"]["value"]).strip(): _machine_signature(m) for m in left["machines"]}
    right_machines = {str(m["mso"]["value"]).strip(): _machine_signature(m) for m in right["machines"]}
    if set(left_machines) != set(right_machines):
        diffs.append(
            f"machines.mso_set: generator={sorted(left_machines)!r} "
            f"vs blind={sorted(right_machines)!r}"
        )
    for mso in sorted(set(left_machines) & set(right_machines)):
        for field in _MACHINE_FIELDS:
            if left_machines[mso][field] != right_machines[mso][field]:
                diffs.append(
                    f"machines[{mso!r}].{field}: generator={_sig_text(left_machines[mso][field])} "
                    f"vs blind={_sig_text(right_machines[mso][field])}"
                )

    def group_key(group: Mapping[str, Any]) -> tuple:
        return tuple(sorted(str(env.get("value") or "").strip() for env in group["msos"]))

    left_groups = {group_key(g): _weight_group_signature(g) for g in left["weight_groups"]}
    right_groups = {group_key(g): _weight_group_signature(g) for g in right["weight_groups"]}
    if set(left_groups) != set(right_groups):
        diffs.append(
            f"weight_groups.msos_set: generator={sorted(left_groups)!r} "
            f"vs blind={sorted(right_groups)!r}"
        )
    for msos in sorted(set(left_groups) & set(right_groups)):
        for field in ("msos", "qty", "net_weight", "gross_weight"):
            l_sig, r_sig = left_groups[msos][field], right_groups[msos][field]
            if l_sig != r_sig:
                if field == "msos":
                    detail = f"generator={[s[1] for s in l_sig]} vs blind={[s[1] for s in r_sig]}"
                else:
                    detail = f"generator={_sig_text(l_sig)} vs blind={_sig_text(r_sig)}"
                diffs.append(f"weight_groups[{msos!r}].{field}: {detail}")
    return checked


def compare_declaration_blind_review(verified: VerifiedDeclaration, blind: dict) -> dict:
    """Re-validate the blind declaration and match key facts plus source coordinates."""
    reviewed = validate_declaration_package(
        blind,
        verified.manifest,
        references=verified.references,
        confirmations=verified.confirmations,
        approved_rules=verified.approved_rules,
    )
    if reviewed.business_type != verified.business_type:
        raise ValueError(
            f"blind business_type {reviewed.business_type!r} != {verified.business_type!r}"
        )
    if reviewed.manifest_digest != verified.manifest_digest:
        raise ValueError(
            f"manifest changed between generation and review: "
            f"{verified.manifest_digest} != {reviewed.manifest_digest}"
        )

    diffs: list[str] = []
    if verified.business_type == "parts":
        checked_fields = _compare_parts_declarations(verified, reviewed, diffs)
    else:
        checked_fields = _compare_machine_declarations(verified, reviewed, diffs)
    if diffs:
        shown = "\n".join(diffs[:20])
        suffix = f"\n... ({len(diffs) - 20} more differences)" if len(diffs) > 20 else ""
        raise ValueError(f"independent blind review mismatch:\n{shown}{suffix}")
    return {
        "matched": True,
        "blind_digest": reviewed.declaration_digest,
        "checked_fields": checked_fields,
    }
