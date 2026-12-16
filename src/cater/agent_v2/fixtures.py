"""Synthetic shipment workbooks for the P0 sandbox.

``create(root)`` writes ``root/a/source/shipment.xlsx`` and
``root/b/source/shipment.xlsx``. Ticket a matches the executor spike:
a hidden Archive decoy, an active Dispatch sheet, invoice TEST-482,
destination 刚果, and line items totalling 55.90 USD. Ticket b uses the
same cells with a different invoice, destination and amount.
"""

from __future__ import annotations

import os
from pathlib import Path

from openpyxl import Workbook

from cater.agent_v2.sandbox import (
    SandboxError, assert_existing_dir, ensure_real_dir, hierarchy_symlink,
)

SPECS = {
    "a": {
        "archive_invoice": "OLD-77",
        "archive_amount": 999,
        "invoice": "TEST-482",
        "destination": "刚果",
        "rows": (("P-01", 3, 12.5), ("P-02", 2, 9.2)),
        "printed_total": 55.9,
    },
    "b": {
        "archive_invoice": "OLD-88",
        "archive_amount": 111,
        "invoice": "TEST-917",
        "destination": "巴西",
        "rows": (("P-09", 4, 7.25), ("P-10", 1, 3)),
        "printed_total": 32,
    },
}


def create(root: Path) -> None:
    """Write the two synthetic shipment workbooks under ``root``."""
    absolute = assert_existing_dir(Path(root))
    for ticket, spec in SPECS.items():
        folder = ensure_real_dir(absolute / ticket / "source")
        target = folder / "shipment.xlsx"
        if target.is_symlink() or hierarchy_symlink(target):
            raise SandboxError(f"symlink refused: {target}")
        _write_workbook(target, spec)
        os.chmod(target, 0o644)


def _write_workbook(path: Path, spec: dict) -> None:
    workbook = Workbook()
    archive = workbook.active
    archive.title = "Archive"
    archive["A1"] = "Invoice"
    archive["B1"] = spec["archive_invoice"]
    archive["C1"] = spec["archive_amount"]
    dispatch = workbook.create_sheet("Dispatch")
    dispatch["D4"] = "Commercial reference"
    dispatch["F5"] = spec["invoice"]
    dispatch["B8"] = "Ship to"
    dispatch["D8"] = spec["destination"]
    dispatch["C12"] = "Item"
    dispatch["F12"] = "Units"
    dispatch["H12"] = "USD / unit"
    first, second = spec["rows"]
    dispatch["C13"], dispatch["F13"], dispatch["H13"] = first
    dispatch["C15"], dispatch["F15"], dispatch["H15"] = second
    dispatch["C18"] = "Total USD"
    dispatch["H18"] = spec["printed_total"]
    archive.sheet_state = "hidden"
    workbook.active = dispatch
    workbook.save(path)
