"""Deterministic evidence replay, coverage checking, recomputation, and core conversion.

CATER Agent V2 P2 (plan/agent-v2/05-validation.md):

- :class:`SourceManifest` / :class:`ManifestEntry` bind ``file_id`` to a ticket,
  input revision, safe regular file, and SHA-256 digest. Symlinks, reparse
  points, and ``..`` path traversal are refused; hashes are re-verified on open.
- :func:`replay_evidence` / :func:`verify_envelope` replay field envelopes
  ``{"value": ..., "evidence": [...]}`` against workbook cells, mail HTML
  tables, host confirmation records, a strict allowlist of ``Decimal`` derived
  operations (never ``eval``), and reference snapshots.
- :func:`validate_declaration` performs full-ticket programmatic validation for
  ``parts`` and ``machine`` declarations: schema, evidence, row coverage,
  split/merge conservation, line/total recomputation, the approved Care Kit
  ``0.05`` USD residual boundary, machine uniqueness, and weight-group coverage.
- :func:`declaration_to_parts_standard` and
  :func:`declaration_to_machine_standard` convert a validated declaration into
  ``cater.core`` standard objects for :func:`cater.core.api.process_standard`.

Declaration schema (``schema_version == 1``)::

    {
      "schema_version": 1,
      "ticket_id": "T-001",
      "input_revision": 1,
      "business_type": "parts" | "machine",
      "invoice_no": {"value": "ABC-001", "evidence": [...]},
      "destination": {"value": "BRA", "evidence": [...]},
      # parts:
      "gross_weight": {"value": 120.5, "evidence": [...]},
      "packages": {"value": 2, "evidence": [...]},
      "coverage": {
        "file_id": "f1", "sheet": "CI-For Dealer (2)",
        "first_row": 5, "last_row": 10, "key_column": "A",
        "excluded_rows": [{"row": 10, "reason": "TOTAL row"}],
        "splits": [{"source_row": 6, "target_indices": [1, 2], "reason": "..."}],
        "merges": [{"source_rows": [7, 8], "target_index": 3, "reason": "..."}]
      },
      "items": [{"source_row": 5, "part_code": {...}, "qty": {...},
                 "unit_price": {...}, "line_amount": {...}, "net_weight": {...},
                 "coo": {...}, "hs_code": {...}, "product_name": {...}, "spec": {...}}],
      "summary": {"declared_total": {...}, "total_qty": {...},
                  "total_net_weight": {...}, "source_invoice_total": {...},
                  "rule_id": "care_kit_2dp_v1"},
      # machine:
      "machines": [{"mso": {...}, "model": {...}, "serial_number": {...},
                    "pin": {...}, "engine": {...}, "dealer_code": {...},
                    "dealer_order": {...}, "order": {...},
                    "total_sales_price": {...}, "net_weight": {...},
                    "hs_code": {...}, "product_name": {...}, "declaration": {...}}],
      "weight_groups": [{"msos": [{...}], "qty": {...}, "net_weight": {...},
                         "gross_weight": {...}}]
    }
"""
from __future__ import annotations

import email
import hashlib
import json
import math
import os
import re
import stat
from dataclasses import dataclass, field as dc_field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from email import policy
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from bs4 import BeautifulSoup
from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string, get_column_letter

from cater.agent_v2.sandbox import hierarchy_symlink
from cater.core.models import FieldValue, Issue, PartRecord, Source, WeightGroup
from cater.core.numbertext import (MAX_DP_PRICE, MAX_DP_WEIGHT, clean_spec,
                                   normalize_so, to_decimal)
from cater.core.parsing.machine_wb import MachineRow, MachineWorkbookResult
from cater.core.parsing.mail_html import (MailRow, _cell_text, _is_quoted,
                                          _own_rows)
from cater.core.parsing.parts import PartsParseResult
from cater.core.parsing.workbook import load_workbook_pair
from cater.core.references import CountryIndex, MachineIndex

__all__ = [
    "ManifestEntry", "SourceManifest", "ManifestError", "EvidenceError",
    "ValidationIssue", "ValidationReport",
    "canonical_declaration_digest", "replay_evidence", "verify_envelope",
    "validate_declaration",
    "declaration_to_parts_standard", "declaration_to_machine_standard",
    "DERIVED_OPERATIONS", "CARE_KIT_RULE_ID", "CARE_KIT_MAX_RESIDUAL",
]

SCHEMA_VERSION = 1
VALID_KINDS = frozenset({"workbook", "mail_html", "eml"})
DERIVED_OPERATIONS = frozenset({
    "multiply", "divide", "add", "subtract", "sum",
    "round_half_up", "allocate_by_weight", "normalize_so",
})
_FORBIDDEN_EXPRESSION_KEYS = frozenset({
    "expr", "expression", "python", "eval", "exec", "code", "lambda",
})
CARE_KIT_RULE_ID = "care_kit_2dp_v1"
CARE_KIT_MAX_RESIDUAL = Decimal("0.05")
_CENT = Decimal("0.01")
_MAX_SHEET_CELLS = 3_000_000
_MAX_MAIL_ROWS = 2_000
_MAX_MAIL_COLS = 256
_UNIT_QTY_RE = re.compile(
    r"^\s*(\d+)\s*(?:UNITS?|SETS?|PKGS?|PACKAGES?|台|件|箱)?\s*$", re.I)
_CELL_COORD_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([1-9]\d*)$")
_LEADING_ZERO_RE = re.compile(r"^[+-]?0\d+")


# ----------------------------------------------------------------------
# Errors & JSON helpers
# ----------------------------------------------------------------------

class EvidenceError(ValueError):
    """Blocking deterministic evidence failure carrying a stable issue code."""

    def __init__(self, code: str, message: str, *, expected: Any = None,
                 actual: Any = None, evidence_ref: Optional[dict] = None):
        super().__init__(message)
        self.code = code
        self.expected = expected
        self.actual = actual
        self.evidence_ref = evidence_ref


class ManifestError(EvidenceError):
    """Manifest construction or source-file safety failure."""


