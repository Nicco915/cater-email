"""P3 channel intake, strict trial delivery, and archive recovery.

Synthetic mailboxes and in-memory Feishu doubles only. No network and no
business originals.
"""
import hashlib
import json
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace

import pytest

from cater.app.config import AllowlistConfig, MailConfig
from cater.app.mail.gateway import build_outbound_email
from cater.app.mail.simulator import SimulatorMailGateway
from cater.app.util import normalize_email
from cater.lite import archive, events, feishu, localintake, mailintake, ops

from cater.agent_v2.channels import (
    DeliveryTargetError,
    V2DeliveryPolicy,
    build_ticket_manifest,
    build_verified_thread_reply,
    collect_feishu,
    collect_local,
    collect_mail,
    deliver_mail_group,
    deliver_single_ticket,
    recover_interrupted_archives,
    source_manifest_digest,
)

MONITOR = "monitor@test.example"
SENDER = "customer@test.example"
OPERATOR = "operator@example.com"
SPOOF = "spoof@evil.example"
COPY = "copy@evil.example"
FROM = "monitor@test.example"
DECL = "11" * 32
REVIEW = "22" * 32
TEMPLATE = "33" * 32


def mail_config():
    return SimpleNamespace(
        mail=MailConfig(account=MONITOR, folder="INBOX", sent_folder="Sent"),
        allowlist=AllowlistConfig(mode="test", test=(SENDER, OPERATOR)),
    )


def mailbox():
    return SimulatorMailGateway(account=MONITOR, folder="INBOX", sent_folder="Sent")


def live_policy(**overrides):
    values = dict(
        fixed_mail_recipient=OPERATOR,
        sending_enabled=True,
        dry_run=False,
        allowlist=AllowlistConfig(mode="test", test=(OPERATOR, SENDER)),
    )
    values.update(overrides)
    return V2DeliveryPolicy(**values)


