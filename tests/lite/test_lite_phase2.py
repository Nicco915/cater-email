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
                               confirm_difference, distribute_replies, ticket_ask)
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
        self.notices = []     # 投递完成等状态通知：(request_id, message_id, text)
        self.replies = []

    def send(self, kind, content, *, request_id=None):
        text = content.get("text", "")
        if "邮件已发送" in text:
            message_id = f"om_n{len(self.notices) + 1}"
            self.notices.append((request_id, message_id, text))
            return message_id
        message_id = f"om_q{len(self.questions) + 1}"
        self.questions.append((request_id, message_id, text))
        return message_id

    def history(self, start_time):
        return iter(list(self.replies))

    def reply(self, text, *, parent_id=None):
        self.replies.append(dict(
            chat_id=self.chat_id, msg_type="text", deleted=False,
            message_id=f"om_r{len(self.replies) + 1}", parent_id=parent_id,
            sender={"sender_type": "user"}, mentions=[],
            body={"content": json.dumps({"text": text}, ensure_ascii=False)}))


def sync_replies(group, root):
    """Journal group replies into ticket files, as the unified collector does."""
    distribute_replies(group, root, list(group.history(0)))


def make_eml(subject, *, html="<p>见附件。</p>", text="见附件。", attachments=(),
             message_id="<m@test>", sender=SENDER, in_reply_to=None):
    message = EmailMessage()
    message["From"] = sender
    message["To"] = MONITOR
    message["Subject"] = subject
    message["Message-ID"] = message_id
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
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


def locate(root, task):
    """A task's directory: delivered tasks auto-archive out of the active area."""
    archived = Path(root) / "archive" / task
    return archived if archived.exists() else Path(root) / task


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


def test_destination_label_does_not_cross_newlines_into_signature():
    # 正文以"……目的国"结尾、签名换行紧跟英文时，标签取值不得跨行吞掉签名词，
    # 也不得把 "Best" 逐字符回退成 "Be" 误配比利时（2026-12-08 联调实报）。
    body = "两台 SEM655D 混合目的国\n\nBest Regards\nChonghuang Zhong"
    result = derive_destination("转发：CQLMIT261208M-5/6 两台SEM655D 混合目的国", body)
    assert result is None or result["alpha3"] != "BEL"
    same_line = derive_destination("", "目的国：Best Regards")
    assert same_line is None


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


def test_machine_recipe_rejects_unknown_destination_typo(tmp_path):
    # 实机验收回归：错别字「哈萨尔斯坦」不得原样写入沟通表（blocking=True 由外层定格）
    result = run_local([M2_WORKBOOK, BODY_1433], tmp_path, None, references=REFS,
                       ask=lambda _: "哈萨尔斯坦")
    assert result["status"] == "waiting_input"
    assert any(issue["code"] == "UNKNOWN_COUNTRY" and issue["blocking"]
               for issue in result["issues"])
    assert not list(tmp_path.glob("*.xlsx"))


def test_ask_business_normalizes_correction_label_and_embedded_alpha3(tmp_path):
    # 实机验收回归：「更正：目的国为哈萨克斯坦」与「刚果(金)，COD」均应规范映射
    captured = {}

    def fake_run_agent(complete, prompt, handlers, schemas, history_path, **kwargs):
        handlers["ask_business"]("请确认本票目的国。")
        captured.update(kwargs["facts"]["1"])
        return {"status": "waiting_input", "issues": [], "artifacts": []}

    import cater.lite.cli as cli_mod
    import cater.lite.recipes as recipes_mod
    from unittest.mock import patch
    for reply, expected in [
        ("更正：目的国为哈萨克斯坦", {"alpha3": "KAZ", "name": "哈萨克斯坦", "raw": "更正：目的国为哈萨克斯坦"}),
        ("刚果(金)，COD", {"alpha3": "COD", "name": "刚果（金）", "raw": "刚果(金)，COD"}),
    ]:
        captured.clear()
        with patch.object(cli_mod, "run_agent", fake_run_agent), \
                patch.object(recipes_mod, "read_recipe", return_value=None):
            run_local([M2_WORKBOOK, BODY_1433], tmp_path, lambda *_: None,
                      references=REFS, ask=lambda _: reply)
        assert captured == expected


# --- 票内飞书问答 ---------------------------------------------------------------


