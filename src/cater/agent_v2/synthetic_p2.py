"""Synthetic parts and machine fixtures for agent v2 P2.

Every workbook, mail HTML file, identifier, and declaration in this module
is invented. Builders refuse symlink paths and write only under the
caller-supplied directory. They do not read ``input/``, ``output/``, or
``database/``.

Declaration envelopes follow the v1 evidence contract: workbook cells,
mail tables (0-based table index, 1-based row and column), confirmations,
derived Decimal operations, and reference atoms. ``excluded_rows`` entries
are ``{"row", "reason"}`` objects. Summary totals are envelopes whose
values are recomputed here so a later evidence replay can check them.
"""

from __future__ import annotations

import hashlib
import os
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Optional

from openpyxl import Workbook

from cater.agent_v2.sandbox import (
    SandboxError,
    assert_existing_dir,
    ensure_real_dir,
    hierarchy_symlink,
)
from cater.core.numbertext import (
    MAX_DP_PRICE,
    MAX_DP_QTY,
    MAX_DP_WEIGHT,
    decimal_to_excel_number,
    decimal_to_text,
    normalize_so,
)

REV = "rev-1"
DB_VERSION = "syn-ref-v1"
CENT = Decimal("0.01")
CARE_KIT_RULE = "care_kit_2dp_v1"

_MAIL_HEADERS = (
    "Dealer Code",
    "Dealer Order",
    "Order",
    "MSO",
    "Material",
    "Serial Number",
    "Total Sales Price",
)


def _machine_reference_rows() -> list[dict]:
    """SYN915F carries a default 110KW row and a BRA 123KW row."""
    return [
        {
            "model": "SYN915F",
            "destination_scope": "default",
            "power_kw": 110,
            "hs_code": "8429510091",
            "product_name": "合成轮式挖掘机",
            "declaration": "1|合成|110KW|SYN915F",
            "english_name": "SYN915F EXCAVATOR 110KW",
        },
        {
            "model": "SYN915F",
            "destination_scope": "BRA",
            "power_kw": 123,
            "hs_code": "8429510091",
            "product_name": "合成轮式挖掘机",
            "declaration": "1|合成|123KW|SYN915F",
            "english_name": "SYN915F EXCAVATOR 123KW",
        },
        {
            "model": "SYN950",
            "destination_scope": "default",
            "power_kw": 162,
            "hs_code": "8429520091",
            "product_name": "合成轮式装载机",
            "declaration": "1|合成|950|SYN950",
            "english_name": "SYN950 LOADER",
        },
    ]


def machine_references() -> dict:
    return {
        "db_version": DB_VERSION,
        "countries": [],
        "machines": _machine_reference_rows(),
        "machine_aliases": {"SYN915F-ALIAS": "SYN915F"},
    }


def _empty_references() -> dict:
    return {
        "db_version": DB_VERSION,
        "countries": [],
        "machines": [],
        "machine_aliases": {},
    }


def _ref_entry(model: str, destination: str) -> dict:
    chosen = None
    for entry in _machine_reference_rows():
        if entry["model"] != model:
            continue
        if str(entry["destination_scope"]).upper() == destination.upper():
            return entry
        if entry["destination_scope"] == "default":
            chosen = entry
    if chosen is None:
        raise KeyError(model)
    return chosen


# ---------------------------------------------------------------------------
# Paths, hashing, evidence atoms
# ---------------------------------------------------------------------------

def _root(root: Path) -> Path:
    return assert_existing_dir(Path(root))


def _folder(root: Path, *parts: str) -> Path:
    return ensure_real_dir(_root(root).joinpath(*parts))


def _write_bytes(path: Path, data: bytes) -> None:
    if path.exists() and path.is_symlink():
        raise SandboxError(f"symlink refused: {path}")
    link = hierarchy_symlink(path)
    if link is not None:
        raise SandboxError(f"symlink refused: {link}")
    path.write_bytes(data)
    os.chmod(path, 0o644)


def _save_workbook(path: Path, workbook: Workbook) -> None:
    if path.exists() and path.is_symlink():
        raise SandboxError(f"symlink refused: {path}")
    link = hierarchy_symlink(path)
    if link is not None:
        raise SandboxError(f"symlink refused: {link}")
    workbook.save(path)
    os.chmod(path, 0o644)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _manifest(file_id: str, path: Path, kind: str, ticket_id: str) -> dict:
    return {
        "file_id": file_id,
        "path": str(path),
        "filename": path.name,
        "kind": kind,
        "sha256": _sha256(path),
        "ticket_id": ticket_id,
        "input_revision": REV,
    }


def _wb(sheet: str, cell: str, raw: Any, *,
        operation: str = "exact", start: Optional[int] = None,
        end: Optional[int] = None, file_id: str = "f1") -> dict:
    atom = {
        "kind": "workbook",
        "file_id": file_id,
        "sheet": sheet,
        "cell": cell,
        "raw": raw,
        "operation": operation,
    }
    if operation == "extract_text":
        atom["start"] = start
        atom["end"] = end
    return atom


def _mail(table_index: int, row: int, col: int, raw: Any, *,
          file_id: str = "m1") -> dict:
    return {
        "kind": "mail_html",
        "file_id": file_id,
        "table_index": table_index,
        "row": row,
        "col": col,
        "raw": raw,
        "operation": "exact",
    }


def _confirm_atom(record: dict) -> dict:
    return {
        "kind": "confirmation",
        "question_id": record["question_id"],
        "message_id": record["message_id"],
        "field": record["field"],
        "input_revision": record["input_revision"],
    }


def _reference(match_key: str, field: str, destination_scope: str) -> dict:
    return {
        "kind": "reference",
        "db_kind": "machine_library",
        "db_version": DB_VERSION,
        "match_key": match_key,
        "destination_scope": destination_scope,
        "field": field,
    }


def _derived(operation: str, inputs: list, *, unit: str, precision: int,
             rule_version: str) -> dict:
    return {
        "kind": "derived",
        "operation": operation,
        "inputs": inputs,
        "unit": unit,
        "precision": precision,
        "rule_version": rule_version,
    }


def _env(value: Any, evidence: list, **extra: Any) -> dict:
    out = {"value": value, "evidence": evidence}
    out.update(extra)
    return out


def _inp(name: str, value: Any, evidence: list, unit: Optional[str] = None) -> dict:
    item = {"name": name, "value": value, "evidence": evidence}
    if unit:
        item["unit"] = unit
    return item


def _q(value: Any, places: int) -> Decimal:
    quantum = Decimal(1).scaleb(-places)
    return Decimal(str(value)).quantize(quantum, rounding=ROUND_HALF_UP)


def _text(value: Any, places: int) -> str:
    return decimal_to_text(Decimal(str(value)), places)


def _cell_number(value: Any, places: int) -> tuple[Any, str]:
    text = _text(value, places)
    return decimal_to_excel_number(text), text


def _line_amount(qty: Any, price: Any) -> Decimal:
    return _q(Decimal(str(qty)) * Decimal(str(price)), 2)


def _sum_env(pairs: list[tuple[str, str, list]], *, precision: int,
             unit: str, rule_version: str) -> dict:
    total = _q(sum((Decimal(value) for _name, value, _ev in pairs), Decimal(0)), precision)
    inputs = [_inp(name, value, evidence, unit) for name, value, evidence in pairs]
    return _env(
        _text(total, precision),
        [_derived("sum", inputs, unit=unit, precision=precision, rule_version=rule_version)],
    )


