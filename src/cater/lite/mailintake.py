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

A reply on a staged thread (In-Reply-To/References naming the group's
original Message-ID, from an allowlisted sender) is a supplement, never a
new task: its new body content or clearly attributable attachments are
stored under supplements/ next to the original MIME, unfinished subtasks
resume in place, and delivery still happens once on the original thread.
Completed or send-pending groups are never reopened by late supplements;
supplements that cannot be attributed to exactly one group or that would
overwrite originals are recorded and halt the affected groups. This inbound
path is unrelated to the outbound resend.ok authorization file.
"""
import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from bs4 import BeautifulSoup

from cater.app.errors import MailTransportError, SendRejectedError, SendUnknownError
from cater.app.mail.message import parse_mail
from cater.app.supplement import _QUOTE_BOUNDARIES, strip_quoted

from . import events, ops, wakeup
from .deliver import thread_reply
from .destination import derive_destination, ticket_destination, workbook_destination
from .feishu import AwaitingAnswer, confirm_difference, ticket_ask
from .agent import AgentStalled
from .standard import StandardRejected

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


# --- 原线程补件 -----------------------------------------------------------------

_QUOTE_CLASS = re.compile(r"quote", re.I)


def _cut_from(element):
    """Remove element and everything after it in document order."""
    node = element
    while node.parent is not None and node.parent.name != "[document]":
        for sibling in list(node.next_siblings):
            sibling.extract()
        node = node.parent
    element.extract()


def _clean_supplement_html(html):
    """Reply HTML minus quoted history: only newly written content counts, so
    an old quoted table or destination can never be applied again."""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all("blockquote"):
        tag.decompose()
    for tag in soup.find_all(attrs={"class": _QUOTE_CLASS}):
        tag.decompose()
    for element in soup.find_all(string=True):
        if element.find_parent("table"):
            continue  # 业务表单元格里的字样不算引用边界
        text = element.strip()
        if text and any(pattern.match(text) for pattern in _QUOTE_BOUNDARIES):
            _cut_from(element.parent)
            break
    return str(soup)


def _supplement_html(parsed):
    if parsed.html_body.strip():
        return _clean_supplement_html(parsed.html_body)
    text = strip_quoted(parsed.text_body)
    lines = "".join(f"<p>{escape(line)}</p>" for line in text.splitlines() if line.strip())
    return f"<html><body>{lines}</body></html>"


def _supplement_index(group_dir):
    return _read_json(Path(group_dir) / "supplements.json", [])


def _record_supplement(group_dir, entry):
    index = _supplement_index(group_dir)
    index.append(entry)
    _write_json(Path(group_dir) / "supplements.json", index)


def _halt_supplement(group_dir, base, reason):
    """Record an unresolvable supplement and stop the group's processing."""
    _record_supplement(group_dir, {**base, "status": "conflict", "note": reason})
    _write_json(Path(group_dir) / "supplement-conflict.json",
                {"reason": reason, "supplement_message_id": base["message_id"],
                 "at": _utc_now()})
    events.record(group_dir, "supplement_conflict", reason=reason,
                  supplement=base["message_id"])


def _unfreeze(group_dir, subtask_names):
    for name in subtask_names:
        subtask = Path(group_dir) / "subtasks" / name
        (subtask / "blocked.json").unlink(missing_ok=True)
        # 有效补件同样结束技术退避：新资料立即推动该票，不等到期
        (subtask / "retry.json").unlink(missing_ok=True)


def _invalidate_subtask(group_dir, subtask_name, reason):
    """Drop stale reads/verdicts/artifacts after a supplement while keeping answers."""
    subtask = Path(group_dir) / "subtasks" / subtask_name
    done = subtask / "done.json"
    if done.exists():
        stale_path = subtask / "done.stale.json"
        stale_path.unlink(missing_ok=True)  # Windows 下 rename 不覆盖已有目标
        done.rename(stale_path)
    for relative in ("output/agent-state.json", "blocked.json", "retry.json"):
        (subtask / relative).unlink(missing_ok=True)
    events.record(group_dir, "subtask_invalidated", subtask=subtask_name, reason=reason)


