"""Monitored-mailbox intake for the Lite daemon (phase two).

One read-only IMAP poll per cycle follows the app's watermark rules (first
run only establishes the UID watermark; UIDVALIDITY changes rescan and rely
on per-message task directories for dedup). Each accepted message is staged
atomically into a task group holding the original MIME, the body HTML and
one subtask per workbook attachment; the watermark only advances after the
group has landed. Destination evidence is decided per subtask: labelled
cells inside that ticket's own workbook always count, mail-level evidence
only when the mail holds a single ticket, and any cross-source conflict
parks the ticket for a business answer. When every subtask has passed
verification, one merged reply goes back on the original thread behind a
recoverable sending marker: an uncertain or interrupted SMTP result is
checked against the Sent folder, and never resent automatically — Sent may
not record this configuration's mail, so resending needs an explicit
resend.ok placed in the group directory.
"""
import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup

from cater.app.errors import MailTransportError, SendRejectedError, SendUnknownError
from cater.app.mail.message import parse_mail

from .deliver import thread_reply
from .destination import derive_destination, ticket_destination, workbook_destination
from .feishu import AwaitingAnswer, confirm_difference, ticket_ask

STATE_FILE = "mail-state.json"
WORKBOOK_SUFFIXES = (".xlsx", ".xls")
# 业务等待（差额确认、目的国答复）不算失败，其余 issue 只停本票
BUSINESS_ISSUES = {"INVOICE_DIFFERENCE", "AWAITING_ANSWER"}
# 发送侧待处理状态：等待人工核验或授权，不作为扫描错误
SEND_PENDING_ISSUES = {"SEND_UNKNOWN", "SEND_DISABLED"}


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
    replies, bounces, senders outside the test allowlist, no workbook
    attachments) and for messages already staged — the message key makes
    rescans idempotent. The group is built in a ``.part`` directory and
    renamed into place, so a crash mid-staging is rebuilt cleanly on the
    next scan and the watermark never advances past a missing task.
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
    if group_dir.exists():
        shutil.rmtree(group_dir)  # 旧版本留下的半成品，重建

    workbook_parts = [a for a in parsed.attachments
                      if a.filename.lower().endswith(WORKBOOK_SUFFIXES)]
    if not workbook_parts:
        return None  # 无工作簿附件的来信不建任务，水位照常推进

    staging = group_dir.with_name(key + ".part")
    if staging.exists():
        shutil.rmtree(staging)  # 上次中途崩溃的暂存，重建
    (staging / "attachments").mkdir(parents=True)
    (staging / "subtasks").mkdir()
    (staging / "original.eml").write_bytes(raw.raw)  # 原始 MIME 留档
    (staging / "body.html").write_text(parsed.html_body or "", encoding="utf-8")

    workbooks, skipped = [], []
    for attachment in parsed.attachments:
        if attachment in workbook_parts:
            name = attachment.filename
            if (staging / "attachments" / name).exists():
                stem, suffix = Path(name).stem, Path(name).suffix
                name = f"{stem}-{len(workbooks) + 1}{suffix}"
            (staging / "attachments" / name).write_bytes(attachment.data)
            workbooks.append(name)
        else:
            skipped.append(attachment.filename)

    # 邮件级证据（主题/正文）只属于整封邮件：单票时归属该票，
    # 多票时无法分配，各子票只用自己的工作簿证据
    mail_derived = derive_destination(parsed.subject, _body_text(parsed))
    group = {
        "key": key, "message_id": parsed.message_id, "subject": parsed.subject,
        "from": sender, "uid": raw.uid, "uid_validity": raw.uid_validity,
        "staged_at": _utc_now(), "workbooks": workbooks, "skipped_attachments": skipped,
        "mail_destination": mail_derived,
    }
    for index, name in enumerate(workbooks, 1):
        subtask = staging / "subtasks" / f"t{index}"
        subtask.mkdir(parents=True)
        try:
            evidence = workbook_destination(staging / "attachments" / name)
        except Exception:  # noqa: BLE001 — 打不开的附件交给子票核验报错
            evidence = []
        usable_mail = mail_derived if len(workbooks) == 1 else None
        decision = ticket_destination(usable_mail, evidence)
        _write_json(subtask / "subtask.json", {
            "workbook": name,
            "destination": decision if decision and "alpha3" in decision else None,
            "destination_conflict": (decision or {}).get("conflict"),
            "workbook_evidence": evidence,
        })
    _write_json(staging / "group.json", group)
    if group_dir.exists():
        shutil.rmtree(staging)
        return None
    staging.rename(group_dir)  # 同卷原子落地，任务完整后才算收件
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

    # 已发出但结果不确定（含崩溃在发送中）：先查已发送文件夹。
    # 查不到不代表未送达——本配置的 SMTP 未必存 Sent——保持未知，
    # 只有人工核验后放置 resend.ok 才用同一 Message-ID 补发，禁止自动重复。
    # 未知标记一直保留到补发成功，中途任何中断都仍按未知安全停住。
    resend_authorized = False
    if "sending" in receipts or "mail_unknown" in receipts:
        try:
            found = gateway.find_sent(config.mail.account, config.mail.sent_folder,
                                      reply.message_id)
        except MailTransportError as exc:
            return {"code": "SEND_UNKNOWN",
                    "message": f"投递状态仍不确定，已发送文件夹查询失败：{exc}"}
        if found:
            receipts.pop("sending", None)
            receipts.pop("mail_unknown", None)
            receipts["mail"] = {"message_id": reply.message_id, "accepted_at": None,
                                "recovered": "sent-folder"}
            _write_json(receipts_path, receipts)
            return None
        marker = receipts.get("mail_unknown") or receipts.get("sending") or {}
        if not (group_dir / "resend.ok").exists():
            if marker.get("message_id") != reply.message_id:
                return {"code": "SEND_UNKNOWN",
                        "message": "未知状态标记与当前回复的 Message-ID 不一致，保持待人工核验，"
                                   "不当作新信自动发送；人工确认后可放置 resend.ok 授权发送当前回复"}
            return {"code": "SEND_UNKNOWN",
                    "message": "SMTP 结果不确定且已发送文件夹查不到该信；已发送不代表未送达，"
                               "请人工核验收件箱，确认未送达后在任务组目录放置 resend.ok 再补发"}
        resend_authorized = True

    # 自动发送必须过授权开关：仅发现 test.local.toml 不代表可以真发
    if not config.sending.live_allowed(config.allowlist):
        return {"code": "SEND_DISABLED",
                "message": "配置未授权真实发送（需 sending.enabled=true、dry_run=false "
                           "且允许名单为 test/production 模式），出表已就绪、暂不发送"}

    if resend_authorized:
        # 一次性消耗人工授权：在 SMTP 调用前消耗，本次补发再中断也不会自动重发
        (group_dir / "resend.ok").unlink()
        receipts["resend"] = {"message_id": reply.message_id, "authorized_at": _utc_now()}

    # SMTP 调用前落可恢复标记：崩溃在发送中下一轮按 unknown 恢复
    receipts["sending"] = {"message_id": reply.message_id, "at": _utc_now()}
    _write_json(receipts_path, receipts)
    try:
        receipt = gateway.send(reply, from_address=from_address)
    except SendUnknownError as exc:
        receipts.pop("sending", None)
        receipts["mail_unknown"] = {"message_id": reply.message_id, "error": str(exc),
                                    "at": _utc_now()}
        _write_json(receipts_path, receipts)
        return {"code": "SEND_UNKNOWN", "message": f"SMTP 投递状态不确定：{exc}"}
    except (SendRejectedError, MailTransportError) as exc:
        receipts.pop("sending", None)
        _write_json(receipts_path, receipts)  # 确定未送达；旧未知标记仍在，保守待人工核验
        return {"code": "SEND_FAILED", "message": f"{type(exc).__name__}: {exc}"}
    receipts.pop("sending", None)
    receipts.pop("mail_unknown", None)
    (group_dir / "resend.ok").unlink(missing_ok=True)  # 授权通常已在发送前消耗，此处兜底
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
                subtask_meta = _read_json(subtask / "subtask.json", {})
                workbook = group_dir / "attachments" / subtask_meta["workbook"]
                sources = [workbook] + ([body_html] if has_body else [])
                try:
                    result = run_ticket(
                        sources, output, complete, references=references,
                        ask=ticket_ask(client, output / "feishu-answers.json",
                                       workbook.name),
                        confirm_difference=lambda pending: confirm_difference(
                            client, pending, output / "feishu-question.json", timeout=0),
                        destination=subtask_meta.get("destination"))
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
        if not group_dir.is_dir() or group_dir.suffix == ".part":
            continue  # 暂存中的任务组尚未落地
        if (group_dir / "group.json").exists():
            results.append(process_group(group_dir, config, gateway, client,
                                         complete=complete, references=references,
                                         from_address=from_address, run_ticket=run_ticket))
    return results