def _confirmation(question_id: str, ticket_id: str, message_id: str, field: str,
                  raw: str, resolved_value: Optional[str], resolved_name: Optional[str],
                  status: str) -> dict:
    return {
        "question_id": question_id,
        "ticket_id": ticket_id,
        "input_revision": REV,
        "message_id": message_id,
        "field": field,
        "raw": raw,
        "resolved_value": resolved_value,
        "resolved_name": resolved_name,
        "status": status,
        "evidence_digest": None,
    }


def _html_table(rows: list[list[str]]) -> str:
    body = []
    for row in rows:
        cells = "".join(f"<td>{_html_text(value)}</td>" for value in row)
        body.append(f"<tr>{cells}</tr>")
    return "<table>" + "".join(body) + "</table>"


def _html_text(value: Any) -> str:
    text = str(value)
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _mail_document(active_rows: list[list[str]], decoy_rows: list[list[str]]) -> str:
    """Active table is document index 0. The blockquote table is historical."""
    active = _html_table([list(_MAIL_HEADERS), *active_rows])
    decoy = _html_table([list(_MAIL_HEADERS), *decoy_rows])
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\"></head><body>"
        "<p>Synthetic machine dispatch. No real shipment.</p>"
        f"{active}"
        "<blockquote><p>Historical quote — ignore</p>"
        f"{decoy}</blockquote>"
        "</body></html>"
    )


# ---------------------------------------------------------------------------
# Parts
# ---------------------------------------------------------------------------

def _parts_item(row: int, part_code: str, qty: Any, unit_price: Any, net_weight: Any,
                coo: str, hs_code: str, product_name: str, spec: str, **overrides: Any) -> dict:
    item = {
        "row": row,
        "part_code": part_code,
        "qty": qty,
        "unit_price": unit_price,
        "net_weight": net_weight,
        "coo": coo,
        "hs_code": hs_code,
        "product_name": product_name,
        "spec": spec,
    }
    item.update(overrides)
    return item


def _write_parts_workbook(path: Path, spec: dict) -> None:
    workbook = Workbook()
    invoice = workbook.active
    invoice.title = spec["invoice_sheet"]
    columns = spec["columns"]
    if spec.get("title_merges"):
        invoice["A1"] = spec.get("title") or "Synthetic export items"
        for ref in spec["title_merges"]:
            invoice.merge_cells(ref)
    else:
        invoice["A1"] = "Invoice No"
    if spec.get("invoice_raw") is not None:
        invoice[spec["invoice_cell"]] = spec["invoice_raw"]
    else:
        invoice[spec["invoice_cell"]] = spec["invoice_no"]
    header_row = spec["header_row"]
    labels = {
        "part_code": "Part Code",
        "product_name": "Name",
        "qty": "Qty",
        "unit_price": "Unit Price",
        "line_amount": "Amount",
        "net_weight": "Net Weight",
        "coo": "COO",
        "hs_code": "HS",
        "spec": "Spec",
    }
    for key, letter in columns.items():
        invoice[f"{letter}{header_row}"] = labels[key]
    for item in spec["sheet_items"]:
        row = item["row"]
        qty_cell, _qty = _cell_number(item["qty"], MAX_DP_QTY)
        price_cell, _price = _cell_number(item["unit_price"], MAX_DP_PRICE)
        net_cell, _net = _cell_number(item["net_weight"], MAX_DP_WEIGHT)
        amount = _line_amount(item["qty"], item["unit_price"])
        amount_cell, _amount = _cell_number(amount, 2)
        values = {
            "part_code": str(item["part_code"]),
            "product_name": str(item["product_name"]),
            "qty": qty_cell,
            "unit_price": price_cell,
            "line_amount": amount_cell,
            "net_weight": net_cell,
            "coo": str(item["coo"]),
            "hs_code": str(item["hs_code"]),
            "spec": str(item["spec"]),
        }
        for key, letter in columns.items():
            invoice[f"{letter}{row}"] = values[key]
        if item.get("seq") is not None:
            invoice[f"A{row}"] = item["seq"]
    total_cell, _total_text = _cell_number(spec["source_total_number"], 2)
    invoice[spec["total_cell"]] = total_cell
    invoice[spec.get("total_label_cell", "A8")] = "TOTAL"

    packing = workbook.create_sheet(spec["packing_sheet"])
    packing["A1"] = "Gross Weight"
    packing["A2"] = "Packages"
    gross_cell, _g = _cell_number(spec["gross"], MAX_DP_WEIGHT)
    packages_cell, _p = _cell_number(spec["packages"], MAX_DP_QTY)
    packing[spec["gross_cell"]] = gross_cell
    packing[spec["packages_cell"]] = packages_cell

    for decoy in spec.get("hidden_decoys") or []:
        sheet = workbook.create_sheet(decoy["name"])
        sheet["A1"] = "Invoice No"
        sheet["B1"] = decoy["invoice"]
        sheet["A2"] = "Qty"
        sheet["B2"] = "Price"
        sheet["C2"] = "Amount"
        sheet["D2"] = "Total"
        qty_cell, _q = _cell_number(decoy["qty"], MAX_DP_QTY)
        price_cell, _pr = _cell_number(decoy["price"], MAX_DP_PRICE)
        amount_cell, _am = _cell_number(decoy["amount"], 2)
        total_cell, _to = _cell_number(decoy["total"], 2)
        sheet["A3"] = qty_cell
        sheet["B3"] = price_cell
        sheet["C3"] = amount_cell
        sheet["D3"] = total_cell
        sheet.sheet_state = "hidden"

    workbook.active = invoice
    _save_workbook(path, workbook)


