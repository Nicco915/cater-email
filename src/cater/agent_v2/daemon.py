"""V2 trial daemon, Lite dashboard reuse, and rollback reconciliation.

One consumer holds ``v2-daemon-consumer``. A second process exits. Heartbeat
files stay compatible with the Lite dashboard and add the V2 queue fields.
Secrets are stripped before they reach ``daemon.log`` or the heartbeat.

Intake stays on its own lock and keeps persisting new tickets and replies
while a ticket holds the single execution slot. Channel cursors move only
inside the channel callback, after that callback has persisted its batch.
"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import re
import shutil
import sys
import threading
import time
import tomllib
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cater.lite import archive, events, ops

from . import channels, qa, scheduler, workflow
from .channels import V2DeliveryPolicy, load_v2_policy

CONSUMER_LOCK = scheduler.CONSUMER_TASK_NAME
INTAKE_LOCK = "v2-intake-collect"
INTAKE_LEDGER = "intake-ledger.jsonl"
CONTROL_FILE = "v2-control.json"
HEARTBEAT_FILE = "daemon-heartbeat.json"
TASKS_FILE = "daemon-tasks.json"
RECONCILE_FILE = "rollback-reconciliation.json"
HANDOFF_FILE = "rollback-handoff-report.json"
RELEASE_FILE = "v2-ownership-released.json"
_SECRET_ENV = (
    "DEEPSEEK_API_KEY",
    "CATER_IMAP_PASSWORD",
    "CATER_SMTP_PASSWORD",
    "CATER_FEISHU_APP_SECRET",
)
_SECRET_ASSIGN = re.compile(
    r"(?i)\b(DEEPSEEK_API_KEY|CATER_IMAP_PASSWORD|CATER_SMTP_PASSWORD|CATER_FEISHU_APP_SECRET)"
    r"(\s*[=:]\s*)(\S+)"
)
_SK_TOKEN = re.compile(r"\bsk-[A-Za-z0-9_\-]{6,}\b")
_BEARER = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._\-]{6,}")
_CURSOR_FILES = ("mail-state.json", "feishu-cursor.json", "local-state.json")
_UNMAPPABLE_STAGES = {
    "extract", "resume", "generate", "generated", "blind", "blind_frozen",
    "compare", "review", "approved", "blocked", "complete",
}
P0_LOCK = {
    "p0_sdk_version": "0.2.195",
    "p0_cli_version": "2.1.348",
    "p0_model": "deepseek-flash",
    "p0_endpoint": "https://api.deepseek.com/anthropic",
    "p0_docker_image": "cater-agent-v2:p0",
}
_BUCKETS = (
    "delivered",
    "send_unknown",
    "waiting_business",
    "not_started",
    "in_flight_unmappable",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_json(path: Path, default: Any) -> Any:
    path = Path(path)
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path: Path, data: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def read_control(root) -> dict:
    """Runtime kill switch. Missing file means intake and sending are allowed."""
    data = _read_json(Path(root) / CONTROL_FILE, {})
    if not isinstance(data, dict):
        data = {}
    return {
        "intake_enabled": bool(data.get("intake_enabled", True)),
        "sending_enabled": bool(data.get("sending_enabled", True)),
        "reason": str(data.get("reason") or ""),
        "updated_at": data.get("updated_at"),
    }


def write_control(root, *, intake_enabled=None, sending_enabled=None, reason="") -> dict:
    current = read_control(root)
    if intake_enabled is not None:
        current["intake_enabled"] = bool(intake_enabled)
    if sending_enabled is not None:
        current["sending_enabled"] = bool(sending_enabled)
    current["reason"] = reason or ""
    current["updated_at"] = utc_now()
    _write_json(Path(root) / CONTROL_FILE, current)
    return current


def redact_secrets(text, *, extra_secrets=()) -> str:
    """Remove API keys, mail passwords, Feishu secrets, Bearer and sk- tokens."""
    rendered = "" if text is None else str(text)
    secrets = [os.environ.get(name) for name in _SECRET_ENV]
    secrets.extend(extra_secrets)
    for secret in secrets:
        if secret and len(secret) >= 6:
            rendered = rendered.replace(str(secret), "[REDACTED]")
    rendered = _SECRET_ASSIGN.sub(r"\1\2[REDACTED]", rendered)
    rendered = _SK_TOKEN.sub("[REDACTED]", rendered)
    rendered = _BEARER.sub(r"\1[REDACTED]", rendered)
    return rendered


def _redact_value(value: Any, extra_secrets) -> Any:
    if isinstance(value, str):
        return redact_secrets(value, extra_secrets=extra_secrets)
    if isinstance(value, dict):
        return {str(key): _redact_value(item, extra_secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_value(item, extra_secrets) for item in value]
    return value


def assert_p0_locked(config_path) -> None:
    """Refuse a trial config whose P0 SDK, model, endpoint or image drifted."""
    import tomllib

    with Path(config_path).open("rb") as handle:
        data = tomllib.load(handle)
    section = data.get("v2") or {}
    drifted = [
        f"{key}={section.get(key)!r} (locked {expected})"
        for key, expected in P0_LOCK.items()
        if str(section.get(key) or "") != expected
    ]
    if drifted:
        raise ValueError("P0 lock mismatch: " + "; ".join(drifted))


def _call(fn, *args):
    if fn is None:
        return None
    try:
        count = len(__import__("inspect").signature(fn).parameters)
    except (TypeError, ValueError):
        count = 0
    if count <= 0:
        return fn()
    return fn(*args[:count])


class _RedactFormatter(logging.Formatter):
    def __init__(self, extra_secrets):
        super().__init__("[%(asctime)s] %(levelname)s %(message)s",
                         datefmt="%Y-%m-%dT%H:%M:%S+00:00")
        self.extra_secrets = extra_secrets
        self.converter = time.gmtime

    def format(self, record: logging.LogRecord) -> str:
        return redact_secrets(super().format(record), extra_secrets=self.extra_secrets)


def _build_logger(log_path: Path, *, days: int, extra_secrets) -> logging.Logger:
    logger = logging.getLogger("cater.agent_v2.daemon")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.TimedRotatingFileHandler(
        str(log_path), when="midnight", backupCount=days, encoding="utf-8", utc=True)
    handler.setFormatter(_RedactFormatter(extra_secrets))
    logger.addHandler(handler)
    return logger


def _active_dirs(root: Path):
    if not root.is_dir():
        return
    for directory in sorted(root.iterdir()):
        if not directory.is_dir() or directory.name.startswith(".") or directory.suffix == ".part":
            continue
        if directory.name in {"archive", "local-input"}:
            continue
        if (directory / RELEASE_FILE).is_file():
            continue
        if ((directory / "group.json").is_file() or (directory / "input").is_dir()
                or (directory / "workflow.json").is_file()):
            yield directory


def _workflows(directory: Path) -> list[dict]:
    found = []
    own = _read_json(directory / "workflow.json", None)
    if isinstance(own, dict):
        found.append(own)
    for subtask in sorted((directory / "subtasks").glob("t*")):
        state = _read_json(subtask / "workflow.json", None)
        if isinstance(state, dict):
            found.append(state)
    return found


def _receipts(directory: Path) -> dict:
    merged = {}
    for path in (directory / "delivery.json", directory / "output" / "delivery.json"):
        data = _read_json(path, {})
        if isinstance(data, dict):
            merged.update(data)
    return merged


def _open_question(directory: Path) -> dict | None:
    journals = [directory / "output" / "feishu-answers.json", directory / "feishu-answers.json"]
    journals.extend(sorted((directory / "subtasks").glob("t*/output/feishu-answers.json")))
    for path in journals:
        for entry in _read_json(path, {}).get("entries") or []:
            if not entry.get("answer") and not entry.get("superseded") and not entry.get("stale"):
                return {
                    "question_id": entry.get("question_id"),
                    "role": entry.get("role") or entry.get("context") or entry.get("field") or "business",
                }
    questions = [directory / "output" / "feishu-question.json"]
    questions.extend(sorted((directory / "subtasks").glob("t*/output/feishu-question.json")))
    for path in questions:
        state = _read_json(path, {})
        if state and not state.get("confirmation"):
            return {"question_id": state.get("question_id"), "role": "business"}
    return None


def _has_session(directory: Path, workflows: list[dict]) -> bool:
    if (directory / "v2-session.json").is_file():
        return True
    for state in workflows:
        if state.get("sessions"):
            return True
    return False


def _is_delivered(receipts: dict) -> bool:
    mail = receipts.get("mail")
    if isinstance(mail, dict) and mail.get("message_id"):
        return True
    feishu_receipt = receipts.get("feishu")
    if isinstance(feishu_receipt, dict) and feishu_receipt.get("files"):
        return True
    return any(isinstance(value, dict) and value.get("sha256") for value in receipts.values())


def _is_unknown(receipts: dict) -> bool:
    return "sending" in receipts or "mail_unknown" in receipts


def classify_ticket(root, directory) -> dict:
    """Place one active ticket into a rollback bucket."""
    directory = Path(directory)
    root = Path(root)
    receipts = _receipts(directory)
    workflows = _workflows(directory)
    question = _open_question(directory)
    has_session = _has_session(directory, workflows)
    stage = next((state.get("stage") for state in workflows if state.get("stage")), None)
    role = None
    if question:
        role = question.get("role")
    elif workflows and workflows[0].get("sessions"):
        role = next(iter(workflows[0]["sessions"]))
    elif workflows:
        role = workflows[0].get("step")
    delivered = _is_delivered(receipts) or archive.is_archived(root, directory.name)
    unknown = _is_unknown(receipts) and not (isinstance(receipts.get("mail"), dict)
                                              and receipts["mail"].get("message_id"))
    if delivered and not unknown:
        bucket = "delivered"
    elif unknown:
        bucket = "send_unknown"
    elif question or stage == "waiting_business":
        bucket = "waiting_business"
    elif has_session or stage in _UNMAPPABLE_STAGES:
        bucket = "in_flight_unmappable"
    else:
        bucket = "not_started"
    return {
        "name": directory.name,
        "bucket": bucket,
        "status": bucket,
        "owner": "v2",
        "question_id": None if question is None else question.get("question_id"),
        "role": role,
        "has_v2_session": has_session,
        "location": str(directory),
    }


def _archived_tickets(root: Path, seen: set[str]) -> list[dict]:
    entries = []
    index = root / archive.ARCHIVE_DIR / archive.INDEX_FILE
    if not index.is_file():
        return entries
    for line in index.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        name = str(item.get("task") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        entries.append({
            "name": name,
            "bucket": "delivered",
            "status": "delivered",
            "owner": "v2",
            "question_id": None,
            "role": None,
            "has_v2_session": False,
            "location": str(root / str(item.get("location") or f"archive/{name}")),
        })
    return entries


def _cursors(root: Path) -> dict:
    return {name: _read_json(root / name, None) for name in _CURSOR_FILES}


def stop_and_reconcile(root, *, reason="", operator="operator") -> dict:
    """Stop V2 intake and sending, then classify every ticket for rollback."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    control = write_control(root, intake_enabled=False, sending_enabled=False,
                            reason=reason or "rollback")
    tickets = []
    seen: set[str] = set()
    for directory in _active_dirs(root):
        record = classify_ticket(root, directory)
        seen.add(record["name"])
        tickets.append(record)
    tickets.extend(_archived_tickets(root, seen))
    buckets = {name: [item["name"] for item in tickets if item["bucket"] == name]
               for name in _BUCKETS}
    report = {
        "generated_at": utc_now(),
        "operator": operator,
        "reason": reason,
        "control": control,
        "cursors": _cursors(root),
        "tickets": tickets,
        "buckets": buckets,
    }
    _write_json(root / RECONCILE_FILE, report)
    return report