def test_per_ticket_answers_never_leak_across_tickets(tmp_path):
    group = FakeGroup()
    ask1 = ticket_ask(group, tmp_path / "t1" / "output" / "feishu-answers.json", "a.xlsx")
    ask2 = ticket_ask(group, tmp_path / "t2" / "output" / "feishu-answers.json", "b.xlsx")
    with pytest.raises(AwaitingAnswer):
        ask1("请确认本票目的国。")
    with pytest.raises(AwaitingAnswer):
        ask2("请确认本票目的国。")
    assert len(group.questions) == 2  # 每票各发一次问题
    qid1 = group.questions[0][0]
    group.reply(f"{qid1} TZA 坦桑尼亚")
    sync_replies(group, tmp_path)
    assert ask1("请确认本票目的国。") == "TZA 坦桑尼亚"
    with pytest.raises(AwaitingAnswer):
        ask2("请确认本票目的国。")  # 他票答复不串票
    assert len(group.questions) == 2  # 重问不重复发


def test_quoted_reply_and_restart_recovery(tmp_path):
    group = FakeGroup()
    journal = tmp_path / "om_t1" / "output" / "feishu-answers.json"
    with pytest.raises(AwaitingAnswer):
        ticket_ask(group, journal, "a.xlsx")("请确认本票目的国。")
    _, message_id, _ = group.questions[0]
    group.reply("KAZ 哈萨克斯坦", parent_id=message_id)
    sync_replies(group, tmp_path)
    # 模拟重启：新进程只凭票内 journal 恢复同一问题
    assert ticket_ask(group, journal, "a.xlsx")("请确认本票目的国。") == "KAZ 哈萨克斯坦"
    assert len(group.questions) == 1


def test_reworded_question_reuses_outstanding_entry(tmp_path):
    group = FakeGroup()
    ask = ticket_ask(group, tmp_path / "om_t1" / "output" / "feishu-answers.json", "a.xlsx")
    with pytest.raises(AwaitingAnswer):
        ask("请确认本票目的国。")
    with pytest.raises(AwaitingAnswer):
        ask("请问本票的目的国是哪个国家？")  # 模型换措辞重问同一疑问
    assert len(group.questions) == 1  # 未答复期间不向群里重复发
    group.reply(f"{group.questions[0][0]} TZA 坦桑尼亚")
    sync_replies(group, tmp_path)
    assert ask("请问本票的目的国是哪个国家？") == "TZA 坦桑尼亚"
    assert len(group.questions) == 1


