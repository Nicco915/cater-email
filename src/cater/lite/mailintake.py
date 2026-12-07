"""Monitored-mailbox intake for the Lite daemon (phase two).

One read-only IMAP poll per cycle follows the app's watermark rules (first
run only establishes the UID watermark; UIDVALIDITY changes rescan and rely
on per-message task directories for dedup). Each accepted message becomes a
task group holding the original MIME, the body HTML and one subtask per
workbook attachment. Subtasks share the original mail identity; a ticket
parked on a business answer never blocks its siblings. When every subtask
has passed verification, one merged reply goes back on the original thread;
an uncertain SMTP result is checked against the Sent folder before any
resend, and the deterministic Message-ID keeps a resend detectable.
"""
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup

from cater.app.errors import MailTransportError, SendRejectedError, SendUnknownError
from cater.app.mail.message import parse_mail

from .deliver import thread_reply
from .destination import derive_destination
from .feishu import AwaitingAnswer, confirm_difference, ticket_ask

STATE_FILE = "mail-state.json"
WORKBOOK_SUFFIXES = (".xlsx", ".xls")
# 业务等待（差额确认、目的国答复）不算失败，其余 issue 只停本票
BUSINESS_ISSUES = {"INVOICE_DIFFERENCE", "AWAITING_ANSWER"}


def _read_json(path, default):
    path = Path(path)
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path, data):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _body_text(parsed):
    if parsed.text_body.strip():
        return parsed.text_body
    if parsed.html_body.strip():
        return BeautifulSoup(parsed.html_body, "lxml").get_text(" ", strip=True)
    return ""


def stage_message(raw, root, config):
    """Persist one accepted message as a task group; return its directory.

    Returns None for mail that must not become a task (own account, auto
    replies, bounces, senders outside the test allowlist) and for messages
    already staged — the message key makes rescans idempotent.
    """
    from cater.app.util import normalize_email

    parsed = parse_mail(raw.raw, max_attachment_bytes=config.mail.max_attachment_bytes)
    if parsed.is_auto or parsed.is_bounce:
        return None
    sender = normalize_email(parsed.sender)
    if not sender or sender == normalize_email(config.mail.account):
        return None
    if not config.allowlist.contains(sender):
        return None
    identity = parsed.message_id or hashlib.sha256(raw.raw).hexdigest()
    key = "mail-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    group_dir = Path(root) / key
    if (group_dir / "group.json").exists():
        return None

    workbook_parts = [a for a in parsed.attachments
                      if a.filename.lower().endswith(WORKBOOK_SUFFIXES)]
    if not workbook_parts:
        return None  # 无工作簿附件的来信不建任务，水位照常推进

    (group_dir / "attachments").mkdir(parents=True)
    (group_dir / "subtasks").mkdir()
    (group_dir / "original.eml").write_bytes(raw.raw)  # 原始 MIME 留档
    (group_dir / "body.html").write_text(parsed.html_body or "", encoding="utf-8")

    workbooks, skipped = [], []
    for attachment in parsed.attachments:
        if attachment in workbook_parts:
            name = attachment.filename
            if (group_dir / "attachments" / name).exists():
                stem, suffix = Path(name).stem, Path(name).suffix
                name = f"{stem}-{len(workbooks) + 1}{suffix}"
            (group_dir / "attachments" / name).write_bytes(attachment.data)
            workbooks.append(name)
        else:
            skipped.append(attachment.filename)

    derived = derive_destination(parsed.subject, _body_text(parsed))
    group = {
        "key": key, "message_id": parsed.message_id, "subject": parsed.subject,
        "from": sender, "uid": raw.uid, "uid_validity": raw.uid_validity,
        "staged_at": _utc_now(), "workbooks": workbooks, "skipped_attachments": skipped,
        "destination": derived if derived and "alpha3" in derived else None,
        "destination_conflict": derived.get("conflict") if derived else None,
    }
    for index, name in enumerate(workbooks, 1):
        subtask = group_dir / "subtasks" / f"t{index}"
        subtask.mkdir(parents=True)
        _write_json(subtask / "subtask.json", {"workbook": name})
    _write_json(group_dir / "group.json", group)
    return group_dir


