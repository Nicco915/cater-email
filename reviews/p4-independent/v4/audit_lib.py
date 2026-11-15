"""Shared, checkout-bound helpers for the P4 v2 independent re-audit.

Every helper imports the modules from ``P4_AUDIT_CHECKOUT`` (set by run_v2.py)
and refuses to run if ``cater`` resolves outside that checkout.  There is no
fallback to the audit worktree's own src.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable

CHECKOUT = Path(os.environ.get("P4_AUDIT_CHECKOUT", "")).resolve()
EXPECTED_HEAD = os.environ.get("P4_AUDIT_HEAD", "")
V2_DIR = Path(__file__).resolve().parent
SRC = CHECKOUT / "src"
TESTS_APP = CHECKOUT / "tests" / "app"
PYTHON = os.environ.get("P4_AUDIT_PYTHON", sys.executable)


def assert_candidate_imports() -> dict:
    if not CHECKOUT.is_dir():
        raise RuntimeError(f"checkout does not exist: {CHECKOUT}")
    import cater  # noqa: PLC0415
    import cater.app.application  # noqa: PLC0415
    import cater.core.api  # noqa: PLC0415

    app_file = Path(cater.app.application.__file__).resolve()
    core_file = Path(cater.core.api.__file__).resolve()
    if SRC not in app_file.parents or SRC not in core_file.parents:
        raise RuntimeError(
            f"cater imported outside {SRC} (app={app_file}, core={core_file}); "
            "refusing fallback")
    cater_file = app_file
    import helpers  # noqa: PLC0415

    helpers_file = Path(helpers.__file__).resolve()
    if TESTS_APP not in helpers_file.parents:
        raise RuntimeError(
            f"tests helpers imported from {helpers_file}, outside {TESTS_APP}")
    import pytest  # noqa: PLC0415
    return {
        "checkout": str(CHECKOUT),
        "expected_head": EXPECTED_HEAD,
        "cater_file": str(cater_file),
        "helpers_file": str(helpers_file),
        "src": str(SRC),
        "tests_app": str(TESTS_APP),
        "python": PYTHON,
        "sys_executable": sys.executable,
        "sys_prefix": sys.prefix,
        "python_version": sys.version.split()[0],
        "pytest_version": pytest.__version__,
    }


def make_config(tmp: Path, *, test_addresses=("tester@example.com",
                                              "tester2@example.com"),
                port: int = 8994):
    from cater.app.config import (AllowlistConfig, AppConfig, LoggingConfig,
                                  MailConfig, PathsConfig, SendingConfig,
                                  WebConfig)
    return AppConfig(
        paths=PathsConfig(runtime_dir=tmp / "runtime"),
        mail=MailConfig(
            account="bot@example.com", folder="INBOX", sent_folder="Sent",
            imap_host="imap.example.com", smtp_host="smtp.example.com",
            first_run_new_only=True),
        allowlist=AllowlistConfig(
            mode="test", test=tuple(test_addresses), production=()),
        sending=SendingConfig(dry_run=True, enabled=False),
        web=WebConfig(host="127.0.0.1", port=port),
        logging=LoggingConfig(),
    )


def new_service(tmp: Path, *, engine: Any = None, provider: Any = None,
                config: Any = None, recover: bool = True):
    from cater.app.application import AppService
    from cater.app.engine import CoreProcessEngine
    from cater.app.mail.simulator import SimulatorMailGateway
    config = config or make_config(tmp)
    if engine is None:
        engine = CoreProcessEngine()
    return AppService(config, engine=engine, gateway=SimulatorMailGateway(),
                      model_provider=provider, recover=recover)


def client_for(service: Any, *, raise_server_exceptions: bool = True,
               port: int = 8994):
    from fastapi.testclient import TestClient
    from cater.app.web.app import create_app
    return TestClient(create_app(service),
                      base_url=f"http://127.0.0.1:{port}",
                      raise_server_exceptions=raise_server_exceptions)


def csrf(client: Any) -> str:
    from cater.app.web.security import COOKIE_NAME
    if client.cookies.get(COOKIE_NAME) is None:
        client.get("/")
    cookie = client.cookies.get(COOKIE_NAME)
    assert cookie
    session = client.app.state.session_signer.load(cookie)
    return str(session.get("csrf"))


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      default=str, separators=(",", ":"))


def sha(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def read_rows(service: Any, sql: str, params: Iterable[Any] = ()) -> list[dict]:
    return [dict(row) for row in service.db.fetchall(sql, list(params))]


def state_fingerprint(service: Any, task_id: str) -> dict:
    """Content-level fingerprint used to prove the offline run changed nothing."""
    task = service.tasks.require(task_id)
    artifacts = [dict(row) for row in service.db.fetchall(
        "SELECT * FROM task_artifacts WHERE task_id = ? ORDER BY id",
        (task_id,))]
    provenance = [dict(row) for row in service.db.fetchall(
        "SELECT * FROM field_provenance WHERE task_id = ? ORDER BY id",
        (task_id,))]
    outbox = [dict(row) for row in service.db.fetchall(
        "SELECT * FROM outbox WHERE task_id = ? ORDER BY id", (task_id,))]
    mails = [dict(row) for row in service.db.fetchall(
        "SELECT * FROM mail_messages WHERE task_id = ? ORDER BY id",
        (task_id,))]
    versions = [dict(row) for row in service.db.fetchall(
        "SELECT * FROM task_versions WHERE task_id = ? ORDER BY version",
        (task_id,))]
    hold = service.tasks.batch_hold(task_id)
    payload = {
        "task": task, "versions": versions, "hold": hold,
        "artifacts": artifacts, "provenance": provenance,
        "outbox": outbox, "mails": mails,
    }
    return {
        "digest": sha(payload),
        "task": {"status": task.get("status"),
                 "version": int(task.get("version") or 0),
                 "updated_at": task.get("updated_at"),
                 "output_dir": task.get("output_dir"),
                 "delivered_at": task.get("delivered_at")},
        "hold": bool(hold),
        "artifacts": len(artifacts),
        "provenance": len(provenance),
        "outbox": len(outbox),
        "mail": len(mails),
    }


def parts_workbook(path: Path, rows: list[tuple], *,
                   invoice_no: str = "SYN-V2-INV-001") -> Path:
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


def legacy_provenance_seed(service: Any, task_id: str,
                           version: int = 1) -> list[dict]:
    """Explicitly labelled synthetic pre-P4 row shape (values/sources unchanged)."""
    return [{
        "record_key": row.get("record_key"),
        "field": row.get("field"),
        "value": row.get("value"),
        "source_kind": row.get("source_kind"),
        "source_ref": row.get("source_ref"),
        "mail_id": row.get("mail_id"),
    } for row in service.tasks.provenance(task_id, version)]


def write_config(tmp: Path, runtime: Path) -> Path:
    config = tmp / "config.toml"
    config.write_text(
        "[runtime]\n"
        f'dir = "{runtime}"\n\n'
        "[allowlist]\n"
        'mode = "test"\n'
        'test = ["tester@example.com"]\n'
        "production = []\n\n"
        "[sending]\n"
        "dry_run = true\n"
        "enabled = false\n",
        encoding="utf-8")
    return config


def run_cli(*args: str, checkout: Path, cwd: Path,
            timeout: int = 240) -> dict:
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(cwd),
        "PYTHONPATH": f"{checkout / 'src'}:{checkout / 'tests' / 'app'}",
        "CATER_ENV_FILE": str(cwd / "no-such.env"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    completed = subprocess.run(
        [PYTHON, "-m", "cater.app.cli", *args],
        capture_output=True, text=True, env=env, cwd=str(cwd),
        timeout=timeout)
    return {"argv": list(args), "exit": completed.returncode,
            "stdout": completed.stdout, "stderr": completed.stderr}


def parse_json_tail(text: str) -> Any:
    text = (text or "").strip()
    for opener in ("{", "["):
        index = text.find(opener)
        while index != -1:
            try:
                return json.loads(text[index:])
            except ValueError:
                index = text.find(opener, index + 1)
    return None


def result(probe: str, title: str, requirement: str, *, expected: str,
           observations: dict, checks: dict, required: list[str],
           component: bool = False, notes: str = "",
           blocked: str | None = None) -> dict:
    return {
        "probe": probe,
        "title": title,
        "requirement": requirement,
        "expected": expected,
        "observations": observations,
        "checks": checks,
        "required": required,
        "component": component,
        "notes": notes,
        "blocked": blocked,
        "checkout": str(CHECKOUT),
        "expected_head": EXPECTED_HEAD,
        "candidate_imports": None,
        "generated_at": _now(),
    }


def _now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def emit(payload: dict) -> None:
    payload.setdefault("candidate_imports", {})
    try:
        payload["candidate_imports"] = assert_candidate_imports()
    except Exception as exc:  # pragma: no cover
        payload["candidate_imports"] = {"error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
