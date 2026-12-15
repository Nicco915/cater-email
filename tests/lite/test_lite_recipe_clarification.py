"""生产回归（2026-12-15 mail-d6d6a1383bfee838/t1）：

1. 飞书 ``@_user_1英国``（@ 与正文无空格）须剥掉占位符，不能记成国家名；
2. 配方（免模型）通道遇到目的国无法映射/不明确时，必须发新编号澄清问题挂起等待，
   不能静默返回 UNKNOWN_COUNTRY 让外层直接写 blocked.json。
"""
import json
from pathlib import Path

import pytest

from cater.core.api import import_machine_reference
from cater.lite.cli import _parse_business_answer, run_local
from cater.lite.feishu import (_user_reply, apply_replies, distribute_replies,
                               intake_tasks, ticket_ask)
from cater.lite.wakeup import is_deterministic_failure

DATABASE = next(Path("database").glob("*.xlsx"))
REFS = {"machines": import_machine_reference(str(DATABASE))}
M2_WORKBOOK = next(Path("input/邮件研究").glob("*/1433/*CQLMIT261026M-2--*.xlsx"))
BODY_1433 = next(Path("input/邮件研究").glob("*/1433/body_4.html"))


class FakeGroup:
    chat_id = "oc_test"

    def __init__(self):
        self.sent = []
        self.replies = []
        self.clock = 1_797_297_500

    def send(self, kind, content, *, request_id=None):
        self.clock += 10
        message_id = f"om_q{len(self.sent) + 1}"
        self.sent.append({"request_id": request_id, "message_id": message_id,
                          "text": content.get("text", "")})
        return message_id

    def history(self, start_time):
        bot = [dict(chat_id=self.chat_id, msg_type="text", deleted=False,
                    message_id=item["message_id"], create_time=str(self.clock * 1000),
                    sender={"sender_type": "app"}, mentions=[],
                    body={"content": json.dumps({"text": item["text"]})})
               for item in self.sent]
        return iter(sorted(bot + list(self.replies),
                           key=lambda m: int(m.get("create_time", "0"))))

    def reply(self, text, *, parent_id, mentions=()):
        self.clock += 10
        message_id = f"om_r{len(self.replies) + 1}"
        self.replies.append(dict(
            chat_id=self.chat_id, msg_type="text", deleted=False,
            message_id=message_id, parent_id=parent_id,
            create_time=str(self.clock * 1000),
            sender={"sender_type": "user", "id": "ou_business"},
            mentions=list(mentions),
            body={"content": json.dumps({"text": text}, ensure_ascii=False)}))
        return message_id


def _read_journal(out):
    return json.loads((out / "feishu-answers.json").read_text(encoding="utf-8"))


def test_user_reply_strips_glued_mention_and_question_prefix():
    message = dict(
        chat_id="oc_test", msg_type="text", deleted=False, message_id="om_r1",
        parent_id="om_q1", sender={"sender_type": "user"},
        mentions=[{"key": "@_user_1", "name": "cater单据处理"}],
        body={"content": json.dumps({"text": "@_user_1英国"}, ensure_ascii=False)})
    assert _user_reply(message, "oc_test") == "英国"
    message["body"]["content"] = json.dumps({"text": "@_user_1Q8A6FCD95D8 英国"},
                                            ensure_ascii=False)
    state = {"entries": [{"question_id": "Q8A6FCD95D8", "question": "目的国？",
                          "message_id": "om_q1", "context": "m2.xlsx"}]}
    assert apply_replies(state, [message], chat_id="oc_test") is True
    assert state["entries"][0]["answer"]["answer"] == "英国"


def test_parse_business_answer_strips_legacy_glued_mention():
    assert _parse_business_answer("@_user_1英国")["alpha3"] == "GBR"
    assert _parse_business_answer("@_user_1 目的国法国")["alpha3"] == "FRA"


