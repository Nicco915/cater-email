"""V2 intake, strict trial delivery and archive recovery.

Reuses the Lite channel modules for staging, cursors, receipts and archive
roll-forward. Trial mail always goes to the operator's fixed mailbox, and a
parent group is sent once, only after every subtask is ready.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from email import policy as email_policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from cater.app.config import AllowlistConfig
from cater.app.errors import MailTransportError, SendRejectedError, SendUnknownError
from cater.app.mail.gateway import build_outbound_email
from cater.app.mail.message import OutboundAttachment, OutboundMessage
from cater.app.util import EMAIL_RE, normalize_email
from cater.lite import archive, events, feishu, localintake, mailintake, ops

from . import template_readback

_INPUT_SUFFIXES = {".xlsx", ".xls", ".eml", ".html", ".htm"}
_KIND_BY_SUFFIX = {
    ".xlsx": "workbook",
    ".xls": "workbook",
    ".eml": "eml",
    ".html": "mail_html",
    ".htm": "mail_html",
}
_REVISION_FILE = "input-revision.json"


class DeliveryTargetError(Exception):
    """The trial destination could not be verified. Nothing was sent."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


class DeliveryBlockedError(Exception):
    """A ticket is not allowed to leave the workspace."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class V2DeliveryPolicy:
    """Trial delivery switches. Mail never follows the original Reply-To."""

    fixed_mail_recipient: str | None
    allowed_feishu_targets: tuple[str, ...] = ()
    feishu_delivery_target: str | None = None
    sending_enabled: bool = False
    dry_run: bool = True
    allowlist: AllowlistConfig | None = None

    @property
    def mail_live(self) -> bool:
        return bool(self.sending_enabled) and not bool(self.dry_run)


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


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_id(filename: str) -> str:
    return "f-" + hashlib.sha256(filename.encode("utf-8")).hexdigest()[:16]


def _kind_for(path: Path) -> str | None:
    return _KIND_BY_SUFFIX.get(path.suffix.lower())


def source_manifest_digest(entries: list[dict]) -> str:
    """Same canonical digest the V2 workflow stores on ``workflow.json``."""
    from cater.agent_v2.validator import manifest_digest

    return manifest_digest(entries)


def _local_fingerprints(watch: Path) -> list[tuple[str, str]]:
    """Content fingerprints using the same grouping rules as ``stage_local``."""
    groups: dict[str, list[Path]] = {}
    if watch.is_dir():
        for path in sorted(watch.iterdir()):
            if (path.is_file() and path.suffix.lower() in localintake.SUFFIXES
                    and not path.name.startswith((".", "~$"))):
                groups.setdefault(path.stem, []).append(path)
    found = []
    for paths in groups.values():
        digests = sorted(_sha256_file(path) for path in paths)
        fingerprint = hashlib.sha256("".join(digests).encode("ascii")).hexdigest()
        found.append((fingerprint, f"local-{fingerprint[:12]}"))
    return found


def collect_local(watch_dir, root) -> list[Path]:
    """Stage new local drops. An archived fingerprint is not recreated.

    A sharing violation or other copy error leaves the fingerprint unrecorded
    so the next pass retries the bytes. Callers may run this during a ticket
    step; it does not take that ticket's lock.
    """
    watch, root = Path(watch_dir), Path(root)
    root.mkdir(parents=True, exist_ok=True)
    before = {
        path.name for path in root.glob("local-*")
        if path.is_dir() and (path / "input").is_dir()
    }
    state_path = root / localintake.STATE_FILE
    state = _read_json(state_path, {"files": {}})
    files = dict(state.get("files") or {})
    for fingerprint, task_name in _local_fingerprints(watch):
        # Seed the watermark before stage_local so a wiped state file cannot
        # recreate a task the archive index already owns.
        if archive.is_archived(root, task_name):
            files[fingerprint] = task_name
    state["files"] = files
    _write_json(state_path, state)
    localintake.stage_local(watch, root)
    state = _read_json(state_path, {"files": {}})
    staged: list[Path] = []
    for task_name in dict.fromkeys((state.get("files") or {}).values()):
        directory = root / str(task_name)
        if task_name in before or not directory.is_dir():
            continue
        if archive.is_archived(root, task_name):
            if directory.exists():
                shutil.rmtree(directory)
            continue
        names = sorted(path.name for path in (directory / "input").iterdir()
                       if path.is_file()) if (directory / "input").is_dir() else []
        events.record(directory, "local_staged", task=task_name, files=names)
        staged.append(directory)
    return staged


def _mail_cursor_key(config) -> tuple[str, str, str]:
    account = config.mail.account
    folder = config.mail.folder
    return account, folder, f"{account}|{folder}"


def _supplement_ids(group_dir: Path) -> set[str]:
    return {
        str(entry.get("message_id") or "")
        for entry in _read_json(group_dir / "supplements.json", [])
        if entry.get("message_id")
    }


def _applied_supplements(root: Path, seen: dict[str, set[str]]) -> list[tuple[Path, str, str]]:
    """Newly applied supplements on active groups that have not been sent."""
    found: list[tuple[Path, str, str]] = []
    for group_dir in sorted(root.glob("mail-*")):
        if not group_dir.is_dir() or group_dir.suffix == ".part":
            continue
        if not (group_dir / "group.json").is_file():
            continue
        receipts = _read_json(group_dir / "delivery.json", {})
        if "mail" in receipts or "sending" in receipts or "mail_unknown" in receipts:
            continue
        previous = seen.get(str(group_dir), set())
        for entry in _read_json(group_dir / "supplements.json", []):
            if entry.get("status") != "applied":
                continue
            message_id = str(entry.get("message_id") or "")
            if not message_id or message_id in previous:
                continue
            names = list(entry.get("subtasks") or [])
            if not names and entry.get("subtask"):
                names = [entry["subtask"]]
            reason = "正文补件" if entry.get("kind") == "body" else "补件替换/追加工作簿"
            for name in names:
                found.append((group_dir, str(name), reason))
    return found


def collect_mail(config, gateway, root) -> dict:
    """Stage mail, then advance the UID watermark.

    The first scan only records the watermark. Supplements land through
    ``stage_message`` (which also refuses archived groups). Newly applied
    supplements on undelivered groups are returned so the scheduler can drop
    stale revisions. The UID watermark is written only after every message in
    the batch has been persisted or rejected; a scan or staging error leaves
    the previous watermark in place.
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    account, folder, key = _mail_cursor_key(config)
    state = _read_json(root / mailintake.STATE_FILE, {})
    cursor = state.get(key)
    scan = gateway.scan(
        account, folder,
        last_uid=None if cursor is None else cursor.get("last_uid"),
        uid_validity=None if cursor is None else cursor.get("uid_validity"),
    )
    if scan.first_scan:
        state[key] = {
            "last_uid": scan.last_uid,
            "uid_validity": scan.uid_validity,
            "first_scan_completed": True,
        }
        _write_json(root / mailintake.STATE_FILE, state)
        return {"staged": [], "supplements": [], "first_scan": True, "messages": 0}

    before = {
        str(group_dir): _supplement_ids(group_dir)
        for group_dir in root.glob("mail-*")
        if group_dir.is_dir() and (group_dir / "group.json").is_file()
    }
    staged: list[Path] = []
    for raw in scan.messages:
        # Persist the group (or the supplement) before the watermark write
        # below. A crash here leaves the UID unmoved so the message is retried.
        group_dir = mailintake.stage_message(raw, root, config)
        if group_dir is not None:
            staged.append(Path(group_dir))
    state = _read_json(root / mailintake.STATE_FILE, {})
    state[key] = {
        "last_uid": scan.last_uid,
        "uid_validity": scan.uid_validity,
        "first_scan_completed": True,
    }
    if getattr(scan, "skipped_oversized", None):
        state[key]["skipped_oversized"] = list(scan.skipped_oversized)
    _write_json(root / mailintake.STATE_FILE, state)
    return {
        "staged": staged,
        "supplements": _applied_supplements(root, before),
        "first_scan": False,
        "messages": len(scan.messages),
    }


