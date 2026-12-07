"""Offline doubles for the phase-two scenarios 2A/2B/2C.

Covers monitored-mailbox intake with original MIME retention, watermark and
rescan dedup, per-ticket Feishu answers without cross-ticket pollution,
direct output when the original states one clear destination, merged
single-thread replies for multi-ticket mail, and uncertain SMTP recovery.
No network, Feishu or SMTP access is used.
"""
import json
import sys
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace

import pytest

from cater.app.config import AllowlistConfig, MailConfig, SendingConfig
from cater.app.errors import SendUnknownError
from cater.app.mail.gateway import RawMessage, ScanResult
from cater.core.api import import_machine_reference
from cater.lite.cli import run_local
from cater.lite.destination import derive_destination
from cater.lite.feishu import (AwaitingAnswer, ask_business_question,
                               confirm_difference, ticket_ask)
from cater.lite.localintake import pending_tasks, stage_local
from cater.lite.mailintake import run_cycle, stage_message

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "golden"))
from lite_baseline import cells  # noqa: E402

MONITOR = "monitor@test.example"
SENDER = "junjie@test.example"
DATABASE = next(Path("database").glob("*.xlsx"))
REFS = {"machines": import_machine_reference(str(DATABASE))}
M2_WORKBOOK = next(Path("input/邮件研究").glob("*/1433/*CQLMIT261026M-2--*.xlsx"))
BODY_1433 = next(Path("input/邮件研究").glob("*/1433/body_4.html"))
QM30 = next(p for p in Path("input/邮件研究").glob("*/1435/*_QM30_*.xlsx")
            if not p.name.startswith((".~", "~$")))
QM35 = next(p for p in Path("input/邮件研究").glob("*/1435/*_QM35_*.xlsx")
            if not p.name.startswith((".~", "~$")))


def config(*, sending=None):
    return SimpleNamespace(
        mail=MailConfig(account=MONITOR, imap_host="imap.test", smtp_host="smtp.test",
                        sent_folder="Sent"),
        allowlist=AllowlistConfig(mode="test", test=(SENDER,)),
        sending=sending or SendingConfig(enabled=True, dry_run=False))


class FakeMailbox:
    """IMAP+SMTP double following the gateway protocol."""

    def __init__(self):
        self.messages = []          # raw bytes, UID = index + 1
        self.uid_validity = 1
        self.sent = []
        self.send_attempts = 0
        self.sent_folder_ids = set()
        self.fail_next_send = None

    def scan(self, account, folder, *, last_uid, uid_validity, include_history=False):
        if last_uid is None and not include_history:
            return ScanResult(messages=[], uid_validity=self.uid_validity,
                              last_uid=len(self.messages), first_scan=True)
        start = 1 if (last_uid is None or uid_validity != self.uid_validity) else last_uid + 1
        found = [RawMessage(account=account, folder=folder, uid_validity=self.uid_validity,
                            uid=uid, raw=raw, size=len(raw))
                 for uid, raw in enumerate(self.messages, 1) if uid >= start]
        return ScanResult(messages=found, uid_validity=self.uid_validity,
                          last_uid=len(self.messages))

    def send(self, message, *, from_address):
        self.send_attempts += 1
        if self.fail_next_send:
            error, self.fail_next_send = self.fail_next_send, None
            raise error
        self.sent.append(message)
        return SimpleNamespace(accepted_at="2026-12-07T00:00:00+00:00")

    def find_sent(self, account, sent_folder, message_id):
        header = message_id if message_id.startswith("<") else f"<{message_id}>"
        return (header in self.sent_folder_ids
                or any(item.message_id == message_id for item in self.sent))


class FakeGroup:
    """Feishu test-group double recording questions and scripted replies."""

    chat_id = "oc_test"

    def __init__(self):
        self.questions = []   # (question_id, message_id, text)
        self.replies = []

    def send(self, kind, content, *, request_id=None):
        message_id = f"om_q{len(self.questions) + 1}"
        self.questions.append((request_id, message_id, content.get("text", "")))
        return message_id

    def history(self, start_time):
        return iter(list(self.replies))

    def reply(self, text, *, parent_id=None):
        self.replies.append(dict(
            chat_id=self.chat_id, msg_type="text", deleted=False,
            message_id=f"om_r{len(self.replies) + 1}", parent_id=parent_id,
            sender={"sender_type": "user"}, mentions=[],
            body={"content": json.dumps({"text": text}, ensure_ascii=False)}))


def make_eml(subject, *, html="<p>见附件。</p>", text="见附件。", attachments=(),
             message_id="<m@test>", sender=SENDER):
    message = EmailMessage()
    message["From"] = sender
    message["To"] = MONITOR
    message["Subject"] = subject
    message["Message-ID"] = message_id
    message.set_content(text)
    message.add_alternative(html, subtype="html")
    for name, data in attachments:
        message.add_attachment(data, maintype="application",
                               subtype="octet-stream", filename=name)
    return message.as_bytes()