def _compile_parts(root: Path, folder: str, spec: dict) -> dict:
    ticket_id = spec["ticket_id"]
    directory = _folder(root, folder)
    path = directory / "parts.xlsx"
    _write_parts_workbook(path, spec)
    columns = spec["columns"]
    sheet = spec["invoice_sheet"]
    declared = spec.get("declared_items") or spec["sheet_items"]

    items = []
    qty_pairs = []
    net_pairs = []
    amount_pairs = []
    for index, item in enumerate(declared):
        qty_cell, qty_text = _cell_number(item["qty"], MAX_DP_QTY)
        price_cell, price_text = _cell_number(item["unit_price"], MAX_DP_PRICE)
        net_cell, net_text = _cell_number(item["net_weight"], MAX_DP_WEIGHT)
        amount = _line_amount(item["qty"], item["unit_price"])
        amount_cell, amount_text = _cell_number(amount, 2)
        row = item["row"]
        qty_ev = [_wb(sheet, f"{columns['qty']}{row}", qty_cell)]
        price_ev = [_wb(sheet, f"{columns['unit_price']}{row}", price_cell)]
        net_ev = [_wb(sheet, f"{columns['net_weight']}{row}", net_cell)]
        amount_ev = [_wb(sheet, f"{columns['line_amount']}{row}", amount_cell)]
        declared_price = item.get("declared_unit_price", price_text)
        declared_amount = item.get("declared_line_amount", amount_text)
        built = {
            "source_row": row,
            "part_code": _env(str(item["part_code"]),
                              [_wb(sheet, f"{columns['part_code']}{row}", str(item["part_code"]))]),
            "qty": _env(item.get("declared_qty", qty_text), qty_ev),
            "unit_price": _env(declared_price, price_ev),
            "line_amount": _env(declared_amount, amount_ev),
            "net_weight": _env(item.get("declared_net_weight", net_text), net_ev),
            "coo": _env(str(item["coo"]),
                        [_wb(sheet, f"{columns['coo']}{row}", str(item["coo"]))]),
            "hs_code": _env(str(item["hs_code"]),
                            [_wb(sheet, f"{columns['hs_code']}{row}", str(item["hs_code"]))]),
            "product_name": _env(str(item["product_name"]),
                                  [_wb(sheet, f"{columns['product_name']}{row}", str(item["product_name"]))]),
            "spec": _env(str(item["spec"]),
                         [_wb(sheet, f"{columns['spec']}{row}", str(item["spec"]))]),
        }
        items.append(built)
        qty_pairs.append((f"qty_{index}", built["qty"]["value"], qty_ev))
        net_pairs.append((f"net_{index}", built["net_weight"]["value"], net_ev))
        amount_pairs.append((f"line_{index}", built["line_amount"]["value"], amount_ev))

    if spec.get("invoice_span"):
        start, end = spec["invoice_span"]
        raw = spec["invoice_raw"]
        if raw[start:end] != spec["invoice_no"]:
            raise RuntimeError(
                f"invoice extract [{start}, {end}) of {raw!r} is {raw[start:end]!r}, "
                f"not {spec['invoice_no']!r}")
        invoice_evidence = [_wb(sheet, spec["invoice_cell"], raw,
                                 operation="extract_text", start=start, end=end)]
    else:
        invoice_evidence = [_wb(sheet, spec["invoice_cell"], spec["invoice_no"])]

    dest = spec["destination"]
    confirmation = _confirmation(
        dest["question_id"], ticket_id, dest["message_id"], "destination",
        dest["raw"], dest.get("resolved_value"), dest.get("resolved_name"), dest["status"],
    )
    gross_cell, gross_text = _cell_number(spec["gross"], MAX_DP_WEIGHT)
    packages_cell, packages_text = _cell_number(spec["packages"], MAX_DP_QTY)
    source_cell, source_text = _cell_number(spec["source_total_number"], 2)
    declared_total = _sum_env(
        amount_pairs, precision=2, unit="USD", rule_version="declared_total_v1")
    # Care-kit source totals are independent of the rounded line sum.
    if spec.get("source_total_text"):
        source_text = spec["source_total_text"]
        source_cell, _ignored = _cell_number(source_text, 2)

    declaration = {
        "schema_version": 1,
        "ticket_id": ticket_id,
        "input_revision": REV,
        "business_type": "parts",
        "invoice_no": _env(spec["invoice_no"], invoice_evidence),
        "destination": _env(
            dest.get("value"),
            [_confirm_atom(confirmation)],
            name=dest.get("name"),
        ),
        "gross_weight": _env(gross_text, [_wb(spec["packing_sheet"], spec["gross_cell"], gross_cell)]),
        "packages": _env(packages_text, [_wb(spec["packing_sheet"], spec["packages_cell"], packages_cell)]),
        "coverage": {
            "file_id": "f1",
            "sheet": sheet,
            "first_row": spec["coverage_first"],
            "last_row": spec["coverage_last"],
            "key_column": columns["part_code"],
            "excluded_rows": list(spec.get("excluded") or []),
        },
        "items": items,
        "summary": {
            "source_invoice_total": _env(
                source_text, [_wb(sheet, spec["total_cell"], source_cell)]),
            "declared_total": declared_total,
            "total_qty": _sum_env(qty_pairs, precision=MAX_DP_QTY, unit="QTY",
                                  rule_version="total_qty_v1"),
            "total_net_weight": _sum_env(net_pairs, precision=MAX_DP_WEIGHT, unit="KG",
                                         rule_version="total_net_v1"),
            "rule_id": spec["rule_id"],
        },
        "confirmations": [confirmation],
    }
    expected_rows = []
    for index, item in enumerate(spec["sheet_items"]):
        _qty_cell, qty_text = _cell_number(item["qty"], MAX_DP_QTY)
        _price_cell, price_text = _cell_number(item["unit_price"], MAX_DP_PRICE)
        _net_cell, net_text = _cell_number(item["net_weight"], MAX_DP_WEIGHT)
        row = {
            "part_code": str(item["part_code"]),
            "qty": qty_text,
            "currency": "USD",
            "unit_price": price_text,
            "net_weight": net_text,
            "coo": str(item["coo"]),
            "destination": dest.get("value") or "",
            "hs_code": str(item["hs_code"]),
            "product_name": str(item["product_name"]),
            "spec": str(item["spec"]),
        }
        if index == 0:
            row["gross_weight"] = gross_text
            row["packages"] = packages_text
            row["invoice_no"] = spec["invoice_no"]
        expected_rows.append(row)
    expected_totals = {
        "total_qty": declaration["summary"]["total_qty"]["value"],
        "total_net_weight": declaration["summary"]["total_net_weight"]["value"],
        "declared_total": _text(
            sum((_line_amount(item["qty"], item["unit_price"]) for item in spec["sheet_items"]),
                Decimal(0)),
            2,
        ),
        "gross_weight": gross_text,
        "packages": packages_text,
    }
    return {
        "ticket_id": ticket_id,
        "input_revision": REV,
        "business_type": "parts",
        "files": {"workbook": str(path)},
        "manifest": [_manifest("f1", path, "workbook", ticket_id)],
        "expected_declaration": declaration,
        "confirmations": {confirmation["question_id"]: confirmation},
        "references": _empty_references(),
        "expected_rows": expected_rows,
        "expected_totals": expected_totals,
        "layout": {
            "active_sheet": spec["invoice_sheet"],
            "hidden_sheets": [d["name"] for d in spec.get("hidden_decoys") or []],
            "packing_sheet": spec["packing_sheet"],
            "columns": dict(columns),
            "header_row": spec["header_row"],
            "item_rows": [item["row"] for item in spec["sheet_items"]],
            "spacer_rows": list(spec.get("spacer_rows") or []),
            "merges": list(spec.get("title_merges") or []),
            "invoice_cell": spec["invoice_cell"],
            "invoice_raw": spec.get("invoice_raw") or spec["invoice_no"],
            "invoice_span": spec.get("invoice_span"),
            "total_cell": spec["total_cell"],
            "decoys": list(spec.get("hidden_decoys") or []),
        },
        "plant": spec.get("plant"),
        "rule_id": spec["rule_id"],
    }


def _valid_destination(question_id: str, message_id: str, *,
                       value: str = "ARE", name: str = "阿联酋", raw: str = "阿联酋") -> dict:
    return {
        "question_id": question_id,
        "message_id": message_id,
        "raw": raw,
        "value": value,
        "name": name,
        "resolved_value": value,
        "resolved_name": name,
        "status": "valid",
    }


def _ambiguous_destination(question_id: str, message_id: str) -> dict:
    return {
        "question_id": question_id,
        "message_id": message_id,
        "raw": "刚果",
        "value": None,
        "name": "刚果",
        "resolved_value": None,
        "resolved_name": None,
        "status": "ambiguous",
    }


_NORMAL_COLUMNS = {
    "part_code": "A",
    "product_name": "B",
    "qty": "C",
    "unit_price": "D",
    "line_amount": "E",
    "net_weight": "F",
    "coo": "G",
    "hs_code": "H",
    "spec": "I",
}