def _ticket_map(root: Path) -> dict[str, dict]:
    report = stop_and_reconcile(root, reason="rollback handoff preflight")
    # stop_and_reconcile disables intake again; that is intentional.
    return {item["name"]: item for item in report["tickets"]}


def execute_rollback_handoff(root, lite_root, *, ticket_names=None,
                             operator="operator", reason="") -> dict:
    """Copy released undelivered tickets to Lite. Delivered mail stays here.

    Refuses while the V2 consumer lock is held. Naming a delivered or
    send-unknown ticket raises ``ValueError`` and copies nothing.
    """
    root = Path(root)
    lite_root = Path(lite_root)
    try:
        with ops.task_lock(root, CONSUMER_LOCK):
            return _handoff_locked(root, lite_root, ticket_names=ticket_names,
                                   operator=operator, reason=reason)
    except ops.OpRefused as exc:
        raise ops.OpRefused(
            "V2 daemon consumer is running; stop it before rollback handoff") from exc


def _handoff_locked(root, lite_root, *, ticket_names, operator, reason) -> dict:
    if root.resolve() == lite_root.resolve():
        raise ValueError("V2 and Lite handoff roots must be distinct")
    classified = _ticket_map(root)
    if ticket_names is None:
        selected = [
            item for item in classified.values()
            if item["bucket"] in {"not_started", "waiting_business"}
        ]
    else:
        selected = []
        for name in ticket_names:
            item = classified.get(name)
            if item is None:
                raise ValueError(f"unknown ticket {name}")
            if item["bucket"] in {"delivered", "send_unknown"}:
                raise ValueError(
                    f"refusing to hand back {item['bucket']} ticket {name}")
            if item["bucket"] == "in_flight_unmappable":
                raise ValueError(f"refusing to hand back unmappable ticket {name}")
            selected.append(item)
    lite_root.mkdir(parents=True, exist_ok=True)
    handed = []
    for item in selected:
        source = root / item["name"]
        if not source.is_dir():
            raise ValueError(f"ticket directory is missing: {item['name']}")
        with ops.task_lock(root, item["name"]):
            release = {
                "released_at": utc_now(),
                "operator": operator,
                "reason": reason,
                "owner": "lite",
                "ticket": item["name"],
                "source": str(source.resolve()),
            }
            destination = lite_root / item["name"]
            if destination.exists():
                if _read_json(destination / RELEASE_FILE, {}).get("source") != release["source"]:
                    raise ValueError(f"Lite already owns a different directory: {destination}")
            else:
                staging = destination.with_name(f".{destination.name}.v2-handoff.part")
                if staging.exists():
                    shutil.rmtree(staging)
                shutil.copytree(source, staging)
                _write_json(staging / RELEASE_FILE, release)
                staging.rename(destination)
            _write_json(source / RELEASE_FILE, release)
            handed.append({
                **item,
                "owner": "lite",
                "handed_back": True,
                "lite_path": str(destination),
            })
    kept = []
    handed_names = {item["name"] for item in handed}
    for item in classified.values():
        if item["name"] in handed_names:
            continue
        kept.append({**item, "owner": "v2", "handed_back": False})
    cursors = _cursors(root)
    for name in ("mail-state.json", "feishu-cursor.json"):
        source = root / name
        destination = lite_root / name
        if source.is_file() and not destination.exists():
            shutil.copy2(source, destination)
    report = {
        "generated_at": utc_now(),
        "operator": operator,
        "reason": reason,
        "basis": ("V2 intake and sending are off. Only undelivered, released "
                  "tickets were copied. Delivered and send-unknown tickets stay on V2."),
        "rollback_basis": reason or "operator rollback",
        "lite_root": str(lite_root),
        "cursors": cursors,
        "tickets": handed + kept,
    }
    _write_json(root / HANDOFF_FILE, report)
    return report