def send_merged_reply(group_dir, group, config, gateway, *, from_address):
    """Send the single merged original-thread reply once every subtask is
    ready. Returns an issue dict when delivery cannot complete this cycle."""
    group_dir = Path(group_dir)
    receipts_path = group_dir / "delivery.json"
    receipts = _read_json(receipts_path, {})
    if "mail" in receipts:
        return None

    subtasks = sorted((group_dir / "subtasks").glob("t*"))
    attachments = []
    for subtask in subtasks:
        result = _read_json(subtask / "done.json", {})
        label = re.sub(r'[\\/|:*?"<> ]+', "-", str(result.get("business_identity")
                                                  or subtask.name))
        for artifact in result.get("artifacts", []):
            name = artifact["filename"]
            attachments.append({"path": artifact["path"],
                                "filename": f"{label}-{name}" if len(subtasks) > 1 else name})
    if not attachments:
        return {"code": "NO_ARTIFACTS", "message": "子票均无产出，无法回复原线程"}
    try:
        reply = thread_reply(group_dir / "original.eml",
                             f"mail-group:{group['key']}", attachments,
                             body=f"本邮件 {len(subtasks)} 票已核验，出表文件见附件。")
    except ValueError as exc:
        return {"code": "NO_THREAD", "message": str(exc)}
    if not config.allowlist.contains(reply.recipient):
        return {"code": "RECIPIENT_NOT_ALLOWED",
                "message": f"回复地址 {reply.recipient} 不在测试允许名单"}

    if "mail_unknown" in receipts:
        try:
            found = gateway.find_sent(config.mail.account, config.mail.sent_folder,
                                      reply.message_id)
        except MailTransportError as exc:
            return {"code": "SEND_UNKNOWN",
                    "message": f"投递状态仍不确定，已发送文件夹查询失败：{exc}"}
        if found:
            receipts.pop("mail_unknown")
            receipts["mail"] = {"message_id": reply.message_id, "accepted_at": None,
                                "recovered": "sent-folder"}
            _write_json(receipts_path, receipts)
            return None
        # Sent 文件夹确认没有该信，用同一 Message-ID 补发

    try:
        receipt = gateway.send(reply, from_address=from_address)
    except SendUnknownError as exc:
        receipts["mail_unknown"] = {"message_id": reply.message_id, "error": str(exc),
                                    "at": _utc_now()}
        _write_json(receipts_path, receipts)
        return {"code": "SEND_UNKNOWN", "message": f"SMTP 投递状态不确定：{exc}"}
    except (SendRejectedError, MailTransportError) as exc:
        return {"code": "SEND_FAILED", "message": f"{type(exc).__name__}: {exc}"}
    receipts.pop("mail_unknown", None)
    receipts["mail"] = {"message_id": reply.message_id, "accepted_at": receipt.accepted_at}
    _write_json(receipts_path, receipts)
    return None