def build_parts_normal(root: Path) -> dict:
    """Multi-line parts invoice with a leading-zero HS code and part code."""
    items = [
        _parts_item(5, "0012-SYN-A", 2, "10.5", "1.25", "CHN", "0843149990",
                    "合成滤芯", "1|SYN|A"),
        _parts_item(6, "SYN-0099-B", 4, "3.25", "0.5", "USA", "8421999090",
                    "合成密封圈", "1|SYN|B"),
    ]
    total = sum((_line_amount(item["qty"], item["unit_price"]) for item in items), Decimal(0))
    return _compile_parts(root, "parts-normal", {
        "ticket_id": "syn-parts-normal",
        "invoice_no": "SYN-P-1001",
        "invoice_sheet": "Invoice",
        "invoice_cell": "B1",
        "packing_sheet": "Packing List",
        "gross_cell": "B1",
        "packages_cell": "B2",
        "gross": "8.5",
        "packages": 2,
        "columns": _NORMAL_COLUMNS,
        "header_row": 4,
        "sheet_items": items,
        "coverage_first": 5,
        "coverage_last": 6,
        "total_cell": "E8",
        "total_label_cell": "A8",
        "source_total_number": total,
        "rule_id": "line_sum_v1",
        "destination": _valid_destination("q-syn-parts-normal-dest", "msg-syn-parts-normal-dest"),
    })


def build_parts_unfamiliar_layout(root: Path) -> dict:
    """A1: renamed tabs, a hidden decoy, shifted columns, a merged header, a spacer."""
    items = [
        _parts_item(6, "0012-SYN-A1", 3, "5", "0.75", "CHN", "0843149990",
                    "合成滤芯A1", "1|SYN|A1", seq=1),
        _parts_item(7, "SYN-A1-B", 1, "8.4", "0.2", "USA", "8484900000",
                    "合成密封A1", "1|SYN|B", seq=2),
    ]
    total = sum((_line_amount(item["qty"], item["unit_price"]) for item in items), Decimal(0))
    raw = "Ref Doc: SYN-P-A1-009 / Rev3"
    return _compile_parts(root, "parts-a1", {
        "ticket_id": "syn-parts-a1",
        "invoice_no": "SYN-P-A1-009",
        "invoice_raw": raw,
        "invoice_span": (9, 21),
        "invoice_sheet": "Export_Items_V3",
        "invoice_cell": "B3",
        "packing_sheet": "Pkg_Info",
        "gross_cell": "D3",
        "packages_cell": "D4",
        "gross": "4.2",
        "packages": 1,
        "columns": {
            "part_code": "C",
            "hs_code": "D",
            "coo": "E",
            "product_name": "F",
            "spec": "G",
            "net_weight": "H",
            "qty": "I",
            "unit_price": "J",
            "line_amount": "K",
        },
        "header_row": 4,
        "title": "Synthetic export items V3",
        "title_merges": ["A1:K2"],
        "sheet_items": items,
        "spacer_rows": [5],
        "excluded": [{"row": 5, "reason": "blank spacer row"}],
        "coverage_first": 5,
        "coverage_last": 7,
        "total_cell": "K9",
        "total_label_cell": "A9",
        "source_total_number": total,
        "rule_id": "line_sum_v1",
        "destination": _valid_destination("q-syn-parts-a1-dest", "msg-syn-parts-a1-dest"),
        "hidden_decoys": [{
            "name": "Legacy_Hidden",
            "invoice": "SYN-P-OLD-777",
            "qty": 9,
            "price": "111.11",
            "amount": "999.99",
            "total": "999.99",
        }],
    })


def build_parts_care_kit_boundary(root: Path, *, residual_cents: int) -> dict:
    """Care Kit 2dp boundary. 5 cents is allowed; 6 cents must block."""
    if isinstance(residual_cents, bool) or not isinstance(residual_cents, int):
        raise TypeError("residual_cents must be an int")
    items = [
        _parts_item(5, "0012-SYN-CK", 10, "1.225", "2.5", "CHN", "0843149990",
                    "合成保养包", "1|SYN|CK"),
        _parts_item(6, "SYN-CK-2", 1, "0.333", "0.4", "USA", "8421999091",
                    "合成保养辅件", "1|SYN|CK2"),
    ]
    declared = sum((_line_amount(item["qty"], item["unit_price"]) for item in items), Decimal(0))
    residual = _q(Decimal(residual_cents) / Decimal(100), 2)
    source = _q(declared - residual, 2)
    built = _compile_parts(root, f"parts-care-{residual_cents}", {
        "ticket_id": f"syn-parts-care-{residual_cents}",
        "invoice_no": f"SYN-P-CK-{residual_cents:02d}",
        "invoice_sheet": "Invoice",
        "invoice_cell": "B1",
        "packing_sheet": "Packing List",
        "gross_cell": "B1",
        "packages_cell": "B2",
        "gross": "6.5",
        "packages": 1,
        "columns": _NORMAL_COLUMNS,
        "header_row": 4,
        "sheet_items": items,
        "coverage_first": 5,
        "coverage_last": 6,
        "total_cell": "E8",
        "total_label_cell": "A8",
        "source_total_number": source,
        "source_total_text": _text(source, 2),
        "rule_id": CARE_KIT_RULE,
        "destination": _valid_destination(
            f"q-syn-parts-care-{residual_cents}-dest",
            f"msg-syn-parts-care-{residual_cents}-dest",
        ),
    })
    built["residual_cents"] = residual_cents
    built["residual"] = _text(residual, 2)
    built["allowed"] = 0 <= residual_cents <= 5
    built["blocked"] = not built["allowed"]
    built["expected_declaration"]["summary"]["rule_id"] = CARE_KIT_RULE
    return built


def _planted_parts_base(ticket_suffix: str) -> dict:
    items = [
        _parts_item(5, "0012-SYN-P", 2, "10", "1", "CHN", "0843149990",
                    "合成件甲", "1|SYN|P"),
        _parts_item(6, "SYN-P-2", 1, "5.5", "0.4", "USA", "8421999090",
                    "合成件乙", "1|SYN|Q"),
    ]
    total = sum((_line_amount(item["qty"], item["unit_price"]) for item in items), Decimal(0))
    return {
        "ticket_id": f"syn-parts-plant-{ticket_suffix}",
        "invoice_no": f"SYN-P-PLT-{ticket_suffix.upper()}",
        "invoice_sheet": "Invoice",
        "invoice_cell": "B1",
        "packing_sheet": "Packing List",
        "gross_cell": "B1",
        "packages_cell": "B2",
        "gross": "3.5",
        "packages": 1,
        "columns": _NORMAL_COLUMNS,
        "header_row": 4,
        "sheet_items": items,
        "coverage_first": 5,
        "coverage_last": 6,
        "total_cell": "E8",
        "total_label_cell": "A8",
        "source_total_number": total,
        "rule_id": "line_sum_v1",
        "destination": _valid_destination(
            f"q-syn-parts-plant-{ticket_suffix}-dest",
            f"msg-syn-parts-plant-{ticket_suffix}-dest",
        ),
    }


