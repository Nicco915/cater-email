"""Host-managed Feishu business Q&A for CATER Agent V2 (P3).

Reuses the Lite group transport and global reply attribution
(:mod:`cater.lite.feishu`) while adding role-prefixed question publishing,
revision-bound confirmation extraction, and clarification tracking. No SDK or
network calls happen while a ticket is parked waiting for business input.
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from cater.core.references import CountryIndex
from cater.lite.destination import derive_destination
from cater.lite.feishu import (
    _journal_paths,
    _locate_question_message,
    _read_journal,
    _write_journal,
    answers_digest,
    consume_corrections,
    distribute_replies,
    effective_answer,
    sync_group,
)

ROLE_PREFIXES = {
    "generator": "[生成Agent]",
    "reviewer": "[审核Agent]",
}
JOURNAL_RELATIVE = Path("output") / "feishu-answers.json"
AMBIGUOUS_DESTINATIONS = frozenset({"刚果", "congo", "刚果民主共和国", "刚果共和国"})
_ISO_PREFIX = re.compile(r"^([A-Za-z]{3})(?=$|[\s:：,，(（])")


def journal_path(ticket_dir: str | Path) -> Path:
    return Path(ticket_dir) / JOURNAL_RELATIVE


def role_context(role: str, ticket_id: str) -> str:
    if role not in ROLE_PREFIXES:
        raise ValueError(f"unsupported business-question role: {role!r}")
    return f"{ROLE_PREFIXES[role]} {ticket_id}"


def format_question(entry: Mapping[str, Any]) -> str:
    """Render ``【Q... | [生成Agent] ticket】...`` compatible with Lite matching."""
    text = (
        f"【{entry['question_id']} | {entry['context']}】{entry['question']}\n"
        f"请引用本消息回复本票答复，或发送“{entry['question_id']} <答复>”。"
    )
    if entry.get("previous"):
        text += f"\n（本条是对 {entry['previous']} 的澄清，请按本条编号答复。）"
    if entry.get("destination_candidate"):
        text += (f"\n待确认目的国：{entry['destination_candidate']}。"
                 "如正确请回复“确认”，否则请回复实际目的国或 ISO 三位码。")
    return text


def _same_fields(entry: Mapping[str, Any], requested: list[str]) -> bool:
    existing = list(entry.get("fields") or ([entry["field"]] if entry.get("field") else []))
    if requested or existing:
        return existing == requested
    return True


def _ensure_entry_published(client: Any, journal: Path, entry: dict[str, Any]) -> None:
    """Send once; reconcile an uncertain earlier send against group history."""
    if entry.get("message_id"):
        return
    found = _locate_question_message(client, entry)
    message_id = found or client.send(
        "text", {"text": format_question(entry)}, request_id=entry["question_id"]
    )
    fresh = _read_journal(journal)
    target = next(
        (item for item in fresh.get("entries", [])
         if item.get("question_id") == entry["question_id"]),
        None,
    )
    if target is not None and not target.get("message_id"):
        target["message_id"] = message_id
        if found:
            target["reconciled"] = True
        _write_journal(journal, fresh)
    entry["message_id"] = message_id


def publish_question(
    client: Any,
    ticket_dir: str | Path,
    *,
    ticket_id: str,
    role: str,
    question: str,
    fields: Sequence[str] | None = None,
    input_revision: Any = 1,
    manifest_digest: str = "",
    previous: str | None = None,
    destination_candidate: str | None = None,
) -> dict[str, Any]:
    """Publish (or reuse) one role-prefixed Feishu business question.

    The journal entry is persisted **before** ``client.send``. Re-publishing
    while the same ``(fields, input_revision)`` question is still open reuses
    its ``question_id`` and never posts a duplicate group message, even if the
    wording changed or the process restarted. A clarification after an answered
    or ambiguous reply creates a new ``question_id`` linked via ``previous``.
    """
    context = role_context(role, ticket_id)
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question must be non-empty text")
    ticket_dir = Path(ticket_dir)
    if destination_candidate is not None and (
        list(fields or ()) != ["destination"] or not _resolve_destination(destination_candidate, CountryIndex())
    ):
        raise ValueError("destination_candidate requires a single resolvable destination")
    journal = journal_path(ticket_dir)
    state = _read_journal(journal)
    if getattr(client, "chat_id", None):
        state["chat_id"] = client.chat_id
    entries = state.setdefault("entries", [])
    requested = list(dict.fromkeys(str(item).strip() for item in (fields or ()) if str(item).strip()))
    matching = [
        item for item in entries
        if item.get("context") == context and _same_fields(item, requested)
    ]
    latest = matching[-1] if matching else None

    for item in reversed(matching):
        if item.get("answer") or item.get("superseded") or item.get("muted"):
            continue
        if previous is not None and item.get("previous") != previous:
            continue
        same_revision = (
            str(item.get("input_revision")) == str(input_revision)
            and (not manifest_digest or not item.get("manifest_digest")
                 or item.get("manifest_digest") == manifest_digest)
        )
        if same_revision:
            _ensure_entry_published(client, journal, item)
            return {
                "question_id": item["question_id"],
                "message_id": item.get("message_id"),
                "status": "open",
                "reused": True,
                "answer": None,
                "entry": item,
            }

    # Same wording with an unconsumed reply already on disk: hand back the
    # reply instead of asking the group a second time.
    if previous is None and latest is not None and latest.get("question") == question:
        answer = effective_answer(latest)
        if answer and not answer.get("consumed") and not latest.get("ambiguous"):
            return {
                "question_id": latest["question_id"],
                "message_id": latest.get("message_id"),
                "status": "answered",
                "reused": True,
                "answer": answer,
                "entry": latest,
            }

    question_id = "Q" + uuid4().hex[:10].upper()
    prev_qid = previous or (latest.get("question_id") if latest else None)
    entry: dict[str, Any] = {
        "question": question.strip(),
        "context": context,
        "question_id": question_id,
        "start_time": int(time.time()),
        "role": role,
        "ticket_id": ticket_id,
        "fields": requested,
        "input_revision": input_revision,
        "manifest_digest": manifest_digest,
        "destination_candidate": destination_candidate,
        "previous": prev_qid,
        "round": (latest or {}).get("round", 0) + 1,
    }
    if len(requested) == 1:
        entry["field"] = requested[0]
    if latest is not None and latest.get("ambiguous"):
        # Keep the old entry routable for explicit corrections, but stop
        # reporting its superseded ambiguity once a clarification is posted.
        latest["superseded_by"] = question_id
    entries.append(entry)
    # Journal-first: crash between write and send reconciles on next call.
    _write_journal(journal, state)
    _ensure_entry_published(client, journal, entry)
    return {
        "question_id": question_id,
        "message_id": entry.get("message_id"),
        "status": "open",
        "reused": False,
        "answer": None,
        "entry": entry,
    }


def _seen_reply_ids(root: Path) -> set[str]:
    seen: set[str] = set()
    for path in _journal_paths(root):
        for entry in _read_journal(path).get("entries", []):
            answer = entry.get("answer") or {}
            if answer.get("reply_id"):
                seen.add(answer["reply_id"])
            for correction in entry.get("corrections", []):
                if correction.get("reply_id"):
                    seen.add(correction["reply_id"])
    return seen


def collect_and_route_replies(
    client: Any,
    root: str | Path,
    messages: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Route group replies only to their uniquely matched ticket (idempotent).

    With ``messages=None`` runs one incremental ``sync_group`` collection
    (replies + new intake staging + cursor commit). Otherwise routes the given
    batch via :func:`cater.lite.feishu.distribute_replies`, skipping already
    journaled ``message_id``s. Returns conflicts and staged intake directories.
    """
    root = Path(root)
    if messages is None:
        batch, staged = sync_group(client, root)
        return {
            "collected": len(batch),
            "routed": len(batch),
            "conflicts": [],
            "staged": [str(path) for path, _source in staged],
        }
    seen = _seen_reply_ids(root)
    fresh = [
        dict(message) for message in messages
        if not message.get("message_id") or message.get("message_id") not in seen
    ]
    conflicts = distribute_replies(client, root, fresh)
    return {
        "collected": len(messages),
        "routed": len(fresh),
        "conflicts": list(conflicts),
        "staged": [],
    }