def _json_safe(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    return value


def canonical_declaration_digest(declaration: dict) -> str:
    """Deterministic SHA-256 hex digest of the canonical declaration JSON."""
    canonical = json.dumps(
        _json_safe(declaration), sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _is_reparse_point(path: Path) -> bool:
    if os.name != "nt":
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _sha256_file(path: Path) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ManifestError("SOURCE_UNREADABLE", f"无法打开来源文件：{exc}") from exc
    try:
        with os.fdopen(fd, "rb") as stream:
            digest = hashlib.sha256()
            while True:
                chunk = stream.read(1 << 16)
                if not chunk:
                    break
                digest.update(chunk)
            return digest.hexdigest()
    except OSError as exc:
        raise ManifestError("SOURCE_UNREADABLE", f"读取来源文件失败：{exc}") from exc


# ----------------------------------------------------------------------
# Source manifest & safe loading
# ----------------------------------------------------------------------

@dataclass(frozen=True)
class ManifestEntry:
    """One read-only source file bound to a ticket and input revision."""

    file_id: str
    path: str
    filename: str
    kind: str
    sha256: str
    ticket_id: str
    input_revision: Any

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ManifestEntry":
        if not isinstance(data, Mapping):
            raise ManifestError("MANIFEST_INVALID", "清单条目必须是对象")
        file_id = str(data.get("file_id") or "").strip()
        raw_path = str(data.get("path") or "").strip()
        sha256 = str(data.get("sha256") or "").strip().lower()
        ticket_id = str(data.get("ticket_id") or "").strip()
        if not file_id or not raw_path or not ticket_id:
            raise ManifestError(
                "MANIFEST_INVALID", "清单条目必须包含 file_id、path、ticket_id")
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise ManifestError(
                "MANIFEST_INVALID", f"文件 {file_id!r} 的 sha256 格式非法")
        filename = str(data.get("filename") or Path(raw_path).name)
        kind = str(data.get("kind") or "").strip()
        if not kind:
            suffix = Path(filename).suffix.lower()
            kind = {".xlsx": "workbook", ".xls": "workbook",
                    ".eml": "eml"}.get(suffix, "mail_html")
        if kind not in VALID_KINDS:
            raise ManifestError(
                "MANIFEST_INVALID", f"文件 {file_id!r} 的 kind 不受支持：{kind!r}")
        return cls(
            file_id=file_id, path=raw_path, filename=filename, kind=kind,
            sha256=sha256, ticket_id=ticket_id,
            input_revision=data.get("input_revision"),
        )

    def to_dict(self) -> dict:
        return {
            "file_id": self.file_id,
            "path": self.path,
            "filename": self.filename,
            "kind": self.kind,
            "sha256": self.sha256,
            "ticket_id": self.ticket_id,
            "input_revision": self.input_revision,
        }


@dataclass
class _WorkbookView:
    filename: str
    sheetnames: list[str]
    sheet_states: dict[str, str]
    cells: dict[str, dict[tuple[int, int], Any]]

    def cell(self, sheet: str, row: int, col: int) -> Any:
        return self.cells.get(sheet, {}).get((row, col))


@dataclass
class _MailView:
    filename: str
    message_id: Optional[str]
    tables: dict[int, list[list[str]]]
    quoted_tables: set[int]

    def cell(self, table_index: int, row: int, col: int) -> str:
        rows = self.tables.get(table_index)
        if rows is None or row < 1 or row > len(rows):
            raise EvidenceError(
                "MAIL_CELL_NOT_FOUND",
                f"{self.filename} 邮件表 #{table_index} 不存在第 {row} 行")
        cells = rows[row - 1]
        if col < 1 or col > len(cells):
            raise EvidenceError(
                "MAIL_CELL_NOT_FOUND",
                f"{self.filename} 邮件表 #{table_index} 第 {row} 行不存在第 {col} 列")
        return cells[col - 1]


class SourceManifest:
    """Read-only, hash-pinned manifest of source files for one or more tickets."""

    def __init__(self, entries: Iterable[ManifestEntry | Mapping[str, Any]], *,
                 base_dir: str | Path | None = None,
                 ticket_id: Optional[str] = None):
        self.base_dir = Path(base_dir) if base_dir is not None else None
        self.ticket_id = str(ticket_id) if ticket_id is not None else None
        self.entries: dict[str, ManifestEntry] = {}
        for raw in entries:
            entry = raw if isinstance(raw, ManifestEntry) else ManifestEntry.from_dict(raw)
            if entry.file_id in self.entries:
                raise ManifestError(
                    "MANIFEST_INVALID", f"重复的 file_id：{entry.file_id!r}")
            self._check_path_syntax(entry)
            self.entries[entry.file_id] = entry

    def _candidate_path(self, entry: ManifestEntry) -> Path:
        raw = Path(entry.path)
        if ".." in raw.parts:
            raise ManifestError(
                "SOURCE_PATH_TRAVERSAL", f"来源路径禁止包含 ..：{entry.path!r}")
        if raw.is_absolute():
            return raw
        if self.base_dir is not None:
            return self.base_dir / raw
        return Path(os.getcwd()) / raw

    def _check_path_syntax(self, entry: ManifestEntry) -> None:
        candidate = self._candidate_path(entry)
        if self.base_dir is not None and candidate.is_absolute():
            base_abs = Path(os.path.abspath(self.base_dir))
            cand_abs = Path(os.path.abspath(candidate))
            if cand_abs != base_abs and base_abs not in cand_abs.parents:
                raise ManifestError(
                    "SOURCE_PATH_TRAVERSAL",
                    f"来源文件超出清单根目录：{entry.path!r}")
        link = hierarchy_symlink(candidate)
        if link is not None:
            raise ManifestError(
                "SOURCE_SYMLINK", f"来源路径包含符号链接，拒绝读取：{link}")

    def _resolve(self, file_id: Any, ticket_id: Optional[str] = None) -> ManifestEntry:
        fid = str(file_id or "")
        entry = self.entries.get(fid)
        if entry is None:
            raise EvidenceError(
                "FILE_NOT_IN_MANIFEST", f"file_id {fid!r} 不在本票只读清单中")
        if self.ticket_id is not None and entry.ticket_id != self.ticket_id:
            raise EvidenceError(
                "FILE_NOT_IN_MANIFEST",
                f"文件 {fid!r} 属于票 {entry.ticket_id!r}，不属于本票 {self.ticket_id!r}")
        if ticket_id is not None and entry.ticket_id != str(ticket_id):
            raise EvidenceError(
                "FILE_NOT_IN_MANIFEST",
                f"文件 {fid!r} 属于票 {entry.ticket_id!r}，不属于当前票 {ticket_id!r}")
        return entry

    def checked_path(self, file_id: str, ticket_id: Optional[str] = None) -> tuple[ManifestEntry, Path]:
        """Verify ticket ownership, symlink-free regular file, and SHA-256."""
        entry = self._resolve(file_id, ticket_id)
        path = self._candidate_path(entry)
        link = hierarchy_symlink(path)
        if link is not None or os.path.islink(path) or _is_reparse_point(path):
            raise ManifestError(
                "SOURCE_SYMLINK", f"来源文件为符号链接或重解析点：{link or path}")
        try:
            st = os.lstat(path)
        except OSError as exc:
            raise ManifestError("SOURCE_NOT_FOUND", f"来源文件不存在：{path}") from exc
        if not stat.S_ISREG(st.st_mode):
            raise ManifestError("SOURCE_NOT_REGULAR_FILE", f"来源不是常规文件：{path}")
        digest = _sha256_file(path)
        if digest != entry.sha256:
            raise ManifestError(
                "MANIFEST_HASH_MISMATCH",
                f"文件 {entry.filename} 的 SHA-256 与清单不符",
                expected=entry.sha256, actual=digest)
        return entry, path

    def load_workbook(self, file_id: str, ticket_id: Optional[str] = None) -> _WorkbookView:
        entry, path = self.checked_path(file_id, ticket_id)
        suffix = path.suffix.lower()
        if suffix not in (".xlsx", ".xls") and entry.kind == "workbook":
            raise ManifestError(
                "UNSUPPORTED_SOURCE", f"不支持的工作簿格式：{entry.filename}")
        if suffix == ".xls":
            return self._load_xls(entry, path)
        return self._load_xlsx(entry, path)

    @staticmethod
    def _load_xlsx(entry: ManifestEntry, path: Path) -> _WorkbookView:
        try:
            wb = load_workbook(path, read_only=True, data_only=True)
        except Exception as exc:
            raise ManifestError(
                "SOURCE_UNREADABLE", f"无法解析 xlsx 工作簿 {entry.filename}：{exc}") from exc
        cells: dict[str, dict[tuple[int, int], Any]] = {}
        states: dict[str, str] = {}
        try:
            for name in wb.sheetnames:
                ws = wb[name]
                states[name] = str(getattr(ws, "sheet_state", "visible") or "visible")
                if (ws.max_row or 0) * max(ws.max_column or 0, 1) > _MAX_SHEET_CELLS:
                    raise ManifestError(
                        "SOURCE_TOO_LARGE", f"工作表 {name!r} 超出单元格安全上限")
                sheet_cells: dict[tuple[int, int], Any] = {}
                for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                    for c_idx, val in enumerate(row, start=1):
                        if val is not None:
                            sheet_cells[(r_idx, c_idx)] = val
                cells[name] = sheet_cells
        finally:
            wb.close()
        return _WorkbookView(entry.filename, list(wb.sheetnames), states, cells)

    @staticmethod
    def _load_xls(entry: ManifestEntry, path: Path) -> _WorkbookView:
        try:
            wb, _formula = load_workbook_pair(str(path))
        except Exception as exc:
            raise ManifestError(
                "SOURCE_UNREADABLE", f"无法解析 xls 工作簿 {entry.filename}：{exc}") from exc
        cells: dict[str, dict[tuple[int, int], Any]] = {}
        states: dict[str, str] = {}
        try:
            for name in wb.sheetnames:
                ws = wb[name]
                states[name] = str(getattr(ws, "sheet_state", "visible") or "visible")
                if (ws.max_row or 0) * max(ws.max_column or 0, 1) > _MAX_SHEET_CELLS:
                    raise ManifestError(
                        "SOURCE_TOO_LARGE", f"工作表 {name!r} 超出单元格安全上限")
                sheet_cells: dict[tuple[int, int], Any] = {}
                for r in range(1, ws.max_row + 1):
                    for c in range(1, ws.max_column + 1):
                        val = ws.cell(r, c).value
                        if val is not None:
                            sheet_cells[(r, c)] = val
                cells[name] = sheet_cells
        finally:
            close = getattr(wb, "close", None)
            if callable(close):
                close()
        return _WorkbookView(entry.filename, list(wb.sheetnames), states, cells)

    def load_mail(self, file_id: str, ticket_id: Optional[str] = None) -> _MailView:
        entry, path = self.checked_path(file_id, ticket_id)
        raw = path.read_bytes()
        message_id: Optional[str] = None
        if entry.kind == "eml" or path.suffix.lower() == ".eml":
            msg = email.message_from_bytes(raw, policy=policy.default)
            message_id = str(msg.get("Message-ID") or "").strip() or None
            html_part = msg.get_body(preferencelist=("html", "plain"))
            if html_part is None:
                payload = raw.decode("utf-8", "replace")
            else:
                content = html_part.get_content()
                if html_part.get_content_type() == "text/plain":
                    from html import escape
                    payload = f"<pre>{escape(content)}</pre>"
                else:
                    payload = content
        else:
            payload = raw.decode("utf-8", "replace")
        return _parse_mail_tables(payload, entry.filename, message_id)


def _parse_mail_tables(html: str, filename: str,
                       message_id: Optional[str] = None) -> _MailView:
    soup = BeautifulSoup(html or "", "lxml")
    tables: dict[int, list[list[str]]] = {}
    quoted: set[int] = set()
    for idx, table in enumerate(soup.find_all("table")):
        if _is_quoted(table):
            quoted.add(idx)
            continue
        rows: list[list[str]] = []
        for tr in _own_rows(table, limit=_MAX_MAIL_ROWS):
            cells = [
                c for c in tr.find_all(["td", "th"])
                if c.find_parent("tr") is tr and c.find_parent("table") is table
            ][: _MAX_MAIL_COLS]
            rows.append([_cell_text(c) for c in cells])
        tables[idx] = rows
    return _MailView(filename, message_id, tables, quoted)


# ----------------------------------------------------------------------
# Value comparison & evidence atom replay
# ----------------------------------------------------------------------

def _finite_decimal(value: Any) -> Optional[Decimal]:
    """Strict finite Decimal conversion rejecting bool, NaN, and Infinity."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        try:
            d = Decimal(str(value))
        except InvalidOperation:
            return None
        return d if d.is_finite() else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            d = to_decimal(text)
        except (InvalidOperation, ValueError):
            return None
        return d if (d is not None and d.is_finite()) else None
    return None


# IEEE-754 formula caches in real Excel workbooks carry noise such as
# 31.200000000000003. Tolerate only sub-nanounit float error on plain numeric
# fields; money/weight precision rules still reject cent-level differences and
# leading-zero identifiers remain strict strings.
_NUMERIC_EPSILON = Decimal("1e-9")


def _decimals_close(da: Optional[Decimal], dc: Optional[Decimal]) -> bool:
    return da is not None and dc is not None and abs(da - dc) <= _NUMERIC_EPSILON


def _values_equal_exact(actual: Any, claimed: Any) -> bool:
    """Numeric equality within 1e-9 float tolerance; trimmed string equality.

    Leading-zero identifiers (``"007"``, ``"01012100"``) are never collapsed
    into numbers: a numeric cell or value cannot silently match a string with
    a leading zero, and two strings are compared verbatim after trimming.
    """
    if isinstance(actual, bool) or isinstance(claimed, bool):
        return False
    if actual is None or claimed is None:
        return actual is None and claimed is None
    a_num = isinstance(actual, (int, float, Decimal))
    c_num = isinstance(claimed, (int, float, Decimal))
    if a_num and c_num:
        da, dc = _finite_decimal(actual), _finite_decimal(claimed)
        return _decimals_close(da, dc)
    if isinstance(actual, str) and isinstance(claimed, str):
        return actual.strip() == claimed.strip()
    if a_num and isinstance(claimed, str):
        if _LEADING_ZERO_RE.match(claimed.strip()):
            return False
        da, dc = _finite_decimal(actual), _finite_decimal(claimed)
        return _decimals_close(da, dc)
    if isinstance(actual, str) and c_num:
        if _LEADING_ZERO_RE.match(actual.strip()):
            return False
        da, dc = _finite_decimal(actual), _finite_decimal(claimed)
        return _decimals_close(da, dc)
    return False


def _cell_text_for_slice(actual: Any) -> str:
    if actual is None:
        return ""
    if isinstance(actual, str):
        return actual
    if isinstance(actual, float):
        return str(actual)
    if isinstance(actual, Decimal):
        return format(actual, "f")
    return str(actual)


@dataclass
class _ReplayContext:
    manifest: SourceManifest
    ticket_id: str
    input_revision: Any
    references: dict
    confirmations: dict[str, dict]
    allow_hidden_sheets: bool = False
    _workbooks: dict[str, _WorkbookView] = dc_field(default_factory=dict)
    _mails: dict[str, _MailView] = dc_field(default_factory=dict)
    _machines: Optional[MachineIndex] = None
    _countries: Optional[CountryIndex] = None

    def workbook(self, file_id: str) -> _WorkbookView:
        if file_id not in self._workbooks:
            self._workbooks[file_id] = self.manifest.load_workbook(file_id, self.ticket_id)
        return self._workbooks[file_id]

    def mail(self, file_id: str) -> _MailView:
        if file_id not in self._mails:
            self._mails[file_id] = self.manifest.load_mail(file_id, self.ticket_id)
        return self._mails[file_id]

    def machine_index(self) -> MachineIndex:
        if self._machines is None:
            self._machines = MachineIndex(
                self.references.get("machines"),
                self.references.get("machine_aliases"))
        return self._machines

    def country_index(self) -> CountryIndex:
        if self._countries is None:
            self._countries = CountryIndex(self.references.get("countries"))
        return self._countries


def _issue_from_error(exc: EvidenceError, field_path: str) -> "ValidationIssue":
    return ValidationIssue(
        code=exc.code, severity="blocking", field_path=field_path,
        message=str(exc), evidence_ref=_json_safe(exc.evidence_ref),
        expected=_json_safe(exc.expected), actual=_json_safe(exc.actual),
        correctable=exc.code not in ("UNSUPPORTED_DERIVED_OPERATION",),
    )


def _replay_slice_or_exact(actual: Any, atom: Mapping[str, Any], value: Any) -> None:
    raw = atom.get("raw")
    if "raw" in atom and not _values_equal_exact(actual, raw):
        raise EvidenceError(
            "EVIDENCE_RAW_MISMATCH",
            f"声明 raw={raw!r} 与来源实际值 {actual!r} 不一致",
            expected=actual, actual=raw)
    operation = atom.get("operation") or "exact"
    if operation == "exact":
        if not _values_equal_exact(actual, value):
            raise EvidenceError(
                "EVIDENCE_VALUE_MISMATCH",
                f"来源值 {actual!r} 与字段值 {value!r} 不一致",
                expected=actual, actual=value)
        return
    if operation == "extract_text":
        if "start" not in atom or "end" not in atom:
            raise EvidenceError(
                "EVIDENCE_SLICE_INVALID", "extract_text 必须提供整数 start 与 end")
        start, end = atom["start"], atom["end"]
        if (isinstance(start, bool) or isinstance(end, bool)
                or not isinstance(start, int) or not isinstance(end, int)):
            raise EvidenceError("EVIDENCE_SLICE_INVALID", "start/end 必须是整数")
        raw_str = _cell_text_for_slice(actual)
        if not (0 <= start < end <= len(raw_str)):
            raise EvidenceError(
                "EVIDENCE_SLICE_OUT_OF_BOUNDS",
                f"截取区间 [{start}, {end}) 超出原文长度 {len(raw_str)}",
                expected=f"0 <= start < end <= {len(raw_str)}", actual=[start, end])
        extracted = raw_str[start:end]
        if not _values_equal_exact(extracted, value):
            raise EvidenceError(
                "EVIDENCE_VALUE_MISMATCH",
                f"原文 [{start}:{end}] 截取 {extracted!r} 与字段值 {value!r} 不一致",
                expected=extracted, actual=value)
        return
    raise EvidenceError(
        "UNSUPPORTED_EVIDENCE_OPERATION", f"不支持的证据操作：{operation!r}")


def _parse_workbook_coord(cell_ref: Any) -> tuple[int, int]:
    if not isinstance(cell_ref, str):
        raise EvidenceError("INVALID_CELL_COORDINATE", f"非法单元格坐标：{cell_ref!r}")
    match = _CELL_COORD_RE.match(cell_ref.strip())
    if not match:
        raise EvidenceError("INVALID_CELL_COORDINATE", f"非法单元格坐标：{cell_ref!r}")
    col = column_index_from_string(match.group(1).upper())
    row = int(match.group(2))
    return row, col


def _model_key(text: Any) -> str:
    return " ".join(str(text).replace("\xa0", " ").split()).upper()


def _parse_machine_qty(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    d = _finite_decimal(value)
    if d is not None:
        return int(d) if d == d.to_integral_value() else None
    if isinstance(value, str):
        m = _UNIT_QTY_RE.match(value)
        if m:
            return int(m.group(1))
    return None


def _replay_atom(atom: Any, value: Any, field_path: str, ctx: _ReplayContext) -> None:
    if not isinstance(atom, Mapping):
        raise EvidenceError("EVIDENCE_INVALID", f"{field_path} 证据原子必须是对象")
    kind = atom.get("kind")
    ref = {k: v for k, v in atom.items() if k not in ("inputs",)}

    if kind == "workbook":
        wb = ctx.workbook(str(atom.get("file_id") or ""))
        sheet = atom.get("sheet")
        if sheet not in wb.cells:
            raise EvidenceError(
                "SHEET_NOT_FOUND", f"工作簿 {wb.filename} 中不存在工作表 {sheet!r}")
        if not ctx.allow_hidden_sheets and wb.sheet_states.get(sheet, "visible") != "visible":
            raise EvidenceError(
                "HIDDEN_SHEET_EVIDENCE",
                f"工作表 {sheet!r} 状态为 {wb.sheet_states.get(sheet)}，"
                "禁止默认依赖隐藏历史表作为证据")
        row, col = _parse_workbook_coord(atom.get("cell"))
        actual = wb.cell(sheet, row, col)
        if actual is None:
            raise EvidenceError(
                "CELL_EMPTY", f"单元格 {sheet}!{atom.get('cell')} 为空")
        _replay_slice_or_exact(actual, atom, value)
        return

    if kind == "mail_html":
        view = ctx.mail(str(atom.get("file_id") or ""))
        t_idx = atom.get("table_index")
        row = atom.get("row")
        col = atom.get("col")
        for label, num, minimum in (("table_index", t_idx, 0), ("row", row, 1), ("col", col, 1)):
            if isinstance(num, bool) or not isinstance(num, int) or num < minimum:
                raise EvidenceError(
                    "INVALID_MAIL_ADDRESS",
                    f"邮件证据 {label} 必须是 >= {minimum} 的整数，实际为 {num!r}")
        if t_idx in view.quoted_tables:
            raise EvidenceError(
                "QUOTED_MAIL_TABLE",
                f"邮件表 #{t_idx} 位于引用历史容器中，禁止作为当前事实证据")
        actual = view.cell(t_idx, row, col)
        _replay_slice_or_exact(actual, atom, value)
        return

    if kind == "confirmation":
        qid = str(atom.get("question_id") or "").strip()
        record = ctx.confirmations.get(qid)
        if record is None:
            raise EvidenceError(
                "CONFIRMATION_NOT_FOUND", f"业务确认 {qid!r} 不存在")
        if (str(record.get("ticket_id")) != str(ctx.ticket_id)
                or str(record.get("message_id")) != str(atom.get("message_id"))
                or str(record.get("field")) != str(atom.get("field"))):
            raise EvidenceError(
                "CONFIRMATION_MISMATCH",
                f"业务确认 {qid!r} 的票号、消息 ID 或字段与引用不符")
        status = record.get("status")
        if status != "valid":
            code = "AMBIGUOUS_CONFIRMATION" if status == "ambiguous" else "CONFIRMATION_INVALID"
            raise EvidenceError(
                code, f"业务确认 {qid!r} 状态为 {status!r}，非有效确认")
        rec_rev = record.get("input_revision")
        if (rec_rev is not None and str(rec_rev) != str(ctx.input_revision)) or (
                "input_revision" in atom
                and str(atom.get("input_revision")) != str(rec_rev)):
            raise EvidenceError(
                "STALE_CONFIRMATION",
                f"业务确认 {qid!r} 的输入版本已过期（{rec_rev!r} vs {ctx.input_revision!r}）")
        if ("evidence_digest" in atom
                and atom.get("evidence_digest") != record.get("evidence_digest")):
            raise EvidenceError(
                "STALE_CONFIRMATION",
                f"业务确认 {qid!r} 的证据摘要已变化，需重新确认")
        quote = atom.get("quote")
        if quote is not None and str(quote) and str(quote) not in str(record.get("raw") or ""):
            raise EvidenceError(
                "CONFIRMATION_QUOTE_MISMATCH",
                f"引文 {quote!r} 未在确认原文 {record.get('raw')!r} 中找到")
        resolved = record.get("resolved_value")
        if not _values_equal_exact(resolved, value) and not (
                record.get("resolved_name") and _values_equal_exact(record["resolved_name"], value)):
            raise EvidenceError(
                "CONFIRMATION_VALUE_MISMATCH",
                f"字段值 {value!r} 与业务确认结果 {resolved!r} 不一致",
                expected=resolved, actual=value)
        return

    if kind == "derived":
        if any(k in atom for k in _FORBIDDEN_EXPRESSION_KEYS):
            raise EvidenceError(
                "UNSUPPORTED_DERIVED_OPERATION",
                "派生值禁止携带任意表达式或代码字段")
        op = atom.get("operation")
        if op not in DERIVED_OPERATIONS:
            raise EvidenceError(
                "UNSUPPORTED_DERIVED_OPERATION",
                f"不支持的派生运算：{op!r}（仅允许 {sorted(DERIVED_OPERATIONS)}）")
        rule_version = atom.get("rule_version")
        if not isinstance(rule_version, str) or not rule_version.strip():
            raise EvidenceError("INVALID_DERIVED_SPEC", "派生值必须提供非空 rule_version")
        precision = atom.get("precision", 2)
        if isinstance(precision, bool) or not isinstance(precision, int) or precision < 0:
            raise EvidenceError("INVALID_DERIVED_SPEC", f"非法派生精度：{precision!r}")
        inputs = atom.get("inputs")
        if not isinstance(inputs, list) or not inputs:
            raise EvidenceError("INVALID_DERIVED_SPEC", "派生值必须提供非空 inputs")
        input_values: dict[str, Any] = {}
        for idx, inp in enumerate(inputs):
            if not isinstance(inp, Mapping) or not str(inp.get("name") or "").strip():
                raise EvidenceError("INVALID_DERIVED_SPEC", f"派生输入 #{idx} 缺少 name")
            input_issues = verify_envelope(inp, f"{field_path}.inputs[{idx}]", ctx)
            if input_issues:
                first_issue = input_issues[0]
                raise EvidenceError(
                    first_issue.code, first_issue.message,
                    expected=first_issue.expected, actual=first_issue.actual,
                    evidence_ref=first_issue.evidence_ref)
            input_values[str(inp["name"])] = inp.get("value")
        computed = _compute_derived(op, inputs, input_values, precision)
        if op == "normalize_so":
            if not _values_equal_exact(computed, value):
                raise EvidenceError(
                    "DERIVED_VALUE_MISMATCH",
                    f"派生结果 {computed!r} 与字段值 {value!r} 不一致",
                    expected=computed, actual=value)
        else:
            quantum = Decimal(1).scaleb(-precision)
            cv = _finite_decimal(value)
            if cv is None or cv != cv.quantize(quantum) or computed != cv:
                raise EvidenceError(
                    "DERIVED_VALUE_MISMATCH",
                    f"按精度 {precision} 复算结果 {computed} 与字段值 {value!r} 不一致",
                    expected=str(computed), actual=value)
        return

    if kind == "reference":
        if "db_version" not in atom or not isinstance(atom.get("db_version"), str):
            raise EvidenceError("REFERENCE_VERSION_MISMATCH", "参考证据缺少 db_version")
        if atom.get("db_version") != ctx.references.get("db_version"):
            raise EvidenceError(
                "REFERENCE_VERSION_MISMATCH",
                f"参考库版本 {atom.get('db_version')!r} 与宿主版本 "
                f"{ctx.references.get('db_version')!r} 不一致")
        db_kind = atom.get("db_kind")
        match_key = atom.get("match_key")
        field_name = atom.get("field")
        if db_kind == "machine_library":
            idx = ctx.machine_index()
            entry = idx.match(match_key, atom.get("destination_scope"))
            if entry is None:
                target = idx.alias_target(match_key) or match_key
                if _model_key(target) in idx.deferred_unconfirmed:
                    raise EvidenceError(
                        "UNCONFIRMED_SPECIAL_RULE",
                        f"机型 {match_key!r} 的特殊配置规则未经业务确认")
                raise EvidenceError(
                    "REFERENCE_NOT_FOUND", f"机型库中未找到 {match_key!r}")
            expected_val = entry.get(field_name)
            if expected_val is None or not _values_equal_exact(expected_val, value):
                raise EvidenceError(
                    "REFERENCE_VALUE_MISMATCH",
                    f"机型库字段 {field_name}={expected_val!r} 与声明值 {value!r} 不一致",
                    expected=expected_val, actual=value)
            return
        if db_kind == "country_index":
            c_idx = ctx.country_index()
            alpha3 = c_idx.resolve(match_key)
            if alpha3 is None:
                raise EvidenceError(
                    "REFERENCE_NOT_FOUND", f"国家库中未找到 {match_key!r}")
            if field_name == "name":
                expected_val = c_idx.name_of(alpha3)
            else:
                expected_val = alpha3
            if not _values_equal_exact(expected_val, value):
                raise EvidenceError(
                    "REFERENCE_VALUE_MISMATCH",
                    f"国家库字段 {field_name}={expected_val!r} 与声明值 {value!r} 不一致",
                    expected=expected_val, actual=value)
            return
        raise EvidenceError("UNSUPPORTED_REFERENCE_KIND", f"不支持的参考库类型：{db_kind!r}")

    raise EvidenceError("UNSUPPORTED_EVIDENCE_KIND", f"不支持的证据类型：{kind!r}")


def _compute_derived(op: str, inputs: list, named: dict[str, Any], precision: int) -> Any:
    quantum = Decimal(1).scaleb(-precision)
    with localcontext() as ctx:
        ctx.prec = 50
        if op == "normalize_so":
            if len(inputs) != 1:
                raise EvidenceError("INVALID_DERIVED_SPEC", "normalize_so 需要 1 个输入")
            return normalize_so(str(inputs[0].get("value") or ""))

        def num_at(idx: int, label: str) -> Decimal:
            d = _finite_decimal(inputs[idx].get("value"))
            if d is None:
                raise EvidenceError(
                    "INVALID_DERIVED_SPEC", f"派生输入 {label} 不是有限数值")
            return d

        def num_named(*keys: str, fallback_idx: int, label: str) -> Decimal:
            for k in keys:
                if k in named:
                    d = _finite_decimal(named[k])
                    if d is None:
                        raise EvidenceError("INVALID_DERIVED_SPEC", f"派生输入 {k} 不是有限数值")
                    return d
            return num_at(fallback_idx, label)

        if op == "multiply":
            if len(inputs) != 2:
                raise EvidenceError("INVALID_DERIVED_SPEC", "multiply 需要 2 个输入")
            result = num_at(0, "a") * num_at(1, "b")
        elif op == "divide":
            if len(inputs) != 2:
                raise EvidenceError("INVALID_DERIVED_SPEC", "divide 需要 2 个输入")
            denominator = num_at(1, "divisor")
            if denominator == 0:
                raise EvidenceError("DERIVED_DIVISION_BY_ZERO", "派生除法除数为零")
            result = num_at(0, "dividend") / denominator
        elif op in ("add", "sum"):
            result = sum((num_at(i, str(i)) for i in range(len(inputs))), Decimal(0))
        elif op == "subtract":
            if len(inputs) < 2:
                raise EvidenceError("INVALID_DERIVED_SPEC", "subtract 至少需要 2 个输入")
            result = num_at(0, "minuend") - sum(
                (num_at(i, str(i)) for i in range(1, len(inputs))), Decimal(0))
        elif op == "round_half_up":
            if len(inputs) != 1:
                raise EvidenceError("INVALID_DERIVED_SPEC", "round_half_up 需要 1 个输入")
            result = num_at(0, "value")
        elif op == "allocate_by_weight":
            if len(inputs) < 3:
                raise EvidenceError(
                    "INVALID_DERIVED_SPEC", "allocate_by_weight 需要 weight、total_weight、amount 三个输入")
            weight = num_named("weight", "part_weight", fallback_idx=0, label="weight")
            total_weight = num_named("total_weight", fallback_idx=1, label="total_weight")
            amount = num_named("amount", "total_amount", "value", fallback_idx=2, label="amount")
            if total_weight == 0:
                raise EvidenceError("DERIVED_DIVISION_BY_ZERO", "按重分摊总重为零")
            result = weight / total_weight * amount
        else:  # pragma: no cover - guarded by caller allowlist
            raise EvidenceError("UNSUPPORTED_DERIVED_OPERATION", f"不支持运算 {op!r}")
        return result.quantize(quantum, rounding=ROUND_HALF_UP)


def verify_envelope(envelope: Any, field_path: str, ctx: _ReplayContext) -> list["ValidationIssue"]:
    """Validate one ``{"value": ..., "evidence": [...]}`` envelope."""
    if not isinstance(envelope, Mapping) or "value" not in envelope:
        return [ValidationIssue(
            code="INVALID_FIELD_ENVELOPE", severity="blocking", field_path=field_path,
            message=f"{field_path} 必须是包含 value 与 evidence 的字段对象")]
    atoms = envelope.get("evidence")
    if not isinstance(atoms, list) or not atoms:
        return [ValidationIssue(
            code="MISSING_EVIDENCE", severity="blocking", field_path=field_path,
            message=f"{field_path} 缺少非空 evidence 证据列表")]
    issues: list[ValidationIssue] = []
    for idx, atom in enumerate(atoms):
        try:
            _replay_atom(atom, envelope.get("value"), f"{field_path}[{idx}]", ctx)
        except EvidenceError as exc:
            issues.append(_issue_from_error(exc, f"{field_path}.evidence[{idx}]"))
    return issues


def replay_evidence(value: Any, evidence: list, *,
                    manifest: SourceManifest | Sequence[ManifestEntry | Mapping[str, Any]],
                    ticket_id: Optional[str] = None,
                    input_revision: Any = None,
                    references: Optional[dict] = None,
                    confirmations: Optional[Mapping[str, dict]] = None,
                    allow_hidden_sheets: bool = False) -> list["ValidationIssue"]:
    """Public helper replaying a single field's evidence atoms."""
    src = manifest if isinstance(manifest, SourceManifest) else SourceManifest(
        manifest, ticket_id=ticket_id)
    tid = ticket_id or src.ticket_id or ""
    if confirmations and not isinstance(confirmations, Mapping):
        conf_map = {str(c["question_id"]): c for c in confirmations}
    else:
        conf_map = dict(confirmations or {})
    ctx = _ReplayContext(
        manifest=src, ticket_id=tid, input_revision=input_revision,
        references=dict(references or {}), confirmations=conf_map,
        allow_hidden_sheets=allow_hidden_sheets)
    return verify_envelope({"value": value, "evidence": evidence}, "field", ctx)


# ----------------------------------------------------------------------
# Validation report types
# ----------------------------------------------------------------------

@dataclass
class ValidationIssue:
    code: str
    severity: str = "blocking"  # "blocking" | "warning"
    field_path: str = ""
    message: str = ""
    evidence_ref: Optional[dict] = None
    expected: Any = None
    actual: Any = None
    correctable: bool = False

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "field_path": self.field_path,
            "message": self.message,
            "evidence_ref": _json_safe(self.evidence_ref),
            "expected": _json_safe(self.expected),
            "actual": _json_safe(self.actual),
            "correctable": self.correctable,
        }


@dataclass
class ValidationReport:
    ok: bool
    ticket_id: Any = None
    input_revision: Any = None
    business_type: Optional[str] = None
    declaration_digest: str = ""
    blocking_issues: list[ValidationIssue] = dc_field(default_factory=list)
    warnings: list[ValidationIssue] = dc_field(default_factory=list)
    checked_items: list[str] = dc_field(default_factory=list)
    summary: dict = dc_field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "ticket_id": self.ticket_id,
            "input_revision": self.input_revision,
            "business_type": self.business_type,
            "declaration_digest": self.declaration_digest,
            "blocking_issues": [i.to_dict() for i in self.blocking_issues],
            "warnings": [i.to_dict() for i in self.warnings],
            "checked_items": list(self.checked_items),
            "summary": _json_safe(self.summary),
        }