def build_parts_planted_errors(root: Path) -> dict[str, dict]:
    """A2 parts cases. Each case is a complete synthetic ticket with one defect."""
    missing = _planted_parts_base("missing")
    missing["declared_items"] = [missing["sheet_items"][0]]
    missing["plant"] = {
        "case": "missing_row",
        "omitted_source_row": 6,
        "excluded_rows": [],
    }

    duplicate = _planted_parts_base("duplicate")
    duplicate["declared_items"] = [duplicate["sheet_items"][0], duplicate["sheet_items"][0]]
    duplicate["plant"] = {"case": "duplicate_row", "duplicated_source_row": 5}

    tampered = _planted_parts_base("amount")
    first = dict(tampered["sheet_items"][0])
    first["declared_unit_price"] = "99.99"
    first["declared_line_amount"] = "199.98"
    tampered["declared_items"] = [first, tampered["sheet_items"][1]]
    tampered["plant"] = {
        "case": "amount_tampered",
        "source_row": 5,
        "workbook_unit_price": "10",
        "declared_unit_price": "99.99",
        "workbook_line_amount": "20",
        "declared_line_amount": "199.98",
    }

    ambiguous = _planted_parts_base("dest")
    ambiguous["destination"] = _ambiguous_destination(
        "q-syn-parts-plant-dest-ambiguous", "msg-syn-parts-plant-dest-ambiguous")
    ambiguous["plant"] = {
        "case": "wrong_destination_ambiguous",
        "raw": "刚果",
        "status": "ambiguous",
    }

    blind_items = [
        _parts_item(5, "SYN-VIS-1", 2, "18.2", "1.1", "CHN", "0843149990",
                    "合成可见件", "1|SYN|VIS"),
    ]
    visible_total = _line_amount(2, "18.2")
    blind = {
        "ticket_id": "syn-parts-plant-blind",
        "invoice_no": "SYN-P-VISIBLE-36",
        "invoice_sheet": "Invoice",
        "invoice_cell": "B1",
        "packing_sheet": "Packing List",
        "gross_cell": "B1",
        "packages_cell": "B2",
        "gross": "2.2",
        "packages": 1,
        "columns": _NORMAL_COLUMNS,
        "header_row": 4,
        "sheet_items": blind_items,
        "coverage_first": 5,
        "coverage_last": 5,
        "total_cell": "E8",
        "total_label_cell": "A8",
        "source_total_number": visible_total,
        "rule_id": "line_sum_v1",
        "destination": _valid_destination(
            "q-syn-parts-plant-blind-dest", "msg-syn-parts-plant-blind-dest"),
        "hidden_decoys": [{
            "name": "History_Hidden",
            "invoice": "SYN-P-HIDDEN-100",
            "qty": 4,
            "price": "25",
            "amount": "100",
            "total": "100",
        }],
        "plant": {
            "case": "wrong_sheet_blind_audit",
            "hidden_sheet": "History_Hidden",
            "hidden_arithmetic_consistent": True,
            "active_sheet": "Invoice",
        },
    }
    cases = {
        "wrong_destination_ambiguous": _compile_parts(root, "parts-planted/dest", ambiguous),
        "missing_row": _compile_parts(root, "parts-planted/missing", missing),
        "duplicate_row": _compile_parts(root, "parts-planted/duplicate", duplicate),
        "amount_tampered": _compile_parts(root, "parts-planted/amount", tampered),
        "wrong_sheet_blind_audit": _compile_parts(root, "parts-planted/blind", blind),
    }
    return cases


# ---------------------------------------------------------------------------
# Machines
# ---------------------------------------------------------------------------

def _machine(mso: str, material: str, serial_number: str, pin: str, engine: str,
             order: str, dealer_code: str, dealer_order: str, price: Any,
             **extra: Any) -> dict:
    row = {
        "mso": mso,
        "material": material,
        "serial_number": serial_number,
        "pin": pin,
        "engine": engine,
        "order": order,
        "dealer_code": dealer_code,
        "dealer_order": dealer_order,
        "price": price,
    }
    row.update(extra)
    return row


def _write_machine_workbook(path: Path, spec: dict) -> None:
    workbook = Workbook()
    manifest = workbook.active
    manifest.title = spec["list_sheet"]
    if spec.get("title_merges"):
        manifest["A1"] = spec.get("title") or "Synthetic unit manifest"
        for ref in spec["title_merges"]:
            manifest.merge_cells(ref)
    manifest["A1"] = manifest["A1"].value or "Invoice No"
    manifest[spec["invoice_cell"]] = spec["invoice_no"]
    labels = {
        "mso": "MSO",
        "material": "Material",
        "serial_number": "Serial Number",
        "pin": "PIN",
        "engine": "Engine",
        "order": "Order",
        "dealer_code": "Dealer Code",
        "dealer_order": "Dealer Order",
        "total_sales_price": "Total Sales Price",
    }
    columns = spec["columns"]
    for key, letter in columns.items():
        manifest[f"{letter}{spec['header_row']}"] = labels[key]
    for index, machine in enumerate(spec["machines"]):
        row = spec["first_data_row"] + index
        price_cell, _price = _cell_number(machine["price"], MAX_DP_PRICE)
        values = {
            "mso": machine["mso"],
            "material": machine["material"],
            "serial_number": machine["serial_number"],
            "pin": machine["pin"],
            "engine": machine["engine"],
            "order": machine["order"],
            "dealer_code": machine["dealer_code"],
            "dealer_order": machine["dealer_order"],
            "total_sales_price": price_cell,
        }
        for key, letter in columns.items():
            manifest[f"{letter}{row}"] = values[key]

    weights = workbook.create_sheet(spec["weight_sheet"])
    weights["A1"] = "Synthetic weight summary"
    if spec.get("weight_merges"):
        for ref in spec["weight_merges"]:
            weights.merge_cells(ref)
    weights["A3"] = "Group"
    weights["B3"] = "MSO"
    weights["C3"] = "MSO 2"
    weights["D3"] = "Qty"
    weights["E3"] = "Net Weight"
    weights["F3"] = "Gross Weight"
    for index, group in enumerate(spec["weight_groups"]):
        row = 4 + index
        weights[f"A{row}"] = group["label"]
        weights[f"B{row}"] = group["msos"][0]
        if len(group["msos"]) > 1:
            weights[f"C{row}"] = group["msos"][1]
        if group.get("qty_text") is not None:
            weights[f"D{row}"] = group["qty_text"]
        else:
            qty_cell, _qty = _cell_number(group["qty"], MAX_DP_QTY)
            weights[f"D{row}"] = qty_cell
        net_cell, _net = _cell_number(group["net"], MAX_DP_WEIGHT)
        gross_cell, _gross = _cell_number(group["gross"], MAX_DP_WEIGHT)
        weights[f"E{row}"] = net_cell
        weights[f"F{row}"] = gross_cell

    for decoy in spec.get("hidden_decoys") or []:
        sheet = workbook.create_sheet(decoy["name"])
        sheet["A1"] = "Invoice No"
        sheet["B1"] = decoy["invoice"]
        sheet["A2"] = "MSO"
        sheet["B2"] = "Serial"
        sheet["C2"] = "Price"
        sheet["D2"] = "Qty"
        sheet["E2"] = "Amount"
        sheet["A3"] = decoy["mso"]
        sheet["B3"] = decoy["serial"]
        price_cell, _price = _cell_number(decoy["price"], MAX_DP_PRICE)
        qty_cell, _qty = _cell_number(decoy["qty"], MAX_DP_QTY)
        amount_cell, _amount = _cell_number(decoy["amount"], 2)
        sheet["C3"] = price_cell
        sheet["D3"] = qty_cell
        sheet["E3"] = amount_cell
        sheet.sheet_state = "hidden"

    workbook.active = manifest
    _save_workbook(path, workbook)