def cycle(mailbox, group, root, *, cfg=None, **kwargs):
    options = dict(complete=None, references=REFS, from_address=MONITOR)
    options.update(kwargs)
    return run_cycle(cfg or config(), mailbox, group, root, **options)


# --- 目的国推导 -----------------------------------------------------------------


def test_destination_from_real_tanzania_sample():
    from email import policy
    from email.parser import BytesParser
    from bs4 import BeautifulSoup

    path = next(Path("input/new_test").glob("*ATL2611039H*.eml"))
    message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    body = message.get_body(preferencelist=("html",))
    text = BeautifulSoup(body.get_content(), "lxml").get_text(" ", strip=True) if body else ""
    result = derive_destination(str(message.get("Subject") or ""), text)
    assert result["alpha3"] == "TZA" and result["name"] == "坦桑尼亚"
    assert {item["rule"] for item in result["evidence"]} >= {"subject_leading", "route"}
    assert result["confirmation_needed"] is True  # 仅主题/航线弱证据，须业务确认


def test_destination_conflict_and_missing_ask_instead():
    conflict = derive_destination("目的国：肯尼亚 整机 from China to TZ", "")
    assert "conflict" in conflict
    assert {item["alpha3"] for item in conflict["conflict"]} == {"KEN", "TZA"}
    assert derive_destination("QM35 配件发票", "见附件。") is None
    labelled = derive_destination("发货通知", "Destination: Tanzania")
    assert labelled["alpha3"] == "TZA"
    assert labelled["confirmation_needed"] is False  # 正文明确标注，无需确认


def test_machine_recipe_direct_output_with_derived_destination(tmp_path):
    destination = {"alpha3": "KAZ", "name": "哈萨克斯坦",
                   "evidence": [{"rule": "subject_leading", "text": "哈萨克斯坦",
                                 "alpha3": "KAZ", "source": "subject"}]}

    def forbidden_ask(question):
        raise AssertionError("目的国明确时不应再询问")

    result = run_local([M2_WORKBOOK, BODY_1433], tmp_path, None, references=REFS,
                       ask=forbidden_ask, destination=destination)
    assert result["status"] == "ready", result["issues"]
    assert result["destination"]["alpha3"] == "KAZ"  # 来源随结果保留
    golden = next(Path("output/整机").glob("Agent最小测试*/CQLMIT261026M-2"))
    for artifact in result["artifacts"]:
        assert cells(artifact["path"]) == cells(golden / artifact["filename"],
                                                read_only=False)


# --- 票内飞书问答 ---------------------------------------------------------------


def test_per_ticket_answers_never_leak_across_tickets(tmp_path):
    group = FakeGroup()
    ask1 = ticket_ask(group, tmp_path / "t1" / "answers.json", "a.xlsx")
    ask2 = ticket_ask(group, tmp_path / "t2" / "answers.json", "b.xlsx")
    with pytest.raises(AwaitingAnswer):
        ask1("请确认本票目的国。")
    with pytest.raises(AwaitingAnswer):
        ask2("请确认本票目的国。")
    assert len(group.questions) == 2  # 每票各发一次问题
    qid1 = group.questions[0][0]
    group.reply(f"{qid1} TZA 坦桑尼亚")
    assert ask1("请确认本票目的国。") == "TZA 坦桑尼亚"
    with pytest.raises(AwaitingAnswer):
        ask2("请确认本票目的国。")  # 他票答复不串票
    assert len(group.questions) == 2  # 重问不重复发


def test_quoted_reply_and_restart_recovery(tmp_path):
    group = FakeGroup()
    journal = tmp_path / "answers.json"
    with pytest.raises(AwaitingAnswer):
        ticket_ask(group, journal, "a.xlsx")("请确认本票目的国。")
    _, message_id, _ = group.questions[0]
    group.reply("KAZ 哈萨克斯坦", parent_id=message_id)
    # 模拟重启：新进程只凭票内 journal 恢复同一问题
    assert ticket_ask(group, journal, "a.xlsx")("请确认本票目的国。") == "KAZ 哈萨克斯坦"
    assert len(group.questions) == 1


def test_reworded_question_reuses_outstanding_entry(tmp_path):
    group = FakeGroup()
    ask = ticket_ask(group, tmp_path / "answers.json", "a.xlsx")
    with pytest.raises(AwaitingAnswer):
        ask("请确认本票目的国。")
    with pytest.raises(AwaitingAnswer):
        ask("请问本票的目的国是哪个国家？")  # 模型换措辞重问同一疑问
    assert len(group.questions) == 1  # 未答复期间不向群里重复发
    group.reply(f"{group.questions[0][0]} TZA 坦桑尼亚")
    assert ask("请问本票的目的国是哪个国家？") == "TZA 坦桑尼亚"
    assert len(group.questions) == 1