def create_v2_dashboard_app(root, *, overdue_days=3):
    """Lite loopback dashboard bound at the V2 task root. Behavior is unchanged."""
    from cater.lite.dashboard.app import create_app

    return create_app(root, overdue_days=overdue_days)


class IntakeCollector:
    """Persist local, mail, and Feishu intake off the execution slot.

    One pass at a time holds ``v2-intake-collect``. A second passer records
    ``busy`` and leaves cursors untouched. Each channel callback must persist
    its batch before it advances that channel's cursor, and must raise if it
    cannot finish. This collector never starts a ticket step.
    """

    def __init__(self, root, channels, *, interval=2.0, logger=None,
                 on_result=None, extra_secrets=()):
        self.root = Path(root)
        self._channels = list(channels)
        self.interval = max(0.01, float(interval))
        self.logger = logger
        self.on_result = on_result
        self.extra_secrets = tuple(extra_secrets)
        self._state = threading.Lock()
        self._lifecycle = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._generation = 0
        self.passes = 0
        self.errors = 0
        self.last_at = None
        self.last_outcome = None
        self.sources = {}

    def snapshot(self) -> dict:
        with self._state:
            return {
                "passes": self.passes,
                "errors": self.errors,
                "last_at": self.last_at,
                "last_result": _intake_label(self.last_outcome),
                "sources": {name: dict(info) for name, info in self.sources.items()},
            }

    def collect_once(self) -> dict:
        """Run one exclusive pass. Disabled intake records a skip and stages nothing."""
        with self._state:
            outcome = self._collect_locked()
            self._remember(outcome)
            return outcome

    def start(self) -> None:
        with self._lifecycle:
            if self._thread is not None and self._thread.is_alive():
                return
            self._generation += 1
            generation = self._generation
            self._stop.clear()
            thread = threading.Thread(
                target=self._loop, args=(generation,), name="v2-intake", daemon=False,
            )
            self._thread = thread
            thread.start()

    def stop(self, *, final=True) -> dict | None:
        """Finish the in-flight pass, then optionally collect once more.

        ``final`` is ignored when intake has been disabled. The in-flight
        pass is never cancelled: a cursor that the callback already moved
        has a persisted batch behind it, and a callback that raises leaves
        its cursor where it was.
        """
        with self._lifecycle:
            self._generation += 1
            self._stop.set()
            thread = self._thread
            self._thread = None
        if (thread is not None and thread.is_alive()
                and thread is not threading.current_thread()):
            thread.join()
        if final and read_control(self.root).get("intake_enabled", True):
            try:
                return self.collect_once()
            except Exception as exc:  # noqa: BLE001 — shutdown must not drop the step
                self._log("intake final pass failed: %s", exc)
                return {"errors": 1, "stopped": True}
        return {"stopped": True, "final": False}

    def _loop(self, generation: int) -> None:
        while generation == self._generation and not self._stop.is_set():
            try:
                self.collect_once()
            except Exception as exc:  # noqa: BLE001 — keep the loop until stop
                self._log("intake pass failed: %s", exc)
            if self._stop.wait(self.interval) or generation != self._generation:
                return

    def _collect_locked(self) -> dict:
        control = read_control(self.root)
        if not control.get("intake_enabled", True):
            outcome = {
                "skipped": True,
                "busy": False,
                "errors": 0,
                "sources": {
                    name: {"last_result": "skipped"} for name, _callback in self._channels
                },
            }
            self._log("intake skipped by v2-control.json")
            self._ledger({"status": "skipped", "reason": "intake_disabled"})
            self._emit(outcome)
            return outcome
        try:
            with ops.task_lock(self.root, INTAKE_LOCK):
                return self._collect_holding_lock()
        except ops.OpRefused:
            outcome = {"skipped": False, "busy": True, "errors": 0, "sources": {}}
            self._ledger({"status": "busy"})
            self._emit(outcome)
            return outcome

    def _collect_holding_lock(self) -> dict:
        sources = {}
        errors = 0
        for name, callback in self._channels:
            if callback is None:
                sources[name] = {"note": "not configured"}
                continue
            try:
                outcome = _call(callback, self.root)
            except Exception as exc:  # noqa: BLE001 — one channel must not drop the others
                errors += 1
                message = redact_secrets(
                    f"{type(exc).__name__}: {exc}", extra_secrets=self.extra_secrets,
                )
                sources[name] = {
                    "last_scan_at": utc_now(),
                    "last_result": "error",
                    "note": message,
                }
                if self.logger is not None:
                    self.logger.error("collect %s failed: %s", name, message)
                self._ledger({"status": "error", "source": name, "error": message})
            else:
                sources[name] = {"last_scan_at": utc_now(), "last_result": "ok"}
                self._log("collect %s ok", name)
                self._ledger({
                    "status": "ok",
                    "source": name,
                    "summary": _summarize_intake(outcome),
                })
        outcome = {"skipped": False, "busy": False, "errors": errors, "sources": sources}
        self._emit(outcome)
        return outcome

    def _remember(self, outcome: dict) -> None:
        self.passes += 1
        self.errors += int(outcome.get("errors") or 0)
        self.last_at = utc_now()
        self.last_outcome = outcome
        if outcome.get("sources"):
            self.sources = {
                name: dict(info) for name, info in outcome["sources"].items()
            }

    def _ledger(self, payload: dict) -> None:
        path = self.root / INTAKE_LEDGER
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps({"at": utc_now(), **payload}, ensure_ascii=False) + "\n"
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
        except OSError as exc:
            self._log("intake ledger failed: %s", exc)

    def _emit(self, outcome: dict) -> None:
        if self.on_result is None:
            return
        try:
            self.on_result(outcome)
        except Exception as exc:  # noqa: BLE001 — heartbeat must not abort intake
            self._log("intake heartbeat update failed: %s", exc)

    def _log(self, message, *args) -> None:
        if self.logger is None:
            return
        if args and isinstance(args[-1], BaseException):
            rendered = redact_secrets(
                f"{type(args[-1]).__name__}: {args[-1]}", extra_secrets=self.extra_secrets,
            )
            self.logger.error(message, *args[:-1], rendered)
            return
        self.logger.info(message, *args)