# ----------------------------------------------------------------------
# Full-ticket validation
# ----------------------------------------------------------------------

def _resolve_country(alpha_or_name: Any, countries: CountryIndex) -> Optional[str]:
    if not isinstance(alpha_or_name, str) or not alpha_or_name.strip():
        return None
    text = alpha_or_name.strip()
    if re.fullmatch(r"[A-Za-z]{3}", text):
        code = text.upper()
        if countries.known(code):
            return code
        return None
    return countries.resolve(text)


def _envelope_decimal(envelope: Any) -> Optional[Decimal]:
    if not isinstance(envelope, Mapping):
        return None
    return _finite_decimal(envelope.get("value"))


def _envelope_str(envelope: Any) -> Optional[str]:
    if not isinstance(envelope, Mapping):
        return None
    val = envelope.get("value")
    if val is None or isinstance(val, bool):
        return None
    return str(val).strip()


def _read_source_number(wb: _WorkbookView, sheet: str, row: int, col_letter: str) -> Optional[Decimal]:
    return _finite_decimal(wb.cell(sheet, row, column_index_from_string(col_letter)))


def _field_col_letter(envelope: Any) -> Optional[str]:
    """Column letter of the first workbook atom for a field envelope."""
    if not isinstance(envelope, Mapping):
        return None
    for atom in envelope.get("evidence") or []:
        if isinstance(atom, Mapping) and atom.get("kind") == "workbook":
            try:
                _r, col = _parse_workbook_coord(atom.get("cell"))
                return get_column_letter(col)
            except EvidenceError:
                continue
    return None