def test_confirm_difference_timeout_zero_is_nonblocking(tmp_path):
    group = FakeGroup()
    pending = dict(ticket="QM35", currency="USD", final_total="6914.00",
                   invoice_total="6913.95", difference="0.05")
    journal = tmp_path / "question.json"
    assert confirm_difference(group, pending, journal, timeout=0) is None
    assert len(group.questions) == 1
    group.reply(f"{group.questions[0][0]} 确认")
    confirmation = confirm_difference(group, pending, journal, timeout=0)
    assert confirmation["type"] == "invoice_difference_confirmed"
    assert len(group.questions) == 1


# --- 邮箱收件：水位、去重、允许名单 --------------------------------------------


def test_first_poll_only_sets_watermark_and_allowlist_filters(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    mailbox.messages.append(make_eml("历史邮件", message_id="<old@test>"))
    assert cycle(mailbox, group, root) == []  # 首次只建立水位，不处理历史
    assert not [d for d in root.glob("mail-*") if d.is_dir()]
    mailbox.messages.append(make_eml("陌生来信", message_id="<x@evil>",
                                     sender="stranger@evil.example"))
    assert cycle(mailbox, group, root) == []  # 允许名单外来信不建任务
    assert not [d for d in root.glob("mail-*") if d.is_dir()]


def test_rescan_and_uidvalidity_change_do_not_duplicate(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    mailbox.messages.append(make_eml("目的国：阿联酋 QM35", message_id="<dup@test>",
                                     attachments=[(QM35.name, QM35.read_bytes())]))
    mailbox.uid_validity = 2  # UIDVALIDITY 变化触发整箱重扫
    first = cycle(mailbox, group, root)
    second = cycle(mailbox, group, root)
    assert len([d for d in root.glob("mail-*") if d.is_dir()]) == 1
    assert first[0]["task"] == second[0]["task"]


def test_stage_keeps_original_mime_and_splits_subtasks(tmp_path):
    mailbox = FakeMailbox()
    root = tmp_path / "intake"
    raw = make_eml("两票", message_id="<multi@test>",
                   attachments=[(QM30.name, QM30.read_bytes()),
                                (QM35.name, QM35.read_bytes()),
                                ("说明.pdf", b"pdf")])
    cycle(mailbox, FakeGroup(), root)
    mailbox.messages.append(raw)
    cycle(mailbox, FakeGroup(), root)
    group_dir = next(d for d in root.glob("mail-*") if d.is_dir())
    assert (group_dir / "original.eml").read_bytes() == raw  # 原始 MIME 留档
    group = json.loads((group_dir / "group.json").read_text(encoding="utf-8"))
    assert group["workbooks"] == [QM30.name, QM35.name]
    assert group["skipped_attachments"] == ["说明.pdf"]
    assert sorted(p.name for p in (group_dir / "subtasks").iterdir()) == ["t1", "t2"]


# --- 2A：目的国明确的整机邮件直接出表 -------------------------------------------


def test_2a_machine_mail_with_clear_destination_delivers_without_questions(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    raw = make_eml("哈萨克斯坦 CQLMIT261026M-2 from China to KZ",
                   html=BODY_1433.read_text(encoding="utf-8").replace(
                       "</body>", "<p>目的国：哈萨克斯坦</p></body>"),
                   text="目的国：哈萨克斯坦",
                   attachments=[(M2_WORKBOOK.name, M2_WORKBOOK.read_bytes())],
                   message_id="<2a@test>")
    mailbox.messages.append(raw)
    results = cycle(mailbox, group, root)
    assert len(results) == 1 and results[0]["status"] == "ready", results
    assert group.questions == []  # 无需飞书确认或终端输入
    assert len(mailbox.sent) == 1
    reply = mailbox.sent[0]
    assert reply.in_reply_to == "<2a@test>" and reply.recipient == SENDER
    assert len(reply.attachments) == 2  # 两张整机表随原线程回复
    group_dir = root / results[0]["task"]
    assert (group_dir / "original.eml").read_bytes() == raw
    staged = json.loads((group_dir / "group.json").read_text(encoding="utf-8"))
    assert staged["mail_destination"]["alpha3"] == "KAZ"
    subtask = json.loads((group_dir / "subtasks" / "t1" / "subtask.json")
                         .read_text(encoding="utf-8"))
    assert subtask["destination"]["alpha3"] == "KAZ"
    assert subtask["destination"]["evidence"]  # 目的国来源可审计
    assert subtask["destination_conflict"] is None
    again = cycle(mailbox, group, root)
    assert again[0]["status"] == "ready" and len(mailbox.sent) == 1  # 重扫不重发


def test_2a_subject_only_destination_needs_feishu_confirmation(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    mailbox.messages.append(make_eml("哈萨克斯坦 CQLMIT261026M-2 from China to KZ",
                                     html=BODY_1433.read_text(encoding="utf-8"),
                                     attachments=[(M2_WORKBOOK.name, M2_WORKBOOK.read_bytes())],
                                     message_id="<2a-weak@test>"))
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "waiting_input"
    assert [issue["code"] for issue in results[0]["issues"]] == ["AWAITING_ANSWER"]
    assert len(group.questions) == 1
    assert "初步识别为KAZ 哈萨克斯坦" in group.questions[0][2]
    assert mailbox.sent == []  # 确认前不出表也不回原线程

    cycle(mailbox, group, root)
    assert len(group.questions) == 1  # 未答复前不重复发问

    group.reply(f"{group.questions[0][0]} 确认")
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "ready", results
    assert len(mailbox.sent) == 1 and len(mailbox.sent[0].attachments) == 2
    subtask = json.loads((root / results[0]["task"] / "subtasks" / "t1" / "subtask.json")
                         .read_text(encoding="utf-8"))
    assert subtask["destination"]["alpha3"] == "KAZ"
    assert subtask["destination"]["confirmation_needed"] is True  # 弱证据来源留档


def test_2a_wrong_candidate_corrected_by_labelled_reply(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    mailbox.messages.append(make_eml("哈萨克斯坦 CQLMIT261026M-2 from China to KZ",
                                     html=BODY_1433.read_text(encoding="utf-8"),
                                     attachments=[(M2_WORKBOOK.name, M2_WORKBOOK.read_bytes())],
                                     message_id="<2a-fix@test>"))
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "waiting_input"

    group.reply(f"{group.questions[0][0]} 目的国：法国")  # 带标注的纠正写法
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "ready", results
    assert len(mailbox.sent) == 1
    group_dir = root / results[0]["task"]
    done = json.loads((group_dir / "subtasks" / "t1" / "done.json")
                      .read_text(encoding="utf-8"))
    assert done["destination"]["alpha3"] == "KAZ"  # 原件候选留档
    assert done["destination"]["confirmed_answer"] == "法国"  # 实际采用业务纠正


# --- 2B：目的国缺失走票内飞书问答，旧 answers.txt 无效 ---------------------------


def test_2b_missing_destination_asks_per_ticket_and_ignores_answers_txt(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    (root / "answers.txt").write_text("ARE 阿联酋\n", encoding="utf-8")  # 旧答复文件
    mailbox.messages.append(make_eml("QM35 配件资料", message_id="<2b@test>",
                                     attachments=[(QM35.name, QM35.read_bytes())]))
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "waiting_input"
    assert [issue["code"] for issue in results[0]["issues"]] == ["AWAITING_ANSWER"]
    assert len(group.questions) == 1  # 放置旧 answers.txt 也不能填值

    cycle(mailbox, group, root)
    assert len(group.questions) == 1  # 未答复前不重复发问，也不占住扫描

    qid_destination = group.questions[0][0]
    group.reply(f"{qid_destination} ARE 阿联酋")
    results = cycle(mailbox, group, root)
    assert [issue["code"] for issue in results[0]["issues"]] == ["INVOICE_DIFFERENCE"]
    assert len(group.questions) == 2  # 差额确认是第二个独立问题

    group.reply(f"{group.questions[1][0]} 确认")
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "ready", results
    assert len(mailbox.sent) == 1
    assert mailbox.sent[0].attachments[0].filename == "出口台账表体.xlsx"
    journal = json.loads(next(root.glob("mail-*/subtasks/t1/output/feishu-answers.json"))
                         .read_text(encoding="utf-8"))
    assert journal["entries"][0]["answer"]["answer"] == "ARE 阿联酋"  # 票内答复留档


# --- 2C：一封邮件多票，子票独立，齐备后合并一封回复 ------------------------------


def test_2c_multi_ticket_mail_waits_for_all_then_sends_one_reply(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    mailbox.messages.append(make_eml("QM30 与 QM35 配件资料", message_id="<2c@test>",
                                     attachments=[(QM30.name, QM30.read_bytes()),
                                                  (QM35.name, QM35.read_bytes())]))
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "waiting_input"
    assert len(group.questions) == 2  # 两票各自的目的国问题

    qid_t1 = group.questions[0][0]
    group.reply(f"{qid_t1} ARE 阿联酋")  # 只答复 t1
    results = cycle(mailbox, group, root)
    codes = {issue["code"] for issue in results[0]["issues"]}
    assert codes == {"INVOICE_DIFFERENCE", "AWAITING_ANSWER"}  # t1 差额、t2 目的国各自等待
    group_dir = root / results[0]["task"]
    journal_t2 = group_dir / "subtasks" / "t2" / "output" / "feishu-answers.json"
    entries = json.loads(journal_t2.read_text(encoding="utf-8"))["entries"]
    assert not entries[0].get("answer")  # t1 的答复没有污染 t2
    assert not mailbox.sent  # 未齐备不回复

    # 问题顺序：0=t1 目的国，1=t2 目的国，2=t1 差额
    group.reply(f"{group.questions[2][0]} 确认")       # t1 差额确认
    group.reply(f"{group.questions[1][0]} ARE 阿联酋")  # t2 目的国
    results = cycle(mailbox, group, root)
    assert [issue["code"] for issue in results[0]["issues"]] == ["INVOICE_DIFFERENCE"]
    assert len(mailbox.sent) == 0

    group.reply(f"{group.questions[3][0]} 确认")       # t2 差额确认
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "ready", results
    assert len(mailbox.sent) == 1  # 全部齐备后仅合并回复一封
    names = [attachment.filename for attachment in mailbox.sent[0].attachments]
    assert len(names) == 2 and len(set(names)) == 2
    assert all(name.endswith("出口台账表体.xlsx") for name in names)
    assert results[0]["tickets"] == sorted(set(results[0]["tickets"]))

    cycle(mailbox, group, root)
    assert len(mailbox.sent) == 1  # 重扫不产生重复投递


# --- SMTP 不确定状态恢复 --------------------------------------------------------


def ready_ticket(sources, output, complete, **kwargs):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    artifact = output / "出口台账表体.xlsx"
    artifact.write_bytes(b"workbook")
    return {"status": "ready", "issues": [], "business_identity": "TICKET-1",
            "artifacts": [{"path": str(artifact), "filename": artifact.name,
                           "sha256": "x"}]}


def deliver_setup(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    mailbox.messages.append(make_eml("目的国：阿联酋", message_id="<smtp@test>",
                                     attachments=[("t.xlsx", b"data")]))
    return mailbox, group, root


def test_send_unknown_recovers_from_sent_folder_without_resend(tmp_path):
    mailbox, group, root = deliver_setup(tmp_path)
    mailbox.fail_next_send = SendUnknownError("提交后连接中断")
    results = cycle(mailbox, group, root, run_ticket=ready_ticket)
    assert results[0]["status"] == "waiting_input"
    assert [issue["code"] for issue in results[0]["issues"]] == ["SEND_UNKNOWN"]
    receipts = json.loads(next(root.glob("mail-*/delivery.json")).read_text(encoding="utf-8"))
    message_id = receipts["mail_unknown"]["message_id"]

    mailbox.sent_folder_ids.add(message_id)  # 已在已发送文件夹中找到
    results = cycle(mailbox, group, root, run_ticket=ready_ticket)
    assert results[0]["status"] == "ready"
    assert mailbox.send_attempts == 1  # 未盲目补发
    receipts = json.loads(next(root.glob("mail-*/delivery.json")).read_text(encoding="utf-8"))
    assert receipts["mail"]["recovered"] == "sent-folder"


def test_send_unknown_never_auto_resends_and_needs_explicit_resend_ok(tmp_path):
    """Sent 查不到不代表未送达：保持未知，放置 resend.ok 才用同一 Message-ID 补发。"""
    mailbox, group, root = deliver_setup(tmp_path)
    mailbox.fail_next_send = SendUnknownError("提交后连接中断")
    cycle(mailbox, group, root, run_ticket=ready_ticket)
    receipts = json.loads(next(root.glob("mail-*/delivery.json")).read_text(encoding="utf-8"))
    unknown_id = receipts["mail_unknown"]["message_id"]

    results = cycle(mailbox, group, root, run_ticket=ready_ticket)
    assert results[0]["status"] == "waiting_input"
    assert [issue["code"] for issue in results[0]["issues"]] == ["SEND_UNKNOWN"]
    assert "resend.ok" in results[0]["issues"][0]["message"]
    assert mailbox.send_attempts == 1  # 禁止自动重复发送
    assert not mailbox.sent

    group_dir = next(d for d in root.glob("mail-*") if d.is_dir())
    (group_dir / "resend.ok").write_text("人工确认未送达，授权补发", encoding="utf-8")
    results = cycle(mailbox, group, root, run_ticket=ready_ticket)
    assert results[0]["status"] == "ready"
    assert mailbox.send_attempts == 2
    assert mailbox.sent[0].message_id == unknown_id  # 同一 Message-ID 补发，可被查重
    receipts = json.loads((group_dir / "delivery.json").read_text(encoding="utf-8"))
    assert "mail_unknown" not in receipts and "sending" not in receipts
    assert not (group_dir / "resend.ok").exists()  # 授权一次性使用


def test_resend_ok_consumed_before_smtp_even_when_resend_is_unknown(tmp_path):
    """人工授权补发再次 unknown：授权已在 SMTP 调用前消耗，重扫不再自动发。"""
    mailbox, group, root = deliver_setup(tmp_path)
    mailbox.fail_next_send = SendUnknownError("提交后连接中断")
    cycle(mailbox, group, root, run_ticket=ready_ticket)
    group_dir = next(d for d in root.glob("mail-*") if d.is_dir())
    (group_dir / "resend.ok").write_text("人工确认未送达，授权补发", encoding="utf-8")
    mailbox.fail_next_send = SendUnknownError("补发提交后连接又中断")

    results = cycle(mailbox, group, root, run_ticket=ready_ticket)
    assert [issue["code"] for issue in results[0]["issues"]] == ["SEND_UNKNOWN"]
    assert mailbox.send_attempts == 2
    assert not (group_dir / "resend.ok").exists()  # SMTP 调用前已消耗

    results = cycle(mailbox, group, root, run_ticket=ready_ticket)
    assert results[0]["status"] == "waiting_input"
    assert [issue["code"] for issue in results[0]["issues"]] == ["SEND_UNKNOWN"]
    assert mailbox.send_attempts == 2  # 重扫不再调用 send


def test_resend_ok_survives_disabled_sending_until_authorized(tmp_path):
    """发送开关未开时不消耗 resend.ok：授权保留到真正允许发送的那一轮。"""
    mailbox, group, root = deliver_setup(tmp_path)
    mailbox.fail_next_send = SendUnknownError("提交后连接中断")
    cycle(mailbox, group, root, run_ticket=ready_ticket)
    group_dir = next(d for d in root.glob("mail-*") if d.is_dir())
    (group_dir / "resend.ok").write_text("人工确认未送达，授权补发", encoding="utf-8")

    offline = config(sending=SendingConfig())  # dry_run=True, enabled=False
    results = cycle(mailbox, group, root, cfg=offline, run_ticket=ready_ticket)
    assert [issue["code"] for issue in results[0]["issues"]] == ["SEND_DISABLED"]
    assert (group_dir / "resend.ok").exists()  # 未消耗
    assert mailbox.send_attempts == 1

    results = cycle(mailbox, group, root, run_ticket=ready_ticket)  # 授权开启后补发
    assert results[0]["status"] == "ready"
    assert mailbox.send_attempts == 2
    assert not (group_dir / "resend.ok").exists()


def test_unknown_marker_mismatch_stays_pending_instead_of_sending_as_new(tmp_path):
    """已保存未知标记与当前 Message-ID 不同：保守待人工核验，不当新信自动发。"""
    mailbox, group, root = deliver_setup(tmp_path)
    mailbox.fail_next_send = SendUnknownError("提交后连接中断")
    cycle(mailbox, group, root, run_ticket=ready_ticket)
    receipts_path = next(root.glob("mail-*/delivery.json"))
    receipts = json.loads(receipts_path.read_text(encoding="utf-8"))
    receipts["mail_unknown"]["message_id"] = "<other@cater.local>"
    receipts_path.write_text(json.dumps(receipts, ensure_ascii=False), encoding="utf-8")

    results = cycle(mailbox, group, root, run_ticket=ready_ticket)
    assert results[0]["status"] == "waiting_input"
    assert [issue["code"] for issue in results[0]["issues"]] == ["SEND_UNKNOWN"]
    assert "不一致" in results[0]["issues"][0]["message"]
    assert mailbox.send_attempts == 1  # 未自动发送

    group_dir = next(d for d in root.glob("mail-*") if d.is_dir())
    (group_dir / "resend.ok").write_text("人工确认，授权发送当前回复", encoding="utf-8")
    results = cycle(mailbox, group, root, run_ticket=ready_ticket)
    assert results[0]["status"] == "ready"  # 显式授权后仍可推进
    assert mailbox.send_attempts == 2


def test_crash_after_smtp_accept_recovers_from_sent_folder(tmp_path):
    """SMTP 已接受、回执落盘前崩溃：凭 sending 标记查 Sent 恢复，不重发。"""
    mailbox, group, root = deliver_setup(tmp_path)

    class CrashAfterAccept(Exception):
        pass

    original_send = mailbox.send

    def crash_after_accept(message, *, from_address):
        original_send(message, from_address=from_address)  # SMTP 侧已接受
        raise CrashAfterAccept("回执落盘前进程崩溃")

    mailbox.send = crash_after_accept
    with pytest.raises(CrashAfterAccept):
        cycle(mailbox, group, root, run_ticket=ready_ticket)
    receipts = json.loads(next(root.glob("mail-*/delivery.json")).read_text(encoding="utf-8"))
    assert "sending" in receipts and "mail" not in receipts  # 可恢复的 sending 标记

    mailbox.send = original_send
    results = cycle(mailbox, group, root, run_ticket=ready_ticket)
    assert results[0]["status"] == "ready"
    assert mailbox.send_attempts == 1  # 查 Sent 命中即恢复，未重复发送
    receipts = json.loads(next(root.glob("mail-*/delivery.json")).read_text(encoding="utf-8"))
    assert receipts["mail"]["recovered"] == "sent-folder"
    assert "sending" not in receipts


def test_sending_requires_explicit_authorization(tmp_path):
    """仅存在 test.local.toml 不足以真发：sending 开关未开时停发且不写发送标记。"""
    mailbox, group, root = deliver_setup(tmp_path)
    offline = config(sending=SendingConfig())  # 出厂默认 dry_run=True, enabled=False
    results = cycle(mailbox, group, root, cfg=offline, run_ticket=ready_ticket)
    assert results[0]["status"] == "waiting_input"
    assert [issue["code"] for issue in results[0]["issues"]] == ["SEND_DISABLED"]
    assert mailbox.send_attempts == 0
    assert not list(root.glob("mail-*/delivery.json"))  # 未授权时不留 sending/unknown 标记

    results = cycle(mailbox, group, root, run_ticket=ready_ticket)  # 授权后同一组补发
    assert results[0]["status"] == "ready"
    assert mailbox.send_attempts == 1


# --- 按子票的目的国证据 ----------------------------------------------------------


def make_labelled_workbook(path, label):
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet["A1"] = label
    book.save(path)
    return path


def test_mail_level_destination_refused_for_multi_ticket_mail(tmp_path):
    """邮件级目的国证据无法分配时不套到多个子票；异国子票各用各的原件证据。"""
    from cater.app.mail.gateway import RawMessage

    root = tmp_path / "intake"
    root.mkdir()
    plain = make_labelled_workbook(tmp_path / "plain.xlsx", "品名 挖掘机配件")
    single = stage_message(RawMessage(account=MONITOR, folder="INBOX", uid_validity=1,
                                      uid=1, size=0, raw=make_eml(
                                          "目的国：阿联酋 配件",
                                          attachments=[("plain.xlsx", plain.read_bytes())],
                                          message_id="<single@test>")),
                           root, config())
    subtask = json.loads((single / "subtasks" / "t1" / "subtask.json")
                         .read_text(encoding="utf-8"))
    assert subtask["destination"]["alpha3"] == "ARE"  # 单票：邮件级证据归属该票

    tanzania = make_labelled_workbook(tmp_path / "tza.xlsx", "目的国：坦桑尼亚")
    kenya = make_labelled_workbook(tmp_path / "ken.xlsx", "Destination: Kenya")
    multi = stage_message(RawMessage(account=MONITOR, folder="INBOX", uid_validity=1,
                                     uid=2, size=0, raw=make_eml(
                                         "目的国：阿联酋 配件",
                                         attachments=[("tza.xlsx", tanzania.read_bytes()),
                                                      ("ken.xlsx", kenya.read_bytes()),
                                                      ("plain.xlsx", plain.read_bytes())],
                                         message_id="<multi-dest@test>")),
                          root, config())
    group = json.loads((multi / "group.json").read_text(encoding="utf-8"))
    assert group["mail_destination"]["alpha3"] == "ARE"  # 邮件级证据仍留档
    decisions = [json.loads((multi / "subtasks" / name / "subtask.json")
                            .read_text(encoding="utf-8"))
                 for name in ("t1", "t2", "t3")]
    assert decisions[0]["destination"]["alpha3"] == "TZA"  # 异国子票各用各的原件
    assert decisions[1]["destination"]["alpha3"] == "KEN"
    assert decisions[2]["destination"] is None  # 无本票证据：拒绝套用邮件的阿联酋
    assert all(record["destination_conflict"] is None for record in decisions)


def test_workbook_label_conflicting_with_subject_parks_for_answer(tmp_path):
    """跨源冲突（主题国 vs 本票工作簿标签）必须问，不得自动采用任一来源。"""
    from cater.app.mail.gateway import RawMessage

    root = tmp_path / "intake"
    root.mkdir()
    workbook = make_labelled_workbook(tmp_path / "wb.xlsx", "目的国：坦桑尼亚")
    group_dir = stage_message(RawMessage(
        account=MONITOR, folder="INBOX", uid_validity=1, uid=1, size=0,
        raw=make_eml("目的国：阿联酋 配件",
                     attachments=[("wb.xlsx", workbook.read_bytes())],
                     message_id="<conflict@test>")), root, config())
    record = json.loads((group_dir / "subtasks" / "t1" / "subtask.json")
                        .read_text(encoding="utf-8"))
    assert record["destination"] is None  # 冲突不直出
    conflict = {item["alpha3"] for item in record["destination_conflict"]}
    assert conflict == {"ARE", "TZA"}
    sources = {item["rule"] for item in record["destination_conflict"]}
    assert "workbook_label" in sources  # 冲突双方来源可定位


def test_workbook_label_agreeing_with_subject_delivers_directly(tmp_path):
    """本票工作簿标签与邮件证据一致时仍属 2A 明确直出。"""
    from cater.app.mail.gateway import RawMessage

    root = tmp_path / "intake"
    root.mkdir()
    workbook = make_labelled_workbook(tmp_path / "wb.xlsx", "目的国：坦桑尼亚")
    group_dir = stage_message(RawMessage(
        account=MONITOR, folder="INBOX", uid_validity=1, uid=1, size=0,
        raw=make_eml("坦桑尼亚 配件资料",
                     attachments=[("wb.xlsx", workbook.read_bytes())],
                     message_id="<agree@test>")), root, config())
    record = json.loads((group_dir / "subtasks" / "t1" / "subtask.json")
                        .read_text(encoding="utf-8"))
    assert record["destination"]["alpha3"] == "TZA"
    rules = {item["rule"] for item in record["destination"]["evidence"]}
    assert "workbook_label" in rules  # 本票原件证据在内


# --- 原子暂存与重扫 -------------------------------------------------------------


def test_staging_crash_rebuilds_atomically_on_rescan(tmp_path):
    """构建目录中途崩溃留下的 .part/半成品重扫时安全重建，进度不越过任务。"""
    import hashlib

    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    raw = make_eml("目的国：阿联酋 QM35", message_id="<crash-stage@test>",
                   attachments=[(QM35.name, QM35.read_bytes())])
    key = "mail-" + hashlib.sha256(b"crash-stage@test").hexdigest()[:16]  # parse_mail 去尖括号
    stale_part = root / f"{key}.part"
    (stale_part / "attachments").mkdir(parents=True)  # 上次崩溃的暂存
    (stale_part / "original.eml").write_bytes(b"partial")
    half = root / key
    half.mkdir()  # 旧版本留下的无 group.json 半成品
    (half / "junk.txt").write_text("x", encoding="utf-8")
    mailbox.messages.append(raw)

    results = cycle(mailbox, group, root)
    assert not stale_part.exists()  # 暂存已清理并原子落地
    group_dir = root / results[0]["task"]
    assert (group_dir / "group.json").exists()
    assert (group_dir / "original.eml").read_bytes() == raw
    assert not (group_dir / "junk.txt").exists()  # 半成品整体重建
    again = cycle(mailbox, group, root)  # 重扫幂等，不重建不报错
    assert again[0]["task"] == results[0]["task"]


def test_part_directory_is_never_processed(tmp_path):
    """暂存目录即便内容完整也不参与处理与状态扫描。"""
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    stray = root / "mail-zzz.part"
    stray.mkdir()
    (stray / "group.json").write_text("{}", encoding="utf-8")
    assert cycle(mailbox, group, root) == []


# --- 本地 input 收件 ------------------------------------------------------------


def test_local_intake_stages_by_fingerprint_and_dedups(tmp_path):
    watch = tmp_path / "drop"
    watch.mkdir()
    (watch / QM35.name).write_bytes(QM35.read_bytes())
    root = tmp_path / "intake"
    stage_local(watch, root)
    tasks = list(pending_tasks(root))
    assert len(tasks) == 1
    directory, sources = tasks[0]
    assert directory.name.startswith("local-")
    assert [path.name for path in sources] == [QM35.name]
    stage_local(watch, root)  # 重扫去重
    assert len([d for d in root.glob("local-*") if d.is_dir()]) == 1
    (directory / "done.json").write_text("{}", encoding="utf-8")
    assert list(pending_tasks(root)) == []  # 已完成任务不再处理


def test_mail_without_workbooks_is_not_staged(tmp_path):
    mailbox = FakeMailbox()
    root = tmp_path / "intake"
    cycle(mailbox, FakeGroup(), root)
    mailbox.messages.append(make_eml("普通咨询", message_id="<nowb@test>",
                                     attachments=[("说明.pdf", b"pdf")]))
    assert cycle(mailbox, FakeGroup(), root) == []
    assert not [d for d in root.glob("mail-*") if d.is_dir()]
    state = json.loads((root / "mail-state.json").read_text(encoding="utf-8"))
    assert next(iter(state.values()))["last_uid"] == 1  # 水位照常推进