def collect_feishu(client, root, *, since_fallback=None) -> tuple[list[dict], list[tuple]]:
    """Journal replies and stage 建单 files before the Feishu cursor moves.

    A history or staging error propagates before ``commit``, so the cursor
    stays put and the next pass reads the same window again.
    """
    messages, staged = feishu.sync_group(client, root, since_fallback=since_fallback)
    return list(messages), list(staged)


def _bump_revision(ticket_dir: Path, pairs: list[tuple[str, str]]) -> int:
    signature = sorted([filename, digest] for filename, digest in pairs)
    path = ticket_dir / _REVISION_FILE
    current = _read_json(path, {"revision": 0, "files": []})
    revision = int(current.get("revision") or 0)
    if revision and list(current.get("files") or []) == signature:
        return revision
    revision += 1
    _write_json(path, {"revision": revision, "files": signature})
    return revision


def _mail_sources(group_dir: Path, subtask_name: str) -> list[Path]:
    """Workbook plus body only when that body belongs to this subtask."""
    subtasks = [path for path in (group_dir / "subtasks").glob("t*") if path.is_dir()]
    meta = _read_json(group_dir / "subtasks" / subtask_name / "subtask.json", {})
    include_body = len(subtasks) == 1 or bool(meta.get("include_body"))
    return list(mailintake.subtask_sources(group_dir, subtask_name, has_body=include_body))