def _intake_label(outcome: dict | None) -> str | None:
    if not outcome:
        return None
    if outcome.get("skipped"):
        return "skipped"
    if outcome.get("busy"):
        return "busy"
    if int(outcome.get("errors") or 0):
        return "error"
    return "ok"


def _summarize_intake(outcome: Any) -> dict:
    if outcome is None:
        return {"kind": "none"}
    if isinstance(outcome, list):
        return {"kind": "list", "count": len(outcome)}
    if isinstance(outcome, tuple) and len(outcome) == 2:
        messages, staged = outcome
        return {
            "messages": len(list(messages or [])),
            "staged": len(list(staged or [])),
        }
    if isinstance(outcome, dict):
        staged = outcome.get("staged") or []
        return {
            "staged": len(list(staged)),
            "messages": outcome.get("messages"),
            "first_scan": outcome.get("first_scan"),
            "supplements": len(list(outcome.get("supplements") or [])),
        }
    return {"kind": type(outcome).__name__}


def _paint_sources(sources: dict, outcome: dict) -> None:
    if outcome.get("skipped"):
        for source in sources.values():
            if source.get("last_result") is None:
                source["last_result"] = "skipped"
        return
    for name, info in (outcome.get("sources") or {}).items():
        slot = sources.get(name)
        if slot is None:
            continue
        for key in ("last_result", "last_scan_at", "note"):
            if info.get(key) is not None:
                slot[key] = info[key]