def test_intake_command_strips_glued_mention(tmp_path):
    class FileGroup(FakeGroup):
        def download_attachment(self, message_id, file_key):
            return b"xlsx-bytes"

    group = FileGroup()
    group.replies.append(dict(
        chat_id="oc_test", msg_type="file", deleted=False, message_id="om_file1",
        create_time="1797297500000", sender={"sender_type": "user"}, mentions=[],
        body={"content": json.dumps({"file_name": "part.xlsx", "file_key": "fk"})}))
    group.reply("@_user_1建单\n目的国:美国", parent_id="om_file1",
                mentions=[{"key": "@_user_1"}])
    staged = list(intake_tasks(group, 0, tmp_path))
    assert len(staged) == 1
    ticket_dir, _ = staged[0]
    assert (ticket_dir / "intake-note.txt").read_text(encoding="utf-8") == "目的国:美国"


def test_recipe_unmappable_destination_asks_followup_then_uses_latest_answer(tmp_path):
    out = tmp_path / "t1" / "output"
    out.mkdir(parents=True)
    group = FakeGroup()
    ask = ticket_ask(group, out / "feishu-answers.json", M2_WORKBOOK.name)

    # 第一轮：发出目的国问题并挂起
    first = run_local([M2_WORKBOOK, BODY_1433], out, None, references=REFS, ask=ask)
    assert first["status"] == "waiting_input"
    assert first["issues"][0]["code"] == "AWAITING_ANSWER"
    assert is_deterministic_failure(first) is False
    journal = _read_journal(out)
    q1 = journal["entries"][0]
    q1_mid = q1["message_id"]

    # 业务答了无法映射的「火星」：不得直接返回 UNKNOWN_COUNTRY 让外层定格，
    # 而应发新编号澄清问题并挂起（结果不是确定性定格）
    group.reply("火星", parent_id=q1_mid)
    distribute_replies(group, tmp_path, group.replies)
    second = run_local([M2_WORKBOOK, BODY_1433], out, None, references=REFS, ask=ask)
    assert second["status"] == "waiting_input"
    assert second["issues"][0]["code"] == "AWAITING_ANSWER"
    assert is_deterministic_failure(second) is False
    journal = _read_journal(out)
    assert len(journal["entries"]) == 2
    q2 = journal["entries"][1]
    assert q2["question_id"] != q1["question_id"]
    assert q2["field"] == "destination"
    assert q2["previous"] == q1["question_id"]
    assert "火星" in q2["question"]
    assert q2["question"] != q1["question"]

    # 业务按新编号答复「GBR 英国」：必须使用 Q2 的最新答复出表，不能回退到 Q1 的「火星」
    group.reply("GBR 英国", parent_id=q2["message_id"])
    distribute_replies(group, tmp_path, group.replies)
    result = run_local([M2_WORKBOOK, BODY_1433], out, None, references=REFS, ask=ask)
    assert result["status"] == "ready", result["issues"]
    standard = json.loads((out / "standard.json").read_text(encoding="utf-8"))
    # journal 两条已答记录被 seed 为 1/2，配方分支取最新答复 Q2 写入 3
    assert standard["destination_answer"] == "3"
    assert list(out.glob("*.xlsx"))


def test_recipe_legacy_journal_glued_mention_recovers_without_reasking(tmp_path):
    """生产 t1 现场：journal 已记下 '@_user_1英国'，修复后直接按 GBR 出表，不重复发问。"""
    out = tmp_path / "t1" / "output"
    out.mkdir(parents=True)
    (out / "feishu-answers.json").write_text(json.dumps({"entries": [{
        "question_id": "Q8A6FCD95D8", "question": "请确认本票目的国。",
        "context": M2_WORKBOOK.name, "message_id": "om_q1",
        "answer": {"answer": "@_user_1英国", "reply_id": "om_r1",
                   "consumed": True}}]}, ensure_ascii=False), encoding="utf-8")

    group = FakeGroup()
    result = run_local([M2_WORKBOOK, BODY_1433], out, None, references=REFS,
                       ask=ticket_ask(group, out / "feishu-answers.json", M2_WORKBOOK.name))
    assert result["status"] == "ready", result["issues"]
    assert group.sent == []  # 未向群里重复发问
    standard = json.loads((out / "standard.json").read_text(encoding="utf-8"))
    assert standard["destination_answer"] in {"1", "2"}
    assert list(out.glob("*.xlsx"))