def _source_paths(ticket_dir: Path, *, group_dir: Path | None, subtask_name: str | None) -> list[Path]:
    if group_dir is not None and subtask_name:
        return _mail_sources(Path(group_dir), subtask_name)
    if subtask_name and (ticket_dir / "subtask.json").is_file() and (ticket_dir.parent.name == "subtasks"):
        return _mail_sources(ticket_dir.parent.parent, subtask_name)
    input_dir = ticket_dir / "input"
    if not input_dir.is_dir():
        return []
    paths = [
        path for path in input_dir.iterdir()
        if path.is_file() and not path.name.startswith((".", "~$"))
        and path.suffix.lower() in _INPUT_SUFFIXES
    ]
    return sorted(paths, key=lambda path: (path.name, str(path)))


def build_ticket_manifest(ticket_dir, *, ticket_id, group_dir=None, subtask_name=None
                          ) -> tuple[list[dict], int]:
    """Build V2 manifest entries and bump ``input_revision`` when bytes change."""
    ticket_dir = Path(ticket_dir)
    ticket_dir.mkdir(parents=True, exist_ok=True)
    sources = _source_paths(ticket_dir, group_dir=Path(group_dir) if group_dir else None,
                            subtask_name=subtask_name)
    pairs: list[tuple[str, str]] = []
    entries: list[dict] = []
    used: dict[str, int] = {}
    for path in sources:
        kind = _kind_for(path)
        if kind is None:
            continue
        filename = path.name
        digest = _sha256_file(path)
        pairs.append((filename, digest))
        used[filename] = used.get(filename, 0) + 1
        identity = filename if used[filename] == 1 else f"{filename}#{used[filename]}"
        entries.append({
            "file_id": _file_id(identity),
            "path": str(path.resolve()),
            "filename": filename,
            "kind": kind,
            "sha256": digest,
            "ticket_id": str(ticket_id),
        })
    revision = _bump_revision(ticket_dir, pairs)
    for entry in entries:
        entry["input_revision"] = revision
    entries.sort(key=lambda item: (item["filename"], item["file_id"]))
    return entries, revision


def _fixed_recipient(policy: V2DeliveryPolicy) -> str:
    recipient = normalize_email(policy.fixed_mail_recipient or "")
    if not recipient or EMAIL_RE.fullmatch(recipient) is None:
        raise DeliveryTargetError(
            "SEND_TARGET_UNVERIFIED",
            "trial mail recipient is missing or not a single email address")
    if policy.allowlist is not None and not policy.allowlist.contains(recipient):
        raise DeliveryTargetError(
            "RECIPIENT_NOT_ALLOWED",
            f"trial mail recipient {recipient} is not on the allowlist")
    return recipient


def _assert_envelope(message: OutboundMessage, recipient: str) -> None:
    """To is only the fixed recipient. Cc and Bcc are never set."""
    if normalize_email(message.recipient) != recipient:
        raise DeliveryTargetError(
            "RECIPIENT_NOT_ALLOWED",
            "envelope recipient does not match the fixed trial mailbox")
    extra = getattr(message, "cc", None) or getattr(message, "bcc", None)
    if extra:
        raise DeliveryTargetError("RECIPIENT_NOT_ALLOWED", "Cc or Bcc is set on the trial reply")
    mime = build_outbound_email(message, from_address="verify@example.com")
    tos = [normalize_email(item) for item in (mime.get_all("To") or [])]
    if tos != [recipient]:
        raise DeliveryTargetError(
            "SEND_TARGET_UNVERIFIED",
            "To is not exactly the fixed trial mailbox")
    if mime.get_all("Cc") or mime.get_all("Bcc"):
        raise DeliveryTargetError("RECIPIENT_NOT_ALLOWED", "trial reply contains Cc or Bcc")


def build_verified_thread_reply(original_eml, task_id, artifacts, *, body, policy) -> OutboundMessage:
    """Thread reply whose recipient is always ``policy.fixed_mail_recipient``.

    The original ``Reply-To`` and ``From`` are ignored. A mismatch or an
    unverified target raises ``DeliveryTargetError`` before any send.
    """
    recipient = _fixed_recipient(policy)
    source = BytesParser(policy=email_policy.default).parsebytes(Path(original_eml).read_bytes())
    parent = str(source.get("Message-ID") or "").strip()
    if not parent:
        raise DeliveryTargetError("SEND_TARGET_UNVERIFIED", "original mail has no Message-ID")
    subject = str(source.get("Subject") or "")
    references = str(source.get("References") or "").split()
    identity = uuid5(NAMESPACE_URL, f"cater-lite:{task_id}:{parent}")
    message = OutboundMessage(
        recipient=recipient,
        subject=subject if subject.lower().startswith("re:") else f"Re: {subject}",
        body=body,
        message_id=f"<{identity}@cater.local>",
        task_id=str(task_id),
        purpose="v2_delivery",
        in_reply_to=parent,
        references=tuple(dict.fromkeys([*references, parent])),
        attachments=tuple(OutboundAttachment(item["path"], item["filename"]) for item in artifacts),
    )
    _assert_envelope(message, recipient)
    return message