class _DeclarationValidator:
    def __init__(self, declaration: Mapping[str, Any],
                 manifest: SourceManifest | Sequence[ManifestEntry | Mapping[str, Any]],
                 references: Optional[dict], confirmations: Optional[Mapping[str, dict]],
                 approved_rules: Optional[Iterable[str]], allow_hidden_sheets: bool):
        self.decl = declaration
        self.manifest = manifest if isinstance(manifest, SourceManifest) else SourceManifest(
            manifest,
            ticket_id=str(declaration.get("ticket_id") or "") or None)
        self.ticket_id = declaration.get("ticket_id")
        self.input_revision = declaration.get("input_revision")
        self.references = dict(references or {})
        self.confirmations = dict(confirmations or {})
        self.approved_rules = set(approved_rules or ())
        self.ctx = _ReplayContext(
            manifest=self.manifest, ticket_id=str(self.ticket_id or ""),
            input_revision=self.input_revision, references=self.references,
            confirmations=self.confirmations, allow_hidden_sheets=allow_hidden_sheets)
        self.blocking: list[ValidationIssue] = []
        self.warnings: list[ValidationIssue] = []
        self.checked: list[str] = []
        self.summary: dict = {}

    def add(self, code: str, path: str, message: str, *,
            expected: Any = None, actual: Any = None,
            correctable: bool = True, severity: str = "blocking") -> None:
        issue = ValidationIssue(
            code=code, severity=severity, field_path=path, message=message,
            expected=_json_safe(expected), actual=_json_safe(actual),
            correctable=correctable)
        if severity == "warning":
            self.warnings.append(issue)
        else:
            self.blocking.append(issue)

    def check_field(self, envelope: Any, path: str) -> bool:
        issues = verify_envelope(envelope, path, self.ctx)
        self.blocking.extend(issues)
        self.checked.append(path)
        return not issues

    def check_header_country(self, path: str = "destination") -> Optional[str]:
        env = self.decl.get("destination")
        if not self.check_field(env, path):
            return None
        val = _envelope_str(env)
        code = _resolve_country(val, self.ctx.country_index())
        if code is None:
            self.add("UNKNOWN_COUNTRY", path,
                     f"目的国 {val!r} 无法唯一映射为有效 ISO 三位码",
                     actual=val)
            return None
        # Destination must come from a verified business confirmation (supplied
        # at intake or answered in Feishu), never inferred from workbook/mail text.
        atoms = env.get("evidence") if isinstance(env, Mapping) else None
        confirmed = any(
            isinstance(atom, Mapping)
            and atom.get("kind") == "confirmation"
            and isinstance(self.ctx.confirmations.get(str(atom.get("question_id"))), Mapping)
            and self.ctx.confirmations[str(atom.get("question_id"))].get("status") == "valid"
            and self.ctx.confirmations[str(atom.get("question_id"))].get("field") == "destination"
            for atom in (atoms or ())
        )
        if not confirmed:
            self.add(
                "MISSING_EVIDENCE", path,
                "目的国必须引用有效的业务确认记录（confirmation）；若尚无确认，"
                "请返回 ask_business 询问业务，禁止直接采用原件文本或自行推断",
                actual=val,
            )
            return None
        return code

    def run(self) -> ValidationReport:
        btype = self.decl.get("business_type")
        ticket_ok = isinstance(self.ticket_id, str) and bool(self.ticket_id.strip())
        rev_ok = (not isinstance(self.input_revision, bool)
                  and ((isinstance(self.input_revision, int) and self.input_revision >= 1)
                       or (isinstance(self.input_revision, str) and bool(self.input_revision.strip()))))
        if self.decl.get("schema_version") != SCHEMA_VERSION or not ticket_ok or not rev_ok:
            self.add("SCHEMA_INVALID", "declaration",
                     "schema_version 必须为 1，且提供非空 ticket_id 与有效 input_revision")
        if btype not in ("parts", "machine"):
            self.add("UNSUPPORTED_BUSINESS_TYPE", "business_type",
                     f"不支持的业务类型：{btype!r}")
        elif ticket_ok and rev_ok:
            self.check_field(self.decl.get("invoice_no"), "invoice_no")
            dest_code = self.check_header_country()
            if btype == "parts":
                self._validate_parts(dest_code)
            else:
                self._validate_machine(dest_code)
        return ValidationReport(
            ok=not self.blocking, ticket_id=self.ticket_id,
            input_revision=self.input_revision, business_type=btype,
            declaration_digest=canonical_declaration_digest(dict(self.decl)),
            blocking_issues=self.blocking, warnings=self.warnings,
            checked_items=self.checked, summary=self.summary)

    # ---------------- parts ----------------

    def _validate_parts(self, dest_code: Optional[str]) -> None:
        gross = _envelope_decimal(self.decl.get("gross_weight"))
        if not self.check_field(self.decl.get("gross_weight"), "gross_weight"):
            pass
        elif gross is None or gross <= 0:
            self.add("INVALID_NUMBER", "gross_weight", "毛重必须为正数", actual=gross)

        packages = _envelope_decimal(self.decl.get("packages"))
        if self.check_field(self.decl.get("packages"), "packages"):
            if packages is None or packages <= 0 or packages != packages.to_integral_value():
                self.add("INVALID_NUMBER", "packages", "件数必须为正整数", actual=packages)

        items = self.decl.get("items")
        if not isinstance(items, list) or not items:
            self.add("NO_RECORDS", "items", "配件明细不能为空")
            return

        cov = self.decl.get("coverage")
        cov_info = self._check_parts_coverage(items, cov)

        total_qty = Decimal(0)
        total_net = Decimal(0)
        declared_total = Decimal(0)
        numeric_fields = (("qty", True), ("unit_price", False),
                          ("line_amount", False), ("net_weight", False))
        text_fields = ("part_code", "product_name", "spec")

        for idx, item in enumerate(items):
            prefix = f"items[{idx}]"
            if not isinstance(item, Mapping):
                self.add("INVALID_ITEM", prefix, "明细项必须是对象")
                continue
            if "source_row" not in item and "source_rows" not in item:
                self.add("MISSING_SOURCE_ROW", f"{prefix}.source_row", "明细缺少 source_row/source_rows")
            for name in text_fields:
                if not self.check_field(item.get(name), f"{prefix}.{name}"):
                    continue
                if not _envelope_str(item[name]):
                    self.add("MISSING_FIELD", f"{prefix}.{name}", f"{name} 不能为空")
            hs_val = _envelope_str(item.get("hs_code"))
            if self.check_field(item.get("hs_code"), f"{prefix}.hs_code"):
                if not hs_val or not hs_val.isdigit():
                    self.add("INVALID_HS_CODE", f"{prefix}.hs_code",
                             "HS 编码必须为非空数字串并保留前导零", actual=hs_val)
            coo_val = _envelope_str(item.get("coo"))
            if self.check_field(item.get("coo"), f"{prefix}.coo"):
                if _resolve_country(coo_val, self.ctx.country_index()) is None:
                    self.add("UNKNOWN_COUNTRY", f"{prefix}.coo",
                             f"原产国 {coo_val!r} 无法映射为有效 ISO 三位码", actual=coo_val)

            vals: dict[str, Decimal] = {}
            for name, positive in numeric_fields:
                if not self.check_field(item.get(name), f"{prefix}.{name}"):
                    continue
                d = _envelope_decimal(item[name])
                if d is None or (d <= 0 if positive else d < 0):
                    self.add("INVALID_NUMBER", f"{prefix}.{name}",
                             f"{name} 必须是{'正' if positive else '非负'}有限数值", actual=d)
                else:
                    vals[name] = d
            if {"qty", "unit_price", "line_amount"} <= vals.keys():
                calc = (vals["qty"] * vals["unit_price"]).quantize(_CENT, rounding=ROUND_HALF_UP)
                line = vals["line_amount"].quantize(_CENT, rounding=ROUND_HALF_UP)
                if calc != line:
                    self.add("LINE_AMOUNT_MISMATCH", f"{prefix}.line_amount",
                             f"行金额 {line} 与 数量×单价 {calc} 不一致",
                             expected=str(calc), actual=str(line))
            if {"qty", "line_amount", "net_weight"} <= vals.keys():
                total_qty += vals["qty"]
                declared_total += vals["line_amount"]
                total_net += vals["net_weight"]

        if cov_info is not None:
            self._check_split_merge_conservation(items, cov_info)

        self.summary.update({
            "declared_total": str(declared_total),
            "total_qty": str(total_qty),
            "total_net_weight": str(total_net),
        })
        summary = self.decl.get("summary")
        if not isinstance(summary, Mapping):
            self.add("MISSING_SUMMARY", "summary", "缺少汇总对象 summary")
            return
        for key, computed in (("total_qty", total_qty), ("total_net_weight", total_net),
                              ("declared_total", declared_total)):
            if key not in summary:
                continue
            raw_env = summary[key]
            if isinstance(raw_env, Mapping):
                if not self.check_field(raw_env, f"summary.{key}"):
                    continue
                claimed: Any = raw_env.get("value")
            else:
                claimed = raw_env
            if not _decimals_close(_finite_decimal(claimed), computed):
                self.add("SUMMARY_TOTAL_MISMATCH", f"summary.{key}",
                         f"{key} 汇总 {claimed!r} 与明细合计 {computed} 不一致",
                         expected=str(computed), actual=str(claimed))

        if not self.check_field(summary.get("source_invoice_total"), "summary.source_invoice_total"):
            return
        invoice_total = _envelope_decimal(summary["source_invoice_total"])
        if invoice_total is None:
            self.add("INVALID_NUMBER", "summary.source_invoice_total", "发票总额不是有效数值")
            return
        self.summary["source_invoice_total"] = str(invoice_total)
        residual = declared_total - invoice_total
        rule_id = summary.get("rule_id")
        if rule_id == CARE_KIT_RULE_ID:
            if rule_id not in self.approved_rules:
                self.add("UNAPPROVED_RULE", "summary.rule_id",
                         f"规则 {rule_id} 未获批准，禁止套用")
            elif abs(residual) > CARE_KIT_MAX_RESIDUAL:
                self.add("CARE_KIT_RESIDUAL_EXCEEDED", "summary.declared_total",
                         f"Care Kit 舍入残差 {abs(residual)} 超过允许上限 {CARE_KIT_MAX_RESIDUAL}",
                         expected=f"abs(diff) <= {CARE_KIT_MAX_RESIDUAL}", actual=str(abs(residual)))
            else:
                self.summary["care_kit_residual"] = str(residual)
        elif abs(residual) > _NUMERIC_EPSILON:
            self.add("TOTAL_MISMATCH", "summary.declared_total",
                     f"非 Care Kit 票申报合计 {declared_total} 与发票总额 {invoice_total} 不一致",
                     expected=str(invoice_total), actual=str(declared_total))

    def _check_parts_coverage(self, items: list, cov: Any) -> Optional[dict]:
        if not isinstance(cov, Mapping):
            self.add("MISSING_COVERAGE", "coverage", "缺少明细覆盖声明 coverage")
            return None
        fid = str(cov.get("file_id") or "")
        sheet = cov.get("sheet")
        first_row, last_row = cov.get("first_row"), cov.get("last_row")
        if (isinstance(first_row, bool) or isinstance(last_row, bool)
                or not isinstance(first_row, int) or not isinstance(last_row, int)
                or first_row < 1 or last_row < first_row):
            self.add("INVALID_COVERAGE", "coverage", "覆盖行区间非法")
            return None
        try:
            col_idx = _parse_key_column(cov.get("key_column"))
        except EvidenceError as exc:
            self.add(exc.code, "coverage.key_column", str(exc))
            return None
        try:
            wb = self.ctx.workbook(fid)
        except EvidenceError as exc:
            self.blocking.append(_issue_from_error(exc, "coverage.file_id"))
            return None
        if sheet not in wb.cells:
            self.add("SHEET_NOT_FOUND", "coverage.sheet", f"工作表 {sheet!r} 不存在")
            return None
        if not self.ctx.allow_hidden_sheets and wb.sheet_states.get(sheet, "visible") != "visible":
            self.add("HIDDEN_SHEET_EVIDENCE", "coverage.sheet",
                     f"覆盖工作表 {sheet!r} 为隐藏表，禁止默认依赖")
            return None

        actual_rows = {
            r for r in range(first_row, last_row + 1)
            if wb.cell(sheet, r, col_idx) not in (None, "")
        }
        excluded: dict[int, str] = {}
        for ex in cov.get("excluded_rows") or []:
            if not isinstance(ex, Mapping) or isinstance(ex.get("row"), bool) or not isinstance(ex.get("row"), int):
                self.add("INVALID_COVERAGE", "coverage.excluded_rows", "排除行格式非法")
                continue
            r = ex["row"]
            reason = str(ex.get("reason") or "").strip()
            if not reason:
                self.add("UNEXPLAINED_EXCLUDED_ROW", f"coverage.excluded_rows[{r}]",
                         f"排除行 {r} 未说明原因")
            excluded[r] = reason

        splits = [s for s in (cov.get("splits") or []) if isinstance(s, Mapping)]
        merges = [m for m in (cov.get("merges") or []) if isinstance(m, Mapping)]
        split_rows = {s.get("source_row") for s in splits}
        merge_groups = {m.get("target_index"): m.get("source_rows") for m in merges}

        row_owners: dict[int, list[int]] = {}
        merged_indices: set[int] = set()
        for idx, item in enumerate(items):
            prefix = f"items[{idx}]"
            if not isinstance(item, Mapping):
                continue
            if idx in merge_groups:
                rows = item.get("source_rows") or merge_groups[idx]
                merged_indices.add(idx)
            elif "source_rows" in item:
                rows = item.get("source_rows")
                merged_indices.add(idx)
            else:
                rows = [item.get("source_row")]
            if not isinstance(rows, list) or not rows:
                self.add("MISSING_SOURCE_ROW", f"{prefix}.source_row", "明细缺少有效来源行")
                continue
            norm_rows = []
            for r in rows:
                if isinstance(r, bool) or not isinstance(r, int) or r not in actual_rows or r in excluded:
                    self.add("COVERAGE_OUT_OF_RANGE", f"{prefix}.source_row",
                             f"来源行 {r!r} 不在覆盖区有效非空行内或已被排除")
                else:
                    norm_rows.append(r)
                    row_owners.setdefault(r, []).append(idx)
            for atom_field in ("part_code", "qty", "unit_price", "line_amount",
                               "net_weight", "coo", "hs_code", "product_name", "spec"):
                env = item.get(atom_field)
                if not isinstance(env, Mapping):
                    continue
                for atom in env.get("evidence") or []:
                    if not (isinstance(atom, Mapping) and atom.get("kind") == "workbook"):
                        continue
                    if atom.get("file_id") != fid or atom.get("sheet") != sheet:
                        continue
                    try:
                        atom_row, _c = _parse_workbook_coord(atom.get("cell"))
                    except EvidenceError:
                        continue
                    if atom_row not in norm_rows and not (len(norm_rows) == 1 and atom_row == norm_rows[0]):
                        self.add("CROSS_ROW_MISMATCH", f"{prefix}.{atom_field}",
                                 f"{atom_field} 证据单元格 {atom.get('cell')} 行 {atom_row} 与明细来源行 {norm_rows} 不一致")

        for s in splits:
            src = s.get("source_row")
            targets = s.get("target_indices")
            if not str(s.get("reason") or "").strip():
                self.add("UNEXPLAINED_SPLIT", "coverage.splits", f"拆分行 {src} 未说明原因")
            if not isinstance(targets, list) or len(targets) < 2 or any(
                    isinstance(t, bool) or not isinstance(t, int) or not (0 <= t < len(items)) for t in targets):
                self.add("INVALID_SPLIT", "coverage.splits", f"拆分行 {src} 的 target_indices 非法")
            else:
                for t in targets:
                    if row_owners.get(src) and t not in row_owners[src]:
                        row_owners.setdefault(src, []).append(t)
                    elif src not in row_owners:
                        row_owners.setdefault(src, []).append(t)

        for r, owners in row_owners.items():
            if r in excluded:
                self.add("COVERAGE_DUPLICATE_ROW", f"items[{owners[0]}].source_row",
                         f"第 {r} 行已被排除却又被明细引用")
            elif len(owners) > 1 and r not in split_rows:
                self.add("COVERAGE_DUPLICATE_ROW", f"items[{owners[1]}].source_row",
                         f"来源第 {r} 行被多个明细重复引用且未声明拆分")
        for missing in sorted(actual_rows - set(row_owners) - set(excluded)):
            self.add("COVERAGE_MISSING_ROW", "coverage",
                     f"覆盖区第 {missing} 行存在非空关键列但未纳入明细或排除清单")
        self.checked.append("coverage")
        return {"wb": wb, "sheet": sheet, "splits": splits, "merges": merges,
                "excluded": excluded}

    def _check_split_merge_conservation(self, items: list, info: dict) -> None:
        wb, sheet = info["wb"], info["sheet"]
        for s in info["splits"]:
            src = s.get("source_row")
            targets = s.get("target_indices")
            if not isinstance(targets, list) or not all(
                    isinstance(t, int) and not isinstance(t, bool) and 0 <= t < len(items) for t in targets):
                continue
            for field_name in ("qty", "net_weight", "line_amount"):
                env0 = items[targets[0]].get(field_name)
                col = _field_col_letter(env0)
                if col is None:
                    continue
                source_val = _read_source_number(wb, sheet, src, col)
                split_vals = [_envelope_decimal(items[t].get(field_name)) for t in targets]
                if source_val is None or any(v is None for v in split_vals):
                    self.add("CONSERVATION_MISMATCH", "coverage.splits",
                             f"拆分行 {src} 的 {field_name} 无法从原件复核")
                elif sum(split_vals, Decimal(0)) != source_val:
                    self.add("CONSERVATION_MISMATCH", "coverage.splits",
                             f"拆分行 {src} 的 {field_name} 合计 {sum(split_vals)} != 原行 {source_val}",
                             expected=str(source_val), actual=str(sum(split_vals)))
        for m in info["merges"]:
            rows = m.get("source_rows")
            target = m.get("target_index")
            if not str(m.get("reason") or "").strip():
                self.add("UNEXPLAINED_MERGE", "coverage.merges", "合并明细未说明原因")
            if (not isinstance(rows, list) or len(rows) < 2
                    or isinstance(target, bool) or not isinstance(target, int)
                    or not (0 <= target < len(items))):
                self.add("INVALID_MERGE", "coverage.merges", "合并声明格式非法")
                continue
            item = items[target]
            if item.get("source_rows") and list(item["source_rows"]) != list(rows):
                self.add("CONSERVATION_MISMATCH", "coverage.merges",
                         f"合并明细 source_rows {item.get('source_rows')} 与声明 {rows} 不一致")
            for field_name in ("qty", "net_weight", "line_amount"):
                col = _field_col_letter(item.get(field_name))
                if col is None:
                    continue
                src_vals = [_read_source_number(wb, sheet, r, col) for r in rows]
                target_val = _envelope_decimal(item.get(field_name))
                if target_val is None or any(v is None for v in src_vals):
                    self.add("CONSERVATION_MISMATCH", "coverage.merges",
                             f"合并行 {rows} 的 {field_name} 无法从原件复核")
                elif sum(src_vals, Decimal(0)) != target_val:
                    self.add("CONSERVATION_MISMATCH", "coverage.merges",
                             f"合并行 {rows} 的 {field_name} 合计 {sum(src_vals)} != 明细 {target_val}",
                             expected=str(sum(src_vals)), actual=str(target_val))

    # ---------------- machine ----------------

    def _validate_machine(self, dest_code: Optional[str]) -> None:
        machines = self.decl.get("machines")
        if not isinstance(machines, list) or not machines:
            self.add("NO_RECORDS", "machines", "整机明细不能为空")
            return

        seen_mso: dict[str, int] = {}
        seen_serial: dict[str, int] = {}
        required_text = ("mso", "model", "serial_number", "pin", "engine",
                         "dealer_code", "dealer_order", "order", "hs_code",
                         "product_name", "declaration")
        total_price = Decimal(0)
        total_net = Decimal(0)
        machine_msos: list[str] = []

        for idx, m in enumerate(machines):
            prefix = f"machines[{idx}]"
            if not isinstance(m, Mapping):
                self.add("INVALID_ITEM", prefix, "整机项必须是对象")
                continue
            mail_locs: set[tuple[Any, Any, Any]] = set()
            for name in required_text:
                if not self.check_field(m.get(name), f"{prefix}.{name}"):
                    continue
                if not _envelope_str(m[name]):
                    self.add("MISSING_FIELD", f"{prefix}.{name}", f"{name} 不能为空")
            for name, envelope in m.items():
                if isinstance(envelope, Mapping):
                    for atom in envelope.get("evidence") or []:
                        if isinstance(atom, Mapping) and atom.get("kind") == "mail_html":
                            mail_locs.add((atom.get("file_id"), atom.get("table_index"), atom.get("row")))
            if len(mail_locs) > 1:
                self.add("CROSS_ROW_MISMATCH", prefix,
                         f"同一台机器的邮件证据来自多行：{sorted(mail_locs, key=str)}")

            mso = _envelope_str(m.get("mso"))
            if mso:
                machine_msos.append(mso)
                if mso in seen_mso:
                    self.add("DUPLICATE_MSO", f"{prefix}.mso",
                             f"MSO {mso!r} 与 machines[{seen_mso[mso]}] 重复")
                else:
                    seen_mso[mso] = idx
            serial = _envelope_str(m.get("serial_number"))
            if serial:
                if serial in seen_serial:
                    self.add("DUPLICATE_SERIAL", f"{prefix}.serial_number",
                             f"序列号 {serial!r} 与 machines[{seen_serial[serial]}] 重复")
                else:
                    seen_serial[serial] = idx
                ticket_kinds = {
                    e.kind for e in self.manifest.entries.values()
                    if e.ticket_id == str(self.ticket_id)
                }
                has_wb = "workbook" in ticket_kinds
                has_mail = bool(ticket_kinds & {"mail_html", "eml"})
                if has_wb and has_mail and isinstance(m.get("serial_number"), Mapping):
                    sn_kinds = {
                        a.get("kind") for a in (m["serial_number"].get("evidence") or [])
                        if isinstance(a, Mapping)
                    }
                    if "workbook" not in sn_kinds or not (sn_kinds & {"mail_html", "eml"}):
                        self.add(
                            "MISSING_CROSS_SOURCE_EVIDENCE",
                            f"{prefix}.serial_number",
                            "整机序列号须同时提供工作簿与邮件双来源证据以防跨源不一致",
                            expected=["mail_html", "workbook"],
                            actual=sorted(k for k in sn_kinds if k is not None),
                        )

            price = _envelope_decimal(m.get("total_sales_price"))
            if self.check_field(m.get("total_sales_price"), f"{prefix}.total_sales_price"):
                if price is None or price <= 0:
                    self.add("INVALID_NUMBER", f"{prefix}.total_sales_price",
                             "Total Sales Price 必须为正数", actual=price)
                else:
                    total_price += price
            net = _envelope_decimal(m.get("net_weight"))
            if self.check_field(m.get("net_weight"), f"{prefix}.net_weight"):
                if net is None or net <= 0:
                    self.add("INVALID_NUMBER", f"{prefix}.net_weight",
                             "单台净重必须为正数", actual=net)
                else:
                    total_net += net

            model = _envelope_str(m.get("model"))
            if model and dest_code and self.references:
                idx = self.ctx.machine_index()
                entry = idx.match(model, dest_code)
                if entry is None:
                    target = idx.alias_target(model) or model
                    if _model_key(target) in idx.deferred_unconfirmed:
                        self.add("UNCONFIRMED_SPECIAL_RULE", f"{prefix}.model",
                                 f"机型 {model!r} 的特殊配置规则未经确认")
                    else:
                        self.add("UNKNOWN_MODEL", f"{prefix}.model",
                                 f"机型 {model!r} 在目的国 {dest_code} 下无匹配")
                else:
                    # The matched scope (destination variant or default fallback)
                    # must agree with declared reference fields.
                    for ref_field in ("hs_code", "product_name", "declaration"):
                        if ref_field in m and entry.get(ref_field) is not None:
                            if not _values_equal_exact(entry[ref_field], m[ref_field].get("value")):
                                self.add("REFERENCE_VALUE_MISMATCH", f"{prefix}.{ref_field}",
                                         f"机型库 {ref_field}={entry[ref_field]!r} 与声明 {m[ref_field].get('value')!r} 不一致")

        if machine_msos and len(set(machine_msos)) != len(machine_msos):
            pass  # already reported per duplicate

        self._validate_weight_groups(machines, machine_msos)
        self.summary.update({
            "machine_count": len(machines),
            "total_sales_price": str(total_price),
            "total_net_weight": str(total_net),
        })
        summary = self.decl.get("summary")
        if isinstance(summary, Mapping):
            for key, computed in (("machine_count", len(machines)),
                                  ("total_sales_price", total_price),
                                  ("total_net_weight", total_net)):
                if key not in summary:
                    continue
                raw_env = summary[key]
                if isinstance(raw_env, Mapping):
                    if not self.check_field(raw_env, f"summary.{key}"):
                        continue
                    claimed: Any = raw_env.get("value")
                else:
                    claimed = raw_env
                if key == "machine_count":
                    ok = claimed == computed
                else:
                    ok = _finite_decimal(claimed) == computed
                if not ok:
                    self.add("SUMMARY_TOTAL_MISMATCH", f"summary.{key}",
                             f"{key} 汇总 {claimed!r} 与明细合计 {computed} 不一致",
                             expected=str(computed), actual=str(claimed))

    def _validate_weight_groups(self, machines: list, machine_msos: list[str]) -> None:
        groups = self.decl.get("weight_groups")
        if not isinstance(groups, list) or not groups:
            self.add("MISSING_WEIGHT_GROUP", "weight_groups", "整机重量组不能为空")
            return
        net_by_mso: dict[str, Decimal] = {}
        for m in machines:
            if isinstance(m, Mapping):
                n = _envelope_decimal(m.get("net_weight"))
                mso = _envelope_str(m.get("mso"))
                if mso and n is not None:
                    net_by_mso[mso] = n

        grouped_msos: list[str] = []
        for gi, group in enumerate(groups):
            prefix = f"weight_groups[{gi}]"
            if not isinstance(group, Mapping):
                self.add("INVALID_WEIGHT_GROUP", prefix, "重量组必须是对象")
                continue
            msos_raw = group.get("msos")
            if not isinstance(msos_raw, list) or not msos_raw:
                self.add("WEIGHT_GROUP_COVERAGE_MISMATCH", f"{prefix}.msos", "重量组 MSO 列表为空")
                continue
            msos: list[str] = []
            for mi, env in enumerate(msos_raw):
                if self.check_field(env, f"{prefix}.msos[{mi}]"):
                    val = _envelope_str(env)
                    if val:
                        msos.append(val)
            qty_raw = group.get("qty")
            qty = _parse_machine_qty(qty_raw.get("value") if isinstance(qty_raw, Mapping) else qty_raw)
            if isinstance(qty_raw, Mapping):
                self.check_field(qty_raw, f"{prefix}.qty")
            if qty is None or qty <= 0 or qty != len(msos) or len(set(msos)) != len(msos):
                self.add("WEIGHT_GROUP_QTY_MISMATCH", f"{prefix}.qty",
                         f"重量组数量 {qty_raw!r} 与组内唯一 MSO 数 {len(set(msos))} 不一致")
                continue
            net_env, gross_env = group.get("net_weight"), group.get("gross_weight")
            net = _envelope_decimal(net_env)
            if self.check_field(net_env, f"{prefix}.net_weight"):
                if net is None or net <= 0:
                    self.add("INVALID_NUMBER", f"{prefix}.net_weight", "组净重必须为正数")
                    continue
            if gross_env is not None and self.check_field(gross_env, f"{prefix}.gross_weight"):
                gross = _envelope_decimal(gross_env)
                if gross is None or gross <= 0:
                    self.add("INVALID_NUMBER", f"{prefix}.gross_weight", "组毛重必须为正数")
            for mso in msos:
                grouped_msos.append(mso)
                if mso in net_by_mso:
                    expected_unit = (net / Decimal(qty)) if net is not None else None
                    actual_unit = net_by_mso[mso]
                    if expected_unit is None or (
                            expected_unit != actual_unit
                            and expected_unit.quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)
                            != actual_unit.quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)):
                        self.add("WEIGHT_RECOMPUTE_MISMATCH", f"{prefix}.net_weight",
                                 f"MSO {mso} 单台净重 {actual_unit} 与 组净重/数量 {expected_unit} 不一致",
                                 expected=str(expected_unit), actual=str(actual_unit))

        if len(grouped_msos) != len(set(grouped_msos)):
            self.add("WEIGHT_GROUP_COVERAGE_MISMATCH", "weight_groups",
                     "同一 MSO 出现在多个重量组中")
        if set(grouped_msos) != set(machine_msos):
            self.add("WEIGHT_GROUP_COVERAGE_MISMATCH", "weight_groups",
                     "重量组 MSO 并集与整机明细 MSO 集合不一致",
                     expected=sorted(set(machine_msos)), actual=sorted(set(grouped_msos)))