def _apply_supplement(group_dir, parsed, raw, base):
    """Attach a reply's new content to the not-yet-delivered group.

    Original MIME and attachments are never overwritten. A same-name workbook
    is accepted as a versioned replacement when it uniquely belongs to one
    subtask (kept under supplements/<skey>/, invalidating that subtask's stale
    reads and artifacts while retaining its valid answers). Supplements that
    arrive after every subtask produced tables but before the merged reply is
    sent still apply and re-verify instead of being ignored.
    """
    subtasks = sorted(path.name for path in (group_dir / "subtasks").glob("t*"))
    workbook_parts = [a for a in parsed.attachments
                      if a.filename.lower().endswith(WORKBOOK_SUFFIXES)]
    skey = "s" + hashlib.sha256(base["message_id"].encode("utf-8")).hexdigest()[:12]
    directory = group_dir / "supplements"
    if workbook_parts:
        owners = {}
        for name in subtasks:
            meta = _read_json(Path(group_dir) / "subtasks" / name / "subtask.json", {})
            owners.setdefault(meta.get("workbook"), []).append(name)
        replaced, added = {}, []
        for attachment in workbook_parts:
            matched = owners.get(attachment.filename, [])
            if len(matched) > 1:
                _halt_supplement(group_dir, base,
                                 f"补件附件 {attachment.filename} 对应多个子票，"
                                 "无法唯一归属，待人工处理")
                return
            if len(matched) == 1:
                replaced[attachment.filename] = matched[0]
            elif len(subtasks) == 1:
                added.append(attachment.filename)
            else:
                _halt_supplement(group_dir, base,
                                 f"补件带工作簿附件，但任务组有 {len(subtasks)} 个子票，"
                                 "无法唯一归属，待人工处理")
                return
        directory.mkdir(exist_ok=True)
        (directory / f"{skey}.eml").write_bytes(raw)  # 补件原始 MIME 留档
        files = []
        for attachment in workbook_parts:
            if attachment.filename in replaced:
                version_dir = directory / skey
                version_dir.mkdir(exist_ok=True)
                (version_dir / attachment.filename).write_bytes(attachment.data)
            else:
                (directory / attachment.filename).write_bytes(attachment.data)
            files.append(attachment.filename)
        affected = sorted(set(replaced.values()) | set(subtasks if added else ()))
        kind = ("replacement" if replaced and not added
                else "attachments" if added and not replaced else "mixed")
        _record_supplement(group_dir, {**base, "status": "applied", "kind": kind,
                                       "subtask": affected[0] if len(affected) == 1 else None,
                                       "subtasks": affected, "replaces": sorted(replaced),
                                       "files": files, "eml": f"{skey}.eml"})
        events.record(group_dir, "supplement_applied", kind=kind,
                      subtask=affected[0] if len(affected) == 1 else None, files=files)
        for name in affected:
            _invalidate_subtask(group_dir, name, "补件替换/追加工作簿")
        _unfreeze(group_dir, affected)
        return
    # 无附件的正文补件：与原始正文一致全组共享，只取新写内容（引用历史已剔除）
    directory.mkdir(exist_ok=True)
    (directory / f"{skey}.eml").write_bytes(raw)
    (directory / f"{skey}.html").write_text(_supplement_html(parsed), encoding="utf-8")
    _record_supplement(group_dir, {**base, "status": "applied", "kind": "body",
                                   "subtask": None, "subtasks": subtasks,
                                   "files": [f"{skey}.html"], "eml": f"{skey}.eml"})
    events.record(group_dir, "supplement_applied", kind="body", files=[f"{skey}.html"])
    for name in subtasks:
        _invalidate_subtask(group_dir, name, "正文补件")
    _unfreeze(group_dir, subtasks)