def _resolve_destination(text: str, countries: CountryIndex) -> str | None:
    raw = str(text or "").strip()
    alpha3 = countries.resolve(raw)
    if alpha3 is not None:
        return alpha3
    prefix = _ISO_PREFIX.match(raw)
    if prefix:
        return countries.resolve(prefix.group(1))
    return None


def extract_intake_confirmation(
    ticket_dir: str | Path,
    *,
    current_input_revision: Any,
    current_manifest_digest: str,
) -> dict[str, dict[str, Any]]:
    """Build a verified confirmation from an explicit intake destination label.

    Only strong ``目的国：...`` / ``Destination: ...`` labels in the Feishu
    command note (``intake-note.txt``) or mail body count. Printed ports/routes
    inside workbooks are never consulted; missing/ambiguous notes yield no
    confirmation so the generator must ask the business.
    """
    ticket_dir = Path(ticket_dir)
    note_path = ticket_dir / "intake-note.txt"
    subject, body = "", ""
    message_id = f"intake:{ticket_dir.name}"
    if note_path.is_file():
        body = note_path.read_text(encoding="utf-8", errors="replace").strip()
    group_dir = ticket_dir.parent.parent if ticket_dir.parent.name == "subtasks" else None
    if not body and group_dir is not None and (group_dir / "group.json").is_file():
        body_path = group_dir / "body.html"
        if body_path.is_file():
            body = body_path.read_text(encoding="utf-8", errors="replace")
        eml_path = group_dir / "original.eml"
        if eml_path.is_file():
            from email import policy as email_policy
            from email.parser import BytesParser

            source = BytesParser(policy=email_policy.default).parsebytes(eml_path.read_bytes())
            subject = str(source.get("Subject") or "")
            message_id = str(source.get("Message-ID") or message_id).strip()
    if not body.strip():
        return {}
    derived = derive_destination(subject, body)
    if not derived or "alpha3" not in derived or derived.get("confirmation_needed"):
        return {}
    mention = next(
        (str(item.get("text") or "") for item in derived.get("evidence", [])
         if item.get("rule") in {"label_zh", "label_en"} and item.get("source") != "subject"),
        "",
    )
    record = {
        "question_id": "INTAKE-DEST",
        "ticket_id": ticket_dir.name,
        "input_revision": current_input_revision,
        "message_id": message_id,
        "field": "destination",
        "raw": mention or body.strip()[:80],
        "resolved_value": derived["alpha3"],
        "resolved_name": derived["name"],
        "status": "valid",
        "evidence_digest": None,
    }
    return {"INTAKE-DEST": record}


