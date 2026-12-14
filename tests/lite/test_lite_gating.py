"""D2/D3: question identity, clarification rounds, corrections, gating and
the incremental group collector.

Fully synthetic doubles (scripted Feishu group and mailbox, tiny openpyxl
workbooks). No network, Feishu, SMTP or business originals.
"""
import json
import sys
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace

import pytest

from cater.app.config import AllowlistConfig, MailConfig, SendingConfig
from cater.app.mail.gateway import RawMessage, ScanResult
from cater.lite.cli import run_local
from cater.lite.feishu import (AwaitingAnswer, apply_replies, ask_business_question,
                               consume_corrections, distribute_replies, poll_group,
                               ticket_ask)
from cater.lite.mailintake import run_cycle
from cater.lite.wakeup import parked_result, ticket_wakeup

MONITOR = "monitor@test.example"
SENDER = "junjie@test.example"


class FakeGroup:
    """Feishu test-group double with create_time-ordered history."""

    chat_id = "oc_test"

    def __init__(self):
        self.questions = []   # (request_id, message_id, text)
        self.replies = []     # user text replies, oldest first
        self.clock = 1_700_000_000

    def send(self, kind, content, *, request_id=None):
        self.clock += 10
        message_id = f"om_q{len(self.questions) + 1}"
        self.questions.append((request_id, message_id, content.get("text", "")))
        return message_id

    def history(self, start_time):
        bot = [dict(chat_id=self.chat_id, msg_type="text", deleted=False,
                    message_id=mid, create_time=str(self.clock * 1000),
                    sender={"sender_type": "app"}, mentions=[],
                    body={"content": json.dumps({"text": text})})
               for _, mid, text in self.questions]
        return iter(sorted(bot + list(self.replies),
                           key=lambda m: int(m.get("create_time", "0"))))

    def reply(self, text, *, parent_id=None, create_time=None):
        self.clock += 10
        when = create_time if create_time is not None else self.clock
        self.replies.append(dict(
            chat_id=self.chat_id, msg_type="text", deleted=False,
            message_id=f"om_r{len(self.replies) + 1}", parent_id=parent_id,
            create_time=str(when * 1000),
            sender={"sender_type": "user", "id": "ou_business"}, mentions=[],
            body={"content": json.dumps({"text": text}, ensure_ascii=False)}))


class FakeMailbox:
    def __init__(self):
        self.messages = []
        self.uid_validity = 1
        self.sent = []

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
        self.sent.append(message)
        return SimpleNamespace(accepted_at="2026-12-08T00:00:00+00:00")

    def find_sent(self, account, sent_folder, message_id):
        return any(item.message_id == message_id for item in self.sent)


def config():
    return SimpleNamespace(
        mail=MailConfig(account=MONITOR, imap_host="imap.test", smtp_host="smtp.test",
                        sent_folder="Sent"),
        allowlist=AllowlistConfig(mode="test", test=(SENDER,)),
        sending=SendingConfig(enabled=True, dry_run=False))


def make_eml(subject, *, attachments=(), message_id="<m@test>", sender=SENDER,
             in_reply_to=None):
    message = EmailMessage()
    message["From"] = sender
    message["To"] = MONITOR
    message["Subject"] = subject
    message["Message-ID"] = message_id
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
    message.set_content("见附件。")
    for name, data in attachments:
        message.add_attachment(data, maintype="application",
                               subtype="octet-stream", filename=name)
    return message.as_bytes()


def make_workbook(path, label="合成票"):
    from openpyxl import Workbook

    book = Workbook()
    book.active["A1"] = label
    book.save(path)
    return path