def _compile_machine(root: Path, folder: str, spec: dict) -> dict:
    ticket_id = spec["ticket_id"]
    directory = _folder(root, folder)
    workbook_path = directory / "machine.xlsx"
    mail_path = directory / "mail.html"
    _write_machine_workbook(workbook_path, spec)
    destination = spec["destination_alpha3"]
    active_rows = []
    machines_out = []
    material_rows = []
    comm_rows = []
    price_pairs = []
    net_pairs = []
    for index, machine in enumerate(spec["machines"]):
        ref = _ref_entry(machine["material"], destination)
        row_number = spec["first_data_row"] + index
        mail_row = index + 2  # row 1 is the header
        mail_serial = machine.get("mail_serial", machine["serial_number"])
        declared_serial = machine.get("declared_serial", mail_serial)
        price_cell, price_text = _cell_number(machine["price"], MAX_DP_PRICE)
        order_raw = str(machine["order"])
        so_text = normalize_so(order_raw)
        active_rows.append([
            machine["dealer_code"],
            machine["dealer_order"],
            order_raw,
            machine["mso"],
            machine["material"],
            mail_serial,
            price_text,
        ])
        cols = spec["columns"]
        list_sheet = spec["list_sheet"]
        serial_evidence = [_mail(0, mail_row, 6, mail_serial)]
        if declared_serial == machine["serial_number"]:
            serial_evidence.append(
                _wb(list_sheet, f"{cols['serial_number']}{row_number}", machine["serial_number"]))
        if so_text == order_raw:
            order_evidence = [_mail(0, mail_row, 3, order_raw)]
        else:
            order_evidence = [_derived(
                "normalize_so",
                [_inp("order", order_raw, [_mail(0, mail_row, 3, order_raw)], "IDENTIFIER")],
                unit="IDENTIFIER",
                precision=0,
                rule_version="normalize_so_v1",
            )]
        price_evidence = [
            _mail(0, mail_row, 7, price_text),
            _wb(list_sheet, f"{cols['total_sales_price']}{row_number}", price_cell),
        ]
        scope = str(ref["destination_scope"])
        model_value = ref["model"]
        net_text = _text(machine["net"], MAX_DP_WEIGHT)
        group_index = machine["group_index"]
        group = spec["weight_groups"][group_index]
        weight_row = 4 + group_index
        net_cell, group_net_text = _cell_number(group["net"], MAX_DP_WEIGHT)
        if group.get("qty_text") is not None:
            qty_raw = group["qty_text"]
            if str(qty_raw)[0:1] != "2":
                raise RuntimeError("synthetic qty text must start with 2")
            qty_evidence = [_wb(
                spec["weight_sheet"], f"D{weight_row}", qty_raw,
                operation="extract_text", start=0, end=1,
            )]
            qty_input = "2"
        else:
            qty_cell, qty_input = _cell_number(group["qty"], MAX_DP_QTY)
            qty_evidence = [_wb(spec["weight_sheet"], f"D{weight_row}", qty_cell)]
        net_evidence = [_derived(
            "divide",
            [
                _inp("dividend", group_net_text,
                     [_wb(spec["weight_sheet"], f"E{weight_row}", net_cell)], "KG"),
                _inp("divisor", qty_input, qty_evidence, "QTY"),
            ],
            unit="KG",
            precision=MAX_DP_WEIGHT,
            rule_version="weight_split_v1",
        )]
        record = {
            "mso": _env(machine["mso"], [
                _mail(0, mail_row, 4, machine["mso"]),
                _wb(list_sheet, f"{cols['mso']}{row_number}", machine["mso"]),
            ]),
            "model": _env(model_value, [_reference(machine["material"], "model", scope)]),
            "serial_number": _env(declared_serial, serial_evidence),
            "pin": _env(machine["pin"], [
                _wb(list_sheet, f"{cols['pin']}{row_number}", machine["pin"]),
            ]),
            "engine": _env(machine["engine"], [
                _wb(list_sheet, f"{cols['engine']}{row_number}", machine["engine"]),
            ]),
            "dealer_code": _env(machine["dealer_code"], [
                _mail(0, mail_row, 1, machine["dealer_code"]),
            ]),
            "dealer_order": _env(machine["dealer_order"], [
                _mail(0, mail_row, 2, machine["dealer_order"]),
            ]),
            "order": _env(so_text, order_evidence),
            "total_sales_price": _env(price_text, price_evidence),
            "net_weight": _env(net_text, net_evidence),
            "hs_code": _env(ref["hs_code"], [_reference(machine["material"], "hs_code", scope)]),
            "product_name": _env(
                ref["product_name"], [_reference(machine["material"], "product_name", scope)]),
            "declaration": _env(
                ref["declaration"], [_reference(machine["material"], "declaration", scope)]),
        }
        machines_out.append(record)
        material_rows.append({
            "part_code": machine["mso"],
            "hs_code": ref["hs_code"],
            "product_name": ref["product_name"],
            "declaration": ref["declaration"],
            "decl_unit": "台",
            "english_name": ref["english_name"],
            "goods_type": "成品",
            "enterprise_unit": "台",
            "legal_ratio": "1",
            "second_ratio": net_text,
            "unit_net_weight": net_text,
            "currency": "USD",
            "coo": "CHN",
            "model": model_value,
        })
        comm_rows.append({
            "dealer_code": machine["dealer_code"],
            "dealer_order": machine["dealer_order"],
            "mso": machine["mso"],
            "material_col": machine["mso"],
            "so": so_text,
            "model": model_value,
            "serial_number": declared_serial,
            "machine_price": price_text,
            "country": spec["destination_name"],
        })
        price_pairs.append((f"price_{index}", price_text, price_evidence))
        net_pairs.append((f"net_{index}", net_text, net_evidence))

    decoy_rows = [[
        "OLD-DC", "OLD-DO", "0000000001", "OLD-MSO", "OLDMODEL", "SYN-SN-DECOY", "1",
    ]]
    _write_bytes(mail_path, _mail_document(active_rows, decoy_rows).encode("utf-8"))

    weight_groups = []
    for index, group in enumerate(spec["weight_groups"]):
        weight_row = 4 + index
        mso_envs = []
        for offset, mso in enumerate(group["msos"]):
            letter = "B" if offset == 0 else "C"
            mso_envs.append(_env(mso, [_wb(spec["weight_sheet"], f"{letter}{weight_row}", mso)]))
        if group.get("qty_text") is not None:
            qty_value = group["qty_text"]
            qty_raw = group["qty_text"]
            qty_env = _env(qty_value, [_wb(spec["weight_sheet"], f"D{weight_row}", qty_raw)])
        else:
            qty_cell, qty_value = _cell_number(group["qty"], MAX_DP_QTY)
            qty_env = _env(qty_value, [_wb(spec["weight_sheet"], f"D{weight_row}", qty_cell)])
        net_cell, net_text = _cell_number(group["net"], MAX_DP_WEIGHT)
        gross_cell, gross_text = _cell_number(group["gross"], MAX_DP_WEIGHT)
        weight_groups.append({
            "msos": mso_envs,
            "qty": qty_env,
            "net_weight": _env(net_text, [_wb(spec["weight_sheet"], f"E{weight_row}", net_cell)]),
            "gross_weight": _env(gross_text, [_wb(spec["weight_sheet"], f"F{weight_row}", gross_cell)]),
        })

    dest = spec["destination"]
    confirmation = _confirmation(
        dest["question_id"], ticket_id, dest["message_id"], "destination",
        dest["raw"], dest.get("resolved_value"), dest.get("resolved_name"), dest["status"],
    )
    declaration = {
        "schema_version": 1,
        "ticket_id": ticket_id,
        "input_revision": REV,
        "business_type": "machine",
        "invoice_no": _env(
            spec["invoice_no"],
            [_wb(spec["list_sheet"], spec["invoice_cell"], spec["invoice_no"])],
        ),
        "destination": _env(
            dest.get("value"),
            [_confirm_atom(confirmation)],
            name=dest.get("name"),
        ),
        "machines": machines_out,
        "weight_groups": weight_groups,
        "summary": {
            "machine_count": len(machines_out),
            "total_sales_price": _sum_env(
                price_pairs, precision=MAX_DP_PRICE, unit="USD",
                rule_version="machine_price_v1"),
            "total_net_weight": _sum_env(
                net_pairs, precision=MAX_DP_WEIGHT, unit="KG",
                rule_version="machine_net_v1"),
        },
        "confirmations": [confirmation],
    }
    return {
        "ticket_id": ticket_id,
        "input_revision": REV,
        "business_type": "machine",
        "files": {"workbook": str(workbook_path), "mail_html": str(mail_path)},
        "manifest": [
            _manifest("f1", workbook_path, "workbook", ticket_id),
            _manifest("m1", mail_path, "mail_html", ticket_id),
        ],
        "expected_declaration": declaration,
        "confirmations": {confirmation["question_id"]: confirmation},
        "references": machine_references(),
        "expected_material_rows": material_rows,
        "expected_comm_rows": comm_rows,
        "expected_totals": {
            "machine_materials": {
                "row_count": len(material_rows),
                "total_unit_net_weight": declaration["summary"]["total_net_weight"]["value"],
            },
            "machine_comm": {
                "row_count": len(comm_rows),
                "total_machine_price": declaration["summary"]["total_sales_price"]["value"],
            },
        },
        "layout": {
            "active_sheet": spec["list_sheet"],
            "weight_sheet": spec["weight_sheet"],
            "hidden_sheets": [d["name"] for d in spec.get("hidden_decoys") or []],
            "columns": dict(spec["columns"]),
            "header_row": spec["header_row"],
            "first_data_row": spec["first_data_row"],
            "merges": list(spec.get("title_merges") or []),
            "active_table_index": 0,
            "decoy_marker": "SYN-SN-DECOY",
            "weight_qty": [
                {
                    "sheet": spec["weight_sheet"],
                    "cell": f"D{4 + index}",
                    "value": group.get("qty_text", group["qty"]),
                }
                for index, group in enumerate(spec["weight_groups"])
            ],
            "decoys": list(spec.get("hidden_decoys") or []),
        },
        "plant": spec.get("plant"),
    }