def route_supplement(root, parsed, raw):
    """Route a thread reply to its existing task group; True when referenced.

    Association follows the app router's rule: In-Reply-To/References must
    name a staged group's original Message-ID — a matching subject alone
    never associates. Completed or send-pending groups only record the late
    supplement; ambiguity or overwrite attempts halt the affected groups.
    """
    ids = {item.strip().strip("<>") for item in
           [*(parsed.in_reply_to or []), *(parsed.references or [])] if item.strip()}
    if not ids:
        return False
    referenced = []
    for group_dir in sorted(Path(root).glob("mail-*")):
        if not group_dir.is_dir() or group_dir.suffix == ".part":
            continue
        group = _read_json(group_dir / "group.json", {})
        if (group.get("message_id") or "") in ids:
            referenced.append(group_dir)
    if not referenced:
        # 活跃区没有：按需查归档索引。已交付归档的组不重建不重开，
        # 补件记录写回归档目录留档
        from .archive import find
        archived = {entry["task"]: entry for message_id in ids
                    for entry in find(root, source_id=message_id)}
        if not archived:
            return False
        identity = parsed.message_id or hashlib.sha256(raw).hexdigest()
        base = {"message_id": identity, "from": parsed.sender,
                "subject": parsed.subject, "received_at": _utc_now()}
        for entry in archived.values():
            _record_supplement(Path(root) / entry["location"],
                               {**base, "status": "ignored_completed",
                                "note": "任务已交付归档，晚到补件不重开"})
        return True
    identity = parsed.message_id or hashlib.sha256(raw).hexdigest()
    base = {"message_id": identity, "from": parsed.sender, "subject": parsed.subject,
            "received_at": _utc_now()}
    open_dirs = []
    for group_dir in referenced:
        if any(entry.get("message_id") == identity
               for entry in _supplement_index(group_dir)):
            continue  # 重复补件按消息身份去重
        receipts = _read_json(group_dir / "delivery.json", {})
        if "mail" in receipts:
            _record_supplement(group_dir, {**base, "status": "ignored_completed",
                                           "note": "任务已完成回执，晚到补件不重开"})
        elif "sending" in receipts or "mail_unknown" in receipts:
            _record_supplement(group_dir, {**base, "status": "ignored_send_pending",
                                           "note": "投递状态待核验，补件不重开"})
        else:
            open_dirs.append(group_dir)
    if len(open_dirs) > 1:
        for group_dir in open_dirs:
            _halt_supplement(group_dir, base,
                             "补件同时引用多个未完成任务组，无法唯一关联，待人工处理")
    elif open_dirs:
        _apply_supplement(open_dirs[0], parsed, raw, base)
    return True


def _applies_to(entry, subtask_name):
    affected = entry.get("subtasks")
    if affected is not None:
        return subtask_name in affected
    return entry.get("subtask") in (None, subtask_name)