def _parse_key_column(value: Any) -> int:
    if isinstance(value, bool):
        raise EvidenceError("INVALID_COVERAGE", f"非法关键列：{value!r}")
    if isinstance(value, int):
        if value < 1:
            raise EvidenceError("INVALID_COVERAGE", f"关键列必须 >= 1：{value}")
        return value
    if isinstance(value, str):
        text = value.strip().upper()
        if text.isdigit() and int(text) >= 1:
            return int(text)
        if re.fullmatch(r"[A-Z]{1,3}", text):
            return column_index_from_string(text)
    raise EvidenceError("INVALID_COVERAGE", f"非法关键列：{value!r}")


def validate_declaration(
    declaration: dict,
    manifest: SourceManifest | Sequence[ManifestEntry | Mapping[str, Any]],
    *,
    references: Optional[dict] = None,
    confirmations: Optional[Mapping[str, dict]] = None,
    approved_rules: Optional[Iterable[str]] = None,
    allow_hidden_sheets: bool = False,
) -> ValidationReport:
    """Validate a full parts or machine declaration against read-only sources."""
    if not isinstance(declaration, Mapping):
        return ValidationReport(
            ok=False, business_type=None,
            declaration_digest=hashlib.sha256(b"null").hexdigest(),
            blocking_issues=[ValidationIssue(
                code="SCHEMA_INVALID", field_path="declaration",
                message="申报包必须是 JSON 对象")])
    try:
        validator = _DeclarationValidator(
            declaration, manifest, references, confirmations,
            approved_rules, allow_hidden_sheets)
        return validator.run()
    except ManifestError as exc:
        return ValidationReport(
            ok=False, ticket_id=declaration.get("ticket_id"),
            input_revision=declaration.get("input_revision"),
            business_type=declaration.get("business_type"),
            declaration_digest=canonical_declaration_digest(dict(declaration)),
            blocking_issues=[_issue_from_error(exc, "manifest")])