class V2Daemon:
    """One intake/schedule/deliver cycle. The caller holds the consumer lock."""

    def __init__(self, root, *, policy=None, collect_local=None, collect_mail=None,
                 collect_feishu=None, schedule=None, deliver=None, extra_secrets=(),
                 log_days=30, interval=30, collect_interval=2.0):
        self.root = Path(root)
        self.policy = policy
        self.collect_local = collect_local
        self.collect_mail = collect_mail
        self.collect_feishu = collect_feishu
        self.schedule = schedule
        self.deliver = deliver
        self.extra_secrets = tuple(extra_secrets)
        self.log_days = log_days
        self.interval = interval
        self.collect_interval = collect_interval
        self.root.mkdir(parents=True, exist_ok=True)
        self.log_path = self.root / "daemon.log"
        self.logger = _build_logger(self.log_path, days=log_days, extra_secrets=self.extra_secrets)
        self._beat_lock = threading.RLock()
        channels = (
            ("local", collect_local),
            ("mail", collect_mail),
            ("feishu", collect_feishu),
        )
        self._intake = None
        if any(callback is not None for _name, callback in channels):
            self._intake = IntakeCollector(
                self.root, channels, interval=collect_interval, logger=self.logger,
                on_result=self._note_intake, extra_secrets=self.extra_secrets,
            )

    def _effective_policy(self, control: dict) -> V2DeliveryPolicy | None:
        policy = self.policy
        if policy is None:
            return None
        if not control.get("sending_enabled", True):
            policy = replace(policy, sending_enabled=False)
        return policy

    def run_cycle(self) -> dict:
        control = read_control(self.root)
        previous = _read_json(self.root / HEARTBEAT_FILE, {})
        started = previous.get("started_at") or utc_now()
        cycles = int(previous.get("cycles") or 0) + 1
        sources = {
            "local": {"connected": self.collect_local is not None, "last_scan_at": None,
                      "last_result": None},
            "mail": {"connected": self.collect_mail is not None, "last_scan_at": None,
                     "last_result": None},
            "feishu": {"connected": self.collect_feishu is not None, "last_scan_at": None,
                       "last_result": None},
        }
        heartbeat = {
            "pid": os.getpid(),
            "started_at": started,
            "beat_at": utc_now(),
            "state": "running",
            "phase": "intake",
            "exit_reason": None,
            "interval": self.interval,
            "cycles": cycles,
            "consecutive_errors": int(previous.get("consecutive_errors") or 0),
            "last_cycle": previous.get("last_cycle"),
            "collector": {"enabled": True, "last_at": None, "last_result": None},
            "sources": sources,
            "log": {"file": str(self.log_path), "rotation": "daily", "keep_days": self.log_days},
            "runtime": "agent_v2",
            "queue_depth": 0,
            "active_ticket": None,
            "active_role": None,
            "last_event": None,
            "control": control,
        }
        self._beat(heartbeat)
        self.logger.info("cycle %s start intake_enabled=%s sending_enabled=%s",
                         cycles, control["intake_enabled"], control["sending_enabled"])
        errors = 0
        try:
            recovered = channels.recover_interrupted_archives(self.root)
            if recovered:
                self.logger.info("recovered archives: %s", recovered)
        except Exception as exc:  # noqa: BLE001 — archive recovery must not kill the cycle
            errors += 1
            self.logger.error("archive recovery failed: %s", redact_secrets(
                f"{type(exc).__name__}: {exc}", extra_secrets=self.extra_secrets))
        if self._intake is not None:
            before = self._intake.errors
            _paint_sources(sources, self._intake.collect_once())
            errors += self._intake.errors - before
        elif control["intake_enabled"]:
            for name, callback in (
                ("local", self.collect_local),
                ("mail", self.collect_mail),
                ("feishu", self.collect_feishu),
            ):
                if callback is None:
                    sources[name]["note"] = "not configured"
                    continue
                try:
                    _call(callback, self.root)
                except Exception as exc:  # noqa: BLE001 — one channel must not kill the cycle
                    errors += 1
                    message = redact_secrets(f"{type(exc).__name__}: {exc}",
                                             extra_secrets=self.extra_secrets)
                    sources[name].update(last_scan_at=utc_now(), last_result="error", note=message)
                    self.logger.error("collect %s failed: %s", name, message)
                else:
                    sources[name].update(last_scan_at=utc_now(), last_result="ok")
                    self.logger.info("collect %s ok", name)
        else:
            self.logger.info("intake skipped by v2-control.json")
            for source in sources.values():
                source["last_result"] = "skipped"
        report = {}
        if self.schedule is not None:
            heartbeat["phase"] = "scheduling"
            self._merge_intake(heartbeat, sources)
            self._beat(heartbeat)
            overlap_base = self._intake.errors if self._intake is not None else 0
            try:
                report = _call(self.schedule, self.root) or {}
            except Exception as exc:  # noqa: BLE001
                errors += 1
                self.logger.error("schedule failed: %s", redact_secrets(
                    f"{type(exc).__name__}: {exc}", extra_secrets=self.extra_secrets))
                report = {}
            if self._intake is not None:
                errors += self._intake.errors - overlap_base
                self._merge_intake(heartbeat, sources)
        active = [path.name for path in _active_dirs(self.root)]
        heartbeat["queue_depth"] = int(report.get("queue_depth", len(active)))
        heartbeat["active_ticket"] = report.get("active_ticket")
        heartbeat["active_role"] = report.get("active_role")
        heartbeat["last_event"] = report.get("last_event")
        if heartbeat["last_event"] is None and active:
            heartbeat["last_event"] = self._latest_event(active)
        self.logger.info(
            "queue_depth=%s active_ticket=%s active_role=%s last_event=%s",
            heartbeat["queue_depth"], heartbeat["active_ticket"],
            heartbeat["active_role"], heartbeat["last_event"])
        control = read_control(self.root)
        heartbeat["control"] = control
        policy = self._effective_policy(control)
        if self.deliver is not None and policy is not None:
            heartbeat["phase"] = "deliver"
            self._beat(heartbeat)
            if not control.get("sending_enabled", True):
                self.logger.info("sending forced off by v2-control.json")
            try:
                _call(self.deliver, self.root, policy)
            except Exception as exc:  # noqa: BLE001
                errors += 1
                self.logger.error("deliver failed: %s", redact_secrets(
                    f"{type(exc).__name__}: {exc}", extra_secrets=self.extra_secrets))
        heartbeat["consecutive_errors"] = errors
        heartbeat["last_cycle"] = {
            "at": utc_now(),
            "result": "error" if errors else "ok",
            "detail": " ".join(f"{name}={source.get('last_result')}"
                               for name, source in sources.items()),
        }
        heartbeat["collector"].update(last_at=utc_now(),
                                      last_result="error" if errors else "ok")
        heartbeat["phase"] = "idle"
        heartbeat["state"] = "running"
        self._beat(heartbeat)
        self._write_tasks(active)
        self.logger.info("cycle %s done result=%s", cycles, heartbeat["last_cycle"]["result"])
        for handler in self.logger.handlers:
            handler.flush()
        return {"exit_code": 0, "heartbeat": heartbeat, "cycles": cycles}

    def _latest_event(self, names: list[str]) -> str | None:
        latest = None
        for name in names:
            for event in events.read(self.root / name):
                if latest is None or str(event.get("at") or "") >= str(latest.get("at") or ""):
                    latest = event
        if latest is None:
            return None
        return f"{latest.get('type')}"

    def _beat(self, heartbeat: dict) -> None:
        with self._beat_lock:
            heartbeat["beat_at"] = utc_now()
            safe = _redact_value(heartbeat, self.extra_secrets)
            _write_json(self.root / HEARTBEAT_FILE, safe)

    def _note_intake(self, outcome: dict) -> None:
        """Patch the heartbeat while a ticket step is still inside the SDK."""
        with self._beat_lock:
            heartbeat = _read_json(self.root / HEARTBEAT_FILE, {})
            if not isinstance(heartbeat, dict) or not heartbeat:
                return
            collector = heartbeat.setdefault("collector", {})
            collector["enabled"] = True
            collector["last_at"] = utc_now()
            collector["last_result"] = _intake_label(outcome)
            slot = heartbeat.setdefault("sources", {})
            for name, info in (outcome.get("sources") or {}).items():
                current = slot.setdefault(name, {})
                if outcome.get("skipped"):
                    if current.get("last_result") is None:
                        current["last_result"] = "skipped"
                    continue
                for key in ("last_result", "last_scan_at", "note"):
                    if info.get(key) is not None:
                        current[key] = info[key]
            heartbeat["beat_at"] = utc_now()
            _write_json(self.root / HEARTBEAT_FILE,
                        _redact_value(heartbeat, self.extra_secrets))

    def _merge_intake(self, heartbeat: dict, sources: dict) -> None:
        if self._intake is None:
            return
        snap = self._intake.snapshot()
        if snap.get("sources"):
            _paint_sources(sources, {"sources": snap["sources"]})
        if snap.get("last_at"):
            heartbeat["collector"]["last_at"] = snap["last_at"]

    @contextmanager
    def overlap_intake(self):
        """Keep collecting while the caller is inside one ticket step.

        When intake is already disabled, the step still finishes and nothing
        new is staged. Shutdown joins the in-flight pass before returning.
        """
        intake = self._intake
        if intake is None or not read_control(self.root).get("intake_enabled", True):
            yield
            return
        intake.start()
        try:
            yield
        finally:
            enabled = read_control(self.root).get("intake_enabled", True)
            intake.stop(final=bool(enabled))

    def report_slot(self, ticket_id: str, role: str) -> None:
        with self._beat_lock:
            heartbeat = _read_json(self.root / HEARTBEAT_FILE, {})
            if not isinstance(heartbeat, dict):
                heartbeat = {}
            heartbeat.update(active_ticket=ticket_id, active_role=role,
                             last_event=f"{ticket_id}:running", beat_at=utc_now())
            _write_json(self.root / HEARTBEAT_FILE,
                        _redact_value(heartbeat, self.extra_secrets))

    def _write_tasks(self, names: list[str]) -> None:
        _write_json(self.root / TASKS_FILE, {
            "updated_at": utc_now(),
            "tasks": [{"task": name, "runtime": "agent_v2"} for name in sorted(names)],
        })


