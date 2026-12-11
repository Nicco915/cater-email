"""Acceptance-fix regressions for A1/A3/A4/A6/A7/A8/A9/A10.

All doubles are synthetic (in-memory Feishu group, scripted mailbox, tiny
openpyxl workbooks and scripted models). No network, Feishu or SMTP access.
"""
import importlib.util
import io
import json
import threading
from contextlib import redirect_stdout
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace

import pytest

import cater.lite.standard as standard
from cater.app.config import AllowlistConfig, MailConfig, SendingConfig
from cater.app.mail.gateway import RawMessage, ScanResult
from cater.lite import archive as archive_mod
from cater.lite.agent import ConversationSuspended, run_agent
from cater.lite.cli import run_local, run_scanned_ticket
from cater.lite.dashboard import state as dashboard_state
from cater.lite.feishu import (AwaitingAnswer, ask_business_question,
                               distribute_replies, poll_group, sync_group,
                               ticket_ask)
from cater.lite.mailintake import run_cycle

MONITOR = "monitor@test.example"
SENDER = "junjie@test.example"

DAEMON_SPEC = importlib.util.spec_from_file_location(
    "lite_daemon_acceptance",
    Path(__file__).resolve().parents[2] / "scripts" / "lite-daemon.py")
lite_daemon = importlib.util.module_from_spec(DAEMON_SPEC)
DAEMON_SPEC.loader.exec_module(lite_daemon)


class FakeGroup:
    chat_id = "oc_test"

    def __init__(self):
        import time
        self.clock = int(time.time())
        self.messages = []
        self.questions = []
        self.history_calls = []
        self.fail_get_message = False

    def send(self, kind, content, *, request_id=None):
        self.clock += 10
        message_id = f"om_q{len(self.questions) + 1}"
        text = content.get("text", "")
        self.questions.append((request_id, message_id, text))
        self.messages.append(dict(
            chat_id=self.chat_id, msg_type="text", deleted=False,
            message_id=message_id, create_time=str(self.clock * 1000),
            sender={"sender_type": "app"}, mentions=[],
            body={"content": json.dumps({"text": text}, ensure_ascii=False)}))
        return message_id

    def send_file_message(self, filename, file_key="fk_1", *, when=None):
        self.clock += 1
        message_id = f"om_f{len(self.messages)}"
        self.messages.append(dict(
            chat_id=self.chat_id, msg_type="file", deleted=False,
            message_id=message_id, create_time=str((when or self.clock) * 1000),
            sender={"sender_type": "user"}, mentions=[],
            body={"content": json.dumps({"file_name": filename, "file_key": file_key})}))
        return message_id

    def reply(self, text, *, parent_id=None):
        self.clock += 10
        message_id = f"om_r{len(self.messages)}"
        self.messages.append(dict(
            chat_id=self.chat_id, msg_type="text", deleted=False,
            message_id=message_id, parent_id=parent_id,
            create_time=str(self.clock * 1000),
            sender={"sender_type": "user", "id": "ou_biz"}, mentions=[],
            body={"content": json.dumps({"text": text}, ensure_ascii=False)}))
        return message_id

    def history(self, start_time):
        self.history_calls.append(start_time)
        return iter([m for m in self.messages
                     if int(m.get("create_time", "0")) >= start_time * 1000])

    def get_message(self, message_id):
        if self.fail_get_message:
            raise TimeoutError("Feishu get_message timeout")
        return next((m for m in self.messages if m["message_id"] == message_id), None)

    def download_attachment(self, message_id, file_key):
        return b"synthetic-workbook"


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
        return SimpleNamespace(accepted_at="2026-12-11T00:00:00+00:00")

    def find_sent(self, account, sent_folder, message_id):
        return any(item.message_id == message_id for item in self.sent)


def config():
    return SimpleNamespace(
        mail=MailConfig(account=MONITOR, imap_host="imap.test", smtp_host="smtp.test",
                        sent_folder="Sent"),
        allowlist=AllowlistConfig(mode="test", test=(SENDER,)),
        sending=SendingConfig(enabled=True, dry_run=False))