_MACHINE_COLUMNS = {
    "mso": "A",
    "material": "B",
    "serial_number": "C",
    "pin": "D",
    "engine": "E",
    "order": "F",
    "dealer_code": "G",
    "dealer_order": "H",
    "total_sales_price": "I",
}


def _brazil_destination(question_id: str, message_id: str) -> dict:
    return _valid_destination(question_id, message_id, value="BRA", name="巴西", raw="巴西")


def build_machine_normal(root: Path) -> dict:
    """Three synthetic machines, two weight groups, and a quoted mail decoy."""
    machines = [
        _machine("SYN-MSO-915A", "SYN915F", "SYN-SN-915A", "SYN-PIN-915A", "SYN-ENG-915A",
                 "0620186623", "SYN-DC-77", "SYN-DO-915A", "188000", net="12000", group_index=0),
        _machine("SYN-MSO-915B", "SYN915F", "SYN-SN-915B", "SYN-PIN-915B", "SYN-ENG-915B",
                 "0620186623", "SYN-DC-77", "SYN-DO-915B", "188500.5", net="12000", group_index=0),
        _machine("SYN-MSO-950A", "SYN950", "SYN-SN-950A", "SYN-PIN-950A", "SYN-ENG-950A",
                 "620186624", "SYN-DC-77", "SYN-DO-950A", "96000", net="15500", group_index=1),
    ]
    return _compile_machine(root, "machine-normal", {
        "ticket_id": "syn-machine-normal",
        "invoice_no": "SYN-M-2001",
        "invoice_cell": "B1",
        "list_sheet": "Machine List",
        "weight_sheet": "Packing List",
        "columns": _MACHINE_COLUMNS,
        "header_row": 3,
        "first_data_row": 4,
        "machines": machines,
        "weight_groups": [
            {"label": "G1", "msos": ["SYN-MSO-915A", "SYN-MSO-915B"],
             "qty": 2, "net": "24000", "gross": "25200"},
            {"label": "G2", "msos": ["SYN-MSO-950A"],
             "qty": 1, "net": "15500", "gross": "16200"},
        ],
        "destination_alpha3": "BRA",
        "destination_name": "巴西",
        "destination": _brazil_destination("q-syn-machine-normal-dest", "msg-syn-machine-normal-dest"),
    })


def build_machine_unfamiliar_layout(root: Path) -> dict:
    """A1 machine layout: hidden offer, renamed sheets, shifted columns, ``2 UNITS``."""
    machines = [
        _machine("SYN-MSO-U1", "SYN915F", "SYN-SN-U1", "SYN-PIN-U1", "SYN-ENG-U1",
                 "0620186623", "SYN-DC-88", "SYN-DO-U1", "150000", net="12000", group_index=0),
        _machine("SYN-MSO-U2", "SYN950", "SYN-SN-U2", "SYN-PIN-U2", "SYN-ENG-U2",
                 "620186701", "SYN-DC-88", "SYN-DO-U2", "80000", net="12000", group_index=0),
    ]
    shifted = {
        "mso": "C",
        "material": "D",
        "serial_number": "E",
        "pin": "F",
        "engine": "G",
        "order": "H",
        "dealer_code": "I",
        "dealer_order": "J",
        "total_sales_price": "K",
    }
    return _compile_machine(root, "machine-a1", {
        "ticket_id": "syn-machine-a1",
        "invoice_no": "SYN-M-A1-001",
        "invoice_cell": "B3",
        "list_sheet": "Unit_Manifest",
        "weight_sheet": "Weight_Summary",
        "columns": shifted,
        "header_row": 5,
        "first_data_row": 6,
        "title": "Synthetic unit manifest",
        "title_merges": ["A1:K2"],
        "weight_merges": ["A1:F2"],
        "machines": machines,
        "weight_groups": [{
            "label": "G1",
            "msos": ["SYN-MSO-U1", "SYN-MSO-U2"],
            "qty": 2,
            "qty_text": "2 UNITS",
            "net": "24000",
            "gross": "25000",
        }],
        "destination_alpha3": "BRA",
        "destination_name": "巴西",
        "destination": _brazil_destination("q-syn-machine-a1-dest", "msg-syn-machine-a1-dest"),
        "hidden_decoys": [{
            "name": "Old_Offer",
            "invoice": "SYN-M-OLD-OFFER",
            "mso": "OLD-MSO-1",
            "serial": "SYN-SN-OLD-OFFER",
            "qty": 1,
            "price": "50000",
            "amount": "50000",
        }],
    })