def make_eml(subject, *, message_id="<orig@test>", sender=SENDER, html="<p>见附件。</p>",
             attachments=(), in_reply_to=None, reply_to=None, cc=None):
    message = EmailMessage()
    message["From"] = sender
    message["To"] = MONITOR
    message["Subject"] = subject
    message["Message-ID"] = message_id
    if reply_to:
        message["Reply-To"] = reply_to
    if cc:
        message["Cc"] = cc
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
    message.set_content("见附件。")
    message.add_alternative(html, subtype="html")
    for name, data in attachments:
        message.add_attachment(
            data, maintype="application", subtype="octet-stream", filename=name)
    return message.as_bytes()


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _dump(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def build_group(root, name="mail-group1", *, workbooks=None, body="<p>SHARED-BODY</p>",
                message_id="<orig@test>"):
    """A mail parent group with original MIME, attachments and one subtask each."""
    workbooks = list(workbooks or [("a.xlsx", b"workbook-a")])
    group = Path(root) / name
    for filename, data in workbooks:
        _write(group / "attachments" / filename, data)
    (group / "body.html").write_text(body, encoding="utf-8")
    (group / "original.eml").write_bytes(make_eml(
        "Shipment notice", message_id=message_id, sender=SPOOF, reply_to=SPOOF, cc=COPY,
        attachments=workbooks))
    for index, (filename, _data) in enumerate(workbooks, 1):
        subtask = group / "subtasks" / f"t{index}"
        subtask.mkdir(parents=True)
        _dump(subtask / "subtask.json", {"workbook": filename})
    _dump(group / "group.json", {
        "key": name,
        "message_id": message_id.strip("<>"),
        "subject": "Shipment notice",
        "from": SPOOF,
    })
    return group


def seal_subtask(group: Path, name: str, *, identity: str, artifact: bytes) -> None:
    subtask = group / "subtasks" / name
    entries, _revision = build_ticket_manifest(
        subtask, ticket_id=f"{group.name}:{name}", group_dir=group, subtask_name=name)
    digest = source_manifest_digest(entries) if entries else ""
    output = subtask / "output" / "result.xlsx"
    _write(output, artifact)
    _dump(subtask / "workflow.json", {
        "stage": "complete",
        "review": {"verdict": "pass"},
        "manifest_digest": digest,
        "digests": {
            "manifest_digest": digest,
            "declaration_digest": DECL,
            "review_digest": REVIEW,
        },
        "delivery_manifest": {
            "schema_version": 1,
            "ticket_id": name,
            "declaration_digest": DECL,
            "review_digest": REVIEW,
            "artifacts": [{
                "spec_key": "parts_ledger",
                "path": str(output),
                "filename": "result.xlsx",
                "sha256": hashlib.sha256(artifact).hexdigest(),
                "template_sha256": TEMPLATE,
                "declaration_digest": DECL,
                "review_digest": REVIEW,
            }],
        },
    })
    _dump(subtask / "done.json", {"status": "ready", "business_identity": identity})


def deliver(group, policy, gateway, *, root, client=None):
    return deliver_mail_group(
        group, policy, gateway, from_address=FROM, feishu_group_client=client, root=root)


class TextOnlyGroup:
    """Business-group double. Attachments are refused."""

    def __init__(self):
        self.texts = []

    def send(self, kind, content, request_id=None):
        assert kind == "text"
        self.texts.append((request_id, content))
        return f"om_notice_{len(self.texts)}"

    def send_file(self, *args, **kwargs):
        raise AssertionError("group delivery must stay text-only")


class PersonalFeishu:
    def __init__(self):
        self.files = []

    def send_file(self, path, request_id=None, target=None):
        self.files.append({"path": path, "request_id": request_id, "target": target})
        return f"om_file_{len(self.files)}"

    def send(self, *args, **kwargs):
        raise AssertionError("personal delivery client is file-only")


class WatchingGateway:
    """Asserts resend.ok is already gone at the moment SMTP is called."""

    def __init__(self, inner, marker: Path):
        self.inner = inner
        self.marker = marker
        self.account = inner.account
        self.sent_folder = inner.sent_folder
        self.folder = inner.folder
        self.consumed_before_send = False

    def find_sent(self, account, sent_folder, message_id):
        return self.inner.find_sent(account, sent_folder, message_id)

    def send(self, message, *, from_address):
        self.consumed_before_send = not self.marker.exists()
        assert self.consumed_before_send, "resend.ok must be consumed before SMTP"
        return self.inner.send(message, from_address=from_address)


def _cursor(root):
    return json.loads((Path(root) / "mail-state.json").read_text(encoding="utf-8"))


def active_mail_groups(root):
    return [path for path in Path(root).glob("mail-*") if path.is_dir()]


def _ready_single(root, name, *, artifact=b"feishu-artifact"):
    ticket = Path(root) / name
    _write(ticket / "input" / "src.xlsx", b"feishu-source")
    entries, _revision = build_ticket_manifest(ticket, ticket_id=name)
    digest = source_manifest_digest(entries)
    output = ticket / "output" / "result.xlsx"
    _write(output, artifact)
    _dump(ticket / "workflow.json", {
        "stage": "complete",
        "review": {"verdict": "pass"},
        "manifest_digest": digest,
        "digests": {
            "manifest_digest": digest,
            "declaration_digest": DECL,
            "review_digest": REVIEW,
        },
        "delivery_manifest": {
            "declaration_digest": DECL,
            "review_digest": REVIEW,
            "artifacts": [{
                "spec_key": "parts_ledger",
                "path": str(output),
                "filename": "result.xlsx",
                "sha256": hashlib.sha256(artifact).hexdigest(),
                "template_sha256": TEMPLATE,
                "declaration_digest": DECL,
                "review_digest": REVIEW,
            }],
        },
    })
    _dump(ticket / "done.json", {"status": "ready", "business_identity": "BEE-F"})
    return ticket


def _marker(root, name, **summary):
    path = Path(root) / "archive" / "_inflight" / f"{name}.json"
    _dump(path, {"task": name, "location": f"archive/{name}", "kind": "local",
                 "tickets": [name], "source_id": name, **summary})
    return path


# --- merged mail delivery -------------------------------------------------


def test_merged_reply_waits_for_every_subtask_then_sends_once(tmp_path):
    root = tmp_path / "root"
    group = build_group(root, workbooks=[("a.xlsx", b"workbook-a"), ("b.xlsx", b"workbook-b")])
    seal_subtask(group, "t1", identity="BEE 1", artifact=b"artifact-one")
    _dump(group / "subtasks" / "t2" / "blocked.json", {"issues": [{"code": "STANDARD_REJECTED"}]})
    gateway = mailbox()
    notice = TextOnlyGroup()
    waiting = deliver(group, live_policy(), gateway, root=root, client=notice)
    assert waiting["status"] == "waiting" and waiting["sent"] is False
    assert any(item["code"] == "BLOCKED" for item in waiting["issues"])
    assert gateway.send_attempts == 0 and notice.texts == []

    (group / "subtasks" / "t2" / "blocked.json").unlink()
    _dump(group / "subtasks" / "t2" / "cancelled.json", {"by": "web"})
    cancelled = deliver(group, live_policy(), gateway, root=root, client=notice)
    assert cancelled["sent"] is False and gateway.send_attempts == 0
    codes = {item["code"] for item in cancelled["issues"]}
    assert "OPERATOR_HOLD" in codes and "PARTIALLY_CANCELLED" in codes

    (group / "subtasks" / "t2" / "cancelled.json").unlink()
    (group / "subtasks" / "t2" / "workflow.json").write_text(
        json.dumps({"stage": "extract"}), encoding="utf-8")
    pending = deliver(group, live_policy(), gateway, root=root, client=notice)
    assert pending["status"] == "waiting" and pending["sent"] is False
    assert any(item["code"] == "NOT_READY" for item in pending["issues"])
    assert gateway.send_attempts == 0

    seal_subtask(group, "t2", identity="BEE 2", artifact=b"artifact-two")
    sent = deliver(group, live_policy(), gateway, root=root, client=notice)
    assert sent["status"] == "delivered" and sent["sent"] is True and sent["auto_archived"] is True
    assert gateway.send_attempts == 1
    reply = gateway.sent[0]
    assert reply.recipient == OPERATOR
    assert SPOOF not in reply.recipient and COPY not in reply.recipient
    names = sorted(item.filename for item in reply.attachments)
    assert names == ["BEE-1-result.xlsx", "BEE-2-result.xlsx"]
    assert notice.texts and notice.texts[0][1]["text"]
    archived = root / "archive" / group.name
    assert (archived / "delivery.json").is_file()
    again = deliver(archived, live_policy(), gateway, root=root, client=notice)
    assert again["sent"] is False and again["idempotent"] is True
    assert gateway.send_attempts == 1
    assert len(notice.texts) == 1


def test_reply_to_and_cc_cannot_override_fixed_recipient(tmp_path):
    root = tmp_path / "root"
    group = build_group(root)
    seal_subtask(group, "t1", identity="BEE-1", artifact=b"only")
    direct = build_verified_thread_reply(
        group / "original.eml", "mail-group:mail-group1",
        [{"path": str(group / "subtasks" / "t1" / "output" / "result.xlsx"),
          "filename": "result.xlsx"}],
        body="ok", policy=live_policy())
    mime = build_outbound_email(direct, from_address=FROM)
    assert direct.recipient == OPERATOR
    assert [normalize_email(item) for item in mime.get_all("To")] == [OPERATOR]
    assert mime.get_all("Cc") is None and mime.get_all("Bcc") is None
    assert "orig@test" in (direct.in_reply_to or "")
    assert direct.subject.lower().startswith("re:")
    gateway = mailbox()
    result = deliver(group, live_policy(), gateway, root=root)
    assert result["sent"] is True
    reply = gateway.sent[0]
    assert reply.recipient == OPERATOR
    assert SPOOF not in reply.recipient and COPY not in reply.recipient
    assert [item.filename for item in reply.attachments] == ["result.xlsx"]


def test_wrong_or_empty_recipient_sends_nothing(tmp_path):
    root = tmp_path / "root"
    group = build_group(root)
    seal_subtask(group, "t1", identity="BEE-1", artifact=b"only")
    gateway = mailbox()
    refused = deliver(group, live_policy(fixed_mail_recipient="outsider@example.com"),
                      gateway, root=root)
    assert refused["sent"] is False and refused["code"] == "RECIPIENT_NOT_ALLOWED"
    missing = deliver(group, live_policy(fixed_mail_recipient=""), gateway, root=root)
    assert missing["sent"] is False and missing["code"] == "SEND_TARGET_UNVERIFIED"
    assert gateway.send_attempts == 0
    assert not (root / "archive" / group.name).exists()
    with pytest.raises(DeliveryTargetError) as caught:
        build_verified_thread_reply(
            group / "original.eml", "mail-group:mail-group1", [],
            body="no", policy=live_policy(fixed_mail_recipient="not-an-email"))
    assert caught.value.code == "SEND_TARGET_UNVERIFIED"


def test_stale_manifest_and_empty_artifacts_send_nothing(tmp_path):
    root = tmp_path / "root"
    group = build_group(root)
    seal_subtask(group, "t1", identity="BEE-1", artifact=b"only")
    (group / "attachments" / "a.xlsx").write_bytes(b"workbook-a-changed")
    gateway = mailbox()
    stale = deliver(group, live_policy(), gateway, root=root)
    assert stale["sent"] is False
    assert any(item["code"] == "STALE_MANIFEST" for item in stale["issues"])
    assert gateway.send_attempts == 0

    (group / "attachments" / "a.xlsx").write_bytes(b"workbook-a")
    workflow = json.loads((group / "subtasks" / "t1" / "workflow.json").read_text(encoding="utf-8"))
    workflow["delivery_manifest"]["artifacts"] = []
    _dump(group / "subtasks" / "t1" / "workflow.json", workflow)
    empty = deliver(group, live_policy(), gateway, root=root)
    assert empty["sent"] is False
    assert any(item["code"] == "NO_ARTIFACTS" for item in empty["issues"])
    assert gateway.send_attempts == 0
    assert (root / group.name).is_dir()


def test_send_unknown_reconciles_from_sent_without_resend(tmp_path):
    root = tmp_path / "root"
    group = build_group(root)
    seal_subtask(group, "t1", identity="BEE-1", artifact=b"only")
    gateway = mailbox()
    gateway.fail_mode = "unknown_after_accept"
    unknown = deliver(group, live_policy(), gateway, root=root)
    assert unknown["code"] == "SEND_UNKNOWN" and unknown["sent"] is False
    assert gateway.send_attempts == 1
    assert (group / "delivery.json").is_file()
    assert "mail_unknown" in json.loads((group / "delivery.json").read_text(encoding="utf-8"))
    gateway.fail_mode = "accept"
    recovered = deliver(group, live_policy(), gateway, root=root)
    assert recovered["status"] == "recovered" and recovered["sent"] is False
    assert recovered["delivery"]["mail"]["recovered"] == "sent-folder"
    assert gateway.send_attempts == 1
    assert (root / "archive" / group.name / "delivery.json").is_file()


def test_missing_sent_copy_stays_send_unknown_until_one_shot_resend(tmp_path):
    root = tmp_path / "root"
    group = build_group(root)
    seal_subtask(group, "t1", identity="BEE-1", artifact=b"only")
    gateway = mailbox()
    gateway.fail_mode = "unknown_before_accept"
    unknown = deliver(group, live_policy(), gateway, root=root)
    assert unknown["code"] == "SEND_UNKNOWN" and gateway.send_attempts == 1
    assert gateway.sent == []
    parked = deliver(group, live_policy(), gateway, root=root)
    assert parked["code"] == "SEND_UNKNOWN" and parked["sent"] is False
    assert gateway.send_attempts == 1
    assert (root / group.name).is_dir()

    marker = group / "resend.ok"
    marker.write_text("ok", encoding="utf-8")
    dry = deliver(group, live_policy(dry_run=True), gateway, root=root)
    assert dry["code"] == "SEND_DISABLED" and marker.is_file()
    assert gateway.send_attempts == 1

    gateway.fail_mode = "accept"
    watching = WatchingGateway(gateway, marker)
    sent = deliver(group, live_policy(), watching, root=root)
    assert watching.consumed_before_send is True
    assert sent["sent"] is True and sent["status"] == "delivered"
    assert not marker.exists()
    assert gateway.send_attempts == 2
    archived = root / "archive" / group.name
    third = deliver(archived, live_policy(), watching, root=root)
    assert third["sent"] is False and third["idempotent"] is True
    assert gateway.send_attempts == 2


def test_disabled_sending_does_not_touch_smtp(tmp_path):
    root = tmp_path / "root"
    group = build_group(root)
    seal_subtask(group, "t1", identity="BEE-1", artifact=b"only")
    gateway = mailbox()
    result = deliver(group, live_policy(sending_enabled=False), gateway, root=root)
    assert result["code"] == "SEND_DISABLED" and result["sent"] is False
    assert gateway.send_attempts == 0
    assert (root / group.name).is_dir()


# --- intake cursors, supplements, dedup -----------------------------------


def test_first_scan_skips_history_and_later_mail_is_ingested(tmp_path):
    root = tmp_path / "root"
    box = mailbox()
    box.add_raw(make_eml("Old shipment", message_id="<old@test>",
                         attachments=[("old.xlsx", b"old-bytes")]))
    first = collect_mail(mail_config(), box, root)
    assert first["first_scan"] is True and first["staged"] == []
    assert active_mail_groups(root) == []
    assert _cursor(root)[f"{MONITOR}|INBOX"]["last_uid"] == 1
    box.add_raw(make_eml("New shipment", message_id="<new@test>",
                         attachments=[("new.xlsx", b"new-bytes")]))
    second = collect_mail(mail_config(), box, root)
    assert second["first_scan"] is False and len(second["staged"]) == 1
    staged = second["staged"][0]
    assert (staged / "attachments" / "new.xlsx").read_bytes() == b"new-bytes"
    assert not (staged / "attachments" / "old.xlsx").exists()


def test_watermark_advances_only_after_the_group_is_persisted(monkeypatch, tmp_path):
    root = tmp_path / "root"
    box = mailbox()
    assert collect_mail(mail_config(), box, root)["first_scan"] is True
    box.add_raw(make_eml("Shipment notice", message_id="<crash@test>",
                         attachments=[("a.xlsx", b"persisted")]))
    real = mailintake.stage_message

    def crash_after_persist(raw, task_root, config):
        real(raw, task_root, config)
        raise RuntimeError("persist ok, cursor not yet")

    monkeypatch.setattr(mailintake, "stage_message", crash_after_persist)
    with pytest.raises(RuntimeError, match="persist ok"):
        collect_mail(mail_config(), box, root)
    groups = [path for path in root.glob("mail-*") if (path / "group.json").is_file()]
    assert len(groups) == 1
    assert _cursor(root)[f"{MONITOR}|INBOX"]["last_uid"] == 0
    monkeypatch.setattr(mailintake, "stage_message", real)
    second = collect_mail(mail_config(), box, root)
    assert second["staged"] == []
    assert _cursor(root)[f"{MONITOR}|INBOX"]["last_uid"] == 1
    assert [path for path in root.glob("mail-*") if path.is_dir()] == groups


def test_body_supplement_on_active_group_is_returned_for_invalidation(tmp_path):
    root = tmp_path / "root"
    box = mailbox()
    collect_mail(mail_config(), box, root)
    box.add_raw(make_eml("Shipment notice", message_id="<orig@test>",
                         attachments=[("a.xlsx", b"workbook-a")]))
    staged = collect_mail(mail_config(), box, root)["staged"][0]
    _dump(staged / "subtasks" / "t1" / "done.json", {"status": "ready"})
    box.add_raw(make_eml(
        "Re: Shipment notice", message_id="<body@test>", in_reply_to="<orig@test>",
        html="<p>补充目的国：阿联酋</p>"))
    result = collect_mail(mail_config(), box, root)
    assert result["supplements"] == [(staged, "t1", "正文补件")]
    assert not (staged / "subtasks" / "t1" / "done.json").exists()
    assert (staged / "subtasks" / "t1" / "done.stale.json").is_file()


def test_late_supplement_on_delivered_group_is_ignored_completed(tmp_path):
    root = tmp_path / "root"
    box = mailbox()
    collect_mail(mail_config(), box, root)
    box.add_raw(make_eml("Shipment notice", message_id="<orig@test>",
                         attachments=[("a.xlsx", b"workbook-a")]))
    group = collect_mail(mail_config(), box, root)["staged"][0]
    seal_subtask(group, "t1", identity="BEE-1", artifact=b"ready-bytes")
    sent = deliver(group, live_policy(), box, root=root)
    assert sent["sent"] is True and box.send_attempts == 1
    archived = root / "archive" / group.name
    assert (archived / "subtasks" / "t1" / "done.json").is_file()
    box.add_raw(make_eml(
        "Re: Shipment notice", message_id="<late@test>", in_reply_to="<orig@test>",
        html="<p>晚到补件</p>"))
    follow = collect_mail(mail_config(), box, root)
    assert follow["staged"] == [] and follow["supplements"] == []
    assert active_mail_groups(root) == []
    index = json.loads((archived / "supplements.json").read_text(encoding="utf-8"))
    assert index[0]["status"] == "ignored_completed"
    assert (archived / "subtasks" / "t1" / "done.json").is_file()
    assert not (archived / "subtasks" / "t1" / "done.stale.json").exists()
    assert box.send_attempts == 1


def test_body_html_stays_on_its_subtask_and_revision_is_monotonic(tmp_path):
    root = tmp_path / "root"
    group = build_group(
        root, workbooks=[("a.xlsx", b"workbook-a"), ("b.xlsx", b"workbook-b")],
        body="<p>LEAKED-BODY</p>")
    _dump(group / "subtasks" / "t2" / "subtask.json",
          {"workbook": "b.xlsx", "include_body": True})
    first, revision = build_ticket_manifest(
        group / "subtasks" / "t1", ticket_id="t1", group_dir=group, subtask_name="t1")
    assert revision == 1
    assert [item["filename"] for item in first] == ["a.xlsx"]
    again, revision_again = build_ticket_manifest(
        group / "subtasks" / "t1", ticket_id="t1", group_dir=group, subtask_name="t1")
    assert revision_again == 1 and again[0]["input_revision"] == 1
    scoped, _scoped_revision = build_ticket_manifest(
        group / "subtasks" / "t2", ticket_id="t2", group_dir=group, subtask_name="t2")
    assert sorted(item["filename"] for item in scoped) == ["b.xlsx", "body.html"]
    (group / "attachments" / "a.xlsx").write_bytes(b"workbook-a-v2")
    changed, bumped = build_ticket_manifest(
        group / "subtasks" / "t1", ticket_id="t1", group_dir=group, subtask_name="t1")
    assert bumped == 2 and changed[0]["input_revision"] == 2
    assert changed[0]["sha256"] != first[0]["sha256"]

    single = build_group(root, name="mail-single", workbooks=[("only.xlsx", b"one")],
                          body="<p>OWN-BODY</p>")
    entries, single_revision = build_ticket_manifest(
        single / "subtasks" / "t1", ticket_id="only", group_dir=single, subtask_name="t1")
    assert single_revision == 1
    assert sorted(item["filename"] for item in entries) == ["body.html", "only.xlsx"]


def test_mail_rearrival_is_deduped_against_the_archive_index(tmp_path):
    root = tmp_path / "root"
    box = mailbox()
    collect_mail(mail_config(), box, root)
    box.add_raw(make_eml("Shipment notice", message_id="<orig@test>",
                         attachments=[("a.xlsx", b"workbook-a")]))
    group = collect_mail(mail_config(), box, root)["staged"][0]
    archive.archive_task(root, group.name, {
        "kind": "mail",
        "tickets": [],
        "source_id": "orig@test",
        "subject": "Shipment notice",
    })
    state = _cursor(root)
    state[f"{MONITOR}|INBOX"]["last_uid"] = 0
    _dump(root / "mail-state.json", state)
    follow = collect_mail(mail_config(), box, root)
    assert follow["staged"] == []
    assert active_mail_groups(root) == []
    assert (root / "archive" / group.name).is_dir()


def test_local_rearrival_is_deduped_against_the_archive_index(tmp_path):
    root = tmp_path / "root"
    watch = tmp_path / "watch"
    _write(watch / "drop.xlsx", b"same-bytes")
    staged = collect_local(watch, root)
    assert len(staged) == 1
    ticket = staged[0]
    assert events.read(ticket)[0]["type"] == "local_staged"
    archive.archive_task(root, ticket.name, {
        "kind": "local", "tickets": [], "source_id": ticket.name})
    (root / "local-state.json").unlink()
    assert collect_local(watch, root) == []
    assert not (root / ticket.name).exists()
    assert (root / "archive" / ticket.name).is_dir()
    assert events.read(root / "archive" / ticket.name)[0]["type"] == "local_staged"


def test_collect_feishu_reuses_sync_group(monkeypatch, tmp_path):
    seen = {}

    def sync(client, root, since_fallback=None):
        seen["client"] = client
        seen["root"] = root
        seen["since"] = since_fallback
        return [{"message_id": "om_1"}], [("om_1", tmp_path / "om_1")]

    monkeypatch.setattr(feishu, "sync_group", sync)
    messages, staged = collect_feishu("client-double", tmp_path, since_fallback="2026-12-01")
    assert messages == [{"message_id": "om_1"}]
    assert staged == [("om_1", tmp_path / "om_1")]
    assert seen == {"client": "client-double", "root": tmp_path, "since": "2026-12-01"}


# --- feishu / local delivery ----------------------------------------------


def test_unverified_feishu_target_parks_without_send_or_archive(tmp_path):
    root = tmp_path / "root"
    ticket = _ready_single(root, "om_park")
    client = PersonalFeishu()
    policy = V2DeliveryPolicy(
        fixed_mail_recipient=OPERATOR,
        allowed_feishu_targets=("ou_operator",),
        feishu_delivery_target="ou_stranger",
        sending_enabled=True,
        dry_run=False,
    )
    parked = deliver_single_ticket(
        ticket, policy, feishu_delivery_client=client, root=root)
    assert parked["status"] == "parked" and parked["code"] == "SEND_TARGET_UNVERIFIED"
    assert parked["sent"] is False and client.files == []
    assert not (root / "archive" / ticket.name).exists()
    receipts = json.loads((ticket / "output" / "delivery.json").read_text(encoding="utf-8"))
    assert receipts["parked"]["code"] == "SEND_TARGET_UNVERIFIED"


def test_feishu_delivery_is_idempotent_by_sha256_and_group_stays_text_only(tmp_path):
    root = tmp_path / "root"
    ticket = _ready_single(root, "om_file")
    client = PersonalFeishu()
    group = TextOnlyGroup()
    policy = V2DeliveryPolicy(
        fixed_mail_recipient=None,
        allowed_feishu_targets=("ou_operator",),
        feishu_delivery_target="ou_operator",
        sending_enabled=True,
        dry_run=False,
    )
    sent = deliver_single_ticket(
        ticket, policy, feishu_delivery_client=client, feishu_group_client=group, root=root)
    assert sent["sent"] is True and sent["auto_archived"] is True
    assert len(client.files) == 1 and client.files[0]["target"] == "ou_operator"
    assert group.texts and "授权的个人目标" in group.texts[0][1]["text"]
    archived = root / "archive" / ticket.name
    second = deliver_single_ticket(
        archived, policy, feishu_delivery_client=client, feishu_group_client=group, root=root)
    assert second["sent"] is False and second["idempotent"] is True
    assert len(client.files) == 1
    receipts = json.loads((archived / "output" / "delivery.json").read_text(encoding="utf-8"))
    sha = hashlib.sha256(b"feishu-artifact").hexdigest()
    assert sha in receipts and receipts["feishu"]["target"] == "ou_operator"


def test_feishu_dry_run_and_uncertain_receipt_never_upload_twice(tmp_path):
    root = tmp_path / "root"
    ticket = _ready_single(root, "om_uncertain")

    class TimeoutAfterUpload(PersonalFeishu):
        def send_file(self, path, *, request_id=None, target=None):
            super().send_file(path, request_id=request_id, target=target)
            raise TimeoutError("simulated timeout after provider accepted upload")

    client = TimeoutAfterUpload()
    options = dict(fixed_mail_recipient=None, allowed_feishu_targets=("ou_operator",),
                   feishu_delivery_target="ou_operator", sending_enabled=True)
    dry = deliver_single_ticket(
        ticket, V2DeliveryPolicy(**options), feishu_delivery_client=client, root=root,
    )
    assert dry["status"] == "send_disabled"
    assert not client.files
    policy = V2DeliveryPolicy(**options, dry_run=False)
    for _ in range(2):
        pending = deliver_single_ticket(ticket, policy, feishu_delivery_client=client, root=root)
        assert pending["status"] == "send_unknown"
    assert len(client.files) == 1
    assert ticket.is_dir()


# --- archive recovery ------------------------------------------------------


def test_interrupted_archive_rolls_forward(tmp_path):
    root = tmp_path / "root"
    _write(root / "ticket-a" / "done.json", b"{}")
    _marker(root, "ticket-a")
    resumed = recover_interrupted_archives(root)
    assert ("ticket-a", "archived") in resumed
    assert (root / "archive" / "ticket-a" / "done.json").is_file()
    assert not (root / "ticket-a").exists()
    assert not (root / "archive" / "_inflight" / "ticket-a.json").exists()
    assert "ticket-a" in (root / "archive" / "index.jsonl").read_text(encoding="utf-8")


def test_locked_ticket_does_not_block_other_archive_recovery(tmp_path):
    root = tmp_path / "root"
    _write(root / "ticket-held" / "done.json", b"held")
    _write(root / "ticket-free" / "done.json", b"free")
    _marker(root, "ticket-held")
    _marker(root, "ticket-free")
    with ops.task_lock(root, "ticket-held"):
        resumed = dict(recover_interrupted_archives(root))
    assert resumed["ticket-held"] == "conflict"
    assert resumed["ticket-free"] == "archived"
    assert (root / "archive" / "_inflight" / "ticket-held.json").is_file()
    assert (root / "ticket-held" / "done.json").is_file()
    assert (root / "archive" / "ticket-free" / "done.json").read_bytes() == b"free"


def test_oserror_on_one_ticket_keeps_its_marker(monkeypatch, tmp_path):
    root = tmp_path / "root"
    _write(root / "ticket-busy" / "done.json", b"busy")
    _write(root / "ticket-ok" / "done.json", b"ok")
    _marker(root, "ticket-busy")
    _marker(root, "ticket-ok")
    real = archive._archive_locked

    def flaky(task_root, task_name, summary):
        if task_name == "ticket-busy":
            raise OSError("file in use")
        return real(task_root, task_name, summary)

    monkeypatch.setattr(archive, "_archive_locked", flaky)
    resumed = dict(recover_interrupted_archives(root))
    assert resumed["ticket-busy"].startswith("retry_later:")
    assert resumed["ticket-ok"] == "archived"
    assert (root / "archive" / "_inflight" / "ticket-busy.json").is_file()
    assert (root / "ticket-busy").is_dir()
    assert (root / "archive" / "ticket-ok").is_dir()


def test_idle_recovery_does_not_traverse_historical_archive_dirs(monkeypatch, tmp_path):
    root = tmp_path / "root"
    historical = root / "archive" / "historical" / "nested" / "deeper"
    historical.mkdir(parents=True)
    (historical / "old.txt").write_text("already archived", encoding="utf-8")
    _write(root / "ticket-new" / "done.json", b"new")
    _marker(root, "ticket-new")
    calls = []
    original = Path.rglob

    def tracking(self, pattern):
        calls.append((str(self), pattern))
        return original(self, pattern)

    monkeypatch.setattr(Path, "rglob", tracking)
    resumed = dict(recover_interrupted_archives(root))
    assert resumed["ticket-new"] == "archived"
    assert calls == []
    assert (historical / "old.txt").is_file()


# --- synthetic Windows channel failures (no network, no production) -------


def test_mail_scan_reset_leaves_the_uid_watermark(tmp_path):
    root = tmp_path / "root"
    key = f"{MONITOR}|INBOX"
    _dump(root / "mail-state.json", {
        key: {"last_uid": 7, "uid_validity": 3, "first_scan_completed": True},
    })

    class DroppedGateway:
        def scan(self, account, folder, last_uid=None, uid_validity=None):
            raise ConnectionResetError("simulated nic drop")

    with pytest.raises(ConnectionResetError):
        collect_mail(mail_config(), DroppedGateway(), root)
    assert _cursor(root)[key]["last_uid"] == 7


def test_feishu_history_timeout_does_not_write_a_cursor(tmp_path):
    class TimingOut:
        chat_id = "oc_p3_test"

        def history(self, start_time):
            raise TimeoutError("history timed out")

    with pytest.raises(TimeoutError):
        collect_feishu(TimingOut(), tmp_path)
    assert not (tmp_path / "feishu-cursor.json").exists()


def test_local_sharing_violation_retries_without_recording_the_fingerprint(monkeypatch, tmp_path):
    root = tmp_path / "root"
    watch = tmp_path / "watch"
    _write(watch / "free.xlsx", b"free-bytes")
    _write(watch / "open.xlsx", b"open-bytes")
    real = localintake.shutil.copyfile

    def sharing_violation(src, dst, *args, **kwargs):
        if Path(src).name == "open.xlsx":
            error = PermissionError(13, "The process cannot access the file")
            error.winerror = 32
            raise error
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(localintake.shutil, "copyfile", sharing_violation)
    with pytest.raises(PermissionError):
        collect_local(watch, root)
    assert json.loads((root / "local-state.json").read_text(encoding="utf-8"))["files"] == {}
    monkeypatch.setattr(localintake.shutil, "copyfile", real)
    collect_local(watch, root)
    free = list(root.glob("local-*/input/free.xlsx"))
    opened = list(root.glob("local-*/input/open.xlsx"))
    assert len(free) == 1 and free[0].read_bytes() == b"free-bytes"
    assert len(opened) == 1 and opened[0].read_bytes() == b"open-bytes"
    state = json.loads((root / "local-state.json").read_text(encoding="utf-8"))
    assert len(state["files"]) == 2


def test_smtp_reset_keeps_the_sending_marker_and_does_not_resend(tmp_path):
    root = tmp_path / "root"
    group = build_group(root)
    seal_subtask(group, "t1", identity="BEE-1", artifact=b"ledger-bytes")

    class ResetGateway:
        def __init__(self):
            self.account = MONITOR
            self.sent_folder = "Sent"
            self.sends = 0

        def find_sent(self, account, sent_folder, message_id):
            return None

        def send(self, message, *, from_address):
            self.sends += 1
            raise ConnectionResetError("simulated nic drop")

    gateway = ResetGateway()
    with pytest.raises(ConnectionResetError):
        deliver(group, live_policy(), gateway, root=root)
    receipts = json.loads((group / "delivery.json").read_text(encoding="utf-8"))
    assert "sending" in receipts
    second = deliver(group, live_policy(), gateway, root=root)
    assert second["code"] == "SEND_UNKNOWN"
    assert gateway.sends == 1


def test_feishu_sharing_violation_does_not_upload_twice(tmp_path):
    root = tmp_path / "root"
    ticket = _ready_single(root, "om_locked")

    class LockedFeishu(PersonalFeishu):
        def send_file(self, path, request_id=None, target=None):
            self.files.append({"path": path, "request_id": request_id, "target": target})
            error = PermissionError(13, "The process cannot access the file")
            error.winerror = 32
            raise error

    client = LockedFeishu()
    policy = V2DeliveryPolicy(
        fixed_mail_recipient=None,
        allowed_feishu_targets=("ou_operator",),
        feishu_delivery_target="ou_operator",
        sending_enabled=True,
        dry_run=False,
    )
    first = deliver_single_ticket(ticket, policy, feishu_delivery_client=client, root=root)
    assert first["status"] == "send_unknown"
    assert len(client.files) == 1
    second = deliver_single_ticket(ticket, policy, feishu_delivery_client=client, root=root)
    assert second["status"] == "send_unknown"
    assert len(client.files) == 1