# ----------------------------------------------------------------------
# Pure conversion helpers -> cater.core standard objects
# ----------------------------------------------------------------------

def _source_from_envelope(envelope: Mapping[str, Any], manifest: SourceManifest,
                          ticket_id: str) -> Source:
    """Build the primary ``cater.core.models.Source`` from verified atoms."""
    atoms = [a for a in (envelope.get("evidence") or []) if isinstance(a, Mapping)]
    for atom in atoms:
        kind = atom.get("kind")
        if kind in ("workbook", "mail_html", "eml"):
            entry = manifest._resolve(str(atom.get("file_id") or ""), ticket_id)
            if kind == "workbook":
                row, _col = _parse_workbook_coord(atom["cell"])
                return Source(type="workbook", filename=entry.filename,
                              sheet=str(atom["sheet"]), cell=str(atom["cell"]), row=row)
            row = atom.get("row")
            detail = f"col {atom.get('col')}" if atom.get("col") is not None else None
            return Source(type="mail_html", filename=entry.filename,
                          message_id=atom.get("message_id"),
                          table_index=atom.get("table_index"), row=row, detail=detail)
    for atom in atoms:
        if atom.get("kind") == "derived":
            op = atom.get("operation")
            wb_atoms = [a for inp in atom.get("inputs") or [] for a in inp.get("evidence") or []
                        if isinstance(a, Mapping) and a.get("kind") == "workbook"]
            if wb_atoms:
                first = wb_atoms[0]
                entry = manifest._resolve(str(first["file_id"]), ticket_id)
                return Source(type="computed", filename=entry.filename,
                              sheet=str(first["sheet"]), cell=str(first["cell"]),
                              detail=f"derived:{op}@{atom.get('rule_version')}")
            return Source(type="computed", detail=f"derived:{op}@{atom.get('rule_version')}")
    for atom in atoms:
        if atom.get("kind") == "reference":
            return Source(type="reference", detail=f"{atom.get('db_kind')}:{atom.get('field')}")
        if atom.get("kind") == "confirmation":
            return Source(type="user_input", message_id=atom.get("message_id"),
                          detail=f"confirmation:{atom.get('question_id')}")
    return Source(type="fixed", detail="verified_declaration")


