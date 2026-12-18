"""Single-slot serial priority scheduler for CATER Agent V2 (P3).

One consumer per task root (``v2-daemon-consumer`` lock) and at most one
ticket step executing at any instant. New tickets get an early generator
prescan; after ``max_consecutive_prescans`` prescans the oldest continuable
ticket takes the slot so continuous arrivals cannot starve older tickets.
Parked tickets are gated by local files only and start zero SDK runs.
``during_step`` may persist intake while that one step is inside the SDK.
It must not start another ticket. A ``pause_check`` that becomes true
finishes the current step and does not start the next one.
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any

from cater.lite import events, ops, wakeup
from cater.core.parsing.mail_html import mail_has_business_table

from . import channels, qa, workflow

CONSUMER_TASK_NAME = "v2-daemon-consumer"
SCHEDULER_STATE_FILE = "scheduler-state.json"
PROCESSING_FILE = "processing.json"
TERMINAL_STAGES = frozenset({"complete", "blocked"})
CONTINUABLE_STAGES = frozenset({"prescanned", "generated", "blind_frozen", "approved"})


class ConsumerLockError(RuntimeError):
    """Raised when a second V2 consumer tries to take the same root lock."""


@contextmanager
def acquire_consumer_lock(root: str | Path):
    """Acquire the single-consumer lock or raise :class:`ConsumerLockError`."""
    try:
        with ops.task_lock(root, CONSUMER_TASK_NAME):
            yield
    except (ops.OpRefused, OSError) as exc:
        raise ConsumerLockError(
            f"Another V2 consumer already holds the lock for {Path(root)}"
        ) from exc


def _read_json(path: Path, default: Any = None) -> Any:
    return ops._read_json(path, default)


def _write_json(path: Path, data: Mapping[str, Any]) -> None:
    ops._write_json(path, dict(data))


def _is_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    if os.name == "nt":
        return os.path.normcase(str(path.resolve())) != os.path.normcase(str(path))
    return False


def _is_delivered(directory: Path, parent_dir: Path) -> bool:
    for base in (parent_dir, directory):
        for relative in ("delivery.json", "output/delivery.json"):
            receipt = _read_json(base / relative, None)
            if isinstance(receipt, Mapping) and (receipt.get("mail") or receipt.get("feishu")):
                return True
    return False


def _enqueue_time(directory: Path, state: Mapping[str, Any] | None, parent_dir: Path) -> float:
    for source in (state or {}, _read_json(directory / "subtask.json", {}),
                   _read_json(directory / "ticket.json", {}),
                   _read_json(parent_dir / "group.json", {})):
        if isinstance(source, Mapping):
            for key in ("staged_at", "enqueue_time", "created_at"):
                value = source.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    return float(value)
                if isinstance(value, str) and value.strip():
                    try:
                        return float(value)
                    except ValueError:
                        pass
    try:
        stat = directory.stat()
        return float(getattr(stat, "st_birthtime", stat.st_mtime))
    except OSError:
        return time.time()


def _consume_resumed_replies(ticket_dir: Path, resume_answer: Mapping[str, Any]) -> list[str]:
    """Mark only the replies this step actually resumed.

    A correction or a new reply that landed while the SDK call was in
    progress has a different ``reply_id`` and stays unconsumed, so the next
    step still sees it.
    """
    expected: dict[str, Any] = {}
    for reply in resume_answer.get("replies") or []:
        question_id = reply.get("question_id")
        if question_id:
            expected[str(question_id)] = reply.get("reply_id")
    if not expected:
        return []
    journal = qa._read_journal(qa.journal_path(ticket_dir))
    matched: list[str] = []
    for entry in journal.get("entries", []):
        question_id = str(entry.get("question_id") or "")
        if question_id not in expected:
            continue
        answer = qa.effective_answer(entry)
        if not answer or answer.get("reply_id") != expected[question_id]:
            continue
        matched.append(question_id)
    if matched:
        qa.mark_answers_consumed(ticket_dir, matched)
    return matched


def _waiting_answer_payload(ticket_dir: Path, state: Mapping[str, Any]) -> dict[str, Any] | None:
    journal = qa._read_journal(qa.journal_path(ticket_dir))
    pending = []
    for entry in journal.get("entries", []):
        if entry.get("superseded"):
            continue
        answer = qa.effective_answer(entry)
        if not answer:
            continue
        if answer.get("consumed") and not entry.get("correction_pending"):
            continue
        pending.append({
            "question_id": entry.get("question_id"),
            "role": entry.get("role"),
            "fields": entry.get("fields"),
            "answer": answer.get("answer"),
            "fields_resolved": answer.get("fields"),
            "correction": bool(entry.get("correction_pending")),
            "reply_id": answer.get("reply_id"),
        })
    if not pending:
        return None
    return {"replies": pending}


class SerialScheduler:
    """Serial ticket scheduler with prescan priority and anti-starvation."""

    def __init__(
        self,
        root: str | Path,
        *,
        runner: workflow.Runner | None = None,
        knowledge_repo: Path | None = None,
        knowledge_revision: str | None = None,
        client: Any = None,
        references: Mapping[str, Any] | None = None,
        confirmations: Mapping[str, Mapping[str, dict]] | None = None,
        approved_rules: Iterable[str] | None = None,
        risk_signals: Mapping[str, Any] | None = None,
        max_consecutive_prescans: int = 3,
        on_ready: Callable[[Path, dict[str, Any]], Any] | None = None,
        on_question: Callable[[Path, dict[str, Any]], Any] | None = None,
        on_collect: Callable[[], Any] | None = None,
        on_slot: Callable[[str, str], Any] | None = None,
        during_step: Callable[[], Any] | None = None,
        manifest_provider: Callable[[Path, dict[str, Any] | None], Sequence[Mapping[str, Any]] | None] | None = None,
        use_consumer_lock: bool = True,
    ) -> None:
        if max_consecutive_prescans < 1:
            raise ValueError("max_consecutive_prescans must be >= 1")
        self.root = Path(root).absolute()
        self.runner = runner
        self.knowledge_repo = knowledge_repo
        self.knowledge_revision = knowledge_revision
        self.client = client
        self.references = references
        self.confirmations = confirmations
        self.approved_rules = approved_rules
        self.risk_signals = risk_signals
        self.max_consecutive_prescans = int(max_consecutive_prescans)
        self.on_ready = on_ready
        self.on_question = on_question
        self.on_collect = on_collect
        self.on_slot = on_slot
        self.during_step = during_step
        self.manifest_provider = manifest_provider
        self.use_consumer_lock = bool(use_consumer_lock)

        self.active_ticket: str | None = None
        self.active_role: str | None = None
        self.max_concurrency_observed = 0
        self._in_flight = 0
        self._lock_held = False

    # -- consumer lock ---------------------------------------------------
    @contextmanager
    def hold_consumer_lock(self):
        if self._lock_held or not self.use_consumer_lock:
            yield self
            return
        with acquire_consumer_lock(self.root):
            self._lock_held = True
            try:
                yield self
            finally:
                self._lock_held = False

    # -- persistent scheduler state --------------------------------------
    def _load_state(self) -> dict[str, Any]:
        state = _read_json(self.root / SCHEDULER_STATE_FILE, None)
        if not isinstance(state, dict):
            state = {}
        state.setdefault("version", 1)
        state.setdefault("consecutive_prescans", 0)
        state.setdefault("enqueue_order", {})
        return state

    def _save_state(self, state: Mapping[str, Any]) -> None:
        payload = dict(state)
        payload["updated_at"] = events.utc_now()
        _write_json(self.root / SCHEDULER_STATE_FILE, payload)

    # -- discovery & wakeup gate -----------------------------------------
    def scan_tickets(self) -> list[tuple[Path, Path, str]]:
        """Return ``(ticket_dir, parent_dir, ticket_id)`` for active tickets."""
        if not self.root.is_dir():
            return []
        found: list[tuple[Path, Path, str]] = []
        try:
            children = sorted(self.root.iterdir(), key=lambda item: item.name)
        except OSError:
            return []
        for child in children:
            name = child.name
            if (not child.is_dir() or _is_link(child) or name.endswith(".part")
                    or name.startswith(".") or name == "local-input"):
                continue
            if name.startswith("mail-") and (child / "group.json").is_file():
                if (child / "v2-ownership-released.json").is_file():
                    continue
                group = _read_json(child / "group.json", {})
                group_key = str(group.get("key") or child.name)
                subtasks = child / "subtasks"
                if not subtasks.is_dir() or _is_link(subtasks):
                    continue
                for sub in sorted(subtasks.iterdir(), key=lambda item: item.name):
                    if (sub.is_dir() and not _is_link(sub) and not sub.name.endswith(".part")
                            and not (sub / "v2-ownership-released.json").is_file()
                            and ((sub / "workflow.json").is_file()
                                 or (sub / "subtask.json").is_file()
                                 or (sub / "input").is_dir())):
                        sub_id = (
                            f"{group_key}:{sub.name}"
                            if (sub / "subtask.json").is_file()
                            else sub.name
                        )
                        found.append((sub, child, sub_id))
            elif (name.startswith(("om_", "local-"))
                  and not (child / "v2-ownership-released.json").is_file()
                  and ((child / "workflow.json").is_file() or (child / "input").is_dir())):
                found.append((child, child, name))
        return found

    def _runnable_entry(
        self,
        ticket_dir: Path,
        parent_dir: Path,
        ticket_id: str,
        sched_state: dict[str, Any],
        *,
        now: float,
    ) -> dict[str, Any] | None:
        if (ops.operator_state(parent_dir) or ops.operator_state(ticket_dir)
                or _is_delivered(ticket_dir, parent_dir)):
            return None
        state = _read_json(ticket_dir / "workflow.json", None)
        if (isinstance(state, Mapping) and state.get("stage") == "complete"
                and (ticket_dir / "done.json").is_file()
                and not channels._correction_pending(ticket_dir)):
            return None
        retry = _read_json(ticket_dir / wakeup.RETRY_FILE, None)
        if retry is not None:
            if int(retry.get("attempts", 0)) > wakeup.RETRY_MAX_EXTRA:
                return None
            if now < float(retry.get("next_at", 0)):
                return None
        blocked = ticket_dir / "blocked.json"
        if blocked.exists() and not qa.has_unconsumed_answer(ticket_dir):
            return None

        stage = str((state or {}).get("stage") or "received")
        prescanned = bool((state or {}).get("prescanned", False))
        if stage == "waiting_business":
            waiting = (state or {}).get("waiting") or {}
            changed = _read_json(ticket_dir / "manifest.json", None)
            changed_digest = (
                workflow.validator.manifest_digest(changed)
                if isinstance(changed, Sequence) and not isinstance(changed, (str, bytes)) and changed
                else None
            )
            supplement_changed = bool(
                changed_digest and changed_digest != (state or {}).get("manifest_digest")
            )
            if (not supplement_changed
                    and not qa.has_unconsumed_answer(ticket_dir)
                    and not qa.has_unconsumed_answer(ticket_dir, waiting.get("question_id"))):
                return None
            kind = "continuable"
        elif stage == "received" and not prescanned:
            kind = "new_prescan"
        elif stage in CONTINUABLE_STAGES or stage == "complete" or prescanned:
            kind = "continuable"
        else:
            return None

        order_map = sched_state.setdefault("enqueue_order", {})
        key = str(ticket_dir.relative_to(self.root))
        if key not in order_map:
            order_map[key] = len(order_map)
        ready_map = sched_state.setdefault("ready_since", {})
        if kind == "continuable":
            ready_map.setdefault(key, now)
        ready_time = float(ready_map.get(key, 0.0)) if kind == "continuable" else 0.0
        return {
            "ticket_dir": ticket_dir,
            "parent_dir": parent_dir,
            "ticket_id": ticket_id,
            "key": key,
            "kind": kind,
            "enqueue_time": _enqueue_time(ticket_dir, state, parent_dir),
            "order": order_map[key],
            "ready_time": ready_time,
            "state": dict(state) if isinstance(state, Mapping) else None,
        }

    def runnable_tickets(self, *, now: float | None = None) -> list[dict[str, Any]]:
        """List runnable tickets in priority order without starting any SDK."""
        with self.hold_consumer_lock():
            return self._runnable_locked(now=time.time() if now is None else now)

    def _runnable_locked(self, *, now: float) -> list[dict[str, Any]]:
        sched_state = self._load_state()
        runnable = []
        for ticket_dir, parent_dir, ticket_id in self.scan_tickets():
            entry = self._runnable_entry(ticket_dir, parent_dir, ticket_id, sched_state, now=now)
            if entry is not None:
                runnable.append(entry)
        self._save_state(sched_state)
        new_prescans = sorted(
            (item for item in runnable if item["kind"] == "new_prescan"),
            key=lambda item: (item["enqueue_time"], item["order"], item["key"]),
        )
        continuable = sorted(
            (item for item in runnable if item["kind"] == "continuable"),
            key=lambda item: (item["ready_time"], item["order"], item["key"]),
        )
        return [*new_prescans, *continuable]

    # -- single-slot execution -------------------------------------------
    def _enter_slot(self, ticket_id: str, role: str) -> None:
        if self._in_flight != 0 or self.active_ticket is not None:
            raise RuntimeError("V2 scheduler invariant violated: concurrent ticket execution")
        self._in_flight += 1
        assert self._in_flight <= 1
        self.max_concurrency_observed = max(self.max_concurrency_observed, self._in_flight)
        self.active_ticket = ticket_id
        self.active_role = role

    def _exit_slot(self) -> None:
        self._in_flight -= 1
        self.active_ticket = None
        self.active_role = None

    def _default_manifest(
        self,
        ticket_dir: Path,
        state: Mapping[str, Any] | None,
        *,
        ticket_id: str | None = None,
        parent_dir: Path | None = None,
    ) -> list[dict] | None:
        if self.manifest_provider is not None:
            return self.manifest_provider(ticket_dir, dict(state) if state else None)
        if (ticket_dir / "subtask.json").is_file() and parent_dir is not None and parent_dir != ticket_dir:
            from . import channels
            entries, _rev = channels.build_ticket_manifest(
                ticket_dir,
                ticket_id=ticket_id or ticket_dir.name,
                group_dir=parent_dir,
                subtask_name=ticket_dir.name,
            )
            return entries or None
        if state and state.get("manifest"):
            return list(state["manifest"])
        input_dir = ticket_dir / "input"
        if not input_dir.is_dir():
            return None
        files = [
            path for path in sorted(input_dir.iterdir())
            if path.is_file() and not path.is_symlink() and not path.name.endswith(".part")
            and path.suffix.lower() in (".xlsx", ".xls", ".html", ".eml")
        ]
        if not files:
            return None
        return [
            {
                "file_id": f"f{index}",
                "path": str(path),
                "filename": path.name,
                "kind": "workbook" if path.suffix.lower() in (".xlsx", ".xls") else "mail_html",
                "sha256": workflow._sha256(path),
                "ticket_id": ticket_id or ticket_dir.name,
                "input_revision": 1,
            }
            for index, path in enumerate(files, 1)
        ]

    def _publish_wait(self, entry: dict[str, Any], result: dict[str, Any]) -> None:
        waiting = result.get("waiting") or {}
        role = str(waiting.get("role") or "generator")
        if role.startswith("reviewer"):
            role = "reviewer"
        if self.client is not None:
            state = entry["state"] or _read_json(entry["ticket_dir"] / "workflow.json", {})
            qa.publish_question(
                self.client,
                entry["ticket_dir"],
                ticket_id=entry["ticket_id"],
                role=role,
                question=str(waiting.get("question") or result.get("detail") or "请补充业务信息"),
                fields=waiting.get("fields"),
                destination_candidate=waiting.get("destination_candidate"),
                input_revision=waiting.get("input_revision", 1),
                manifest_digest=waiting.get("manifest_digest", state.get("manifest_digest", "")),
            )
        if self.on_question is not None:
            self.on_question(entry["ticket_dir"], result)

    def _mirror_result(self, entry: dict[str, Any], result: dict[str, Any]) -> None:
        ticket_dir = entry["ticket_dir"]
        parent_dir = entry["parent_dir"]
        status = result.get("status")
        if status == "complete":
            wakeup.clear_retry(ticket_dir)
            (ticket_dir / "blocked.json").unlink(missing_ok=True)
            artifact_digests = (result.get("digests") or {}).get("artifact_digests") or {}
            artifacts = [
                {
                    "path": path,
                    "filename": Path(path).name,
                    "template": key,
                    "sha256": artifact_digests.get(key),
                }
                for key, path in (result.get("outputs") or {}).items()
            ]
            if not artifacts and result.get("output"):
                out_path = result["output"]
                artifacts = [{
                    "path": out_path,
                    "filename": Path(out_path).name,
                    "template": "primary",
                    "sha256": (result.get("digests") or {}).get("artifact_sha256"),
                }]
            done = {
                "status": "ready",
                "artifacts": artifacts,
                "business_identity": result.get("business_identity"),
                "stage": "complete",
                "review_level": result.get("review_level"),
                "usage": result.get("usage"),
                "finished_at": events.utc_now(),
            }
            _write_json(ticket_dir / "done.json", done)
            events.record(parent_dir, "v2_ticket_ready", subtask=entry["ticket_id"] if parent_dir != ticket_dir else None,
                          business_identity=result.get("business_identity"))
        elif status == "blocked":
            wakeup.clear_retry(ticket_dir)
            blocked = {
                "status": "blocked",
                "artifacts": [],
                "business_identity": result.get("business_identity"),
                "reason": result.get("reason"),
                "issues": [{
                    "code": str(result.get("reason") or "AGENT_STALLED").upper(),
                    "message": result.get("detail") or "V2 workflow blocked",
                }],
            }
            _write_json(ticket_dir / "blocked.json", blocked)
        elif status == "waiting_business":
            wakeup.clear_retry(ticket_dir)
            (ticket_dir / "blocked.json").unlink(missing_ok=True)
            self._publish_wait(entry, result)

    def _pick_ordered(self, ordered: list[dict[str, Any]], consecutive: int) -> list[dict[str, Any]]:
        new_prescans = [item for item in ordered if item["kind"] == "new_prescan"]
        continuable = [item for item in ordered if item["kind"] == "continuable"]
        if new_prescans and (not continuable or consecutive < self.max_consecutive_prescans):
            return [*new_prescans, *continuable]
        if continuable:
            return [*continuable, *new_prescans]
        return new_prescans

    def run_next(self) -> dict[str, Any] | None:
        """Execute at most one ticket step serially and return its step record."""
        with self.hold_consumer_lock():
            sched_state = self._load_state()
            now = time.time()
            for ticket_dir, parent_dir, ticket_id in self.scan_tickets():
                self._runnable_entry(ticket_dir, parent_dir, ticket_id, sched_state, now=now)
            ordered = self._pick_ordered(
                self._runnable_locked(now=now),
                int(sched_state.get("consecutive_prescans", 0)),
            )
            for entry in ordered:
                step_result = None
                completed_dir = None
                try:
                    lock = ops.task_lock(self.root, entry["parent_dir"].name)
                    with lock:
                        # Re-read inside the per-ticket lock: an operator may
                        # have cancelled/archived it while we waited.
                        entry = self._runnable_entry(
                            entry["ticket_dir"], entry["parent_dir"], entry["ticket_id"],
                            sched_state, now=time.time(),
                        )
                        if entry is None:
                            continue
                        step_result = self._execute_locked(entry, sched_state)
                        if step_result is not None and step_result.get("status") == "complete":
                            completed_dir = entry["ticket_dir"]
                except (ops.OpRefused, OSError) as exc:
                    events.record(
                        entry["parent_dir"], "v2_ticket_busy",
                        subtask=entry["ticket_id"] if entry["parent_dir"] != entry["ticket_dir"] else None,
                        error=str(exc),
                    )
                    continue
                if step_result is not None:
                    if completed_dir is not None and self.on_ready is not None:
                        self.on_ready(completed_dir, step_result["result"])
                    return step_result
            self._save_state(sched_state)
            return None

    def _execute_locked(self, entry: dict[str, Any], sched_state: dict[str, Any]) -> dict[str, Any] | None:
        ticket_dir = entry["ticket_dir"]
        parent_dir = entry["parent_dir"]
        ticket_id = entry["ticket_id"]
        state = _read_json(ticket_dir / "workflow.json", None)
        manifest = self._default_manifest(
            ticket_dir, state, ticket_id=ticket_id, parent_dir=parent_dir,
        )
        if not manifest:
            return None
        business_type = (state or {}).get("business_type") or (
            "machine" if any(
                item.get("kind") == "mail_html"
                and mail_has_business_table(
                    Path(item["path"]).read_text(encoding="utf-8", errors="replace"), ""
                )
                for item in manifest
            ) else "parts"
        )
        m_digest = workflow.validator.manifest_digest(manifest)
        if state and state.get("manifest_digest") and state["manifest_digest"] != m_digest:
            state = workflow.invalidate_ticket_revision(
                self.root, ticket_id, manifest,
                reason="source_manifest_changed", ticket_dir=ticket_dir, hold_lock=False,
            )
            entry["state"] = dict(state)
        if state and state.get("stage") == "complete" and channels._correction_pending(ticket_dir):
            confirmations, _ = qa.extract_confirmations(
                ticket_dir, current_input_revision=manifest[0]["input_revision"],
                current_manifest_digest=m_digest,
            )
            state = workflow.invalidate_ticket_revision(
                self.root, ticket_id, manifest, reason="business_correction",
                new_confirmations=confirmations, preserve_questions=True,
                ticket_dir=ticket_dir, hold_lock=False,
            )
            qa.mark_answers_consumed(ticket_dir)
            entry["kind"] = "new_prescan"
        if state and state.get("stage") == "complete":
            result = workflow._status(state)
            self._mirror_result(entry, result)
            return {
                "ticket_id": ticket_id, "ticket_dir": str(ticket_dir), "parent_dir": str(parent_dir),
                "kind": entry["kind"], "role": "reviewer", "status": "complete",
                "stage": "complete", "result": result,
            }

        resume_answer = None
        confirmations = dict(
            (self.confirmations or {}).get(ticket_id) or {}
        ) or None
        intake_confs = qa.extract_intake_confirmation(
            ticket_dir,
            current_input_revision=manifest[0]["input_revision"],
            current_manifest_digest=m_digest,
        )
        journal_confs, _journal_issues = qa.extract_confirmations(
            ticket_dir,
            current_input_revision=(state.get("waiting") or {}).get("input_revision", manifest[0]["input_revision"]) if state else manifest[0]["input_revision"],
            current_manifest_digest=m_digest,
        )
        confirmations = {**(confirmations or {}), **intake_confs, **journal_confs} or None
        if state and state.get("stage") == "waiting_business":
            waiting = state.get("waiting") or {}
            issues = _journal_issues
            resume_answer = _waiting_answer_payload(ticket_dir, state)
            if resume_answer is None:
                return None
            if issues:
                resume_answer["issues"] = list(issues)

        is_prescan = entry["kind"] == "new_prescan"
        role = "generator" if is_prescan or (state or {}).get("stage") in ("received", "prescanned") else "reviewer"
        if state and state.get("submission") and not state.get("blind"):
            role = "reviewer"

        marker = ticket_dir / PROCESSING_FILE
        marker.unlink(missing_ok=True)
        _write_json(marker, {"at": events.utc_now(), "role": role, "kind": entry["kind"]})
        events.record(
            parent_dir, "v2_step_started",
            subtask=ticket_id if parent_dir != ticket_dir else None,
            kind=entry["kind"], role=role, stage=(state or {}).get("stage", "received"),
        )
        self._enter_slot(ticket_id, role)
        try:
            if self.on_slot is not None:
                self.on_slot(ticket_id, role)
            overlap = self.during_step() if self.during_step is not None else nullcontext()
            with overlap:
                result = workflow.run_ticket(
                    self.root,
                    ticket_id,
                    runner=self.runner,
                    knowledge_repo=self.knowledge_repo,
                    knowledge_revision=self.knowledge_revision,
                    manifest=manifest,
                    business_type=business_type,
                    references=self.references,
                    confirmations=confirmations,
                    approved_rules=self.approved_rules,
                    risk_signals=self.risk_signals,
                    ticket_dir=ticket_dir,
                    hold_lock=False,
                    stop_after_prescan=is_prescan,
                    resume_answer=resume_answer,
                    resume_confirmations=confirmations,
                    changes_facts=bool(resume_answer and any(
                        reply.get("correction") for reply in resume_answer["replies"]
                    )),
                )
            if resume_answer is not None:
                _consume_resumed_replies(ticket_dir, resume_answer)
            self._mirror_result(entry, result)

            sched_state["consecutive_prescans"] = (
                int(sched_state.get("consecutive_prescans", 0)) + 1 if is_prescan else 0
            )
            sched_state.setdefault("ready_since", {}).pop(entry["key"], None)
            self._save_state(sched_state)
            events.record(
                parent_dir, "v2_step_finished",
                subtask=ticket_id if parent_dir != ticket_dir else None,
                kind=entry["kind"], role=role,
                stage=result.get("stage"), status=result.get("status"),
                review_level=result.get("review_level"),
                reason=result.get("reason"), usage=result.get("usage"),
            )
            return {
                "ticket_id": ticket_id,
                "ticket_dir": str(ticket_dir),
                "parent_dir": str(parent_dir),
                "kind": entry["kind"],
                "role": role,
                "status": result.get("status"),
                "stage": result.get("stage"),
                "result": result,
            }
        except Exception as exc:
            parked = wakeup.note_failure(ticket_dir, f"{type(exc).__name__}: {exc}")
            if parked["status"] == "blocked":
                _write_json(ticket_dir / "blocked.json", parked)
            events.record(
                parent_dir, "v2_step_error",
                subtask=ticket_id if parent_dir != ticket_dir else None,
                role=role, error=f"{type(exc).__name__}: {exc}",
            )
            raise
        finally:
            marker.unlink(missing_ok=True)
            self._exit_slot()

    def _deliver_ready(self) -> int:
        if self.on_ready is None:
            return 0
        delivered = 0
        for ticket_dir, parent_dir, ticket_id in self.scan_tickets():
            if _is_delivered(ticket_dir, parent_dir) or ops.operator_state(ticket_dir):
                continue
            done = _read_json(ticket_dir / "done.json", None)
            state = _read_json(ticket_dir / "workflow.json", None)
            if not (isinstance(done, Mapping) and done.get("status") == "ready"):
                continue
            if not (isinstance(state, Mapping) and state.get("stage") == "complete"):
                continue
            if _is_delivered(ticket_dir, parent_dir):
                continue
            try:
                self.on_ready(ticket_dir, dict(state))
                delivered += 1
            except (ops.OpRefused, OSError):
                continue
        return delivered

    def run_cycle(
        self,
        *,
        max_steps: int = 20,
        collect: bool = True,
        pause_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Collect (optional), run up to ``max_steps`` serially, deliver ready.

        ``pause_check`` is read between steps. A true result leaves the step
        that is already inside the SDK to finish, then stops the cycle.
        """
        steps: list[dict[str, Any]] = []
        paused = False
        with self.hold_consumer_lock():
            collected = None
            if collect:
                if self.on_collect is not None:
                    collected = self.on_collect()
                elif self.client is not None:
                    collected = qa.collect_and_route_replies(self.client, self.root)
            if self.client is not None:
                self._recover_question_publications()
            for _ in range(max(0, int(max_steps))):
                if pause_check is not None and pause_check():
                    paused = True
                    break
                step = self.run_next()
                if step is None:
                    break
                steps.append(step)
            delivered = self._deliver_ready()
            sched_state = self._load_state()
            summary = {
                "executed": len(steps),
                "steps": steps,
                "delivered": delivered,
                "consecutive_prescans": sched_state.get("consecutive_prescans", 0),
                "max_concurrency_observed": self.max_concurrency_observed,
                "collected": collected,
                "paused": paused,
            }
            events.record(self.root, "v2_cycle_done", executed=len(steps),
                          delivered=delivered,
                          consecutive_prescans=summary["consecutive_prescans"])
            return summary

    def _recover_question_publications(self) -> None:
        for ticket_dir, parent_dir, ticket_id in self.scan_tickets():
            try:
                with ops.task_lock(self.root, parent_dir.name):
                    if ops.operator_state(parent_dir) or ops.operator_state(ticket_dir):
                        continue
                    state = _read_json(ticket_dir / "workflow.json", {})
                    waiting = state.get("waiting") or {}
                    if state.get("stage") != "waiting_business" or not waiting.get("question"):
                        continue
                    entries = qa._read_journal(qa.journal_path(ticket_dir)).get("entries", [])
                    if any(
                        item.get("manifest_digest") == waiting.get("manifest_digest")
                        and item.get("question") == waiting["question"]
                        and not item.get("superseded")
                        and (item.get("message_id") or item.get("answer"))
                        for item in entries
                    ):
                        continue
                    self._publish_wait(
                        {"ticket_dir": ticket_dir, "ticket_id": ticket_id, "state": state},
                        {"waiting": waiting},
                    )
                    wakeup.clear_retry(ticket_dir)
            except ops.OpRefused:
                continue
            except Exception as exc:
                events.record(parent_dir, "v2_question_publish_failed", error=type(exc).__name__)


__all__ = [
    "CONSUMER_TASK_NAME",
    "ConsumerLockError",
    "SerialScheduler",
    "SCHEDULER_STATE_FILE",
    "acquire_consumer_lock",
]