def test_reply_quoting_any_outstanding_question_resumes_the_ticket(tmp_path):
    group = FakeGroup()
    journal = tmp_path / "om_t1" / "output" / "feishu-answers.json"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(json.dumps({"entries": [
        {"question": "旧问法", "context": "a.xlsx", "question_id": "QOLD000000",
         "start_time": 1, "message_id": "om_old"},
        {"question": "新问法", "context": "a.xlsx", "question_id": "QNEW000000",
         "start_time": 2, "message_id": "om_new"}]}), encoding="utf-8")
    group.reply("坦桑尼亚", parent_id="om_new")  # 用户引用的是最新那条遗留问题
    sync_replies(group, tmp_path)
    found = ask_business_question(group, journal, "第三问法", context="a.xlsx")
    assert found["answer"] == "坦桑尼亚"
    assert len(group.questions) == 0  # 等答复期间没有新发问题
    # 同一未决疑问的遗留问法共享答复；原文重问直接复用旧答复
    assert ask_business_question(group, journal, "新问法",
                                 context="a.xlsx")["answer"] == "坦桑尼亚"
    assert len(group.questions) == 0
    # 答复后换措辞再问是新一轮澄清：新编号、关联上一轮，不复用旧答复
    assert ask_business_question(group, journal, "请补充目的国三字码",
                                 context="a.xlsx") is None
    assert len(group.questions) == 1
    state = json.loads(journal.read_text(encoding="utf-8"))
    clarification = state["entries"][-1]
    assert clarification["previous"] == "QNEW000000"
    assert clarification["question"] == "请补充目的国三字码"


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
    group_dir = locate(root, results[0]["task"])  # 已交付：自动归档到 archive/
    assert (group_dir / "original.eml").read_bytes() == raw
    staged = json.loads((group_dir / "group.json").read_text(encoding="utf-8"))
    assert staged["mail_destination"]["alpha3"] == "KAZ"
    subtask = json.loads((group_dir / "subtasks" / "t1" / "subtask.json")
                         .read_text(encoding="utf-8"))
    assert subtask["destination"]["alpha3"] == "KAZ"
    assert subtask["destination"]["evidence"]  # 目的国来源可审计
    assert subtask["destination_conflict"] is None
    assert len(group.notices) == 1  # 邮件送达后在群里提示一次
    assert "邮件已发送" in group.notices[0][2] and "2 个出表文件" in group.notices[0][2]
    again = cycle(mailbox, group, root)
    assert again == [] and len(mailbox.sent) == 1  # 已归档：退出活跃扫描，不重扫不重发
    assert len(group.notices) == 1  # 不重复提示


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
    subtask = json.loads((locate(root, results[0]["task"]) / "subtasks" / "t1" / "subtask.json")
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
    group_dir = locate(root, results[0]["task"])  # 已交付归档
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
    journal = json.loads(next((root / "archive").glob(
        "mail-*/subtasks/t1/output/feishu-answers.json")).read_text(encoding="utf-8"))
    assert journal["entries"][0]["answer"]["answer"] == "ARE 阿联酋"  # 票内答复随档留查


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
    receipts = json.loads(next((root / "archive").glob("mail-*/delivery.json"))
                          .read_text(encoding="utf-8"))  # 恢复确认后自动归档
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
    group_dir = locate(root, group_dir.name)  # 补发成功后自动归档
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
    assert not (locate(root, group_dir.name) / "resend.ok").exists()  # 交付后自动归档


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
    receipts = json.loads(next((root / "archive").glob("mail-*/delivery.json"))
                          .read_text(encoding="utf-8"))  # 确认送达后自动归档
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


# --- 2B 补件：允许名单用户回复原线程补正文业务表 ------------------------------------

MACHINE_BODY_NO_TABLE = "<html><body><p>整机资料，业务表稍后补。目的国：哈萨克斯坦</p></body></html>"


def supplement_html_with_table():
    """回复正文：新写的业务表在前，引用的原信历史在 blockquote 里。"""
    original = BODY_1433.read_text(encoding="utf-8")
    quoted = "<blockquote><p>整机资料，业务表稍后补。</p></blockquote>"
    if "</body>" in original:
        return original.replace("</body>", quoted + "</body>")
    return original + quoted


def stage_machine_without_table(mailbox, group, root):
    cycle(mailbox, group, root)
    raw = make_eml("哈萨克斯坦 CQLMIT261026M-2 整机", html=MACHINE_BODY_NO_TABLE,
                   text="整机资料，业务表稍后补。目的国：哈萨克斯坦",
                   attachments=[(M2_WORKBOOK.name, M2_WORKBOOK.read_bytes())],
                   message_id="<2b-missing@test>")
    mailbox.messages.append(raw)
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "waiting_input"  # 正文缺业务表，无法出表
    return root / results[0]["task"]


def test_body_supplement_resumes_same_task_and_replies_once_on_thread(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    group_dir = stage_machine_without_table(mailbox, group, root)
    original_bytes = (group_dir / "original.eml").read_bytes()

    mailbox.messages.append(make_eml("Re: 哈萨克斯坦 CQLMIT261026M-2 整机",
                                     html=supplement_html_with_table(),
                                     message_id="<2b-supplement@test>",
                                     in_reply_to="<2b-missing@test>"))
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "ready", results
    assert results[0]["task"] == group_dir.name  # 关联原任务，不另建
    group_dir = locate(root, group_dir.name)  # 交付后自动归档到 archive/
    assert not [d for d in root.glob("mail-*") if d.is_dir()]  # 活跃区无第二份任务
    assert (group_dir / "original.eml").read_bytes() == original_bytes  # 原信未替换
    assert len(mailbox.sent) == 1  # 补齐后仍在原线程回一封
    assert mailbox.sent[0].in_reply_to == "<2b-missing@test>"
    assert mailbox.sent[0].recipient == SENDER
    index = json.loads((group_dir / "supplements.json").read_text(encoding="utf-8"))
    assert [entry["status"] for entry in index] == ["applied"]
    assert index[0]["kind"] == "body"
    assert len(list((group_dir / "supplements").glob("*.eml"))) == 1  # 补件 MIME 留档

    again = cycle(mailbox, group, root)
    assert again == [] and len(mailbox.sent) == 1  # 归档后退出活跃扫描，不重扫不重复


def test_same_subject_new_thread_is_not_a_supplement(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    mailbox.messages.append(make_eml("目的国：阿联酋 QM35 配件", message_id="<thread-a@test>",
                                     attachments=[(QM35.name, QM35.read_bytes())]))
    results = cycle(mailbox, group, root)
    first_task = results[0]["task"]
    mailbox.messages.append(make_eml("目的国：阿联酋 QM35 配件",  # 同主题、无线程头
                                     message_id="<thread-b@test>",
                                     attachments=[(QM35.name, QM35.read_bytes())]))
    cycle(mailbox, group, root)
    assert len([d for d in root.glob("mail-*") if d.is_dir()]) == 2  # 独立新任务
    assert not (root / first_task / "supplements.json").exists()  # 原任务未收到补件


def test_duplicate_supplement_is_applied_once(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    group_dir = stage_machine_without_table(mailbox, group, root)
    supplement = make_eml("Re: 哈萨克斯坦 CQLMIT261026M-2 整机",
                          html=supplement_html_with_table(),
                          message_id="<dup-supplement@test>",
                          in_reply_to="<2b-missing@test>")
    mailbox.messages.append(supplement)
    mailbox.messages.append(supplement)  # 重扫/重复取件
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "ready"
    group_dir = locate(root, group_dir.name)  # 交付后自动归档
    index = json.loads((group_dir / "supplements.json").read_text(encoding="utf-8"))
    assert len(index) == 1  # 按消息身份去重，只应用一次
    assert len(list((group_dir / "supplements").glob("*.html"))) == 1


def test_supplement_from_non_allowlisted_sender_is_ignored(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    group_dir = stage_machine_without_table(mailbox, group, root)
    mailbox.messages.append(make_eml("Re: 哈萨克斯坦 CQLMIT261026M-2 整机",
                                     html=supplement_html_with_table(),
                                     message_id="<evil-supplement@test>",
                                     sender="stranger@evil.example",
                                     in_reply_to="<2b-missing@test>"))
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "waiting_input"  # 任务原地不动
    assert not (group_dir / "supplements.json").exists()
    assert len([d for d in root.glob("mail-*") if d.is_dir()]) == 1
    assert not mailbox.sent


def test_multi_subtask_body_supplement_is_shared_and_merges_one_reply(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    mailbox.messages.append(make_eml("两票整机", html="<p>两票整机，业务表稍后补。</p>",
                                     attachments=[("M2-a.xlsx", M2_WORKBOOK.read_bytes()),
                                                  ("M2-b.xlsx", M2_WORKBOOK.read_bytes())],
                                     message_id="<2c-missing@test>"))
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "waiting_input"
    assert group.questions == []  # 缺业务表时配方未匹配，尚未走到目的国询问

    mailbox.messages.append(make_eml("Re: 两票整机", html=supplement_html_with_table(),
                                     message_id="<2c-supplement@test>",
                                     in_reply_to="<2c-missing@test>"))
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "waiting_input"
    assert len(group.questions) == 2  # 正文补件全组共享，两票各自问目的国

    group.reply(f"{group.questions[0][0]} KAZ 哈萨克斯坦")
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "waiting_input"  # 一票未答复，不合并发送
    assert not mailbox.sent

    group.reply(f"{group.questions[1][0]} KAZ 哈萨克斯坦")
    results = cycle(mailbox, group, root)
    assert results[0]["status"] == "ready", results
    assert len(mailbox.sent) == 1  # 全部齐备后原线程仍只回一封
    assert len(mailbox.sent[0].attachments) == 4
    group_dir = locate(root, results[0]["task"])  # 交付后自动归档
    index = json.loads((group_dir / "supplements.json").read_text(encoding="utf-8"))
    assert index[0]["kind"] == "body" and index[0]["subtask"] is None


def ticket_needs_extra(sources, output, complete, **kwargs):
    names = {Path(source).name for source in sources}
    if "extra.xlsx" in names:
        return ready_ticket(sources, output, complete, **kwargs)
    return {"status": "waiting_input", "artifacts": [],
            "issues": [{"code": "MISSING_MATERIAL", "message": "缺补充工作簿"}]}


def test_attachment_supplement_attributed_to_single_subtask(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    mailbox.messages.append(make_eml("缺件票", message_id="<att-orig@test>",
                                     attachments=[("t.xlsx", b"data")]))
    results = cycle(mailbox, group, root, run_ticket=ticket_needs_extra)
    assert [issue["code"] for issue in results[0]["issues"]] == ["MISSING_MATERIAL"]
    group_dir = root / results[0]["task"]
    assert (group_dir / "subtasks" / "t1" / "blocked.json").exists()  # 已停住

    mailbox.messages.append(make_eml("Re: 缺件票", message_id="<att-supplement@test>",
                                     in_reply_to="<att-orig@test>",
                                     attachments=[("extra.xlsx", b"extra-data")]))
    results = cycle(mailbox, group, root, run_ticket=ticket_needs_extra)
    assert results[0]["status"] == "ready", results
    assert len(mailbox.sent) == 1
    group_dir = locate(root, group_dir.name)  # 交付后自动归档
    assert not (group_dir / "subtasks" / "t1" / "blocked.json").exists()  # 同目录恢复
    assert (group_dir / "attachments" / "t.xlsx").read_bytes() == b"data"  # 原件未动
    assert not (group_dir / "attachments" / "extra.xlsx").exists()  # 补件不混入原件
    assert (group_dir / "supplements" / "extra.xlsx").read_bytes() == b"extra-data"
    index = json.loads((group_dir / "supplements.json").read_text(encoding="utf-8"))
    assert index[0]["kind"] == "attachments" and index[0]["subtask"] == "t1"


def test_attachment_supplement_ambiguous_subtasks_halts_group(tmp_path):
    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    mailbox.messages.append(make_eml("两票缺件", message_id="<multi-att@test>",
                                     attachments=[("a.xlsx", b"a"), ("b.xlsx", b"b")]))
    results = cycle(mailbox, group, root, run_ticket=ticket_needs_extra)
    assert results[0]["status"] == "waiting_input"

    mailbox.messages.append(make_eml("Re: 两票缺件", message_id="<multi-att-supplement@test>",
                                     in_reply_to="<multi-att@test>",
                                     attachments=[("extra.xlsx", b"x")]))
    results = cycle(mailbox, group, root, run_ticket=ticket_needs_extra)
    assert [issue["code"] for issue in results[0]["issues"]] == ["SUPPLEMENT_CONFLICT"]
    group_dir = root / results[0]["task"]
    conflict = json.loads((group_dir / "supplement-conflict.json").read_text(encoding="utf-8"))
    assert "无法唯一归属" in conflict["reason"]
    assert not mailbox.sent  # 停住，不发送
    assert not (group_dir / "supplements").exists()  # 冲突补件不落任务内容


def test_attachment_supplement_same_name_replaces_versioned(tmp_path):
    """同名补件在唯一归属时按版本替换：原件不动，新表入 supplements/<版本>/，重验后交付。"""
    from cater.lite.mailintake import subtask_sources

    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    mailbox.messages.append(make_eml("缺件票", message_id="<clash-orig@test>",
                                     attachments=[("t.xlsx", b"data")]))
    cycle(mailbox, group, root, run_ticket=ticket_needs_extra)
    group_dir = next(d for d in root.glob("mail-*") if d.is_dir())

    mailbox.messages.append(make_eml("Re: 缺件票", message_id="<clash-supplement@test>",
                                     in_reply_to="<clash-orig@test>",
                                     attachments=[("t.xlsx", b"other")]))
    seen = []

    def capturing(sources, output, complete, **kwargs):
        contents = {Path(source).name: Path(source).read_bytes() for source in sources}
        seen.append(contents)
        return ready_ticket(sources, output, complete, **kwargs)

    results = cycle(mailbox, group, root, run_ticket=capturing)
    assert results[0]["status"] == "ready", results
    group_dir = locate(root, group_dir.name)
    assert (group_dir / "attachments" / "t.xlsx").read_bytes() == b"data"  # 原件未被覆盖
    index = json.loads((group_dir / "supplements.json").read_text(encoding="utf-8"))
    assert index[-1]["kind"] == "replacement" and index[-1]["replaces"] == ["t.xlsx"]
    replacement = group_dir / "supplements" / index[-1]["eml"].removesuffix(".eml") / "t.xlsx"
    assert replacement.read_bytes() == b"other"  # 版本化替换留档
    assert seen and seen[-1]["t.xlsx"] == b"other"  # 制单实际读到替换后的工作簿
    assert len(mailbox.sent) == 1


def test_late_supplement_never_reopens_completed_or_send_pending(tmp_path):
    mailbox, group, root = deliver_setup(tmp_path)
    results = cycle(mailbox, group, root, run_ticket=ready_ticket)
    assert results[0]["status"] == "ready"
    task = results[0]["task"]
    mailbox.messages.append(make_eml("Re: 目的国：阿联酋", message_id="<late@test>",
                                     in_reply_to="<smtp@test>"))
    results = cycle(mailbox, group, root, run_ticket=ready_ticket)
    assert results == []  # 已交付归档：退出活跃扫描
    assert mailbox.send_attempts == 1  # 已完成任务不重开不重发
    group_dir = locate(root, task)
    index = json.loads((group_dir / "supplements.json").read_text(encoding="utf-8"))
    assert index[0]["status"] == "ignored_completed"  # 晚到补件写回归档目录留档
    assert not (group_dir / "supplements").exists()

    mailbox2, group2, root2 = deliver_setup(tmp_path / "second")
    mailbox2.fail_next_send = SendUnknownError("提交后连接中断")
    results = cycle(mailbox2, group2, root2, run_ticket=ready_ticket)
    assert [issue["code"] for issue in results[0]["issues"]] == ["SEND_UNKNOWN"]
    mailbox2.messages.append(make_eml("Re: 目的国：阿联酋", message_id="<late2@test>",
                                      in_reply_to="<smtp@test>"))
    results = cycle(mailbox2, group2, root2, run_ticket=ready_ticket)
    assert [issue["code"] for issue in results[0]["issues"]] == ["SEND_UNKNOWN"]
    assert mailbox2.send_attempts == 1  # 发送未知任务不被补件隐式重发
    index = json.loads(next(root2.glob("mail-*/supplements.json"))
                       .read_text(encoding="utf-8"))
    assert index[0]["status"] == "ignored_send_pending"


# --- 核验拒绝定格（STANDARD_REJECTED）：确定性失败不重试，恢复后可重跑 ---------


def test_standard_rejection_blocks_subtask_instead_of_retrying(tmp_path):
    from cater.lite import ops
    from cater.lite.dashboard.state import dir_state
    from cater.lite.standard import StandardRejected

    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    mailbox.messages.append(make_eml("目的国：阿联酋", message_id="<rej@test>",
                                     attachments=[("t.xlsx", b"data")]))
    calls = {"n": 0}

    def rejecting_ticket(sources, output, complete, **kwargs):
        calls["n"] += 1
        raise StandardRejected("整机邮件字段须来自同一行")

    results = cycle(mailbox, group, root, run_ticket=rejecting_ticket)
    assert {issue["code"] for issue in results[0]["issues"]} == {"STANDARD_REJECTED"}
    subtask = next(root.glob("mail-*/subtasks/t1"))
    blocked = json.loads((subtask / "blocked.json").read_text(encoding="utf-8"))
    assert blocked["issues"][0]["message"] == "整机邮件字段须来自同一行"
    assert "整机邮件字段须来自同一行" in dir_state(subtask)["detail"]

    cycle(mailbox, group, root, run_ticket=rejecting_ticket)
    assert calls["n"] == 1  # 已定格：不再每轮重试

    ops.restore(root, results[0]["task"], "t1")
    cycle(mailbox, group, root, run_ticket=rejecting_ticket)
    assert calls["n"] == 2  # 恢复后重新核验


def test_transient_process_error_retries_with_backoff_then_freezes(tmp_path):
    from cater.lite import ops

    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    mailbox.messages.append(make_eml("目的国：阿联酋", message_id="<err@test>",
                                     attachments=[("t.xlsx", b"data")]))
    calls = {"n": 0}

    def flaky_ticket(sources, output, complete, **kwargs):
        calls["n"] += 1
        raise RuntimeError("network down")

    results = cycle(mailbox, group, root, run_ticket=flaky_ticket)
    assert {issue["code"] for issue in results[0]["issues"]} == {"RETRY_SCHEDULED"}
    subtask = next(root.glob("mail-*/subtasks/t1"))
    assert not (subtask / "blocked.json").exists()

    cycle(mailbox, group, root, run_ticket=flaky_ticket)
    assert calls["n"] == 1  # 退避未到期：不重复运行

    def make_due():
        retry = json.loads((subtask / "retry.json").read_text(encoding="utf-8"))
        retry["next_at"] = 0
        (subtask / "retry.json").write_text(json.dumps(retry), encoding="utf-8")

    make_due()  # 模拟重试到期
    results = cycle(mailbox, group, root, run_ticket=flaky_ticket)
    assert calls["n"] == 2
    assert {issue["code"] for issue in results[0]["issues"]} == {"RETRY_SCHEDULED"}

    for _ in range(2):  # 第 3、4 次失败：额外重试耗尽，定格需人工
        make_due()
        results = cycle(mailbox, group, root, run_ticket=flaky_ticket)
    assert calls["n"] == 4
    assert {issue["code"] for issue in results[0]["issues"]} == {"RETRY_EXHAUSTED"}
    assert (subtask / "blocked.json").exists()
    cycle(mailbox, group, root, run_ticket=flaky_ticket)
    assert calls["n"] == 4  # 定格后不再自动重试

    ops.restore(root, results[0]["task"], "t1")  # 人工恢复：次数清零重跑
    assert not (subtask / "retry.json").exists()
    cycle(mailbox, group, root, run_ticket=flaky_ticket)
    assert calls["n"] == 5


def test_run_scanned_ticket_converts_standard_rejection(tmp_path):
    from cater.lite.cli import run_scanned_ticket
    from cater.lite.standard import StandardRejected

    directory = tmp_path / "local-1"
    directory.mkdir()
    result = run_scanned_ticket(
        directory, lambda: (_ for _ in ()).throw(StandardRejected("标准件值与原件不符")),
        source="local")
    assert result["status"] == "blocked"
    assert result["issues"][0]["code"] == "STANDARD_REJECTED"
    assert result["issues"][0]["message"] == "标准件值与原件不符"


def test_agent_stall_blocks_subtask_instead_of_retrying(tmp_path):
    from cater.lite import ops
    from cater.lite.agent import AgentStalled
    from cater.lite.dashboard.state import dir_state

    mailbox = FakeMailbox()
    group = FakeGroup()
    root = tmp_path / "intake"
    cycle(mailbox, group, root)
    mailbox.messages.append(make_eml("目的国：阿联酋", message_id="<stall@test>",
                                     attachments=[("t.xlsx", b"data")]))
    calls = {"n": 0}

    def stalling_ticket(sources, output, complete, **kwargs):
        calls["n"] += 1
        raise AgentStalled("模型调用轮数已达上限")

    results = cycle(mailbox, group, root, run_ticket=stalling_ticket)
    assert {issue["code"] for issue in results[0]["issues"]} == {"AGENT_STALLED"}
    subtask = next(root.glob("mail-*/subtasks/t1"))
    blocked = json.loads((subtask / "blocked.json").read_text(encoding="utf-8"))
    assert blocked["issues"][0]["message"] == "模型调用轮数已达上限"
    assert "模型调用轮数已达上限" in dir_state(subtask)["detail"]

    cycle(mailbox, group, root, run_ticket=stalling_ticket)
    assert calls["n"] == 1  # 轮数耗尽是准确定性的：定格不再白烧 API

    ops.restore(root, results[0]["task"], "t1")
    cycle(mailbox, group, root, run_ticket=stalling_ticket)
    assert calls["n"] == 2  # 恢复后重新尝试


def test_run_agent_raises_agent_stalled_at_step_budget(tmp_path):
    from cater.lite.agent import AgentStalled, run_agent

    def keep_calling(messages, tools):
        return {"role": "assistant", "content": None,
                "tool_calls": [{"id": "c1", "type": "function",
                                "function": {"name": "noop", "arguments": "{}"}}]}

    handlers = {"noop": lambda: {"ok": True}}
    schemas = {"noop": ("什么也不做", {})}
    with pytest.raises(AgentStalled, match="模型调用轮数已达上限"):
        run_agent(keep_calling, "prompt", handlers, schemas,
                  tmp_path / "conversation.json", max_steps=3)


def test_run_agent_giving_up_without_tool_call_is_agent_stalled(tmp_path):
    from cater.lite.agent import AgentStalled, run_agent

    def gives_up(messages, tools):
        return {"role": "assistant",
                "content": "问答通道始终只返回同一句答复，无法获得邮件数据。"}

    with pytest.raises(AgentStalled, match="无法获得邮件数据"):
        run_agent(gives_up, "prompt", {}, {}, tmp_path / "conversation.json")


def test_run_agent_empty_reply_freezes_without_tool_calls(tmp_path):
    # 审核第 5 项：无工具调用的空回复属于模型异常结束，直接定格而非消耗技术重试；
    # 网络异常（URLError/SSLError 等）仍由扫描层走技术重试
    from cater.lite.agent import AgentStalled, run_agent

    def empty_reply(messages, tools):
        return {"role": "assistant", "content": None}

    with pytest.raises(AgentStalled, match="空回复"):
        run_agent(empty_reply, "prompt", {}, {}, tmp_path / "conversation.json")


def test_run_scanned_ticket_converts_agent_stall(tmp_path):
    from cater.lite.agent import AgentStalled
    from cater.lite.cli import run_scanned_ticket

    directory = tmp_path / "local-1"
    directory.mkdir()
    result = run_scanned_ticket(
        directory, lambda: (_ for _ in ()).throw(AgentStalled("模型调用轮数已达上限")),
        source="local")
    assert result["status"] == "blocked"
    assert result["issues"][0]["code"] == "AGENT_STALLED"
    assert result["issues"][0]["message"] == "模型调用轮数已达上限"


def test_pending_tasks_skips_blocked_directories(tmp_path):
    directory = tmp_path / "local-1"
    (directory / "input").mkdir(parents=True)
    (directory / "input" / "a.xlsx").write_bytes(b"x")
    assert [item[0].name for item in pending_tasks(tmp_path)] == ["local-1"]
    (directory / "blocked.json").write_text("{}", encoding="utf-8")
    assert list(pending_tasks(tmp_path)) == []


def test_run_local_wraps_verification_valueerror_as_standard_rejected(tmp_path, monkeypatch):
    import cater.lite.standard as standard
    from cater.lite.standard import StandardRejected

    def boom(*args, **kwargs):
        raise ValueError("整机邮件字段须来自同一行")
    monkeypatch.setattr(standard, "run_standard", boom)
    with pytest.raises(StandardRejected, match="整机邮件字段须来自同一行"):
        run_local([QM30], tmp_path / "out", None, ask=lambda q: "1")


def test_run_standard_accepts_wrapped_invoice_total_cell(tmp_path):
    """生产首单回归：模型把 invoice_total_cell 包成 {source:{cell:...}} 时同样可核验。"""
    from cater.core.parsing.workbook import load_workbook_pair
    from cater.lite.standard import run_standard

    out = tmp_path / "first"
    waiting = run_local([QM30], out, None, ask=lambda q: "ARE 阿联酋")
    assert waiting["issues"][0]["code"] == "INVOICE_DIFFERENCE"
    doc = json.loads((out / "standard.json").read_text(encoding="utf-8"))
    cell = doc["invoice_total_cell"]
    doc["invoice_total_cell"] = {"source": {
        "type": "workbook", "file": QM30.name, "sheet": "Invoice ", "cell": cell}}
    wrapped = tmp_path / "wrapped.json"
    wrapped.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    wb, _ = load_workbook_pair(str(QM30))
    pending = dict(ticket="CQLALB261103KHCB", currency="USD", final_total="8289.96",
                   invoice_total="8289.14", difference="0.82")
    result = run_standard(wrapped, {QM30.name: wb}, str(tmp_path / "second"),
                          references=REFS, answers={"1": {"alpha3": "ARE", "name": "阿联酋"}},
                          confirmations=[dict(pending, type="invoice_difference_confirmed",
                                              channel="feishu", reply_id="om_test")])
    assert result["status"] == "ready", result["issues"]


def test_run_standard_accepts_invoice_number_on_next_line(tmp_path):
    """生产第二单回归：'INVOICE NO.:\\n<NUMBER>\\n\\nPRICE EFF DATE: ...' 应识别第二行号码。"""
    import openpyxl
    from cater.core.parsing.workbook import load_workbook_pair
    from cater.lite.standard import run_standard

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "CI-For Dealer (2)"
    ws["E10"] = "INVOICE NO.:  \nCQLUIL260812HCB-BEECS\n\nPRICE EFF DATE: AUG.12, 2026\n"
    ws["B19"], ws["C19"], ws["D19"], ws["E19"], ws["F19"] = "1R0774", 2, 10, 0.5, 20
    ws["G19"] = "CN"
    ws["L19"], ws["M19"], ws["N19"] = "8421999090", "滤芯", "1||3|滤芯"
    ws["F20"] = 20
    pl = wb.create_sheet("Packing List")
    pl["G23"], pl["J23"] = 1, 20
    src = tmp_path / "multi-line.xlsx"
    wb.save(src)
    loaded, _ = load_workbook_pair(str(src))
    doc = {
        "version": 1, "kind": "parts",
        "invoice_no": {"source": {"type": "workbook", "file": src.name,
                                  "sheet": "CI-For Dealer (2)", "cell": "E10"}},
        "destination_answer": "1",
        "gross_weight": {"source": {"type": "workbook", "file": src.name,
                                    "sheet": "Packing List", "cell": "J23"}},
        "packages": {"source": {"type": "workbook", "file": src.name,
                                "sheet": "Packing List", "cell": "G23"}},
        "invoice_total_cell": "F20",
        "coverage": {"first": 19, "last": 19, "key_column": "B",
                     "amount_column": "F", "total_cell": "F20"},
        "records": [{"row": 19, "fields": {
            key: {"source": {"type": "workbook", "file": src.name,
                             "sheet": "CI-For Dealer (2)", "cell": cell}}
            for key, cell in [("part_code", "B19"), ("qty", "C19"), ("unit_price", "D19"),
                              ("net_weight", "E19"), ("coo", "G19"), ("hs_code", "L19"),
                              ("product_name", "M19"), ("spec", "N19")]}}],
    }
    path = tmp_path / "doc.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    result = run_standard(path, {src.name: loaded}, str(tmp_path / "out"),
                          answers={"1": {"alpha3": "TGO", "name": "多哥"}})
    assert result["status"] == "ready", result["issues"]
    assert result["business_identity"] == "CQLUIL260812HCB-BEECS"