def build_v2_daemon(
    root,
    *,
    policy: V2DeliveryPolicy | None = None,
    runner=None,
    local_input: Path | str | None = None,
    mail_config=None,
    mail_gateway=None,
    mail_from_address: str | None = None,
    feishu_group_client=None,
    feishu_delivery_client=None,
    references=None,
    knowledge_repo: Path | None = None,
    knowledge_revision: str | None = None,
    confirmations=None,
    approved_rules=None,
    risk_signals=None,
    max_consecutive_prescans: int = 3,
    max_steps_per_cycle: int = 20,
    feishu_since: int | None = None,
    extra_secrets=(),
    log_days: int = 30,
    interval: int = 30,
    collect_interval: float = 2.0,
) -> V2Daemon:
    """Wire together channels, Q&A, serial scheduler, delivery, and archive recovery."""
    root = Path(root)

    collect_local_cb = None
    if local_input is not None:
        watch = Path(local_input)

        def collect_local_cb(task_root):
            return channels.collect_local(watch, task_root)

    collect_mail_cb = None
    if mail_config is not None and mail_gateway is not None:

        def collect_mail_cb(task_root):
            outcome = channels.collect_mail(mail_config, mail_gateway, task_root)
            return outcome

    collect_feishu_cb = None
    if feishu_group_client is not None:

        def collect_feishu_cb(task_root):
            return channels.collect_feishu(feishu_group_client, task_root,
                                           since_fallback=feishu_since)

    def _manifest_for(ticket_dir: Path, state: dict | None):
        parent = ticket_dir.parent.parent if ticket_dir.parent.name == "subtasks" else ticket_dir
        if parent != ticket_dir and (parent / "group.json").is_file():
            group = _read_json(parent / "group.json", {})
            tid = f"{group.get('key') or parent.name}:{ticket_dir.name}"
            entries, _rev = channels.build_ticket_manifest(
                ticket_dir, ticket_id=tid, group_dir=parent, subtask_name=ticket_dir.name,
            )
            return entries or None
        entries, _rev = channels.build_ticket_manifest(ticket_dir, ticket_id=ticket_dir.name)
        return entries or None

    overlap = any(callback is not None for callback in (
        collect_local_cb, collect_mail_cb, collect_feishu_cb,
    ))

    sched = scheduler.SerialScheduler(
        root,
        runner=runner,
        knowledge_repo=knowledge_repo,
        knowledge_revision=knowledge_revision,
        client=feishu_group_client,
        references=references,
        confirmations=confirmations,
        approved_rules=approved_rules,
        risk_signals=risk_signals,
        max_consecutive_prescans=max_consecutive_prescans,
        on_slot=lambda ticket_id, role: instance.report_slot(ticket_id, role),
        during_step=(lambda: instance.overlap_intake()) if overlap else None,
        manifest_provider=_manifest_for,
        use_consumer_lock=False,
    )

    def schedule_cb(_task_root):
        control = read_control(root)
        # A supplement may already have advanced the IMAP cursor. Check its
        # persisted bytes even on a later cycle or after a restart.
        for ticket_dir, parent_dir, ticket_id in sched.scan_tickets():
            if parent_dir == ticket_dir:
                continue
            try:
                with ops.task_lock(root, parent_dir.name):
                    if _is_delivered(_receipts(parent_dir)) or _is_unknown(_receipts(parent_dir)):
                        continue
                    state = _read_json(ticket_dir / "workflow.json", {})
                    if not state.get("manifest_digest"):
                        continue
                    entries = _manifest_for(ticket_dir, state)
                    if entries and workflow.validator.manifest_digest(entries) != state["manifest_digest"]:
                        workflow.invalidate_ticket_revision(
                            root, ticket_id, entries, reason="mail_source_changed",
                            ticket_dir=ticket_dir, hold_lock=False,
                        )
            except (ops.OpRefused, OSError):
                continue
        sched.client = (feishu_group_client
                        if policy is not None and policy.mail_live and control["sending_enabled"]
                        else None)
        summary = sched.run_cycle(
            max_steps=max_steps_per_cycle,
            collect=False,
            pause_check=lambda: not read_control(root).get("intake_enabled", True),
        )
        steps = summary.get("steps") or []
        last = steps[-1] if steps else None
        return {
            "queue_depth": len(sched.runnable_tickets()),
            "active_ticket": last["ticket_id"] if last else None,
            "active_role": last["role"] if last else None,
            "last_event": (
                f"{last['ticket_id']}:{last['status']}"
                if last else "idle"
            ),
            "summary": summary,
        }

    def deliver_cb(task_root, effective_policy: V2DeliveryPolicy):
        results = []
        for directory in list(_active_dirs(Path(task_root))):
            if (directory / "group.json").is_file():
                if mail_gateway is None:
                    continue
                sender = mail_from_address or getattr(
                    getattr(mail_config, "mail", None), "account", None
                ) or ""
                results.append(channels.deliver_mail_group(
                    directory,
                    effective_policy,
                    mail_gateway,
                    from_address=sender,
                    feishu_group_client=feishu_group_client,
                    root=task_root,
                ))
            elif (directory / "done.json").is_file():
                results.append(channels.deliver_single_ticket(
                    directory,
                    effective_policy,
                    feishu_delivery_client=feishu_delivery_client,
                    feishu_group_client=feishu_group_client,
                    root=task_root,
                ))
        return results

    instance = V2Daemon(
        root,
        policy=policy,
        collect_local=collect_local_cb,
        collect_mail=collect_mail_cb,
        collect_feishu=collect_feishu_cb,
        schedule=schedule_cb if runner is not None else None,
        deliver=deliver_cb if policy is not None else None,
        extra_secrets=extra_secrets,
        log_days=log_days,
        interval=interval,
        collect_interval=collect_interval,
    )
    return instance