def _journal_paths(ticket_dir: Path) -> list[Path]:
    paths = [ticket_dir / "output" / "feishu-answers.json", ticket_dir / "feishu-answers.json"]
    return [path for path in paths if path.is_file()]


def _correction_pending(ticket_dir: Path) -> bool:
    for path in _journal_paths(ticket_dir):
        for entry in _read_json(path, {}).get("entries") or []:
            if entry.get("correction_pending") and not entry.get("superseded") and not entry.get("stale"):
                return True
    return False


def _matching_workflow_manifest(
    ticket_dir: Path,
    current_entries: list[dict],
    current_revision: int,
) -> str:
    """Return expected manifest digest matching workflow's file_id scheme iff files match 1-to-1."""
    wf = _read_json(ticket_dir / "workflow.json", None)
    default_digest = source_manifest_digest(current_entries) if current_entries else ""
    if not isinstance(wf, dict):
        return default_digest
    wf_manifest = wf.get("manifest")
    if not isinstance(wf_manifest, list) or len(wf_manifest) != len(current_entries):
        return default_digest
    current_sig = sorted(
        (str(e["filename"]), str(e["sha256"]), str(e["ticket_id"]))
        for e in current_entries
    )
    wf_sig = sorted(
        (str(e.get("filename")), str(e.get("sha256")), str(e.get("ticket_id")))
        for e in wf_manifest
        if isinstance(e, dict)
    )
    if current_sig != wf_sig:
        return default_digest
    wf_revs = {e.get("input_revision") for e in wf_manifest if isinstance(e, dict)}
    if wf_revs != {current_revision}:
        return default_digest
    return source_manifest_digest(wf_manifest)


def verify_ready_for_delivery(ticket_dir, *, expected_manifest_digest=None) -> dict:
    """Refuse anything short of a passing, current, uncorrected ticket."""
    ticket_dir = Path(ticket_dir)
    flag = ops.operator_state(ticket_dir)
    if flag:
        raise DeliveryBlockedError("OPERATOR_HOLD", f"ticket is {flag}")
    if (ticket_dir / "blocked.json").is_file():
        raise DeliveryBlockedError("BLOCKED", "ticket is blocked")
    workflow = _read_json(ticket_dir / "workflow.json", None)
    done = _read_json(ticket_dir / "done.json", None)
    if not isinstance(workflow, dict):
        raise DeliveryBlockedError("NOT_READY", "workflow.json is missing")
    if workflow.get("stage") != "complete":
        raise DeliveryBlockedError("NOT_READY", f"stage is {workflow.get('stage')!r}")
    review = workflow.get("review") or {}
    if not isinstance(review, dict) or review.get("verdict") != "pass":
        raise DeliveryBlockedError("REVIEW_NOT_PASS", "review verdict is not pass")
    if not isinstance(done, dict):
        raise DeliveryBlockedError("NOT_READY", "done.json is missing")
    if done.get("status") not in (None, "ready", "complete"):
        raise DeliveryBlockedError("NOT_READY", f"done status is {done.get('status')!r}")
    manifest = workflow.get("delivery_manifest") or {}
    digests = workflow.get("digests") or {}
    declared = digests.get("declaration_digest") or manifest.get("declaration_digest")
    reviewed = digests.get("review_digest") or manifest.get("review_digest")
    issues = template_readback.verify_delivery_manifest(
        manifest,
        expected_declaration_digest=declared,
        expected_review_digest=reviewed,
    )
    if issues:
        detail = "; ".join(f"{issue.code}: {issue.message}" for issue in issues)
        raise DeliveryBlockedError("MANIFEST_INVALID", detail)
    recorded = workflow.get("manifest_digest")
    if recorded is None:
        recorded = digests.get("manifest_digest")
    if expected_manifest_digest is not None and recorded != expected_manifest_digest:
        raise DeliveryBlockedError(
            "STALE_MANIFEST",
            "manifest digest does not match the current inputs")
    if _correction_pending(ticket_dir):
        raise DeliveryBlockedError("CORRECTION_PENDING", "a business correction is still pending")
    return {
        "ok": True,
        "workflow": workflow,
        "done": done,
        "manifest_digest": recorded,
        "delivery_manifest": manifest,
    }


def _gateway_mailbox(gateway) -> tuple[str, str]:
    account = getattr(gateway, "account", None)
    sent_folder = getattr(gateway, "sent_folder", None)
    config = getattr(gateway, "config", None)
    if config is not None:
        account = account or getattr(config, "account", None)
        sent_folder = sent_folder or getattr(config, "sent_folder", None)
    for child_name in ("imap", "smtp"):
        child = getattr(gateway, child_name, None)
        if child is None:
            continue
        account = account or getattr(child, "account", None)
        sent_folder = sent_folder or getattr(child, "sent_folder", None)
        child_config = getattr(child, "config", None)
        if child_config is not None:
            account = account or getattr(child_config, "account", None)
            sent_folder = sent_folder or getattr(child_config, "sent_folder", None)
    if not account:
        raise DeliveryTargetError("SEND_TARGET_UNVERIFIED", "mail gateway has no account")
    return str(account), str(sent_folder or "Sent")