def read_journal(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sync_replies(group, root):
    """Journal group replies into ticket files, as the unified collector does."""
    distribute_replies(group, root, list(group.history(0)))


# --- 澄清轮次（刚果用例） ---------------------------------------------------------


def test_clarification_after_answer_gets_new_linked_question(tmp_path):
    """「刚果」之后模型追问三字码：只新增一条带新编号、关联上一轮的澄清。"""
    group = FakeGroup()
    journal = tmp_path / "om_t1" / "output" / "feishu-answers.json"
    ask = ticket_ask(group, journal, "a.xlsx")
    with pytest.raises(AwaitingAnswer):
        ask("请确认本票目的国。")
    group.reply(f"{group.questions[0][0]} 刚果")
    sync_replies(group, tmp_path)
    assert ask("请确认本票目的国。") == "刚果"  # 原文重问复用原编号答复

    with pytest.raises(AwaitingAnswer):
        ask("刚果（布）COG 还是刚果（金）COD？请回复三字代码。")
    assert len(group.questions) == 2  # 只新增一条澄清
    state = read_journal(journal)
    first, second = state["entries"]
    assert second["previous"] == first["question_id"]
    assert second["round"] == first.get("round", 1) + 1
    assert first["answer"]["answer"] == "刚果" and not first["answer"].get("shared")
    assert first["answer"]["answerer"] == "ou_business"  # 答复人留档
    assert second["question_id"] in group.questions[1][2]

    group.reply("COG", parent_id=group.questions[1][1])  # 引用澄清答复
    sync_replies(group, tmp_path)
    assert ask("刚果（布）COG 还是刚果（金）COD？请回复三字代码。") == "COG"
    assert len(group.questions) == 2  # 没有更多新发问题


def test_repeated_same_answer_mutes_and_correction_wakes(tmp_path):
    """反复收到同样不完整的答复：停止群内提醒，看板保留问题；明确更正后唤醒。"""
    group = FakeGroup()
    journal = tmp_path / "om_t1" / "output" / "feishu-answers.json"
    ask = ticket_ask(group, journal, "a.xlsx")
    with pytest.raises(AwaitingAnswer):
        ask("目的国三字码？")
    group.reply("刚果", parent_id=group.questions[0][1])
    sync_replies(group, tmp_path)
    assert ask("目的国三字码？") == "刚果"

    with pytest.raises(AwaitingAnswer):  # 模型不满意，澄清一轮
        ask("请直接回复 COG 或 COD。")
    assert len(group.questions) == 2
    group.reply("刚果", parent_id=group.questions[1][1])  # 又答同样内容
    sync_replies(group, tmp_path)
    assert ask("请直接回复 COG 或 COD。") == "刚果"  # 原文重问仍给答复，但已定格
    state = read_journal(journal)
    assert state["entries"][1].get("muted") is True  # 重复答复已定格
    with pytest.raises(AwaitingAnswer):
        ask("请明确答复 COG 或 COD，谢谢。")
    assert len(group.questions) == 2  # 停止群内重复提醒

    # 更正：引用已答复的问题，保留旧答复，唤醒重验
    group.reply("更正 COD 刚果（金）", parent_id=group.questions[1][1])
    sync_replies(group, tmp_path)
    assert ask("请直接回复 COG 或 COD。") == "COD 刚果（金）"
    state = read_journal(journal)
    entry = state["entries"][1]
    assert entry["answer"]["answer"] == "刚果"  # 旧答复保留
    assert entry["corrections"][0]["answer"] == "COD 刚果（金）"
    assert entry["correction_pending"] is True
    assert consume_corrections(journal) is True  # 消费后重新核验
    assert consume_corrections(journal) is False


def test_muted_question_relief_answer_wakes_without_correction_prefix(tmp_path):
    """定格问题收到不同内容的新答复：按有效答复解围，自动从原对话继续。"""
    group = FakeGroup()
    journal = tmp_path / "om_t1" / "output" / "feishu-answers.json"
    ask = ticket_ask(group, journal, "a.xlsx")
    with pytest.raises(AwaitingAnswer):
        ask("目的国三字码？")
    group.reply("刚果", parent_id=group.questions[0][1])
    sync_replies(group, tmp_path)
    assert ask("目的国三字码？") == "刚果"
    with pytest.raises(AwaitingAnswer):
        ask("请直接回复 COG 或 COD。")
    group.reply("刚果", parent_id=group.questions[1][1])  # 同样内容：定格
    sync_replies(group, tmp_path)
    assert ask("请直接回复 COG 或 COD。") == "刚果"
    with pytest.raises(AwaitingAnswer):
        ask("请明确回复三字代码，谢谢。")
    assert len(group.questions) == 2

    group.reply("刚果", parent_id=group.questions[1][1])  # 重复旧答复：仍不解围
    sync_replies(group, tmp_path)
    with pytest.raises(AwaitingAnswer):
        ask("请明确回复三字代码，谢谢。")
    group.reply("COD 刚果（金）", parent_id=group.questions[1][1])  # 有效新答复
    sync_replies(group, tmp_path)
    assert ask("请直接回复 COG 或 COD。") == "COD 刚果（金）"
    entry = read_journal(journal)["entries"][1]
    assert entry["corrections"][0]["answer"] == "COD 刚果（金）"
    assert entry["correction_pending"] is True
    assert "muted" not in entry


def test_muted_ticket_stays_gated_by_question_anchor(tmp_path):
    """定格票的待答锚点是定格问题：不纠正不唤醒，更正/解围才唤醒。"""
    from cater.lite.feishu import open_question_id

    group = FakeGroup()
    journal = tmp_path / "om_t1" / "output" / "feishu-answers.json"
    ask = ticket_ask(group, journal, "a.xlsx")
    with pytest.raises(AwaitingAnswer):
        ask("目的国三字码？")
    group.reply("刚果", parent_id=group.questions[0][1])
    sync_replies(group, tmp_path)
    assert ask("目的国三字码？") == "刚果"
    with pytest.raises(AwaitingAnswer):
        ask("请直接回复 COG 或 COD。")
    group.reply("刚果", parent_id=group.questions[1][1])
    sync_replies(group, tmp_path)
    assert ask("请直接回复 COG 或 COD。") == "刚果"

    with pytest.raises(AwaitingAnswer) as parked:
        ask("请明确回复三字代码，谢谢。")
    state = read_journal(journal)
    muted_qid = state["entries"][1]["question_id"]
    assert open_question_id(journal, "a.xlsx") == muted_qid  # 锚点是定格问题
    assert parked.value.question_id == muted_qid

    (tmp_path / "om_t1").rename(tmp_path / "t1")
    directory = tmp_path / "t1"
    output = directory / "output"
    assert (output / "feishu-answers.json").is_file()
    (output / "agent-state.json").write_text(json.dumps(
        {"version": 1, "messages": [{"role": "user", "content": "x"}],
         "waiting": {"kind": "business_question", "question_id": muted_qid}}),
        encoding="utf-8")
    assert ticket_wakeup(directory) is False  # 定格期间不空转模型

    group.reply("COD", parent_id=group.questions[1][1])  # 解围答复入账
    messages, commit = poll_group(group, tmp_path)
    distribute_replies(group, tmp_path, messages)
    commit()
    assert ticket_wakeup(directory) is True


def test_difference_send_uncertain_reconciles_instead_of_duplicating(tmp_path):
    from cater.lite.feishu import confirm_difference

    class FlakyGroup(FakeGroup):
        def send(self, kind, content, *, request_id=None):
            message_id = super().send(kind, content, request_id=request_id)
            raise ConnectionResetError("发送后回执未到达")

    group = FlakyGroup()
    pending = dict(ticket="T-1", currency="USD", final_total="10.00",
                   invoice_total="9.95", difference="0.05")
    journal = tmp_path / "question.json"
    with pytest.raises(ConnectionResetError):
        confirm_difference(group, pending, journal, timeout=0)
    assert len(group.questions) == 1  # 群侧其实已发出

    assert confirm_difference(group, pending, journal, timeout=0) is None
    assert len(group.questions) == 1  # 核对到原消息，未重复发
    state = json.loads(journal.read_text(encoding="utf-8"))
    assert state["message_id"] == group.questions[0][1]

    group.reply(f"{state['question_id']} 确认")
    assert confirm_difference(group, pending, journal, timeout=0)["type"] == \
        "invoice_difference_confirmed"
    assert len(group.questions) == 1


def test_plain_chat_and_wrong_group_never_advance(tmp_path):
    state = {"entries": [{"question": "目的国？", "context": "a.xlsx",
                          "question_id": "QAAAA00001", "start_time": 1,
                          "message_id": "om_q1"}]}
    chat = dict(chat_id="oc_test", msg_type="text", deleted=False,
                sender={"sender_type": "user"}, mentions=[],
                message_id="om_r1", parent_id=None,
                body={"content": json.dumps({"text": "今天天气不错"})})
    other_group = dict(chat, chat_id="oc_other", message_id="om_r2",
                       parent_id="om_q1",
                       body={"content": json.dumps({"text": "KAZ"})})
    assert apply_replies(state, [chat, other_group], chat_id="oc_test") is False
    assert state["entries"][0].get("answer") is None  # 无引用无编号不推进


# --- 门控 ------------------------------------------------------------------------


def park(directory, *, question_id="QPARK00001", message_id="om_q1", answered=False):
    output = Path(directory) / "output"
    output.mkdir(parents=True, exist_ok=True)
    entry = {"question": "目的国？", "context": "t.xlsx", "question_id": question_id,
             "start_time": 1, "message_id": message_id}
    if answered:
        entry["answer"] = {"answer": "KAZ 哈萨克斯坦", "reply_id": "om_r1"}
    (output / "feishu-answers.json").write_text(json.dumps({"entries": [entry]}),
                                                encoding="utf-8")
    return output


def test_wakeup_gates_business_waits(tmp_path):
    directory = tmp_path / "t1"
    output = park(directory)
    assert ticket_wakeup(directory) is False  # 未答复：不进入模型
    parked = parked_result(directory)
    assert parked["status"] == "waiting_input"
    assert parked["issues"][0]["code"] == "AWAITING_ANSWER"

    journal = read_journal(output / "feishu-answers.json")
    journal["entries"][0]["answer"] = {"answer": "KAZ", "reply_id": "om_r1"}
    (output / "feishu-answers.json").write_text(json.dumps(journal), encoding="utf-8")
    assert ticket_wakeup(directory) is True  # 答复落盘：唤醒

    (directory / "done.json").write_text("{}", encoding="utf-8")
    assert ticket_wakeup(directory) is False  # 已完成不再运行


def test_wakeup_agent_state_marker_and_muted(tmp_path):
    directory = tmp_path / "t1"
    output = park(directory)
    (output / "agent-state.json").write_text(json.dumps(
        {"version": 1, "messages": [{"role": "user", "content": "x"}],
         "waiting": {"kind": "business_question", "question_id": "QPARK00001"}}),
        encoding="utf-8")
    assert ticket_wakeup(directory) is False

    journal = read_journal(output / "feishu-answers.json")
    journal["entries"][0]["muted"] = True
    journal["entries"][0]["answer"] = {"answer": "刚果", "reply_id": "om_r1"}
    (output / "feishu-answers.json").write_text(json.dumps(journal), encoding="utf-8")
    assert ticket_wakeup(directory) is False  # 反复无进展：停在原问题

    journal["entries"][0]["correction_pending"] = True
    (output / "feishu-answers.json").write_text(json.dumps(journal), encoding="utf-8")
    assert ticket_wakeup(directory) is True  # 更正到达：唤醒重验

    journal["entries"] = []  # 取消后恢复换编号：旧问题已移出，重跑发问
    (output / "feishu-answers.json").write_text(json.dumps(journal), encoding="utf-8")
    assert ticket_wakeup(directory) is True


def test_wakeup_difference_confirmation(tmp_path):
    directory = tmp_path / "t1"
    output = Path(directory) / "output"
    output.mkdir(parents=True)
    (output / "agent-state.json").write_text(json.dumps(
        {"version": 1, "messages": [{"role": "user", "content": "x"}],
         "waiting": {"kind": "invoice_difference"}}), encoding="utf-8")
    question = {"pending": {"ticket": "T-1"}, "chat_id": "oc_test",
                "question_id": "QDIFF00001", "message_id": "om_q9", "start_time": 1}
    (output / "feishu-question.json").write_text(json.dumps(question), encoding="utf-8")
    assert ticket_wakeup(directory) is False
    parked = parked_result(directory)
    assert parked["issues"][0]["code"] == "INVOICE_DIFFERENCE"
    assert parked["business_identity"] == "T-1"

    question["confirmation"] = {"type": "invoice_difference_confirmed"}
    (output / "feishu-question.json").write_text(json.dumps(question), encoding="utf-8")
    assert ticket_wakeup(directory) is True

    (output / "feishu-question.json").unlink()  # 取消后恢复换编号：重跑以新编号发问
    assert ticket_wakeup(directory) is True


# --- 增量收集与分发 -----------------------------------------------------------------


def test_poll_group_is_incremental_and_commits_after_journaling(tmp_path):
    group = FakeGroup()
    root = tmp_path / "intake"
    (root / "t1" / "output").mkdir(parents=True)
    journal = root / "t1" / "output" / "feishu-answers.json"
    journal.write_text(json.dumps({"entries": [
        {"question": "目的国？", "context": "t.xlsx", "question_id": "QPOLL00001",
         "start_time": group.clock - 100, "message_id": "om_old"}]}), encoding="utf-8")

    group.reply("KAZ 哈萨克斯坦", parent_id="om_old")
    messages, commit = poll_group(group, root)
    assert [m["message_id"] for m in messages] == ["om_r1"]  # 只读增量
    distribute_replies(group, root, messages)
    entry = read_journal(journal)["entries"][0]
    assert entry["answer"]["answer"] == "KAZ 哈萨克斯坦"
    commit()

    group.reply("无关闲聊")
    messages, commit = poll_group(group, root)
    assert [m["message_id"] for m in messages] == ["om_r2"]  # 重读不重复入账
    distribute_replies(group, root, messages)
    commit()
    again, _ = poll_group(group, root)
    assert again == []  # 游标推进后无新增


def test_poll_group_recovers_uncommitted_batch(tmp_path):
    """入账前崩溃：游标未推进，下一轮回放同批消息且按消息 ID 去重。"""
    group = FakeGroup()
    root = tmp_path / "intake"
    (root / "t1" / "output").mkdir(parents=True)
    journal = root / "t1" / "output" / "feishu-answers.json"
    journal.write_text(json.dumps({"entries": [
        {"question": "目的国？", "context": "t.xlsx", "question_id": "QPOLL00002",
         "start_time": group.clock - 100, "message_id": "om_old"}]}), encoding="utf-8")
    group.reply("KAZ", parent_id="om_old")

    messages, _ = poll_group(group, root)  # 崩溃在 commit 之前
    distribute_replies(group, root, messages)
    messages, commit = poll_group(group, root)  # 重启补读同一批
    assert [m["message_id"] for m in messages] == ["om_r1"]
    distribute_replies(group, root, messages)
    commit()
    entry = read_journal(journal)["entries"][0]
    assert entry["answer"]["reply_id"] == "om_r1"  # 只入账一次
    assert len(read_journal(journal)["entries"]) == 1


def test_distribute_writes_difference_confirmation(tmp_path):
    group = FakeGroup()
    root = tmp_path / "intake"
    output = root / "t1" / "output"
    output.mkdir(parents=True)
    pending = {"ticket": "T-1", "currency": "USD", "final_total": "10.00",
               "invoice_total": "9.95", "difference": "0.05"}
    (output / "feishu-question.json").write_text(json.dumps(
        {"pending": pending, "chat_id": group.chat_id, "question_id": "QDIFF00009",
         "message_id": "om_qd", "start_time": 1}), encoding="utf-8")
    group.reply("确认", parent_id="om_qd")
    messages, commit = poll_group(group, root)
    distribute_replies(group, root, messages)
    commit()
    state = json.loads((output / "feishu-question.json").read_text(encoding="utf-8"))
    assert state["confirmation"]["type"] == "invoice_difference_confirmed"
    assert state["confirmation"]["reply_id"] == "om_r1"


# --- 发问断点 ---------------------------------------------------------------------


def test_question_send_uncertain_reconciles_instead_of_duplicating(tmp_path):
    """发送成功但 message_id 未落盘：先在群侧核对到原消息，不重复发问。"""
    group = FakeGroup()
    journal = tmp_path / "om_t1" / "output" / "feishu-answers.json"

    class FlakyGroup(FakeGroup):
        def send(self, kind, content, *, request_id=None):
            message_id = super().send(kind, content, request_id=request_id)
            raise ConnectionResetError("发送后回执未到达")

    flaky = FlakyGroup()
    with pytest.raises(ConnectionResetError):
        ticket_ask(flaky, journal, "a.xlsx")("目的国？")
    assert len(flaky.questions) == 1  # 群侧其实已发出
    entry = read_journal(journal)["entries"][0]
    assert entry.get("message_id") is None  # 本地未落盘

    with pytest.raises(AwaitingAnswer):
        ticket_ask(flaky, journal, "a.xlsx")("目的国？")
    assert len(flaky.questions) == 1  # 核对到群侧原消息，未重复发
    entry = read_journal(journal)["entries"][0]
    assert entry["message_id"] == flaky.questions[0][1]


# --- 邮件子票端到端：答复入账唤醒、他票不串、慢票不堵 ------------------------------


def test_mail_subtask_wakes_from_journaled_reply(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    run_cycle(config(), mailbox, group, root)
    workbook = make_workbook(tmp_path / "t.xlsx")
    mailbox.messages.append(make_eml("合成配件票", message_id="<gate@test>",
                                     attachments=[("t.xlsx", workbook.read_bytes())]))

    calls = {"n": 0}

    def waiting_ticket(sources, output, complete, **kwargs):
        calls["n"] += 1
        output = Path(output)
        output.mkdir(parents=True, exist_ok=True)
        ask = ticket_ask(group, output / "feishu-answers.json", "t.xlsx")
        try:
            answer = ask("请确认本票目的国。")
        except AwaitingAnswer as waiting:
            return {"status": "waiting_input", "artifacts": [],
                    "issues": [{"code": "AWAITING_ANSWER", "message": str(waiting)}]}
        artifact = output / "出口台账表体.xlsx"
        artifact.write_bytes(b"book")
        return {"status": "ready", "issues": [], "business_identity": "SYN-GATE",
                "artifacts": [{"path": str(artifact), "filename": artifact.name,
                               "sha256": "x"}],
                "answer_seen": answer}

    results = run_cycle(config(), mailbox, group, root, run_ticket=waiting_ticket)
    assert [issue["code"] for issue in results[0]["issues"]] == ["AWAITING_ANSWER"]
    assert len(group.questions) == 1
    assert calls["n"] == 1

    results = run_cycle(config(), mailbox, group, root, run_ticket=waiting_ticket)
    assert calls["n"] == 1  # 无答复：门控拦截，不再进入票逻辑
    assert len(group.questions) == 1  # 也不重复发问

    group.reply(f"{group.questions[0][0]} KAZ 哈萨克斯坦")
    results = run_cycle(config(), mailbox, group, root, run_ticket=waiting_ticket)
    assert calls["n"] == 2  # 答复入账后唤醒一次
    assert results[0]["status"] == "ready"
    assert len(mailbox.sent) == 1

    again = run_cycle(config(), mailbox, group, root, run_ticket=waiting_ticket)
    assert calls["n"] == 2  # 交付后重扫不再运行
    assert len(mailbox.sent) == 1


# --- 技术重试退避 -------------------------------------------------------------------


def test_scanned_ticket_retry_backoff_and_exhaustion(tmp_path):
    from cater.lite import ops
    from cater.lite.cli import run_scanned_ticket

    directory = tmp_path / "local-1"
    (directory / "input").mkdir(parents=True)
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        raise ConnectionResetError("网络中断")

    result = run_scanned_ticket(directory, flaky, source="local")
    assert result["status"] == "waiting_input"
    assert result["issues"][0]["code"] == "RETRY_SCHEDULED"
    retry = json.loads((directory / "retry.json").read_text(encoding="utf-8"))
    assert retry["attempts"] == 1 and retry["next_at"] > retry["at"]
    assert ticket_wakeup(directory) is False  # 退避未到期不进入
    parked = parked_result(directory)
    assert parked["issues"][0]["code"] == "RETRY_SCHEDULED"

    retry["next_at"] = 0  # 模拟到期（重启后仍按落盘时间判断）
    (directory / "retry.json").write_text(json.dumps(retry), encoding="utf-8")
    assert ticket_wakeup(directory) is True
    run_scanned_ticket(directory, flaky, source="local")
    retry = json.loads((directory / "retry.json").read_text(encoding="utf-8"))
    assert retry["attempts"] == 2
    assert retry["next_at"] - retry["at"] == 300  # 间隔逐步拉长

    for expected in (3, 4):  # 额外三次后耗尽
        retry = json.loads((directory / "retry.json").read_text(encoding="utf-8"))
        retry["next_at"] = 0
        (directory / "retry.json").write_text(json.dumps(retry), encoding="utf-8")
        result = run_scanned_ticket(directory, flaky, source="local")
    assert calls["n"] == 4
    assert result["status"] == "blocked"
    assert result["issues"][0]["code"] == "RETRY_EXHAUSTED"
    assert "需人工处理" in result["issues"][0]["message"]
    (directory / "blocked.json").write_text(json.dumps(result), encoding="utf-8")
    assert ticket_wakeup(directory) is False  # 耗尽后不再自动重试

    ops.restore(tmp_path, directory.name)  # 人工恢复：清零重跑
    assert not (directory / "retry.json").exists()
    result = run_scanned_ticket(directory, lambda: {"status": "ready", "issues": [],
                                                    "artifacts": []},
                                source="local")
    assert result["status"] == "ready"


def test_success_clears_retry_backoff(tmp_path):
    from cater.lite.cli import run_scanned_ticket

    directory = tmp_path / "local-1"
    directory.mkdir()
    run_scanned_ticket(directory, lambda: (_ for _ in ()).throw(RuntimeError("x")),
                       source="local")
    assert (directory / "retry.json").exists()
    retry = json.loads((directory / "retry.json").read_text(encoding="utf-8"))
    retry["next_at"] = 0
    (directory / "retry.json").write_text(json.dumps(retry), encoding="utf-8")
    run_scanned_ticket(directory, lambda: {"status": "waiting_input", "artifacts": [],
                                           "issues": [{"code": "AWAITING_ANSWER",
                                                       "message": "等答复"}]},
                       source="local")
    assert not (directory / "retry.json").exists()  # 有定论即结束退避


# --- 发送前资料版本核验 ---------------------------------------------------------------


def stage_group(mailbox, group, root, workbook, *, message_id="<ver@test>"):
    run_cycle(config(), mailbox, group, root)
    mailbox.messages.append(make_eml("版本票", message_id=message_id,
                                     attachments=[("t.xlsx", workbook.read_bytes())]))
    return root


def test_stale_done_artifacts_are_rerun_before_delivery(tmp_path):
    from cater.lite.mailintake import subtask_input_version

    mailbox = FakeMailbox()
    group = FakeGroup()
    root = stage_group(mailbox, group, tmp_path / "intake",
                       make_workbook(tmp_path / "t.xlsx"))
    offline = config()
    offline.sending = SendingConfig()  # 未授权发送：出表就绪但暂不发送

    calls = {"n": 0}

    def ready_ticket(sources, output, complete, **kwargs):
        calls["n"] += 1
        output = Path(output)
        output.mkdir(parents=True, exist_ok=True)
        artifact = output / "出口台账表体.xlsx"
        artifact.write_bytes(b"book")
        group_dir = next(d for d in root.glob("mail-*") if d.is_dir())
        return {"status": "ready", "issues": [], "business_identity": "SYN-VER",
                "artifacts": [{"path": str(artifact), "filename": artifact.name,
                               "sha256": "x"}],
                "input_version": subtask_input_version(group_dir, "t1")}

    results = run_cycle(offline, mailbox, group, root, run_ticket=ready_ticket)
    assert [issue["code"] for issue in results[0]["issues"]] == ["SEND_DISABLED"]
    assert calls["n"] == 1 and not mailbox.sent
    run_cycle(offline, mailbox, group, root, run_ticket=ready_ticket)
    assert calls["n"] == 1  # 版本一致：不重复运行

    subtask = next(root.glob("mail-*/subtasks/t1"))
    done = json.loads((subtask / "done.json").read_text(encoding="utf-8"))
    done["input_version"] = "outdated"  # 产物变成旧版本（如补件/更正后）
    (subtask / "done.json").write_text(json.dumps(done), encoding="utf-8")

    run_cycle(offline, mailbox, group, root, run_ticket=ready_ticket)
    assert calls["n"] == 2  # 旧版本产物不交付：按当前版本重跑重验
    assert (subtask / "done.stale.json").exists()
    assert not mailbox.sent  # 重验期间仍未发送
    run_cycle(offline, mailbox, group, root, run_ticket=ready_ticket)
    assert calls["n"] == 2  # 新版本稳定，不再重跑

    results = run_cycle(config(), mailbox, group, root, run_ticket=ready_ticket)
    assert results[0]["status"] == "ready"  # 授权后按现行规则发送当前版本
    assert len(mailbox.sent) == 1 and calls["n"] == 2


def test_correction_after_done_invalidates_artifacts(tmp_path):
    from cater.lite.mailintake import subtask_input_version

    mailbox = FakeMailbox()
    group = FakeGroup()
    root = stage_group(mailbox, group, tmp_path / "intake",
                       make_workbook(tmp_path / "t.xlsx"))

    def park(sources, output, complete, **kwargs):
        return {"status": "waiting_input", "artifacts": [],
                "issues": [{"code": "AWAITING_ANSWER", "message": "暂挂"}]}

    offline = config()
    offline.sending = SendingConfig()  # 未授权发送：出表就绪但暂不交付
    run_cycle(offline, mailbox, group, root, run_ticket=park)  # 只落地任务组
    group_dir = next(d for d in root.glob("mail-*") if d.is_dir())
    subtask = group_dir / "subtasks" / "t1"
    output = subtask / "output"
    output.mkdir(parents=True, exist_ok=True)
    artifact = output / "出口台账表体.xlsx"
    artifact.write_bytes(b"book")
    (output / "feishu-answers.json").write_text(json.dumps({"entries": [
        {"question": "目的国？", "context": "t.xlsx", "question_id": "QVER000001",
         "start_time": 1, "message_id": "om_qv",
         "answer": {"answer": "刚果", "reply_id": "om_rv"}}]}), encoding="utf-8")
    (subtask / "done.json").write_text(json.dumps(
        {"status": "ready", "business_identity": "SYN-VER2",
         "artifacts": [{"path": str(artifact), "filename": artifact.name, "sha256": "x"}],
         "input_version": subtask_input_version(group_dir, "t1")}), encoding="utf-8")

    calls = {"n": 0}

    def rerun(sources, out, complete, **kwargs):
        calls["n"] += 1
        return {"status": "waiting_input", "artifacts": [],
                "issues": [{"code": "AWAITING_ANSWER", "message": "重验中等确认"}]}

    results = run_cycle(offline, mailbox, group, root, run_ticket=rerun)
    assert calls["n"] == 0  # 版本一致：不重跑
    assert [issue["code"] for issue in results[0]["issues"]] == ["SEND_DISABLED"]
    assert not mailbox.sent

    group.reply("更正 COG 刚果（布）", parent_id="om_qv")  # 未交付的更正
    results = run_cycle(offline, mailbox, group, root, run_ticket=rerun)
    assert calls["n"] == 1  # 更正使答复版本变化：旧产物失效并重跑
    assert (subtask / "done.stale.json").exists()
    entry = json.loads((output / "feishu-answers.json").read_text(encoding="utf-8"))["entries"][0]
    assert entry["answer"]["answer"] == "刚果"  # 旧答复保留
    assert entry["corrections"][0]["answer"] == "COG 刚果（布）"
    assert not mailbox.sent  # 重验未完成，不发送


def test_identical_correction_after_done_still_invalidates(tmp_path):
    from cater.lite.mailintake import subtask_input_version

    mailbox = FakeMailbox()
    group = FakeGroup()
    root = stage_group(mailbox, group, tmp_path / "intake",
                       make_workbook(tmp_path / "t.xlsx"))

    def park(sources, output, complete, **kwargs):
        return {"status": "waiting_input", "artifacts": [],
                "issues": [{"code": "AWAITING_ANSWER", "message": "暂挂"}]}

    offline = config()
    offline.sending = SendingConfig()
    run_cycle(offline, mailbox, group, root, run_ticket=park)
    group_dir = next(d for d in root.glob("mail-*") if d.is_dir())
    subtask = group_dir / "subtasks" / "t1"
    output = subtask / "output"
    output.mkdir(parents=True, exist_ok=True)
    artifact = output / "出口台账表体.xlsx"
    artifact.write_bytes(b"book")
    (output / "feishu-answers.json").write_text(json.dumps({"entries": [
        {"question": "目的国？", "context": "t.xlsx", "question_id": "QVER000002",
         "start_time": 1, "message_id": "om_qi",
         "answer": {"answer": "：目的国为哈萨克斯坦", "reply_id": "om_ri",
                    "consumed": True},
         "corrections": [{"answer": "：目的国为哈萨克斯坦", "reply_id": "om_rc1",
                          "at": 1, "consumed": True}],
         "correction_pending": True}]}), encoding="utf-8")
    (subtask / "done.json").write_text(json.dumps(
        {"status": "ready", "business_identity": "SYN-VER3",
         "artifacts": [{"path": str(artifact), "filename": artifact.name, "sha256": "x"}],
         "input_version": subtask_input_version(group_dir, "t1")}), encoding="utf-8")
    (subtask / "done.stale.json").write_text('{"stale": true}', encoding="utf-8")  # 模拟二次失效

    calls = {"n": 0}

    def rerun(sources, out, complete, **kwargs):
        calls["n"] += 1
        return {"status": "waiting_input", "artifacts": [],
                "issues": [{"code": "AWAITING_ANSWER", "message": "重验中"}]}

    run_cycle(offline, mailbox, group, root, run_ticket=rerun)
    assert calls["n"] == 1  # 文本相同但存在未消费更正：仍须失效重验
    assert (subtask / "done.stale.json").exists()


# --- 断网补读与长等待 ------------------------------------------------------------------


def test_offline_replies_caught_up_on_reconnect(tmp_path):
    group = FakeGroup()
    root = tmp_path / "intake"
    (root / "t1" / "output").mkdir(parents=True)
    journal = root / "t1" / "output" / "feishu-answers.json"
    journal.write_text(json.dumps({"entries": [
        {"question": "目的国？", "context": "t.xlsx", "question_id": "QOFF000001",
         "start_time": group.clock - 80000, "message_id": "om_old_q"}]}), encoding="utf-8")
    messages, commit = poll_group(group, root)
    assert messages == []
    commit()

    # 断网期间：业务引用很早以前的问题答复，另有闲聊
    group.reply("KAZ 哈萨克斯坦", parent_id="om_old_q")
    group.reply("闲聊无编号")
    messages, commit = poll_group(group, root)
    assert {m["message_id"] for m in messages} == {"om_r1", "om_r2"}  # 恢复后补读
    distribute_replies(group, root, messages)
    commit()
    entry = read_journal(journal)["entries"][0]
    assert entry["answer"]["answer"] == "KAZ 哈萨克斯坦"  # 旧问题匹配到新回复
    again, _ = poll_group(group, root)
    assert again == []  # 不重读不重复入账


def test_poll_window_is_incremental_not_from_fixed_start(tmp_path):
    group = FakeGroup()
    root = tmp_path / "intake"
    root.mkdir()
    starts = []
    original = group.history

    def history(start_time):
        starts.append(start_time)
        return original(start_time)

    group.history = history
    group.reply("第一条")
    messages, commit = poll_group(group, root)
    commit()
    group.reply("第二条")
    messages, commit = poll_group(group, root)
    commit()
    assert starts[0] == 0  # 首次：无记录全量一次
    assert [m["message_id"] for m in messages] == ["om_r2"]  # 只读增量
    assert starts[1] > group.clock - 400  # 之后：增量加短重叠，不从固定旧起点翻页


def test_slow_ticket_does_not_block_other_tickets_answers(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    run_cycle(config(), mailbox, group, root)
    wb_a, wb_b = make_workbook(tmp_path / "a.xlsx", "甲"), make_workbook(tmp_path / "b.xlsx", "乙")
    mailbox.messages.append(make_eml("两票", message_id="<slow@test>",
                                     attachments=[("a.xlsx", wb_a.read_bytes()),
                                                  ("b.xlsx", wb_b.read_bytes())]))

    def parking(sources, output, complete, **kwargs):
        output = Path(output)
        output.mkdir(parents=True, exist_ok=True)
        name = Path(sources[0]).name
        try:
            ticket_ask(group, output / "feishu-answers.json", name)(f"{name} 目的国？")
        except AwaitingAnswer as waiting:
            return {"status": "waiting_input", "artifacts": [],
                    "issues": [{"code": "AWAITING_ANSWER", "message": str(waiting)}]}
        artifact = output / "出口台账表体.xlsx"
        artifact.write_bytes(b"book")
        return {"status": "ready", "issues": [], "business_identity": f"SYN-{name}",
                "artifacts": [{"path": str(artifact), "filename": artifact.name,
                               "sha256": "x"}],
                "input_version": "x"}

    results = run_cycle(config(), mailbox, group, root, run_ticket=parking)
    assert len(group.questions) == 2

    group.reply(f"{group.questions[1][0]} KAZ 哈萨克斯坦")  # 只答 t2；t1 仍在等
    results = run_cycle(config(), mailbox, group, root, run_ticket=parking)
    journal_t2 = next(root.glob("mail-*/subtasks/t2/output/feishu-answers.json"))
    assert read_journal(journal_t2)["entries"][0]["answer"]["answer"] == "KAZ 哈萨克斯坦"
    journal_t1 = next(root.glob("mail-*/subtasks/t1/output/feishu-answers.json"))
    assert not read_journal(journal_t1)["entries"][0].get("answer")  # 互不串票
    assert results[0]["status"] == "waiting_input"  # t1 未齐备不合并发送
    assert not mailbox.sent

    group.reply(f"{group.questions[0][0]} ARE 阿联酋")  # t1 答复落盘
    results = run_cycle(config(), mailbox, group, root, run_ticket=parking)
    assert results[0]["status"] == "ready"
    assert len(mailbox.sent) == 1  # 齐备后原线程合并一封


# --- 审核缺陷修复：飞书票跨周期枚举、定格票更正唤醒、已交付不返工 ---------------------


def test_feishu_ticket_enumerated_on_later_cycles(tmp_path, monkeypatch):
    """游标推进后，既有飞书票目录仍每轮被枚举：答复唤醒、跑完写 done。"""
    import cater.lite.cli as cli
    import cater.lite.feishu as feishu_mod

    group = FakeGroup()
    root = tmp_path / "intake"
    ticket_dir = root / "om_existing1"
    (ticket_dir / "input").mkdir(parents=True)
    (ticket_dir / "input" / "t.xlsx").write_bytes(b"workbook")
    # 非飞书票的干扰项：邮件组、本地票、监视目录、游标文件
    decoy_mail = root / "mail-abc123"
    (decoy_mail / "subtasks").mkdir(parents=True)
    (decoy_mail / "group.json").write_text("{}", encoding="utf-8")
    decoy_local = root / "local-ffff"
    (decoy_local / "input").mkdir(parents=True)
    (decoy_local / "input" / "x.xlsx").write_bytes(b"x")
    (root / "local-input").mkdir()
    (root / "feishu-cursor.json").write_text("{}", encoding="utf-8")

    calls = []

    def double(sources, output, complete, **kwargs):
        calls.append([Path(source).name for source in sources])
        output = Path(output)
        output.mkdir(parents=True, exist_ok=True)
        try:
            kwargs["ask"]("请确认本票目的国。")
        except AwaitingAnswer as waiting:
            return {"status": "waiting_input", "artifacts": [],
                    "issues": [{"code": "AWAITING_ANSWER", "message": str(waiting)}]}
        artifact = output / "出口台账表体.xlsx"
        artifact.write_bytes(b"book")
        return {"status": "ready", "issues": [], "business_identity": "SYN-FS",
                "artifacts": [{"path": str(artifact), "filename": artifact.name,
                               "sha256": "x"}]}

    group.send_file = lambda path, *, request_id: "om_f1"
    monkeypatch.setattr(feishu_mod, "Feishu", lambda *args: group)
    monkeypatch.setattr(cli, "run_local", double)
    monkeypatch.setenv("CATER_FEISHU_APP_ID", "a")
    monkeypatch.setenv("CATER_FEISHU_APP_SECRET", "b")
    monkeypatch.setenv("CATER_FEISHU_RECEIVE_ID", "oc_test")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    def scan():
        argv = ["cater-lite", "--feishu", "--feishu-intake",
                "--scan-feishu-since", "0", "--output", str(root)]
        monkeypatch.setattr(sys, "argv", argv)
        return cli.main()

    assert scan() == 1  # 首轮：枚举到既有票，发问后挂起
    assert calls == [["t.xlsx"]]
    assert len(group.questions) == 1

    assert scan() == 1  # 次轮：票仍在枚举内，门控拦住不进模型
    assert calls == [["t.xlsx"]]
    assert len(group.questions) == 1

    group.reply(f"{group.questions[0][0]} KAZ 哈萨克斯坦")
    assert scan() == 0  # 答复入账后唤醒并交付
    assert calls == [["t.xlsx"], ["t.xlsx"]]
    assert not ticket_dir.exists()  # 已交付：自动归档移出活跃区
    archived = root / "archive" / ticket_dir.name
    assert (archived / "done.json").exists()
    assert (archived / "input" / "t.xlsx").read_bytes() == b"workbook"  # 原件随档
    assert scan() == 0  # 完成后重扫不再运行
    assert len(calls) == 2


def test_blocked_ticket_wakes_on_explicit_correction(tmp_path):
    """定格票：普通重扫不重跑；明确更正入账后唤醒，重新核验。"""
    from cater.lite.standard import StandardRejected

    mailbox = FakeMailbox()
    group = FakeGroup()
    root = stage_group(mailbox, group, tmp_path / "intake",
                       make_workbook(tmp_path / "t.xlsx"))
    calls = {"n": 0}

    def rejecting(sources, output, complete, **kwargs):
        calls["n"] += 1
        output = Path(output)
        output.mkdir(parents=True, exist_ok=True)
        (output / "feishu-answers.json").write_text(json.dumps({"entries": [
            {"question": "目的国？", "context": "t.xlsx", "question_id": "QBLK000001",
             "start_time": 1, "message_id": "om_qb",
             "answer": {"answer": "刚果", "reply_id": "om_rb"}}]}), encoding="utf-8")
        raise StandardRejected("标准件值与原件不符")

    results = run_cycle(config(), mailbox, group, root, run_ticket=rejecting)
    assert [issue["code"] for issue in results[0]["issues"]] == ["STANDARD_REJECTED"]
    subtask = next(root.glob("mail-*/subtasks/t1"))
    assert (subtask / "blocked.json").exists()

    run_cycle(config(), mailbox, group, root, run_ticket=rejecting)
    run_cycle(config(), mailbox, group, root, run_ticket=rejecting)
    assert calls["n"] == 1  # 普通重复扫描不重跑定格票

    group.reply("更正 COG 刚果（布）", parent_id="om_qb")  # 明确更正

    def ready(sources, output, complete, **kwargs):
        calls["n"] += 1
        output = Path(output)
        artifact = output / "出口台账表体.xlsx"
        artifact.write_bytes(b"book")
        return {"status": "ready", "issues": [], "business_identity": "SYN-BLK",
                "artifacts": [{"path": str(artifact), "filename": artifact.name,
                               "sha256": "x"}]}

    results = run_cycle(config(), mailbox, group, root, run_ticket=ready)
    assert calls["n"] == 2  # 更正唤醒并重跑
    assert not (root / results[0]["task"]).exists()  # 已交付：自动归档移出活跃区
    archived = root / "archive" / results[0]["task"]
    assert not (archived / "subtasks" / "t1" / "blocked.json").exists()
    assert results[0]["status"] == "ready"
    entry = read_journal(archived / "subtasks" / "t1" / "output"
                         / "feishu-answers.json")["entries"][0]
    assert entry["answer"]["answer"] == "刚果"  # 旧答复保留
    assert entry["corrections"][0]["answer"] == "COG 刚果（布）"


def test_blocked_feishu_dir_wakes_on_correction_via_scanned_ticket(tmp_path):
    from cater.lite.cli import run_scanned_ticket

    directory = tmp_path / "om_blk1"
    (directory / "input").mkdir(parents=True)
    (directory / "input" / "t.xlsx").write_bytes(b"x")
    output = directory / "output"
    output.mkdir()
    (output / "feishu-answers.json").write_text(json.dumps({"entries": [
        {"question": "目的国？", "context": "t.xlsx", "question_id": "QBLK000002",
         "start_time": 1, "message_id": "om_qc",
         "answer": {"answer": "刚果", "reply_id": "om_rc"}}]}), encoding="utf-8")
    (directory / "blocked.json").write_text(json.dumps(
        {"status": "blocked", "issues": [{"code": "STANDARD_REJECTED",
                                          "message": "核验拒绝"}]}), encoding="utf-8")

    called = []
    assert not ticket_wakeup(directory)  # 无更正：普通重扫不唤醒

    journal = read_journal(output / "feishu-answers.json")
    journal["entries"][0]["corrections"] = [
        {"answer": "COG 刚果（布）", "reply_id": "om_rc2"}]
    journal["entries"][0]["correction_pending"] = True
    (output / "feishu-answers.json").write_text(json.dumps(journal), encoding="utf-8")

    assert ticket_wakeup(directory)  # 更正唤醒
    result = run_scanned_ticket(
        directory, lambda: called.append(1) or {"status": "ready", "issues": [],
                                                "artifacts": []},
        source="feishu")
    assert result["status"] == "ready"
    assert called == [1]
    assert not (directory / "blocked.json").exists()  # 锁内解除定格


def test_delivered_group_ignores_corrections(tmp_path):
    """已交付（delivery.json 有 mail 回执）后收到更正：不自动返工，留人工。"""
    from cater.lite.mailintake import subtask_input_version

    mailbox = FakeMailbox()
    group = FakeGroup()
    root = stage_group(mailbox, group, tmp_path / "intake",
                       make_workbook(tmp_path / "t.xlsx"))

    calls = {"n": 0}

    def ready_ticket(sources, output, complete, **kwargs):
        calls["n"] += 1
        output = Path(output)
        output.mkdir(parents=True, exist_ok=True)
        (output / "feishu-answers.json").write_text(json.dumps({"entries": [
            {"question": "目的国？", "context": "t.xlsx", "question_id": "QDLV000001",
             "start_time": 1, "message_id": "om_qd",
             "answer": {"answer": "刚果", "reply_id": "om_rd"}}]}), encoding="utf-8")
        artifact = output / "出口台账表体.xlsx"
        artifact.write_bytes(b"book")
        group_dir = next(d for d in root.glob("mail-*") if d.is_dir())
        return {"status": "ready", "issues": [], "business_identity": "SYN-DLV",
                "artifacts": [{"path": str(artifact), "filename": artifact.name,
                               "sha256": "x"}],
                "input_version": subtask_input_version(group_dir, "t1")}

    results = run_cycle(config(), mailbox, group, root, run_ticket=ready_ticket)
    assert results[0]["status"] == "ready"
    assert len(mailbox.sent) == 1 and calls["n"] == 1
    task = results[0]["task"]
    assert not (root / task).exists()  # 交付确认即移出活跃区
    archived = root / "archive" / task

    group.reply("更正 COG 刚果（布）", parent_id="om_qd")  # 交付后的更正
    results = run_cycle(config(), mailbox, group, root, run_ticket=ready_ticket)
    assert results == []  # 活跃区已无该任务
    assert calls["n"] == 1  # 不自动重跑
    assert len(mailbox.sent) == 1  # 不重发
    assert (archived / "subtasks" / "t1" / "done.json").exists()  # 产物原样保留
    assert not (archived / "subtasks" / "t1" / "done.stale.json").exists()
    entry = read_journal(archived / "subtasks" / "t1" / "output"
                         / "feishu-answers.json")["entries"][0]
    assert entry["answer"]["answer"] == "刚果"  # 交付后更正不自动入账，留人工处理
