import json
from types import SimpleNamespace

from cater.app.mail.gateway import build_outbound_email
from cater.lite.deliver import deliver
from cater.lite.feishu import confirm_difference


class TestGroup:
    __test__ = False
    chat_id = "oc_test"

    def __init__(self):
        self.messages = []
        self.files = []

    def send(self, kind, content, *, request_id):
        self.messages.append((kind, content, request_id))
        return "om_question"

    def history(self, start_time):
        for group, parent in (("oc_wrong", "om_question"),
                              (self.chat_id, "om_wrong"), (self.chat_id, "om_question")):
            yield dict(chat_id=group, parent_id=parent, msg_type="text",
                       message_id=f"om_reply_{parent}_{group}",
                       sender={"sender_type": "user"},
                       mentions=[{"key": "@_user_1"}],
                       body={"content": json.dumps({"text": "@_user_1 确认"})})

    def send_file(self, path, *, request_id):
        self.files.append((path, request_id))
        return "om_file"


def test_confirm_and_deliver_with_thread_headers(tmp_path):
    group = TestGroup()
    pending = dict(ticket="QM30", currency="USD", final_total="8289.96",
                   invoice_total="8289.14", difference="0.82")
    journal = tmp_path / "question.json"
    confirmation = confirm_difference(group, pending, journal, timeout=1)
    assert confirmation["reply_id"] == "om_reply_om_question_oc_test"
    assert confirm_difference(group, pending, journal, timeout=1) == confirmation
    assert len(group.messages) == 1

    path = tmp_path / "table.xlsx"
    path.write_bytes(b"fixture")
    original = tmp_path / "original.eml"
    original.write_text("From: test@example.com\nSubject: QM30 test\n"
                        "Message-ID: <original@example.com>\nReferences: <earlier@example.com>\n\nTest")
    result = {"status": "ready", "artifacts": [
        {"path": str(path), "filename": path.name, "sha256": "fixture"}]}
    sent = []

    def send(message, *, from_address):
        sent.append(build_outbound_email(message, from_address=from_address))
        return SimpleNamespace(accepted_at="test-time")

    options = dict(task_id="QM30", feishu=group, original=original,
                   mail=SimpleNamespace(send=send), from_address="bot@example.com")
    receipts = tmp_path / "delivery.json"
    deliver(result, receipts, **options)
    deliver(result, receipts, **options)
    assert len(group.files) == len(sent) == 1
    assert sent[0]["In-Reply-To"] == "<original@example.com>"
    assert sent[0]["References"] == "<earlier@example.com> <original@example.com>"
    assert next(sent[0].iter_attachments()).get_filename() == path.name


def test_feishu_only_delivery_and_unchecked_result(tmp_path):
    import pytest

    group = TestGroup()
    receipts = tmp_path / "delivery.json"
    with pytest.raises(ValueError, match="通过核验"):
        deliver({"status": "waiting_input", "artifacts": []}, receipts,
                task_id="QM30", feishu=group)
    assert not group.files
    artifact = {"path": str(tmp_path / "result.xlsx"), "filename": "result.xlsx", "sha256": "test"}
    result = deliver({"status": "ready", "artifacts": [artifact]}, receipts,
                     task_id="QM30", feishu=group)
    assert result["mail"] == "飞书来件，无原邮件"
    assert len(group.files) == 1


def test_intake_downloads_one_quoted_user_attachment(tmp_path):
    from cater.lite.feishu import intake_tasks

    def item(mid, kind, content, **extra):
        return dict(message_id=mid, chat_id="oc_test", msg_type=kind,
                    sender={"sender_type": "user"},
                    body={"content": json.dumps(content)}, **extra)

    messages = [
        item("om_input", "file", {"file_name": "source.xlsx", "file_key": "file_test"}),
        item("om_reply", "text", {"text": "CATER 建单"}, parent_id="om_input"),
        item("om_other", "file", {"file_name": "other.xlsx", "file_key": "unused"}),
    ]
    requests = []

    def download(message_id, key):
        requests.append((message_id, key))
        return b"workbook"

    group = SimpleNamespace(chat_id="oc_test", history=lambda _: messages,
                            download_attachment=download)
    [(directory, source)] = list(intake_tasks(group, 0, tmp_path))
    assert source.read_bytes() == b"workbook"
    assert list(intake_tasks(group, 0, tmp_path)) == [(directory, source)]
    assert requests == [("om_input", "file_test")]