def _subtask_dirs(group_dir: Path) -> list[Path]:
    return sorted(path for path in (group_dir / "subtasks").glob("t*") if path.is_dir())


def _artifacts_for(verified: dict, subtask: Path, *, prefix: str | None) -> list[dict]:
    manifest = verified.get("delivery_manifest") or {}
    items = []
    for artifact in manifest.get("artifacts") or []:
        filename = str(artifact.get("filename") or Path(str(artifact.get("path") or "")).name)
        if prefix:
            filename = f"{prefix}-{filename}"
        items.append({"path": str(artifact["path"]), "filename": filename,
                      "sha256": artifact.get("sha256")})
    return items


def _issue(code: str, message: str, **extra) -> dict:
    return {"code": code, "message": message, **extra}


def _waiting(issues: list[dict], **extra) -> dict:
    return {"status": "waiting", "sent": False, "issues": issues, **extra}


def _send_text(client, text: str, *, request_id: str) -> Any:
    """Text notice only. Group delivery never uploads attachments."""
    if client is None:
        return None
    send = getattr(client, "send", None)
    if send is None:
        return None
    try:
        return send("text", {"text": text}, request_id=request_id)
    except TypeError:
        return send(text)


def _archive_group(root: Path, group_dir: Path, group: dict, tickets: list) -> bool:
    if archive.is_archived(root, group_dir.name) and not (root / group_dir.name).exists():
        return True
    try:
        archive.archive_locked(root, group_dir.name, {
            "kind": "mail",
            "tickets": tickets,
            "source_id": group.get("message_id"),
            "subject": group.get("subject"),
        })
    except ops.OpRefused as exc:
        events.record(group_dir, "auto_archive_refused", reason=str(exc))
        return False
    return True


def deliver_mail_group(group_dir, policy, gateway, *, from_address,
                       feishu_group_client=None, root=None) -> dict:
    """Send one merged thread reply, or send nothing.

    Every subtask must pass ``verify_ready_for_delivery``. An uncertain SMTP
    result is reconciled from the Sent folder and is never resent unless a
    one-shot ``resend.ok`` was consumed before the new attempt.
    """
    group_dir = Path(group_dir)
    root = Path(root) if root is not None else group_dir.parent
    try:
        with ops.task_lock(root, group_dir.name):
            return _deliver_mail_locked(
                group_dir, policy, gateway, from_address=from_address,
                feishu_group_client=feishu_group_client, root=root)
    except ops.OpRefused as exc:
        return _waiting([_issue("BUSY", str(exc))], status="busy")