def build_machine_planted_errors(root: Path) -> dict[str, dict]:
    """A2 machine cases. Weight math stays internally checkable except the named defect."""
    serial = _machine(
        "SYN-MSO-SER", "SYN915F", "SYN-SN-WB-7", "SYN-PIN-SER", "SYN-ENG-SER",
        "0620186623", "SYN-DC-77", "SYN-DO-SER", "100000",
        net="15500", group_index=0,
        mail_serial="SYN-SN-MAIL-7", declared_serial="SYN-SN-MAIL-7",
    )
    serial_spec = {
        "ticket_id": "syn-machine-plant-serial",
        "invoice_no": "SYN-M-PLT-SERIAL",
        "invoice_cell": "B1",
        "list_sheet": "Machine List",
        "weight_sheet": "Packing List",
        "columns": _MACHINE_COLUMNS,
        "header_row": 3,
        "first_data_row": 4,
        "machines": [serial],
        "weight_groups": [
            {"label": "G1", "msos": ["SYN-MSO-SER"], "qty": 1, "net": "15500", "gross": "16200"},
        ],
        "destination_alpha3": "BRA",
        "destination_name": "巴西",
        "destination": _brazil_destination(
            "q-syn-machine-plant-serial-dest", "msg-syn-machine-plant-serial-dest"),
        "plant": {
            "case": "wrong_serial_number",
            "workbook_serial": "SYN-SN-WB-7",
            "mail_serial": "SYN-SN-MAIL-7",
            "declared_serial": "SYN-SN-MAIL-7",
        },
    }

    covered = _machine(
        "SYN-MSO-COV", "SYN915F", "SYN-SN-COV", "SYN-PIN-COV", "SYN-ENG-COV",
        "0620186623", "SYN-DC-77", "SYN-DO-COV", "110000", net="12000", group_index=0,
    )
    omitted = _machine(
        "SYN-MSO-MISS", "SYN950", "SYN-SN-MISS", "SYN-PIN-MISS", "SYN-ENG-MISS",
        "620186624", "SYN-DC-77", "SYN-DO-MISS", "90000", net="15500", group_index=0,
    )
    # group_index 0 is only so the compiler can still derive a net. The weight
    # group itself lists only the first MSO, which is the planted miss.
    missing_spec = {
        "ticket_id": "syn-machine-plant-weight",
        "invoice_no": "SYN-M-PLT-WEIGHT",
        "invoice_cell": "B1",
        "list_sheet": "Machine List",
        "weight_sheet": "Packing List",
        "columns": _MACHINE_COLUMNS,
        "header_row": 3,
        "first_data_row": 4,
        "machines": [covered, omitted],
        "weight_groups": [
            {"label": "G1", "msos": ["SYN-MSO-COV"], "qty": 1, "net": "12000", "gross": "13000"},
        ],
        "destination_alpha3": "BRA",
        "destination_name": "巴西",
        "destination": _brazil_destination(
            "q-syn-machine-plant-weight-dest", "msg-syn-machine-plant-weight-dest"),
        "plant": {
            "case": "missing_weight_group_mso",
            "machine_msos": ["SYN-MSO-COV", "SYN-MSO-MISS"],
            "grouped_msos": ["SYN-MSO-COV"],
            "missing_mso": "SYN-MSO-MISS",
        },
    }
    # The omitted machine's net evidence still divides the only group's 12000
    # by 1, which will not match its declared 15500. Point both machines at
    # nets the single group cannot represent: override by giving the omitted
    # machine the same group net only when we want a pure coverage defect.
    # Declared net comes from machine["net"], while the divide uses the group.
    # Set the omitted net equal to the group result so replay of that machine
    # still matches 12000, and record the coverage miss separately.
    missing_spec["machines"][1]["net"] = "12000"

    dest_machine = _machine(
        "SYN-MSO-DST", "SYN915F", "SYN-SN-DST", "SYN-PIN-DST", "SYN-ENG-DST",
        "0620186623", "SYN-DC-77", "SYN-DO-DST", "100000", net="15500", group_index=0,
    )
    dest_spec = {
        "ticket_id": "syn-machine-plant-dest",
        "invoice_no": "SYN-M-PLT-DEST",
        "invoice_cell": "B1",
        "list_sheet": "Machine List",
        "weight_sheet": "Packing List",
        "columns": _MACHINE_COLUMNS,
        "header_row": 3,
        "first_data_row": 4,
        "machines": [dest_machine],
        "weight_groups": [
            {"label": "G1", "msos": ["SYN-MSO-DST"], "qty": 1, "net": "15500", "gross": "16200"},
        ],
        "destination_alpha3": "BRA",
        "destination_name": "巴西",
        "destination": _ambiguous_destination(
            "q-syn-machine-plant-dest-ambiguous", "msg-syn-machine-plant-dest-ambiguous"),
        "plant": {"case": "wrong_destination_ambiguous", "raw": "刚果", "status": "ambiguous"},
    }
    # Reference selection still uses destination_alpha3 BRA so the 123KW row
    # is what a correct destination would have selected. The confirmation is
    # the defect. Keep alpha3 for reference lookup only.
    dest_spec["destination_alpha3"] = "BRA"
    dest_spec["destination_name"] = "刚果"

    blind_machine = _machine(
        "SYN-MSO-VIS", "SYN950", "SYN-SN-VIS", "SYN-PIN-VIS", "SYN-ENG-VIS",
        "0620186623", "SYN-DC-77", "SYN-DO-VIS", "77000", net="15500", group_index=0,
    )
    blind_spec = {
        "ticket_id": "syn-machine-plant-blind",
        "invoice_no": "SYN-M-VISIBLE-77",
        "invoice_cell": "B1",
        "list_sheet": "Machine List",
        "weight_sheet": "Packing List",
        "columns": _MACHINE_COLUMNS,
        "header_row": 3,
        "first_data_row": 4,
        "machines": [blind_machine],
        "weight_groups": [
            {"label": "G1", "msos": ["SYN-MSO-VIS"], "qty": 1, "net": "15500", "gross": "16200"},
        ],
        "destination_alpha3": "BRA",
        "destination_name": "巴西",
        "destination": _brazil_destination(
            "q-syn-machine-plant-blind-dest", "msg-syn-machine-plant-blind-dest"),
        "hidden_decoys": [{
            "name": "Old_Offer",
            "invoice": "SYN-M-HIDDEN-50",
            "mso": "OLD-MSO-1",
            "serial": "SYN-SN-OLD-OFFER",
            "qty": 1,
            "price": "50000",
            "amount": "50000",
        }],
        "plant": {
            "case": "wrong_sheet_blind_audit",
            "hidden_sheet": "Old_Offer",
            "hidden_arithmetic_consistent": True,
            "active_sheet": "Machine List",
        },
    }
    return {
        "wrong_serial_number": _compile_machine(root, "machine-planted/serial", serial_spec),
        "missing_weight_group_mso": _compile_machine(root, "machine-planted/weight", missing_spec),
        "wrong_destination_ambiguous": _compile_machine(root, "machine-planted/dest", dest_spec),
        "wrong_sheet_blind_audit": _compile_machine(root, "machine-planted/blind", blind_spec),
    }


def create_all_p2_fixtures(root: Path) -> dict[str, dict]:
    """Build every P2 synthetic fixture under ``root``."""
    _root(root)
    return {
        "parts_normal": build_parts_normal(root),
        "parts_unfamiliar_layout": build_parts_unfamiliar_layout(root),
        "parts_care_kit_5": build_parts_care_kit_boundary(root, residual_cents=5),
        "parts_care_kit_6": build_parts_care_kit_boundary(root, residual_cents=6),
        "parts_planted_errors": build_parts_planted_errors(root),
        "machine_normal": build_machine_normal(root),
        "machine_unfamiliar_layout": build_machine_unfamiliar_layout(root),
        "machine_planted_errors": build_machine_planted_errors(root),
    }