def subtask_sources(group_dir, subtask_name, *, has_body=None):
    """Effective sources for one subtask: latest replacement wins over the original.

    Original files stay untouched in ``attachments/``; a uniquely attributed
    same-name replacement in ``supplements/<skey>/`` supersedes it for reads
    and version checks, while unrelated supplements and shared body HTML stay.
    """
    group_dir = Path(group_dir)
    subtask = group_dir / "subtasks" / subtask_name
    meta = _read_json(subtask / "subtask.json", {})
    workbook_name = str(meta.get("workbook", ""))
    replacement = None
    added = []
    for entry in _supplement_index(group_dir):
        if entry.get("status") != "applied" or not _applies_to(entry, subtask_name):
            continue
        if workbook_name in entry.get("replaces", []):
            version_dir = entry["eml"].removesuffix(".eml")
            candidate = group_dir / "supplements" / version_dir / workbook_name
            if candidate.exists():
                replacement = candidate
        for name in entry.get("files", []):
            if name != workbook_name:
                path = group_dir / "supplements" / name
                if path.exists():
                    added.append(path)
    if replacement is not None:
        sources = [replacement]
    else:
        workbook = group_dir / "attachments" / workbook_name
        sources = [workbook] if workbook.exists() else []
    body_html = group_dir / "body.html"
    if has_body is None:
        has_body = body_html.exists() and bool(body_html.read_text(encoding="utf-8").strip())
    if has_body:
        sources.append(body_html)
    return sources + sorted(set(added) - set(sources))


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
    if route_supplement(root, parsed, raw.raw):
        return None  # 原线程补件并入既有任务组，不替换原信也不另建任务
    identity = parsed.message_id or hashlib.sha256(raw.raw).hexdigest()
    key = "mail-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    group_dir = Path(root) / key
    if (group_dir / "group.json").exists():
        return None
    from .archive import is_archived
    if is_archived(root, key):
        return None  # 旧来件已处理并归档：不重建、不重发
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
    events.record(group_dir, "mail_staged", key=key, sender=sender,
                  subject=parsed.subject, workbooks=workbooks)
    return group_dir


def _sent_notice(group, group_dir):
    tickets, attachments = [], 0
    for subtask in sorted((Path(group_dir) / "subtasks").glob("t*")):
        result = _read_json(subtask / "done.json", {})
        if result.get("business_identity"):
            tickets.append(str(result["business_identity"]))
        attachments += len(result.get("artifacts", []))
    label = "、".join(tickets) or str(group.get("key", Path(group_dir).name))
    return f"【{label}】邮件已发送：已在原邮件线程回复，附 {attachments} 个出表文件。"


def _notify_sent(group_dir, group, receipts, receipts_path, client):
    """One text notice in the group after the mail reply is confirmed sent.
    Files still go only on the original thread; rescans reuse the receipt."""
    if client is None or "mail" not in receipts or "notice" in receipts:
        return
    try:
        message_id = client.send(
            "text", {"text": _sent_notice(group, group_dir)},
            request_id=f"sent-{group.get('key', Path(group_dir).name)}")
    except Exception:  # noqa: BLE001 — 通知失败不推翻已完成的投递，下轮重试
        return
    receipts["notice"] = {"message_id": message_id, "at": _utc_now()}
    _write_json(receipts_path, receipts)


def send_merged_reply(group_dir, group, config, gateway, *, from_address, client=None):
    """Send the single merged original-thread reply once every subtask is
    ready. Returns an issue dict when delivery cannot complete this cycle."""
    group_dir = Path(group_dir)
    receipts_path = group_dir / "delivery.json"
    receipts = _read_json(receipts_path, {})
    if "mail" in receipts:
        _notify_sent(group_dir, group, receipts, receipts_path, client)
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
            events.record(group_dir, "delivery_recovered_from_sent",
                          message_id=reply.message_id)
            _notify_sent(group_dir, group, receipts, receipts_path, client)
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
        events.record(group_dir, "delivery_unknown",
                      message_id=reply.message_id, error=str(exc))
        return {"code": "SEND_UNKNOWN", "message": f"SMTP 投递状态不确定：{exc}"}
    except (SendRejectedError, MailTransportError) as exc:
        receipts.pop("sending", None)
        _write_json(receipts_path, receipts)  # 确定未送达；旧未知标记仍在，保守待人工核验
        events.record(group_dir, "delivery_failed",
                      message_id=reply.message_id, error=str(exc))
        return {"code": "SEND_FAILED", "message": f"{type(exc).__name__}: {exc}"}
    receipts.pop("sending", None)
    receipts.pop("mail_unknown", None)
    (group_dir / "resend.ok").unlink(missing_ok=True)  # 授权通常已在发送前消耗，此处兜底
    receipts["mail"] = {"message_id": reply.message_id, "accepted_at": receipt.accepted_at}
    _write_json(receipts_path, receipts)
    events.record(group_dir, "delivery_sent", message_id=reply.message_id,
                  accepted_at=receipt.accepted_at)
    _notify_sent(group_dir, group, receipts, receipts_path, client)
    return None