def _deliver_mail_locked(group_dir, policy, gateway, *, from_address,
                         feishu_group_client, root) -> dict:
    if (group_dir / "v2-ownership-released.json").is_file():
        return _waiting([_issue("RELEASED", "V2 ownership was released")], status="released")
    group = _read_json(group_dir / "group.json", {})
    flag = ops.operator_state(group_dir)
    if flag:
        events.record(group_dir, "ticket_skipped", state=flag)
        return {"status": flag, "sent": False, "issues": [_issue("OPERATOR_HOLD", flag)]}
    if (group_dir / "supplement-conflict.json").is_file():
        conflict = _read_json(group_dir / "supplement-conflict.json", {})
        return _waiting([_issue("SUPPLEMENT_CONFLICT", str(conflict.get("reason") or "supplement conflict"))])
    receipts_path = group_dir / "delivery.json"
    receipts = _read_json(receipts_path, {})
    if "mail" in receipts:
        return {"status": "delivered", "sent": False, "idempotent": True, "delivery": receipts}

    subtasks = _subtask_dirs(group_dir)
    if not subtasks:
        return _waiting([_issue("NOT_READY", "mail group has no subtasks")])
    issues: list[dict] = []
    verified: list[tuple[Path, dict]] = []
    digests: list[str] = []
    for subtask in subtasks:
        ticket_id = f"{group.get('key') or group_dir.name}:{subtask.name}"
        try:
            entries, revision = build_ticket_manifest(
                subtask, ticket_id=ticket_id, group_dir=group_dir, subtask_name=subtask.name)
            digest = _matching_workflow_manifest(subtask, entries, revision)
            checked = verify_ready_for_delivery(subtask, expected_manifest_digest=digest)
        except DeliveryBlockedError as exc:
            issues.append(_issue(exc.code, str(exc), subtask=subtask.name))
            continue
        verified.append((subtask, checked))
        digests.append(str(checked.get("manifest_digest") or digest))
    if issues or len(verified) != len(subtasks):
        if any(item["code"] == "OPERATOR_HOLD" and "cancelled" in item["message"] for item in issues):
            issues.append(_issue("PARTIALLY_CANCELLED", "a cancelled subtask blocks the merged reply"))
        return _waiting(issues)

    many = len(subtasks) > 1
    artifacts: list[dict] = []
    tickets: list[str] = []
    for subtask, checked in verified:
        identity = str((checked.get("done") or {}).get("business_identity") or subtask.name)
        tickets.append(identity)
        label = identity.replace(" ", "-") if many else None
        artifacts.extend(_artifacts_for(checked, subtask, prefix=label))
    if not artifacts:
        return _waiting([_issue("NO_ARTIFACTS", "ready subtasks produced no artifacts")])
    try:
        reply = build_verified_thread_reply(
            group_dir / "original.eml",
            f"mail-group:{group.get('key') or group_dir.name}",
            artifacts,
            body=f"本邮件 {len(subtasks)} 票已核验，出表文件见附件。",
            policy=policy,
        )
    except DeliveryTargetError as exc:
        return {"status": "blocked", "sent": False, "code": exc.code,
                "issues": [_issue(exc.code, str(exc))]}

    input_digest = hashlib.sha256("|".join(digests).encode("utf-8")).hexdigest()
    resend_authorized = False
    if "sending" in receipts or "mail_unknown" in receipts:
        try:
            account, sent_folder = _gateway_mailbox(gateway)
            found = gateway.find_sent(account, sent_folder, reply.message_id)
        except (DeliveryTargetError, MailTransportError) as exc:
            return {"status": "send_unknown", "sent": False, "code": "SEND_UNKNOWN",
                    "issues": [_issue("SEND_UNKNOWN", f"sent-folder lookup failed: {exc}")]}
        if found:
            receipts.pop("sending", None)
            receipts.pop("mail_unknown", None)
            receipts["mail"] = {
                "message_id": reply.message_id,
                "recipient": reply.recipient,
                "recovered": "sent-folder",
                "input_digest": input_digest,
            }
            _write_json(receipts_path, receipts)
            events.record(group_dir, "delivery_recovered_from_sent", message_id=reply.message_id)
            archived = _archive_group(root, group_dir, group, tickets)
            return {"status": "recovered", "sent": False, "code": "RECOVERED",
                    "delivery": receipts, "auto_archived": archived}
        if not (group_dir / "resend.ok").is_file():
            return {"status": "send_unknown", "sent": False, "code": "SEND_UNKNOWN",
                    "issues": [_issue("SEND_UNKNOWN",
                                      "SMTP result is unknown and the message is not in Sent")]}
        resend_authorized = True

    if not policy.mail_live:
        return {"status": "send_disabled", "sent": False, "code": "SEND_DISABLED",
                "issues": [_issue("SEND_DISABLED", "sending is disabled or dry-run")]}

    if resend_authorized:
        # Consume the one-shot authorization before SMTP so a crash cannot resend.
        (group_dir / "resend.ok").unlink()
        receipts["resend"] = {"message_id": reply.message_id, "at": events.utc_now()}
        _write_json(receipts_path, receipts)

    receipts["sending"] = {
        "message_id": reply.message_id,
        "recipient": reply.recipient,
        "input_digest": input_digest,
        "at": events.utc_now(),
    }
    _write_json(receipts_path, receipts)
    try:
        receipt = gateway.send(reply, from_address=from_address)
    except SendUnknownError as exc:
        receipts.pop("sending", None)
        receipts["mail_unknown"] = {
            "message_id": reply.message_id,
            "recipient": reply.recipient,
            "input_digest": input_digest,
            "error": str(exc),
            "at": events.utc_now(),
        }
        _write_json(receipts_path, receipts)
        events.record(group_dir, "delivery_unknown", message_id=reply.message_id, error=str(exc))
        return {"status": "send_unknown", "sent": False, "code": "SEND_UNKNOWN",
                "issues": [_issue("SEND_UNKNOWN", str(exc))]}
    except (SendRejectedError, MailTransportError) as exc:
        receipts.pop("sending", None)
        _write_json(receipts_path, receipts)
        events.record(group_dir, "delivery_failed", message_id=reply.message_id, error=str(exc))
        return {"status": "send_failed", "sent": False, "code": "SEND_FAILED",
                "issues": [_issue("SEND_FAILED", f"{type(exc).__name__}: {exc}")]}

    receipts.pop("sending", None)
    receipts.pop("mail_unknown", None)
    receipts["mail"] = {
        "message_id": reply.message_id,
        "recipient": reply.recipient,
        "accepted_at": getattr(receipt, "accepted_at", None),
        "input_digest": input_digest,
    }
    _write_json(receipts_path, receipts)
    events.record(group_dir, "delivery_sent", message_id=reply.message_id,
                  recipient=reply.recipient)
    notice = _send_text(
        feishu_group_client,
        f"【{group.get('key') or group_dir.name}】邮件已发送给 {reply.recipient}，附件 {len(artifacts)} 个。",
        request_id=f"v2-sent-{group_dir.name}",
    )
    if notice:
        receipts["notice"] = {"message_id": notice, "at": events.utc_now()}
        _write_json(receipts_path, receipts)
    archived = _archive_group(root, group_dir, group, tickets)
    return {"status": "delivered", "sent": True, "code": "SENT",
            "delivery": receipts, "auto_archived": archived}


