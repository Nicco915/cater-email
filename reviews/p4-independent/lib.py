"""Shared helpers for the independent P4 audit (reviews/p4-independent).

Audit-only assets. Nothing here changes production code, shared tests or
migrations. Every probe runs against an isolated temporary runtime, a real
SQLite database and the real core engine; the model provider is the committed
offline ``FakeModelProvider``. No real mail/model/Feishu traffic.

The result schema is deliberately small and machine readable::

    {
      "probe": "P4-A1",
      "concern": 2,
      "title": "...",
      "classification": "contract_violation" | "acceptance_gap" |
                        "security_regression" | "component_observation" |
                        "pass",
      "expected": "...",
      "observed": {...},
      "verdict": "PASS" | "FAIL" | "BLOCKED" | "INCONCLUSIVE" | "INFO",
      "evidence": [...],
      "notes": "..."
    }

Verdict rules used by this audit:

* PASS only when the pre-declared expectation was actually met;
* FAIL when a public contract/acceptance criterion is violated;
* INCONCLUSIVE when an unexpected runtime error prevents observing the
  business behaviour (a TypeError/500 alone is never treated as a business
  rejection);
* BLOCKED when the supported feature path required to observe the behaviour
  does not exist (for example P4.3 needs a registered output for a confirmed
  batch, and the current supported path cannot produce one).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
TESTS_APP = REPO / "tests" / "app"
for _path in (SRC, TESTS_APP):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

# The audit is offline and must not inherit coordinator/main CATER_* settings.
for _key in [key for key in os.environ if key.startswith("CATER_")]:
    os.environ.pop(_key, None)
# A non-existent temporary env file guarantees a stray repo ``.env`` cannot be
# consumed by this audit process (dotenv-specific probes opt out explicitly).
os.environ["CATER_ENV_FILE"] = str(
    Path(tempfile.gettempdir()) / "p4-independent-no-dotenv.env")

CANDIDATE = "86738bb5c6af6618b7f0c95b2e908a0ae80d1cd0"
BASE = "d215e54"  # parent of the P4 candidate (P3 accepted main line)
RESULTS_DIR = Path(__file__).resolve().parent / "results"
EVIDENCE_DIR = Path(__file__).resolve().parent / "evidence"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def make_config(tmp_path: Path, *, test_addresses: tuple[str, ...] = (
        "tester@example.com", "tester2@example.com")):
    from cater.app.config import (AllowlistConfig, AppConfig, LoggingConfig,
                                  MailConfig, PathsConfig, SendingConfig,
                                  WebConfig)
    return AppConfig(
        paths=PathsConfig(runtime_dir=tmp_path / "runtime"),
        mail=MailConfig(
            account="bot@example.com", folder="INBOX", sent_folder="Sent",
            imap_host="imap.example.com", smtp_host="smtp.example.com",
            first_run_new_only=True,
        ),
        allowlist=AllowlistConfig(
            mode="test", test=test_addresses, production=()),
        sending=SendingConfig(dry_run=True, enabled=False),
        web=WebConfig(host="127.0.0.1", port=8991),
        logging=LoggingConfig(),
    )


def new_service(tmp_path: Path, *, engine: Any = None, provider: Any = None,
                recover: bool = True):
    """Create an isolated AppService (fake/offline only)."""
    from cater.app.application import AppService
    from cater.app.mail.simulator import SimulatorMailGateway

    config = make_config(tmp_path)
    if engine is None:
        from cater.app.engine import CoreProcessEngine
        engine = CoreProcessEngine()
    return AppService(config, engine=engine, gateway=SimulatorMailGateway(),
                      model_provider=provider, recover=recover)


def client_for(service: Any, *, raise_server_exceptions: bool = True):
    """TestClient bound to the real loopback app; optional 500 observation."""
    from fastapi.testclient import TestClient
    from cater.app.web.app import create_app

    return TestClient(create_app(service), base_url="http://127.0.0.1:8991",
                      raise_server_exceptions=raise_server_exceptions)


def csrf(client: Any) -> str:
    from cater.app.web.security import COOKIE_NAME

    if client.cookies.get(COOKIE_NAME) is None:
        client.get("/")
    cookie = client.cookies.get(COOKIE_NAME)
    assert cookie
    session = client.app.state.session_signer.load(cookie)
    return str(session.get("csrf"))


def result(probe: str, concern: Any, title: str, *, classification: str,
           expected: str, observed: dict[str, Any], verdict: str,
           evidence: list[str] | None = None, notes: str = "",
           reproducer: str = "") -> dict[str, Any]:
    allowed = {"PASS", "FAIL", "BLOCKED", "INCONCLUSIVE", "INFO"}
    if verdict not in allowed:
        raise ValueError(verdict)
    return {
        "probe": probe,
        "concern": concern,
        "title": title,
        "classification": classification,
        "expected": expected,
        "observed": observed,
        "verdict": verdict,
        "evidence": evidence or [],
        "notes": notes,
        "reproducer": reproducer or str(Path(sys.argv[0]).name),
        "generated_at": now(),
        "candidate": CANDIDATE,
    }


def dump(payload: dict[str, Any], filename: str | None = None) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    if filename:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        (RESULTS_DIR / filename).write_text(text + "\n", encoding="utf-8")
    print(text)


def cleanup(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


# ---------------------------------------------------------------------------
# Synthetic fixtures (all values invented; no commercial input/output data)
# ---------------------------------------------------------------------------
def parts_workbook(path: Path, rows: list[tuple], *,
                   invoice_no: str = "SYN-AUDIT-INV-001") -> Path:
    """Minimal synthetic parts invoice + packing list (legacy single-ticket)."""
    import openpyxl

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "CI-For Dealer (2)"
    sheet["A1"] = f"INVOICE NO.: {invoice_no}"
    headers = ["Part Code", "Qty", "Unit Price", "COO",
               "U'weight/kg", "T'weight/kg", None, "HS Code"]
    for column, header in enumerate(headers, 1):
        if header:
            sheet.cell(3, column, header)
    for row_number, (code, qty, price, coo, unit, net, hs) in enumerate(
            rows, start=4):
        values = [code, qty, price, coo, unit, net, None, hs]
        for column, value in enumerate(values, 1):
            if value is not None:
                sheet.cell(row_number, column, value)
        sheet.cell(row_number, 9, hs)
        sheet.cell(row_number, 10, "合成品名")
        sheet.cell(row_number, 11, "1|0|合成")
    total_row = 4 + len(rows)
    sheet.cell(total_row, 1, "TOTAL")
    sheet.cell(total_row, 2, sum(row[1] for row in rows))
    sheet.cell(total_row, 6, float(sum(row[5] for row in rows)))
    packing = workbook.create_sheet("Packing List")
    packing["A1"] = "PACKING LIST"
    packing.cell(2, 1, "DESCRIPTION")
    packing.cell(2, 7, "PACKAGE")
    packing.cell(2, 10, "GROSS WEIGHT")
    packing.cell(3, 1, "SYNTHETIC GOODS")
    packing.cell(3, 7, 2)
    packing.cell(3, 10, 110.0)
    packing.cell(4, 1, "TOTAL")
    packing.cell(4, 7, 2)
    packing.cell(4, 10, 110.0)
    workbook.save(path)
    return path


def legacy_source_rows(service: Any, task_id: str, version: int = 1) -> list[dict]:
    """Convert real provenance into the pre-P4 legacy row shape.

    This is an explicitly labelled *synthetic legacy-shape seed* for read-only
    trace/compatibility probes: the values, source refs and hashes are the ones
    the real core produced; only the P4-added ``row_index`` column is missing,
    exactly as rows written before migration 20. It is not an approval and it
    does not create or alter any business fact.
    """
    rows = []
    for item in service.tasks.provenance(task_id, version):
        rows.append({
            "record_key": item.get("record_key"),
            "field": item.get("field"),
            "value": item.get("value"),
            "source_kind": item.get("source_kind"),
            "source_ref": item.get("source_ref"),
            "mail_id": item.get("mail_id"),
        })
    return rows