def process_group(group_dir, config, gateway, client, *, complete=None, references=None,
                  from_address=None, run_ticket=None):
    """Advance one mail task group: run pending subtasks, then merge-deliver."""
    from .cli import run_local

    run_ticket = run_ticket or run_local
    group_dir = Path(group_dir)
    group = _read_json(group_dir / "group.json", {})
    key = group.get("key", group_dir.name)
    body_html = group_dir / "body.html"
    has_body = body_html.exists() and bool(body_html.read_text(encoding="utf-8").strip())

    all_ready, issues, tickets, artifacts = True, [], [], []
    for subtask in sorted((group_dir / "subtasks").glob("t*")):
        done = subtask / "done.json"
        if done.exists():
            result = _read_json(done, {})
        else:
            blocked = subtask / "blocked.json"
            if blocked.exists():
                result = _read_json(blocked, {})
            else:
                output = subtask / "output"
                workbook = group_dir / "attachments" / _read_json(
                    subtask / "subtask.json", {})["workbook"]
                sources = [workbook] + ([body_html] if has_body else [])
                try:
                    result = run_ticket(
                        sources, output, complete, references=references,
                        ask=ticket_ask(client, output / "feishu-answers.json",
                                       workbook.name),
                        confirm_difference=lambda pending: confirm_difference(
                            client, pending, output / "feishu-question.json", timeout=0),
                        destination=group.get("destination"))
                except AwaitingAnswer as waiting:
                    result = {"status": "waiting_input", "artifacts": [],
                              "issues": [{"code": "AWAITING_ANSWER",
                                          "message": str(waiting)}]}
                except Exception as exc:  # noqa: BLE001 — 临时错误下一轮重试，不定格
                    result = {"status": "error", "artifacts": [],
                              "issues": [{"code": "PROCESS_ERROR",
                                          "message": f"{type(exc).__name__}: {exc}"}]}
                if result.get("status") == "ready":
                    result.setdefault("business_identity", None)
                    _write_json(done, result)
                else:
                    codes = {str(issue.get("code")) for issue in result.get("issues", [])}
                    if result.get("status") != "error" and not codes <= BUSINESS_ISSUES:
                        _write_json(blocked, result)  # 组不确定或数据问题只停本票

        if result.get("business_identity"):
            tickets.append(result["business_identity"])
        if result.get("status") == "ready":
            artifacts.extend(result.get("artifacts", []))
        else:
            all_ready = False
            issues.extend(result.get("issues", []))

    delivery_issue = None
    if all_ready:
        delivery_issue = send_merged_reply(group_dir, group, config, gateway,
                                           from_address=from_address)
        if delivery_issue:
            issues.append(delivery_issue)
    receipts = _read_json(group_dir / "delivery.json", {})
    ready = all_ready and "mail" in receipts
    return {"status": "ready" if ready else "waiting_input",
            "task": key, "business_identity": key, "tickets": tickets,
            "issues": issues, "artifacts": artifacts if ready else [],
            "delivery": receipts or None}


def run_cycle(config, gateway, client, root, *, complete=None, references=None,
              from_address=None, run_ticket=None):
    """One monitored-mailbox cycle: watermark poll, stage, advance groups."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    account, folder = config.mail.account, config.mail.folder
    state = _read_json(root / STATE_FILE, {})
    cursor = state.get(f"{account}|{folder}")
    scan = gateway.scan(account, folder,
                        last_uid=None if cursor is None else cursor["last_uid"],
                        uid_validity=None if cursor is None else cursor["uid_validity"])
    if scan.first_scan:
        # 首次只建立水位，不处理历史邮件（与 app poll_once 同口径）
        state[f"{account}|{folder}"] = {"last_uid": scan.last_uid,
                                        "uid_validity": scan.uid_validity,
                                        "first_scan_completed": True}
        _write_json(root / STATE_FILE, state)
        return []
    for raw in scan.messages:
        stage_message(raw, root, config)
    state[f"{account}|{folder}"] = {"last_uid": scan.last_uid,
                                    "uid_validity": scan.uid_validity,
                                    "first_scan_completed": True}
    if scan.skipped_oversized:
        state[f"{account}|{folder}"]["skipped_oversized"] = list(scan.skipped_oversized)
    _write_json(root / STATE_FILE, state)

    results = []
    for group_dir in sorted(root.glob("mail-*")):
        if (group_dir / "group.json").exists():
            results.append(process_group(group_dir, config, gateway, client,
                                         complete=complete, references=references,
                                         from_address=from_address, run_ticket=run_ticket))
    return results