def extract_confirmations(
    ticket_dir: str | Path,
    *,
    current_input_revision: Any,
    current_manifest_digest: str,
    countries: CountryIndex | None = None,
    ticket_id: str | None = None,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Build host-verified ``confirmations`` for ``validate_declaration_package``.

    Returns ``(confirmations, issues)``. Entries from a superseded
    ``input_revision`` or ``manifest_digest`` are marked stale and excluded.
    Ambiguous destination answers (e.g. ``"刚果"``) are marked ``ambiguous``
    rather than guessed, so the next question becomes a single linked
    clarification.
    """
    ticket_dir = Path(ticket_dir)
    journal = journal_path(ticket_dir)
    state = _read_journal(journal)
    countries = countries or CountryIndex()
    resolved_ticket = str(ticket_id or state.get("ticket_id") or ticket_dir.name)
    confirmations: dict[str, dict[str, Any]] = {}
    issues: list[dict[str, Any]] = []
    dirty = False

    for entry in state.get("entries", []):
        if entry.get("superseded") or entry.get("superseded_by"):
            continue
        answer = effective_answer(entry)
        if not answer:
            continue
        qid = str(entry.get("question_id"))
        rev = entry.get("input_revision", current_input_revision)
        mdig = entry.get("manifest_digest") or ""
        stale = (
            str(rev) != str(current_input_revision)
            or (bool(mdig) and mdig != current_manifest_digest)
        )
        if stale:
            if not entry.get("stale"):
                entry["stale"] = True
                dirty = True
            issues.append({
                "question_id": qid,
                "field": entry.get("field") or (entry.get("fields") or [None])[0],
                "status": "stale",
                "input_revision": rev,
                "manifest_digest": mdig,
            })
            continue

        fields_map = answer.get("fields")
        if not fields_map:
            names = list(entry.get("fields") or ([entry["field"]] if entry.get("field") else ["destination"]))
            if len(names) == 1:
                fields_map = {names[0]: answer.get("answer")}
        reply_id = answer.get("reply_id")
        for field, raw_value in (fields_map or {}).items():
            if raw_value is None or not str(raw_value).strip():
                continue
            raw_text = str(raw_value).strip()
            if field == "destination":
                candidate = entry.get("destination_candidate") if raw_text == "确认" else None
                alpha3 = _resolve_destination(candidate or raw_text, countries)
                if alpha3 is None:
                    status = (
                        "ambiguous"
                        if raw_text.casefold() in AMBIGUOUS_DESTINATIONS
                        else "unresolved"
                    )
                    if not entry.get("ambiguous"):
                        entry["ambiguous"] = True
                        dirty = True
                    issues.append({
                        "question_id": qid,
                        "message_id": reply_id,
                        "field": field,
                        "raw": raw_text,
                        "status": status,
                        "reason": f"目的国 {raw_text!r} 无法唯一映射为 ISO 三位码，需澄清",
                    })
                    continue
                name = countries.name_of(alpha3) or alpha3
                confirmations[qid] = {
                    "question_id": qid,
                    "ticket_id": entry.get("ticket_id") or resolved_ticket,
                    "message_id": reply_id,
                    "field": field,
                    "raw": raw_text,
                    "value": alpha3,
                    "alpha3": alpha3,
                    "name": name,
                    "resolved_value": alpha3,
                    "resolved_name": name,
                    "status": "valid",
                    "input_revision": current_input_revision,
                    "manifest_digest": current_manifest_digest,
                    "evidence_digest": None,
                }
            else:
                if field != "destination" and qid in confirmations:
                    continue
                confirmations[qid] = {
                    "question_id": qid,
                    "ticket_id": entry.get("ticket_id") or resolved_ticket,
                    "message_id": reply_id,
                    "field": field,
                    "raw": raw_text,
                    "value": raw_text,
                    "alpha3": None,
                    "name": None,
                    "resolved_value": raw_text,
                    "resolved_name": None,
                    "status": "valid",
                    "input_revision": current_input_revision,
                    "manifest_digest": current_manifest_digest,
                    "evidence_digest": None,
                }
    if dirty:
        _write_journal(journal, state)
    return confirmations, issues


def has_unconsumed_answer(ticket_dir: str | Path, question_id: str | None = None) -> bool:
    """True when a new effective reply or correction has landed on disk."""
    for entry in _read_journal(journal_path(ticket_dir)).get("entries", []):
        if entry.get("superseded"):
            continue
        if question_id is not None and entry.get("question_id") != question_id:
            continue
        if entry.get("correction_pending"):
            return True
        answer = effective_answer(entry)
        if answer and not answer.get("consumed") and not answer.get("shared"):
            return True
    return False


def mark_answers_consumed(ticket_dir: str | Path, question_ids: Sequence[str] | None = None) -> None:
    """Mark effective replies as handed to the workflow (zero re-delivery)."""
    journal = journal_path(ticket_dir)
    if not journal.exists():
        return
    state = _read_journal(journal)
    wanted = set(question_ids) if question_ids is not None else None
    changed = False
    for entry in state.get("entries", []):
        if wanted is not None and entry.get("question_id") not in wanted:
            continue
        answer = effective_answer(entry)
        if answer and not answer.get("consumed"):
            answer["consumed"] = True
            entry.pop("correction_pending", None)
            changed = True
    if changed:
        _write_journal(journal, state)


def invalidate_open_questions(
    ticket_dir: str | Path,
    *,
    reason: str,
    new_input_revision: Any,
) -> list[str]:
    """Supersede unresolved or stale-revision questions on an evidence change.

    Moved entries leave ``state["entries"]`` so Lite's global ``_route_index``
    can no longer route late replies to old question numbers.
    """
    journal = journal_path(ticket_dir)
    if not journal.exists():
        return []
    state = _read_journal(journal)
    active: list[dict[str, Any]] = []
    superseded: list[dict[str, Any]] = list(state.get("superseded") or [])
    moved: list[str] = []
    now = int(time.time())
    for entry in state.get("entries", []):
        same_revision = str(entry.get("input_revision")) == str(new_input_revision)
        if entry.get("answer") and same_revision and not entry.get("stale"):
            active.append(entry)
            continue
        entry["superseded"] = True
        entry["superseded_reason"] = str(reason)
        entry["superseded_at"] = now
        superseded.append(entry)
        if entry.get("question_id"):
            moved.append(entry["question_id"])
    if moved:
        state["entries"] = active
        state["superseded"] = superseded
        _write_journal(journal, state)
    return moved


__all__ = [
    "JOURNAL_RELATIVE",
    "ROLE_PREFIXES",
    "answers_digest",
    "collect_and_route_replies",
    "consume_corrections",
    "extract_confirmations",
    "format_question",
    "has_unconsumed_answer",
    "invalidate_open_questions",
    "journal_path",
    "mark_answers_consumed",
    "publish_question",
    "role_context",
]