def _send_feishu_file(client, path: str, *, request_id: str, target: str) -> Any:
    send_file = getattr(client, "send_file", None)
    if send_file is None:
        raise DeliveryTargetError("SEND_TARGET_UNVERIFIED", "feishu delivery client cannot send files")
    if getattr(client, "chat_id", None) == target:
        return send_file(path, request_id=request_id)
    return send_file(path, request_id=request_id, target=target)


def _ticket_kind(name: str) -> str:
    return "local" if name.startswith("local-") else "feishu"


def deliver_single_ticket(ticket_dir, policy, *, feishu_delivery_client=None,
                          feishu_group_client=None, root=None) -> dict:
    """Deliver one Feishu or local ticket to the authorized personal target."""
    ticket_dir = Path(ticket_dir)
    root = Path(root) if root is not None else ticket_dir.parent
    try:
        with ops.task_lock(root, ticket_dir.name):
            return _deliver_single_locked(
                ticket_dir, policy, feishu_delivery_client=feishu_delivery_client,
                feishu_group_client=feishu_group_client, root=root)
    except ops.OpRefused as exc:
        return _waiting([_issue("BUSY", str(exc))], status="busy")


def _deliver_single_locked(ticket_dir, policy, *, feishu_delivery_client,
                           feishu_group_client, root) -> dict:
    if (ticket_dir / "v2-ownership-released.json").is_file():
        return {"status": "released", "sent": False,
                "issues": [_issue("RELEASED", "V2 ownership was released")]}
    flag = ops.operator_state(ticket_dir)
    if flag:
        return {"status": flag, "sent": False, "issues": [_issue("OPERATOR_HOLD", flag)]}
    receipts_path = ticket_dir / "output" / "delivery.json"
    receipts = _read_json(receipts_path, {})
    # A confirmed personal-target receipt is final. Archive moves the artifact
    # paths, so a later call must not re-verify or upload those bytes again.
    feishu_receipt = receipts.get("feishu")
    if isinstance(feishu_receipt, dict) and feishu_receipt.get("files"):
        return {"status": "delivered", "sent": False, "idempotent": True,
                "code": "SENT", "delivery": receipts,
                "auto_archived": archive.is_archived(root, ticket_dir.name)}
    if receipts.get("sending"):
        return _waiting([_issue("SEND_UNKNOWN", "Verify the personal-target receipt before retrying")],
                        status="send_unknown")
    ticket_id = ticket_dir.name
    try:
        entries, revision = build_ticket_manifest(ticket_dir, ticket_id=ticket_id)
        digest = _matching_workflow_manifest(ticket_dir, entries, revision)
        checked = verify_ready_for_delivery(ticket_dir, expected_manifest_digest=digest)
    except DeliveryBlockedError as exc:
        return _waiting([_issue(exc.code, str(exc))])

    target = policy.feishu_delivery_target or None
    configured = target is not None or feishu_delivery_client is not None
    if (not configured or not target or target not in policy.allowed_feishu_targets
            or target == getattr(feishu_group_client, "chat_id", None)):
        receipts["parked"] = {
            "code": "SEND_TARGET_UNVERIFIED",
            "target": target,
            "at": events.utc_now(),
        }
        _write_json(receipts_path, receipts)
        events.record(ticket_dir, "delivery_parked", code="SEND_TARGET_UNVERIFIED", target=target)
        return {"status": "parked", "sent": False, "code": "SEND_TARGET_UNVERIFIED",
                "issues": [_issue("SEND_TARGET_UNVERIFIED", "feishu delivery target is not confirmed")]}
    if feishu_delivery_client is None:
        return {"status": "parked", "sent": False, "code": "SEND_DISABLED",
                "issues": [_issue("SEND_DISABLED", "feishu delivery client is not configured")]}
    if not policy.mail_live:
        return _waiting([_issue("SEND_DISABLED", "sending is disabled or dry-run")],
                        status="send_disabled")

    artifacts = (checked.get("delivery_manifest") or {}).get("artifacts") or []
    if not artifacts:
        return _waiting([_issue("NO_ARTIFACTS", "delivery manifest has no artifacts")])
    sent_now = False
    for artifact in artifacts:
        sha = str(artifact.get("sha256") or "")
        path = str(artifact.get("path") or "")
        if not sha or not path:
            return _waiting([_issue("NO_ARTIFACTS", "delivery manifest artifact is incomplete")])
        previous = receipts.get(sha)
        if isinstance(previous, dict):
            if previous.get("target") != target:
                return _waiting([_issue("SEND_TARGET_UNVERIFIED", "previous receipt used a different target")])
            continue
        request_id = str(uuid5(NAMESPACE_URL, f"cater-v2:{ticket_id}:{sha}:{target}"))
        receipts["sending"] = {
            "sha256": sha, "target": target, "filename": artifact.get("filename"),
            "at": events.utc_now(),
        }
        _write_json(receipts_path, receipts)
        try:
            message_id = _send_feishu_file(
                feishu_delivery_client, path, request_id=request_id, target=target)
        except DeliveryTargetError as exc:
            receipts.pop("sending", None)
            _write_json(receipts_path, receipts)
            return {"status": "parked", "sent": False, "code": exc.code,
                    "issues": [_issue(exc.code, str(exc))]}
        except Exception:
            return _waiting([_issue("SEND_UNKNOWN", "Verify the personal-target receipt before retrying")],
                            status="send_unknown")
        receipts.pop("sending", None)
        receipts[sha] = {
            "sha256": sha, "target": target, "message_id": message_id,
            "filename": artifact.get("filename"), "at": events.utc_now(),
        }
        sent_now = True
        _write_json(receipts_path, receipts)
    files = [str(artifact.get("sha256")) for artifact in artifacts]
    receipts.pop("sending", None)
    receipts.pop("parked", None)
    receipts["feishu"] = {"target": target, "files": files, "at": events.utc_now()}
    _write_json(receipts_path, receipts)
    events.record(ticket_dir, "delivery_sent", channel="feishu", target=target, files=files)
    _send_text(
        feishu_group_client,
        f"【{ticket_id}】附件已发给授权的个人目标（{len(files)} 个文件）。",
        request_id=f"v2-sent-{ticket_id}",
    )
    done = checked.get("done") or {}
    tickets = [done["business_identity"]] if done.get("business_identity") else []
    archived = False
    if not archive.is_archived(root, ticket_dir.name) or (root / ticket_dir.name).exists():
        try:
            archive.archive_locked(root, ticket_dir.name, {
                "kind": _ticket_kind(ticket_dir.name),
                "tickets": tickets,
                "source_id": ticket_dir.name,
            })
            archived = True
        except ops.OpRefused as exc:
            events.record(ticket_dir, "auto_archive_refused", reason=str(exc))
    else:
        archived = True
    return {"status": "delivered", "sent": sent_now, "idempotent": not sent_now,
            "code": "SENT", "delivery": receipts, "auto_archived": archived}


