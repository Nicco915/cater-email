"""Deliver checked workbooks and retain per-channel receipts."""
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from cater.app.mail.message import OutboundAttachment, OutboundMessage


def thread_reply(original, task_id, artifacts, *, body):
    """Build the deterministic in-thread reply for an original test email."""
    source = BytesParser(policy=policy.default).parsebytes(Path(original).read_bytes())
    recipient = parseaddr(str(source.get("Reply-To") or source.get("From") or ""))[1]
    parent = source.get("Message-ID")
    if not recipient or not parent:
        raise ValueError("原邮件缺少回复地址或 Message-ID")
    subject = str(source.get("Subject") or "")
    references = str(source.get("References") or "").split()
    identity = uuid5(NAMESPACE_URL, f"cater-lite:{task_id}:{parent}")
    return OutboundMessage(
        recipient=recipient, subject=subject if subject.lower().startswith("re:") else f"Re: {subject}",
        body=body,
        message_id=f"<{identity}@cater.local>", task_id=task_id, purpose="lite_delivery",
        in_reply_to=str(parent), references=tuple(dict.fromkeys([*references, str(parent)])),
        attachments=tuple(OutboundAttachment(a["path"], a["filename"]) for a in artifacts))


def deliver(result, receipt_path, *, task_id, feishu, original=None, mail=None, from_address=None):
    if result["status"] != "ready" or not result["artifacts"]:
        raise ValueError("只有已通过核验的工作簿可以交付")
    if original and (mail is None or not from_address):
        raise ValueError("原邮件留档需要配置发件邮箱")
    receipt_path = Path(receipt_path)
    receipts = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path.exists() else {}

    def save(key, value):
        receipts[key] = value
        temporary = receipt_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(receipts, ensure_ascii=False), encoding="utf-8")
        temporary.replace(receipt_path)

    reply = None
    if original:
        reply = thread_reply(original, task_id, result["artifacts"],
                             body="本票已核验，出表文件见附件。")

    for artifact in result["artifacts"]:
        key = f"feishu:{feishu.chat_id}:{artifact['filename']}:{artifact['sha256']}"
        if key not in receipts:
            request_id = str(uuid5(NAMESPACE_URL, f"{task_id}:{feishu.chat_id}:{key}"))
            save(key, feishu.send_file(artifact["path"], request_id=request_id))
    if reply is None:
        if "mail" not in receipts:
            save("mail", "飞书来件，无原邮件")
    elif "mail" not in receipts:
        receipt = mail.send(reply, from_address=from_address)
        save("mail", {"message_id": reply.message_id, "accepted_at": receipt.accepted_at})
    return receipts