def _provenance_extras(envelope: Mapping[str, Any], manifest: SourceManifest,
                       ticket_id: str) -> tuple[list, Optional[dict], Optional[dict]]:
    inputs: list = []
    operation: Optional[dict] = None
    reference: Optional[dict] = None
    for atom in envelope.get("evidence") or []:
        if not isinstance(atom, Mapping):
            continue
        if atom.get("kind") == "derived":
            operation = {"rule": atom.get("operation"), "version": atom.get("rule_version"),
                         "precision": atom.get("precision"), "unit": atom.get("unit")}
            for inp in atom.get("inputs") or []:
                inputs.append({
                    "name": inp.get("name"),
                    "value": None if inp.get("value") is None else str(inp.get("value")),
                    "unit": atom.get("unit"),
                    "source": _source_from_envelope(inp, manifest, ticket_id).to_dict(),
                })
        elif atom.get("kind") == "reference":
            reference = {k: atom.get(k) for k in
                         ("db_kind", "db_version", "match_key", "destination_scope", "field")}
            reference["value"] = _json_safe(envelope.get("value"))
    return inputs, operation, reference


def _field_value(envelope: Mapping[str, Any], manifest: SourceManifest,
                 ticket_id: str, *, numeric: bool = False,
                 normalize_text: bool = False) -> FieldValue:
    val = envelope.get("value")
    atoms = [a for a in (envelope.get("evidence") or []) if isinstance(a, Mapping)]
    raw = atoms[0].get("raw") if atoms and "raw" in atoms[0] else val
    if numeric:
        value = to_decimal(val)
    elif normalize_text:
        value = clean_spec(str(val))
    else:
        value = str(val).strip() if val is not None else None
    source = _source_from_envelope(envelope, manifest, ticket_id)
    inputs, operation, reference = _provenance_extras(envelope, manifest, ticket_id)
    return FieldValue(raw, value, source, inputs=inputs,
                      operation=operation, reference=reference)