def process_group(group_dir, config, gateway, client, *, complete=None, references=None,
                  from_address=None, run_ticket=None):
    """Advance one mail task group: run pending subtasks, then merge-deliver.

    The whole round runs under the group's cross-process task lock, so an
    operator action either lands before the round (the round then sees the
    flag) or is refused with ``OpRefused`` until the round ends. The lock
    lives in ``<root>/.locks/`` outside the task directory, so it can never
    keep an open handle inside a tree being deleted. Subtasks cancelled by
    the operator stay frozen and block the merged reply; a subtask that is
    archived but already produced its output keeps counting toward readiness
    (archive only hides it from the active list).
    """
    group_dir = Path(group_dir).resolve()
    with ops.task_lock(group_dir.parent, group_dir.name):
        return _process_group(group_dir, config, gateway, client, complete=complete,
                              references=references, from_address=from_address,
                              run_ticket=run_ticket)


def subtask_input_version(group_dir, subtask_name, *, has_body=None):
    """Current input fingerprint of one subtask (sources + effective answers)."""
    from .cli import input_version

    subtask = Path(group_dir) / "subtasks" / subtask_name
    sources = subtask_sources(group_dir, subtask_name, has_body=has_body)
    if not sources:
        return None
    return input_version(sources, subtask / "output" / "feishu-answers.json")