def make_workbook(path, label="合成票"):
    from openpyxl import Workbook

    book = Workbook()
    book.active["A1"] = label
    book.save(path)
    return path


def make_eml(subject, *, attachments=(), message_id="<m@test>", in_reply_to=None):
    message = EmailMessage()
    message["From"] = SENDER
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


def write_journal(path, entries):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"entries": entries}, ensure_ascii=False), encoding="utf-8")


def read_journal(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def question_entry(qid, mid, context="a.xlsx", **extra):
    return dict(context=context, question="目的国？", question_id=qid,
                message_id=mid, start_time=1000, **extra)


# --- A1：引用与显式编号冲突绝不双写（含同父邮件不同子票） ---------------------------


def test_a1_conflicting_quote_and_question_id_never_write_either_ticket(tmp_path):
    root = tmp_path / "intake"
    qa, qb = "QAAAAAAAAAA", "QBBBBBBBBBB"
    p_a = root / "om_a" / "output" / "feishu-answers.json"
    p_b = root / "om_b" / "output" / "feishu-answers.json"
    write_journal(p_a, [question_entry(qa, "om_bot_a", "a.xlsx")])
    write_journal(p_b, [question_entry(qb, "om_bot_b", "b.xlsx")])
    group = FakeGroup()

    # 引用 A 的机器人消息，正文却带 B 的问题编号：归属冲突，两票都不写入
    conflicts = distribute_replies(group, root, [{
        "message_id": "om_r_conflict", "chat_id": "oc_test", "msg_type": "text",
        "parent_id": "om_bot_a", "sender": {"sender_type": "user"},
        "body": {"content": json.dumps({"text": f"{qb} COD"})}}])
    assert conflicts == ["om_r_conflict"]
    assert "answer" not in read_journal(p_a)["entries"][0]
    assert "answer" not in read_journal(p_b)["entries"][0]

    # 同父邮件下不同子票同样全局唯一归属：t1 引用 + t2 编号被拒绝，单独编号只落 t2
    t1 = root / "mail-g1" / "subtasks" / "t1" / "output" / "feishu-answers.json"
    t2 = root / "mail-g1" / "subtasks" / "t2" / "output" / "feishu-answers.json"
    write_journal(t1, [question_entry("QSUBT1AAAAA", "om_sub1", "1.xlsx")])
    write_journal(t2, [question_entry("QSUBT2BBBBB", "om_sub2", "2.xlsx")])
    group.reply("COD", parent_id="om_sub1")
    conflicts = distribute_replies(group, root, [{
        "message_id": "om_r_sub_conflict", "chat_id": "oc_test", "msg_type": "text",
        "parent_id": "om_sub1", "sender": {"sender_type": "user"},
        "body": {"content": json.dumps({"text": "QSUBT2BBBBB COD"})}}])
    assert conflicts == ["om_r_sub_conflict"]
    assert "answer" not in read_journal(t1)["entries"][0]
    assert "answer" not in read_journal(t2)["entries"][0]

    group.reply("QSUBT2BBBBB COD")
    distribute_replies(group, root, [group.messages[-1]])
    assert "answer" not in read_journal(t1)["entries"][0]
    assert read_journal(t2)["entries"][0]["answer"]["answer"] == "COD"


# --- A9：统一增量接收、跨入口建单、get_message 失败可重试、接续零历史重读 ------------


def test_a9_mail_entry_stages_feishu_command_between_scans(tmp_path):
    root = tmp_path / "intake"
    mailbox, group = FakeMailbox(), FakeGroup()
    assert run_cycle(config(), mailbox, group, root) == []  # 建立水位与游标

    # 飞书扫描刚结束、邮箱扫描开始前到达的文件 + CATER 建单命令
    file_id = group.send_file_message("sample.xlsx")
    group.reply("CATER 建单", parent_id=file_id)
    run_cycle(config(), mailbox, group, root)
    assert (root / file_id / "input" / "sample.xlsx").read_bytes() == b"synthetic-workbook"

    # 游标已安全推进：下一轮邮箱入口不会重读或重复建单
    messages, _ = poll_group(group, root)
    assert messages == []


def test_a9_transient_get_message_failure_keeps_cursor_for_retry(tmp_path):
    root = tmp_path / "intake"
    group = FakeGroup()
    _, commit = poll_group(group, root, since_fallback=1000)
    commit()

    file_id = group.send_file_message("old.xlsx", when=100)  # 早于增量窗口，须按引用补取
    command = group.reply("CATER 建单", parent_id=file_id)
    group.fail_get_message = True
    with pytest.raises(TimeoutError):
        sync_group(group, root)
    assert not (root / file_id).exists()
    # 游标未推进：临时恢复后同一命令仍能读到并建单
    group.fail_get_message = False
    messages, _ = sync_group(group, root)
    assert [m["message_id"] for m in messages] == [command]
    assert (root / file_id / "input" / "old.xlsx").is_file()


def test_a9_resume_answer_never_rereads_group_history(tmp_path):
    journal = tmp_path / "om_a" / "output" / "feishu-answers.json"
    write_journal(journal, [question_entry(
        "QAAAAAAAAAA", "om_bot_a",
        answer={"answer": "COD", "reply_id": "om_r1", "consumed": False})])
    group = FakeGroup()
    found = ask_business_question(group, journal, "目的国？", context="a.xlsx")
    assert found["answer"] == "COD"
    assert group.history_calls == []


# --- A6：并行工具批次断点补齐 & 发问成功但回执未落盘不重复发问 ------------------------


def test_a6_parallel_tool_batch_completes_pending_call_before_model(tmp_path):
    state_path = tmp_path / "agent-state.json"
    history_path = tmp_path / "conversation.json"
    batch = [
        {"id": "read-1", "type": "function",
         "function": {"name": "read_rows", "arguments": "{}"}},
        {"id": "ask-2", "type": "function",
         "function": {"name": "ask_business", "arguments": '{"question": "目的国？"}'}},
    ]
    schemas = {"read_rows": ("read", {}), "ask_business": ("ask", {"question": {"type": "string"}})}
    read_calls = []

    def suspend_ask(question):
        raise ConversationSuspended("AWAITING_ANSWER", "wait",
                                    {"kind": "business_question", "question_id": "Q1"})

    outcome = run_agent(lambda *a: {"role": "assistant", "tool_calls": batch}, "test",
                        {"read_rows": lambda: read_calls.append("read") or 42,
                         "ask_business": suspend_ask}, schemas, history_path, state_path=state_path)
    assert outcome["status"] == "waiting_input"
    assert outcome["issues"][0]["code"] == "AWAITING_ANSWER"
    assert read_calls == ["read"]

    model_calls = []

    class ReachedModel(Exception):
        pass

    def complete(messages, tools):
        model_calls.append([m.get("tool_call_id") for m in messages if m.get("role") == "tool"])
        raise ReachedModel()

    with pytest.raises(ReachedModel):
        run_agent(complete, "test",
                  {"read_rows": lambda: read_calls.append("read-again"),
                   "ask_business": lambda question: "COD"},
                  schemas, history_path, state_path=state_path)
    assert read_calls == ["read"]  # 已落盘的 read_rows 不重复执行
    assert model_calls == [["read-1", "ask-2"]]  # 补齐原 ID 后才调用模型


def test_a6_crash_after_send_before_receipt_reconciles_without_duplicate(tmp_path):
    import cater.lite.feishu as feishu_mod

    journal = tmp_path / "om_a" / "output" / "feishu-answers.json"
    group = FakeGroup()
    real_write = feishu_mod._write_journal
    crashed = {"done": False}

    def crash_on_receipt(path, state):
        entries = state.get("entries", [])
        if (not crashed["done"] and entries and entries[-1].get("message_id")):
            crashed["done"] = True
            raise RuntimeError("crash after group send, before receipt write")
        return real_write(path, state)

    with pytest.raises(RuntimeError, match="before receipt write"):
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(feishu_mod, "_write_journal", crash_on_receipt)
            ask_business_question(group, journal, "目的国？", context="a.xlsx")
    assert len(group.questions) == 1

    # 群侧已有带原编号的机器人消息：恢复时核对回收，不再重复发问
    found = ask_business_question(group, journal, "目的国？", context="a.xlsx")
    assert found is None
    assert len(group.questions) == 1
    assert read_journal(journal)["entries"][0]["message_id"] == group.questions[0][1]


# --- A3：弱候选刚果确认后透传真实 COG/COD 澄清（跨重启） -----------------------------


def test_a3_weak_candidate_congo_confirmation_passes_real_clarification(tmp_path, monkeypatch):
    source = make_workbook(tmp_path / "congo.xlsx")
    out = tmp_path / "om_congo" / "output"
    journal = out / "feishu-answers.json"
    group = FakeGroup()
    ask = ticket_ask(group, journal, "congo.xlsx")
    destination = {"alpha3": "CGO", "name": "刚果", "confirmation_needed": True}

    class Model:
        def __init__(self, script):
            self.script = list(script)
            self.asked = []
            self.before_clarify = []

        def __call__(self, messages, tools):
            step = self.script.pop(0)
            if step == "confirm":
                return {"role": "assistant", "tool_calls": [{
                    "id": "c1", "type": "function",
                    "function": {"name": "ask_business",
                                 "arguments": json.dumps({"question": "目的国是哪里？"})}}]}
            if step == "clarify":
                self.before_clarify.append(messages[-1]["content"])
                return {"role": "assistant", "tool_calls": [{
                    "id": "c2", "type": "function",
                    "function": {"name": "ask_business", "arguments": json.dumps({
                        "question": "请确认 COG 刚果（布）还是 COD 刚果（金）？",
                        "field": "destination"})}}]}
            self.asked.append(messages[-1]["content"])
            return {"role": "assistant", "tool_calls": [{
                "id": "s1", "type": "function",
                "function": {"name": "submit_standard",
                             "arguments": json.dumps({"document": {
                                 "version": 1, "kind": "parts",
                                 "answer": {"alpha3": "COD", "name": "刚果民主共和国"},
                                 "parts": []}})}}]}

    def fake_run_standard(path, books, output_dir, **kwargs):
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        assert doc["answer"] == {"alpha3": "COD", "name": "刚果民主共和国"}
        artifact = Path(output_dir) / "出口台账表体.xlsx"
        artifact.write_bytes(b"congo-book")
        return {"status": "ready", "issues": [], "business_identity": "SYN-CGO",
                "artifacts": [{"path": str(artifact), "filename": artifact.name,
                               "sha256": "x"}]}

    monkeypatch.setattr(standard, "run_standard", fake_run_standard)

    # 第一次：弱候选包装成候选确认，模型在发问处挂起
    first = run_local([source], out, Model(["confirm"]),
                      ask=ask, destination=destination)
    assert first["status"] == "waiting_input"
    assert "初步识别为CGO 刚果" in group.questions[0][2]
    group.reply("刚果", parent_id=group.questions[0][1])
    distribute_replies(group, tmp_path, [group.messages[-1]])

    # 模拟重启后恢复：确认已交付，原调用拿到「刚果」；模型真实 COG/COD 澄清原样透传
    resume_model = Model(["clarify", "submit"])
    second = run_local([source], out, resume_model,
                       ask=ask, destination=destination)
    assert second["status"] == "waiting_input"
    assert resume_model.before_clarify == ['{"answer_id": "1", "answer": "刚果"}']  # 原调用拿到刚果而非候选文案
    assert len(group.questions) == 2
    assert "COG 刚果（布）还是 COD 刚果（金）" in group.questions[1][2]
    entries = read_journal(journal)["entries"]
    assert entries[1]["field"] == "destination"
    assert entries[1]["previous"] == entries[0]["question_id"]

    group.reply(f"{entries[1]['question_id']} COD 刚果民主共和国",
                parent_id=group.questions[1][1])
    distribute_replies(group, tmp_path, [group.messages[-1]])
    model = Model(["submit"])
    third = run_local([source], out, model, ask=ask, destination=destination)
    assert third["status"] == "ready"
    assert model.asked == ['{"answer_id": "2", "answer": "COD 刚果民主共和国"}']  # 澄清结果而非旧「刚果」


# --- A4：多字段部分答复保留已答项、稳定身份复用原问题 ---------------------------------


def test_a4_multi_field_partial_answer_keeps_resolved_and_asks_remainder(tmp_path):
    journal = tmp_path / "om_a" / "output" / "feishu-answers.json"
    group = FakeGroup()
    fields = ["destination", "invoice_no"]
    assert ask_business_question(group, journal, "请提供目的国和发票号",
                                 context="a.xlsx", fields=fields) is None
    qid = read_journal(journal)["entries"][0]["question_id"]

    group.reply(f"{qid} 目的国：刚果", parent_id=group.questions[0][1])
    distribute_replies(group, tmp_path, [group.messages[-1]])
    state = read_journal(journal)
    assert state["entries"][0].get("answer") is None  # 原问题仍待答余项
    assert state["entries"][0]["resolved"] == {"destination": "刚果"}
    assert state["fields"]["destination"]["answer"] == "刚果"

    # 换措辞追问同一字段组合：复用原编号，不重复向群里发问
    assert ask_business_question(group, journal, "还差发票号，麻烦补充",
                                 context="a.xlsx", fields=fields) is None
    assert len(group.questions) == 1

    # 一条带标注的回复把剩余项（甚至全部项）补齐
    group.reply(f"{qid} 发票号：INV-9")
    distribute_replies(group, tmp_path, [group.messages[-1]])
    found = ask_business_question(group, journal, "请提供目的国和发票号",
                                  context="a.xlsx", fields=fields)
    assert found["answer"] == "destination=刚果；invoice_no=INV-9"
    assert found["fields"] == {"destination": "刚果", "invoice_no": "INV-9"}

    # 另一票一条消息带全部字段标注：同样结构化解析
    journal2 = tmp_path / "om_b" / "output" / "feishu-answers.json"
    assert ask_business_question(group, journal2, "请提供目的国和发票号",
                                 context="b.xlsx", fields=fields) is None
    qid2 = read_journal(journal2)["entries"][0]["question_id"]
    group.reply(f"{qid2} 目的国：坦桑尼亚；发票号：INV-10")
    distribute_replies(group, tmp_path, [group.messages[-1]])
    found2 = ask_business_question(group, journal2, "请提供目的国和发票号",
                                   context="b.xlsx", fields=fields)
    assert found2["fields"] == {"destination": "坦桑尼亚", "invoice_no": "INV-10"}


# --- A7：出表未发前同名补件失效重验 & 返回型确定性失败统一停票 ------------------------


def test_a7_same_name_supplement_after_table_before_send_invalidates_done(tmp_path):
    root = tmp_path / "intake"
    mailbox, group = FakeMailbox(), FakeGroup()
    run_cycle(config(), mailbox, group, root)
    wb_a = make_workbook(tmp_path / "a.xlsx", "旧版")
    wb_b = make_workbook(tmp_path / "b.xlsx", "乙票")
    mailbox.messages.append(make_eml("<a7@test>", message_id="<a7@test>",
                                     attachments=[("a.xlsx", wb_a.read_bytes()),
                                                  ("b.xlsx", wb_b.read_bytes())]))

    seen_inputs = {}

    def ticket(sources, output, complete, **kwargs):
        output = Path(output)
        output.mkdir(parents=True, exist_ok=True)
        name = Path(sources[0]).name
        content = Path(sources[0]).read_bytes()
        seen_inputs[name] = content
        if name == "b.xlsx":
            try:
                ticket_ask(group, output / "feishu-answers.json", name)("b.xlsx 目的国？")
            except AwaitingAnswer as waiting:
                return {"status": "waiting_input", "artifacts": [],
                        "issues": [{"code": "AWAITING_ANSWER", "message": str(waiting)}]}
        artifact = output / "出口台账表体.xlsx"
        artifact.write_bytes(content)
        from cater.lite.cli import input_version
        return {"status": "ready", "issues": [],
                "business_identity": f"SYN-{name}", "input_version": input_version(sources),
                "artifacts": [{"path": str(artifact), "filename": artifact.name,
                               "sha256": "x"}]}

    results = run_cycle(config(), mailbox, group, root, run_ticket=ticket)
    task = results[0]["task"]
    group_dir = root / task
    assert (group_dir / "subtasks" / "t1" / "done.json").is_file()
    assert mailbox.sent == []  # 全部齐备前不发送

    # 出表后、合并回执发送前：同名补件替换 t1 原件
    new_wb = make_workbook(tmp_path / "a_new.xlsx", "新版")
    mailbox.messages.append(make_eml("Re: <a7@test>", message_id="<a7-supp@test>",
                                     in_reply_to="<a7@test>",
                                     attachments=[("a.xlsx", new_wb.read_bytes())]))
    group.reply(f"{group.questions[0][0]} COD", parent_id=group.questions[0][1])
    results = run_cycle(config(), mailbox, group, root, run_ticket=ticket)

    assert results[0]["status"] == "ready"
    assert len(mailbox.sent) == 1
    assert seen_inputs["a.xlsx"] == new_wb.read_bytes()  # 使用替换版重验出表
    archived = root / "archive" / task  # 合并回执确认后整组已自动归档
    assert (archived / "subtasks" / "t1" / "done.stale.json").is_file()
    assert (archived / "attachments" / "a.xlsx").read_bytes() == wb_a.read_bytes()  # 原件保留
    assert mailbox.sent[0].attachments[0].filename.endswith("出口台账表体.xlsx")
    t1_done = json.loads((archived / "subtasks" / "t1" / "done.json").read_text(encoding="utf-8"))
    t1_artifact = archived / "subtasks" / "t1" / "output" / t1_done["artifacts"][0]["filename"]
    assert t1_artifact.read_bytes() == new_wb.read_bytes()
    index = json.loads((archived / "supplements.json").read_text(encoding="utf-8"))
    assert index[0]["status"] == "applied" and index[0]["kind"] == "replacement"


def test_a7_returned_deterministic_failure_freezes_scanned_and_mail_tickets(tmp_path):
    root = tmp_path / "intake"
    directory = root / "om_fail"
    (directory / "input").mkdir(parents=True)
    source = make_workbook(directory / "input" / "a.xlsx")
    calls = []

    def failed_work():
        calls.append(1)
        return {"status": "failed", "artifacts": [],
                "issues": [{"code": "STANDARD_CHECK", "message": "合计不一致"}]}

    result = run_scanned_ticket(directory, failed_work, source="feishu")
    assert result["status"] == "blocked"
    from cater.lite.wakeup import is_deterministic_failure, ticket_wakeup
    assert is_deterministic_failure(result)
    (directory / "blocked.json").write_text(json.dumps(result), encoding="utf-8")
    assert not ticket_wakeup(directory)
    assert calls == [1]  # 返回型确定性失败不进入技术重试

    # 邮件子票正常返回确定性失败：写 blocked.json，下轮零重跑
    mailbox, group = FakeMailbox(), FakeGroup()
    run_cycle(config(), mailbox, group, root)
    mailbox.messages.append(make_eml("确定性失败", message_id="<fail@test>",
                                     attachments=[("a.xlsx", make_workbook(
                                         tmp_path / "f.xlsx").read_bytes())]))
    mail_calls = []

    def mail_failed(sources, output, complete, **kwargs):
        mail_calls.append(1)
        return {"status": "failed", "artifacts": [],
                "issues": [{"code": "STANDARD_CHECK", "message": "合计不一致"}]}

    first = run_cycle(config(), mailbox, group, root, run_ticket=mail_failed)
    task = first[0]["task"]
    assert (root / task / "subtasks" / "t1" / "blocked.json").is_file()
    second = run_cycle(config(), mailbox, group, root, run_ticket=mail_failed)
    assert second[0]["status"] == "waiting_input"
    assert len(mail_calls) == 1


# --- A8：守护串行慢扫描期间，后台收集线程独立落盘其他票答复 --------------------------


def test_a8_daemon_collector_lands_reply_while_scan_is_slow(tmp_path):
    root = tmp_path / "intake"
    journal = root / "om_b" / "output" / "feishu-answers.json"
    write_journal(journal, [question_entry("QBBBBBBBBBB", "om_bot_b", "b.xlsx")])
    group = FakeGroup()
    group.reply("QBBBBBBBBBB COD")
    landed = threading.Event()

    def collect_once():
        messages, staged = sync_group(group, root)
        if read_journal(journal)["entries"][0].get("answer"):
            landed.set()
        return len(messages), len(staged)

    def slow_scan(name):
        if name == "feishu":
            assert landed.wait(timeout=8), "慢扫描期间后台收集未落盘其他票答复"
        return 0, "", ""

    args = SimpleNamespace(root=root, reference=None, interval=1, once=True,
                           log_days=30, config=root / "no-mail.toml",
                           local_input=root / "local-input", collect_interval=1)
    with redirect_stdout(io.StringIO()):
        assert lite_daemon.run(args, run_scan=slow_scan, collect_once=collect_once) == 0
    heartbeat = json.loads((root / "daemon-heartbeat.json").read_text(encoding="utf-8"))
    assert heartbeat["collector"]["enabled"] is True
    assert heartbeat["collector"]["last_result"] == "messages=1 staged=0"
    assert read_journal(journal)["entries"][0]["answer"]["answer"] == "COD"


# --- A10：归档按键索引 O(1) 点查、首页免全读 index.jsonl、归档产物重定位 -------------


def test_a10_archive_lookup_and_dashboard_avoid_full_index_read(tmp_path):
    root = tmp_path / "intake"
    task = "om_arch"
    directory = root / task
    (directory / "output").mkdir(parents=True)
    (directory / "input").mkdir()
    artifact = directory / "output" / "出口台账表体.xlsx"
    artifact.write_bytes(b"book")
    (directory / "done.json").write_text(json.dumps({
        "status": "ready", "business_identity": "SYN-ARCH", "issues": [],
        "artifacts": [{"path": str(artifact), "filename": artifact.name, "sha256": "x"}]}),
        encoding="utf-8")
    archive_mod.archive_task(root, task, {
        "kind": "feishu", "tickets": ["SYN-ARCH"], "source_id": task})

    def forbidden_read(_root):
        raise AssertionError("日常去重与首页不应全量读取 index.jsonl")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(archive_mod, "_read_index", forbidden_read)
        assert archive_mod.is_archived(root, task)
        assert archive_mod.find(root, ticket="SYN-ARCH")[0]["task"] == task
        assert archive_mod.find(root, source_id=task)[0]["location"] == f"archive/{task}"
        assert [item["task"] for item in dashboard_state.archived_records(root)] == [task]

        record = dashboard_state.archived_record(root, task)
        assert record["state"] == "archived"
        assert Path(record["artifacts"][0]["path"]).is_file()
        assert Path(record["artifacts"][0]["path"]).is_relative_to(root / "archive" / task)

        # 首页不扫描全量索引；显式检索才走全量查询
        with pytest.raises(AssertionError):
            archive_mod.recent(root, query="SYN-ARCH")