def run_daemon_cycle(root, **kwargs) -> dict:
    """Run one cycle under the single-consumer lock."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    try:
        with ops.task_lock(root, CONSUMER_LOCK):
            return V2Daemon(root, **kwargs).run_cycle()
    except ops.OpRefused as exc:
        print("ERROR: V2 daemon already has a consumer; refusing a second one "
              f"({exc})", file=sys.stderr)
        return {"exit_code": 1, "status": "consumer_busy", "error": str(exc)}


def main(argv=None) -> int:
    """CLI entry. A held consumer lock exits non-zero before any cycle."""
    parser = argparse.ArgumentParser(description="CATER V2 trial daemon (single consumer)")
    parser.add_argument("--root", required=True, type=Path,
                        help="V2 trial task root (runtime/v2-trial)")
    parser.add_argument("--config", type=Path,
                        help="V2 trial TOML (config/v2-trial.local.toml)")
    parser.add_argument("--local-input", type=Path,
                        help="override the configured local drop folder")
    parser.add_argument("--once", action="store_true", help="run one cycle and exit")
    parser.add_argument("--interval", type=int, default=30)
    parser.add_argument("--log-days", type=int, default=30)
    args = parser.parse_args(argv)
    root = args.root
    root.mkdir(parents=True, exist_ok=True)
    policy = None
    settings = {}
    if args.config is not None:
        try:
            assert_p0_locked(args.config)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        policy = load_v2_policy(args.config)
        with args.config.open("rb") as handle:
            settings = tomllib.load(handle).get("v2", {})
    runner = None
    if settings.get("sdk_enabled"):
        if not os.environ.get("DEEPSEEK_API_KEY", "").strip():
            parser.error("sdk_enabled requires DEEPSEEK_API_KEY in the process environment")
        from .agent import _sdk, run as runner

        try:
            sdk = _sdk()
        except ImportError:
            parser.error("install the locked P0 SDK before enabling sdk_enabled")
        if (sdk["sdk_version"] != P0_LOCK["p0_sdk_version"]
                or sdk["cli_version"] != P0_LOCK["p0_cli_version"]):
            parser.error("installed SDK or bundled CLI does not match the P0 lock")
    reference_path = settings.get("references_json")
    references = (json.loads(Path(reference_path).read_text(encoding="utf-8"))
                  if reference_path else None)
    if references is not None and not isinstance(references, dict):
        parser.error("references_json must contain a JSON object")
    knowledge_repo = settings.get("knowledge_repo")
    knowledge_revision = settings.get("knowledge_revision")
    if bool(knowledge_repo) != bool(knowledge_revision):
        parser.error("knowledge_repo and knowledge_revision must be configured together")
    local_input = args.local_input
    if local_input is None and settings.get("local_enabled"):
        local_input = root / "local-input"
    if local_input is not None:
        local_input.mkdir(parents=True, exist_ok=True)

    try:
        with ops.task_lock(root, CONSUMER_LOCK):
            mail_config = gateway = group = personal = None
            secrets = []
            if settings.get("mail_enabled") or settings.get("feishu_enabled"):
                control = read_control(root)
                if not control["intake_enabled"]:
                    parser.error("intake is paused in v2-control.json")
                from cater.app.config import CredentialProvider, _mail_environment, load_config
                from cater.app.mail.gateway import CompositeGateway
                from cater.lite.feishu import Feishu

                if not os.environ.get("CATER_ENV_FILE"):
                    parser.error("set CATER_ENV_FILE to the dedicated V2 trial credentials file")
                environment = _mail_environment()
                secrets = [environment.get(key, "") for key in _SECRET_ENV]
                if settings.get("mail_enabled"):
                    mail_config = load_config(args.config, runtime_dir=root)
                    credentials = CredentialProvider(environment)
                    if (not mail_config.mail.account or not mail_config.mail.imap_host
                            or not environment.get("CATER_IMAP_PASSWORD")):
                        parser.error("configure dedicated V2 IMAP account, host and password")
                    if policy.mail_live and (not mail_config.mail.smtp_host
                                             or not environment.get("CATER_SMTP_PASSWORD")):
                        parser.error("live mail requires dedicated V2 SMTP host and password")
                    gateway = CompositeGateway(mail_config.mail, credentials)
                if settings.get("feishu_enabled"):
                    app_id = environment.get("CATER_FEISHU_APP_ID", "")
                    secret = environment.get("CATER_FEISHU_APP_SECRET", "")
                    chat_id = environment.get("CATER_FEISHU_RECEIVE_ID", "")
                    target = policy.feishu_delivery_target
                    if target and (target == chat_id or target not in policy.allowed_feishu_targets):
                        parser.error("Feishu delivery target must be an allowlisted personal chat distinct from the intake group")
                    group = Feishu(app_id, secret, chat_id)
                    if target and policy.mail_live and control["sending_enabled"]:
                        personal = Feishu(app_id, secret, target)
            daemon = build_v2_daemon(
                root, policy=policy, runner=runner, local_input=local_input,
                mail_config=mail_config, mail_gateway=gateway, feishu_group_client=group,
                feishu_delivery_client=personal, feishu_since=int(time.time()) + 300,
                references=references, approved_rules=settings.get("approved_rules"),
                knowledge_repo=Path(knowledge_repo) if knowledge_repo else None,
                knowledge_revision=knowledge_revision,
                extra_secrets=secrets, log_days=args.log_days, interval=args.interval)
            if args.once:
                daemon.run_cycle()
                return 0
            while True:
                daemon.run_cycle()
                time.sleep(args.interval)
    except ops.OpRefused as exc:
        print("ERROR: V2 daemon already has a consumer; refusing a second one "
              f"({exc})", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0


__all__ = [
    "CONSUMER_LOCK",
    "INTAKE_LEDGER",
    "INTAKE_LOCK",
    "IntakeCollector",
    "P0_LOCK",
    "V2Daemon",
    "assert_p0_locked",
    "build_v2_daemon",
    "classify_ticket",
    "create_v2_dashboard_app",
    "execute_rollback_handoff",
    "main",
    "read_control",
    "redact_secrets",
    "run_daemon_cycle",
    "stop_and_reconcile",
    "write_control",
]