def declaration_to_parts_standard(
    declaration: dict,
    manifest: SourceManifest | Sequence[ManifestEntry | Mapping[str, Any]],
    *,
    references: Optional[dict] = None,
    confirmations: Optional[Mapping[str, dict]] = None,
    approved_rules: Optional[Iterable[str]] = None,
) -> PartsParseResult:
    """Convert a validated parts declaration into ``PartsParseResult``."""
    report = validate_declaration(
        declaration, manifest, references=references, confirmations=confirmations,
        approved_rules=approved_rules)
    result = PartsParseResult()
    if not report.ok:
        result.issues = [_core_issue(i) for i in report.blocking_issues]
        return result
    src = manifest if isinstance(manifest, SourceManifest) else SourceManifest(
        manifest, ticket_id=str(declaration["ticket_id"]))
    tid = str(declaration["ticket_id"])
    cov = declaration["coverage"]
    inv_env = declaration["invoice_no"]
    gross_env = declaration["gross_weight"]
    pkg_env = declaration["packages"]
    countries = CountryIndex((references or {}).get("countries"))

    result.sheet_name = str(cov["sheet"])
    result.invoice_no = _envelope_str(inv_env)
    result.invoice_source = _source_from_envelope(inv_env, src, tid)
    result.gross_weight = to_decimal(gross_env["value"])
    result.gross_source = _source_from_envelope(gross_env, src, tid)
    result.packages = to_decimal(pkg_env["value"])
    result.packages_source = _source_from_envelope(pkg_env, src, tid)

    for idx, item in enumerate(declaration["items"]):
        part_code = _envelope_str(item["part_code"])
        row_index = item.get("source_row") or (item.get("source_rows") or [0])[0]
        coo_val = _resolve_country(_envelope_str(item["coo"]), countries) or _envelope_str(item["coo"])
        rec = PartRecord(part_code=part_code, row_index=int(row_index))
        fields: dict[str, FieldValue] = {
            "part_code": _field_value(item["part_code"], src, tid),
            "qty": _field_value(item["qty"], src, tid, numeric=True),
            "unit_price": _field_value(item["unit_price"], src, tid, numeric=True),
            "net_weight": _field_value(item["net_weight"], src, tid, numeric=True),
            "line_amount": _field_value(item["line_amount"], src, tid, numeric=True),
            "hs_code": _field_value(item["hs_code"], src, tid),
            "product_name": _field_value(item["product_name"], src, tid),
            "spec": _field_value(item["spec"], src, tid, normalize_text=True),
        }
        coo_fv = _field_value(item["coo"], src, tid)
        coo_fv.value = coo_val
        fields["coo"] = coo_fv
        rec.fields = fields
        result.records.append(rec)
    result.layout = {
        "checks": [{"rule": "AGENT_V2_EVIDENCE_VALIDATION", "result": "pass",
                    "detail": f"declaration_digest={report.declaration_digest}"}],
        "parts_invoice": {
            "sheet": result.sheet_name,
            "data_first_row": cov["first_row"],
            "data_last_row": cov["last_row"],
        },
        "packing_total": {
            "sheet": (result.gross_source.sheet if result.gross_source else None),
        },
        "price_rounding": ({
            "declared_total": report.summary.get("declared_total"),
            "invoice_total": report.summary.get("source_invoice_total"),
            "residual": report.summary.get("care_kit_residual"),
        } if "care_kit_residual" in report.summary else None),
    }
    return result


def declaration_to_machine_standard(
    declaration: dict,
    manifest: SourceManifest | Sequence[ManifestEntry | Mapping[str, Any]],
    *,
    references: Optional[dict] = None,
    confirmations: Optional[Mapping[str, dict]] = None,
    approved_rules: Optional[Iterable[str]] = None,
) -> tuple[MachineWorkbookResult, list[MailRow]]:
    """Convert a validated machine declaration into workbook + mail standard rows."""
    report = validate_declaration(
        declaration, manifest, references=references, confirmations=confirmations,
        approved_rules=approved_rules)
    wb_result = MachineWorkbookResult()
    if not report.ok:
        wb_result.issues = [_core_issue(i) for i in report.blocking_issues]
        return wb_result, []
    src = manifest if isinstance(manifest, SourceManifest) else SourceManifest(
        manifest, ticket_id=str(declaration["ticket_id"]))
    tid = str(declaration["ticket_id"])
    wb_result.invoice_no = _envelope_str(declaration["invoice_no"])
    wb_result.invoice_source = _source_from_envelope(declaration["invoice_no"], src, tid)

    mail_rows: list[MailRow] = []
    machine_sheets: list[str] = []
    for m in declaration["machines"]:
        mso = _envelope_str(m["mso"])
        wb_src = _source_from_envelope(m["pin"], src, tid)
        if wb_src.sheet and wb_src.sheet not in machine_sheets:
            machine_sheets.append(wb_src.sheet)
        wb_result.invoice_rows.append(MachineRow(
            mso=mso,
            model=_envelope_str(m["model"]),
            loader=_envelope_str(m["serial_number"]),
            pin=_envelope_str(m["pin"]),
            engine=_envelope_str(m["engine"]),
            source=wb_src,
        ))
        mail_atoms = [a for a in m["mso"].get("evidence") or []
                      if isinstance(a, Mapping) and a.get("kind") == "mail_html"]
        if not mail_atoms:
            for field_env in m.values():
                if not isinstance(field_env, Mapping):
                    continue
                mail_atoms = [a for a in field_env.get("evidence") or []
                              if isinstance(a, Mapping) and a.get("kind") == "mail_html"]
                if mail_atoms:
                    break
        mail_fields = {
            "mso": mso,
            "serial_number": _envelope_str(m["serial_number"]),
            "dealer_code": _envelope_str(m["dealer_code"]),
            "dealer_order": _envelope_str(m["dealer_order"]),
            "order": _envelope_str(m["order"]),
            "material": _envelope_str(m["model"]),
            "total_sales_price": _envelope_str(m["total_sales_price"]),
        }
        if mail_atoms:
            first = mail_atoms[0]
            mail_entry = src._resolve(str(first.get("file_id") or ""), tid)
            col = first.get("col")
            mail_src = Source(
                type="mail_html", filename=mail_entry.filename,
                message_id=first.get("message_id"),
                table_index=first.get("table_index"), row=first.get("row"),
                detail=f"col {col}" if col is not None else None)
        else:
            derived = [a for a in m["mso"].get("evidence") or []
                       if isinstance(a, Mapping) and a.get("kind") in ("confirmation", "derived")]
            msg_id = derived[0].get("message_id") if derived else None
            mail_src = Source(type="user_input", message_id=msg_id,
                              detail="verified_machine_identity")
        mail_rows.append(MailRow(fields=mail_fields, source=mail_src))

    for group in declaration["weight_groups"]:
        msos = [_envelope_str(e) for e in group["msos"]]
        qty = _parse_machine_qty(group["qty"]["value"])
        net = to_decimal(group["net_weight"]["value"])
        gross = to_decimal(group["gross_weight"]["value"]) if group.get("gross_weight") else None
        wb_result.weight_groups.append(WeightGroup(
            msos=msos, qty=int(qty), net_weight=net, gross_weight=gross,
            source=_source_from_envelope(group["net_weight"], src, tid),
            qty_source=_source_from_envelope(group["qty"], src, tid),
            net_source=_source_from_envelope(group["net_weight"], src, tid),
            gross_source=_source_from_envelope(group["gross_weight"], src, tid)
            if group.get("gross_weight") else None,
        ))
    wb_result.layout = {
        "machine_table": [{"sheet": s} for s in machine_sheets],
        "checks": [{"rule": "AGENT_V2_EVIDENCE_VALIDATION", "result": "pass",
                    "detail": f"declaration_digest={report.declaration_digest}"}],
    }
    return wb_result, mail_rows


def _core_issue(issue: ValidationIssue) -> Issue:
    return Issue(code=issue.code, field=issue.field_path, message=issue.message,
                 sources=[], required_action="修正申报证据或数据后重新校验",
                 blocking=issue.severity == "blocking")