def recover_interrupted_archives(root) -> list[tuple[str, str]]:
    """Roll inflight archive markers forward.

    Only ``<root>/archive/_inflight/*.json`` is inspected. One ticket's
    ``OSError`` or lock failure stays on that marker and does not stop the rest.
    """
    root = Path(root)
    inflight = root / archive.ARCHIVE_DIR / archive.INFLIGHT_DIR
    if not inflight.is_dir():
        return []
    # Touch the marker names here so callers can see this path never walks
    # historical archive directories. The roll-forward itself is Lite's.
    list(inflight.glob("*.json"))
    return [(str(task), str(outcome)) for task, outcome in archive.resume_interrupted(root)]


def load_v2_policy(config_path) -> V2DeliveryPolicy:
    """Load the trial policy from a V2 TOML file. Secrets stay out of this file."""
    import tomllib

    with Path(config_path).open("rb") as handle:
        data = tomllib.load(handle)
    section = data.get("v2") or {}
    sending = data.get("sending") or {}
    allow = data.get("allowlist") or {}
    target = section.get("feishu_delivery_target") or None
    if isinstance(target, str) and not target.strip():
        target = None
    recipient = section.get("fixed_mail_recipient") or None
    if isinstance(recipient, str) and not recipient.strip():
        recipient = None
    return V2DeliveryPolicy(
        fixed_mail_recipient=recipient,
        allowed_feishu_targets=tuple(section.get("allowed_feishu_targets") or ()),
        feishu_delivery_target=target,
        sending_enabled=bool(sending.get("enabled", False)),
        dry_run=bool(sending.get("dry_run", True)),
        allowlist=AllowlistConfig(
            mode=str(allow.get("mode") or "test"),
            test=tuple(allow.get("test") or ()),
            production=tuple(allow.get("production") or ()),
        ),
    )


__all__ = [
    "DeliveryBlockedError",
    "DeliveryTargetError",
    "V2DeliveryPolicy",
    "build_ticket_manifest",
    "build_verified_thread_reply",
    "collect_feishu",
    "collect_local",
    "collect_mail",
    "deliver_mail_group",
    "deliver_single_ticket",
    "load_v2_policy",
    "recover_interrupted_archives",
    "source_manifest_digest",
    "verify_ready_for_delivery",
]