def _process_group(group_dir, config, gateway, client, *, complete=None, references=None,
                   from_address=None, run_ticket=None):
    from .cli import run_local

    run_ticket = run_ticket or run_local
    group_dir = Path(group_dir)
    group = _read_json(group_dir / "group.json", {})
    key = group.get("key", group_dir.name)
    flag = ops.operator_state(group_dir)
    if flag:
        # 整组取消/归档：全部文件保留，处理与投递都不发生，迟到答复不能复活
        events.record(group_dir, "ticket_skipped", state=flag)
        return {"status": flag, "task": key, "business_identity": key, "tickets": [],
                "issues": [], "artifacts": [],
                "delivery": _read_json(group_dir / "delivery.json", {}) or None}
    conflict = _read_json(group_dir / "supplement-conflict.json", None)
    if conflict:
        return {"status": "waiting_input", "task": key, "business_identity": key,
                "tickets": [],
                "issues": [{"code": "SUPPLEMENT_CONFLICT",
                            "message": f"补件待人工处理：{conflict.get('reason', '')}"}],
                "artifacts": [],
                "delivery": _read_json(group_dir / "delivery.json", {}) or None}
    body_html = group_dir / "body.html"
    has_body = body_html.exists() and bool(body_html.read_text(encoding="utf-8").strip())
    # 已交付的组不自动返工：更正与资料变化只留记录，交人工处理
    delivered = "mail" in _read_json(group_dir / "delivery.json", {})

    all_ready, issues, tickets, artifacts = True, [], [], []
    partially_cancelled = False
    for subtask in sorted((group_dir / "subtasks").glob("t*")):
        cancelled, archived = ops.is_cancelled(subtask), ops.is_archived(subtask)
        partially_cancelled = partially_cancelled or cancelled
        done = subtask / "done.json"
        stale = False
        if done.exists() and not (cancelled or archived) and not delivered:
            # 发送前的资料版本核验：产物须对应当前资料与有效答复，
            # 否则旧版本产物不得交付，按当前版本重跑重验
            existing = _read_json(done, {})
            version = existing.get("input_version")
            current = subtask_input_version(group_dir, subtask.name, has_body=has_body)
            if version and current and version != current:
                stale = True
            elif wakeup._correction_pending(subtask):
                # 已出表子票收到明确更正（即使更正文本与旧值相同）：旧产物失效重验
                stale = True
        if cancelled:
            # 取消仍阻断：即使有产物也不计入齐备，合并回执暂停
            events.record(group_dir, "subtask_skipped",
                          subtask=subtask.name, state="cancelled")
            result = {"status": "cancelled", "artifacts": [],
                      "business_identity": _read_json(done, {}).get("business_identity"),
                      "issues": []}
        elif done.exists() and not stale:
            # 已齐备的产物永远算数：归档只影响展示，不把可用产物变回未齐备
            result = _read_json(done, {})
        elif archived:
            events.record(group_dir, "subtask_skipped",
                          subtask=subtask.name, state="archived")
            result = {"status": "archived", "artifacts": [],
                      "business_identity": None, "issues": []}
        else:
            if stale:
                events.record(group_dir, "subtask_version_stale", subtask=subtask.name)
                stale_path = subtask / "done.stale.json"
                stale_path.unlink(missing_ok=True)  # 二次失效：Windows 下先移除旧文件
                done.rename(stale_path)
            blocked = subtask / "blocked.json"
            if blocked.exists() and not wakeup.ticket_wakeup(subtask):
                result = _read_json(blocked, {})  # 定格中：普通重扫不重跑
            elif not wakeup.ticket_wakeup(subtask):
                # 业务等待（含反复无进展）与技术退避：不进入模型，按落盘状态汇总
                result = wakeup.parked_result(subtask) or {
                    "status": "waiting_input", "artifacts": [],
                    "business_identity": None,
                    "issues": [{"code": "AWAITING_ANSWER", "message": "等待业务答复"}]}
            else:
                if blocked.exists():
                    # 明确更正唤醒定格票：组锁内解除定格，按更正重新核验
                    blocked.unlink()
                    events.record(group_dir, "subtask_unblocked",
                                  subtask=subtask.name, reason="correction")
                output = subtask / "output"
                subtask_meta = _read_json(subtask / "subtask.json", {})
                sources = subtask_sources(group_dir, subtask.name, has_body=has_body)
                events.record(group_dir, "subtask_processing_started",
                              subtask=subtask.name)
                marker = subtask / "processing.json"
                _write_json(marker, {"at": _utc_now()})
                try:
                    result = run_ticket(
                        sources, output, complete, references=references,
                        ask=ticket_ask(client, output / "feishu-answers.json",
                                       str(subtask_meta["workbook"])),
                        confirm_difference=lambda pending: confirm_difference(
                            client, pending, output / "feishu-question.json", timeout=0),
                        destination=subtask_meta.get("destination"))
                except AwaitingAnswer as waiting:
                    result = {"status": "waiting_input", "artifacts": [],
                              "issues": [{"code": "AWAITING_ANSWER",
                                          "message": str(waiting)}]}
                except StandardRejected as rejected:
                    # 核验拒绝：确定性失败，定格原因停本票（补件/恢复后重跑），
                    # 绝不当临时错误每轮重试
                    issue = {"code": "STANDARD_REJECTED", "message": str(rejected)}
                    for attr in ("field", "source"):
                        if getattr(rejected, attr, None) is not None:
                            issue[attr] = getattr(rejected, attr)
                    result = {"status": "blocked", "artifacts": [], "issues": [issue]}
                except AgentStalled as stalled:
                    # 模型轮数耗尽：重试只会重复同一循环并白烧 API，定格等同核验拒绝
                    issue = {"code": "AGENT_STALLED", "message": str(stalled)}
                    for attr in ("field", "source"):
                        if getattr(stalled, attr, None) is not None:
                            issue[attr] = getattr(stalled, attr)
                    result = {"status": "blocked", "artifacts": [], "issues": [issue]}
                except Exception as exc:  # noqa: BLE001 — 临时错误下一轮重试，不定格
                    result = {"status": "error", "artifacts": [],
                              "issues": [{"code": "PROCESS_ERROR",
                                          "message": f"{type(exc).__name__}: {exc}"}]}
                finally:
                    marker.unlink(missing_ok=True)
                if result.get("status") == "ready":
                    wakeup.clear_retry(subtask)
                    result.setdefault("business_identity", None)
                    _write_json(done, result)
                    events.record(group_dir, "subtask_ready",
                                  subtask=subtask.name,
                                  ticket=result.get("business_identity"))
                else:
                    if result.get("status") == "error":
                        # 临时错误：退避重试（持久化次数与下次时间），耗尽定格需人工
                        result = wakeup.note_failure(
                            subtask, result["issues"][0]["message"]
                            if result.get("issues") else "PROCESS_ERROR")
                        events.record(group_dir, "subtask_retry",
                                      subtask=subtask.name,
                                      code=result["issues"][0]["code"])
                        if result["status"] == "blocked":
                            _write_json(blocked, result)
                    else:
                        wakeup.clear_retry(subtask)  # 已有定论（等待/定格），不再退避
                    codes = {str(issue.get("code")) for issue in result.get("issues", [])}
                    events.record(group_dir, "subtask_waiting",
                                  subtask=subtask.name, codes=sorted(codes))
                    if (result.get("status") != "error"
                            and wakeup.is_deterministic_failure(result)):
                        _write_json(blocked, result)  # 组不确定或数据问题只停本票

        if result.get("business_identity"):
            tickets.append(result["business_identity"])
        if result.get("status") == "ready":
            artifacts.extend(result.get("artifacts", []))
        else:
            all_ready = False
            issues.extend(result.get("issues", []))

    if partially_cancelled:
        issues.append({"code": "PARTIALLY_CANCELLED",
                       "message": "有子票已取消，原线程合并回执暂停，"
                                  "恢复并齐备后才重新发送"})
    delivery_issue = None
    if all_ready:
        delivery_issue = send_merged_reply(group_dir, group, config, gateway,
                                           from_address=from_address, client=client)
        if delivery_issue:
            issues.append(delivery_issue)
    receipts = _read_json(group_dir / "delivery.json", {})
    ready = all_ready and "mail" in receipts
    result = {"status": "ready" if ready else "waiting_input",
              "task": key, "business_identity": key, "tickets": tickets,
              "issues": issues, "artifacts": artifacts if ready else [],
              "partially_cancelled": partially_cancelled or None,
              "delivery": receipts or None}
    if ready:
        # 全部有效子票齐备且合并回执确认：整体自动归档，移出活跃区
        from .archive import archive_locked
        try:
            archive_locked(group_dir.parent, group_dir.name,
                           {"kind": "mail", "tickets": tickets,
                            "source_id": group.get("message_id"),
                            "subject": group.get("subject")})
            result["auto_archived"] = True
        except ops.OpRefused as exc:
            # 归档冲突：交付结果不变，组留在活跃区，标记保留待人工核对
            events.record(group_dir, "auto_archive_refused", reason=str(exc))
    return result


def run_cycle(config, gateway, client, root, *, complete=None, references=None,
              from_address=None, run_ticket=None, group_since=None):
    """One monitored-mailbox cycle: group collect, watermark poll, stage,
    advance groups.

    When a Feishu client is present the cycle first runs :func:`sync_group`,
    which journals replies/difference confirmations and stages any Feishu
    intake commands before advancing the shared cursor — so a file command
    arriving between scans is never swallowed by the mailbox entry point.
    """
    from .archive import resume_interrupted
    from .feishu import sync_group

    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    resume_interrupted(root)  # 上轮中断的归档移动先补完
    if client is not None:
        sync_group(client, root, since_fallback=group_since)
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
            try:
                results.append(process_group(group_dir, config, gateway, client,
                                             complete=complete, references=references,
                                             from_address=from_address, run_ticket=run_ticket))
            except ops.OpRefused:
                continue  # 与本周期交错的网页操作先执行了，下周期由守护看到
    return results
