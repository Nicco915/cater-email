"""Verify destination decisions through the production journal and XLSX writer."""
import json

import openpyxl
import pytest

from cater.lite import cli, wakeup
from cater.lite.feishu import distribute_replies, ticket_ask
from test_lite_acceptance_fixes import FakeGroup
from test_lite_submission_feedback import call, make_workbook, parts_doc


def _assert_country(output, expected):
    book = openpyxl.load_workbook(output / "出口台账表体.xlsx", read_only=True)
    try:
        assert book.active["N6"].value == expected
    finally:
        book.close()


def test_ambiguous_latest_answer_blocks_old_submission_until_clarified(tmp_path):
    source = make_workbook(tmp_path / "sample.xlsx")
    ticket = tmp_path / "om_ambiguous"
    output = ticket / "output"
    output.mkdir(parents=True)
    journal = output / "feishu-answers.json"
    journal.write_text(json.dumps({"entries": [
        {"field": "destination", "context": source.name, "question": question, "question_id": key,
         "answer": {"answer": answer, "consumed": True}}
        for question, key, answer in [
            ("最初的目的国？", "QOLD", "TGO 多哥"),
            ("当前目的国？", "QNEW", "刚果")]
    ]}), encoding="utf-8")
    group = FakeGroup()
    ask = ticket_ask(group, journal, source.name)
    document = parts_doc(source, "E11")

    def initial_model(messages, tools):
        if messages[-1]["role"] == "user":
            return call("submit_standard", {"document": document}, "stale")
        feedback = json.loads(messages[-1]["content"])
        assert feedback["code"] == "DESTINATION_CLARIFICATION_REQUIRED"
        assert not list(output.glob("*.xlsx"))
        return call("ask_business", {"question": "请确认 COG 或 COD？",
                                     "field": "destination"}, "clarify")

    assert cli.run_local([source], output, initial_model, ask=ask)["status"] == "waiting_input"
    assert len(group.questions) == 1
    assert not wakeup.ticket_wakeup(ticket)

    group.reply("COD 刚果民主共和国", parent_id=group.questions[0][1])
    distribute_replies(group, tmp_path, [group.messages[-1]])

    def resumed_model(messages, tools):
        reply = json.loads(messages[-1]["content"])
        assert reply["answer"] == "COD 刚果民主共和国"
        document["destination_answer"] = reply["answer_id"]
        return call("submit_standard", {"document": document}, "resolved")

    assert cli.run_local([source], output, resumed_model, ask=ask)["status"] == "ready"
    assert len(group.questions) == 1
    _assert_country(output, "COD")


@pytest.mark.parametrize(("reply", "country"), [("确认", "FRA"), ("目的国：德国", "DEU")])
def test_consumed_weak_confirmation_survives_restart(tmp_path, reply, country):
    source = make_workbook(tmp_path / "sample.xlsx")
    output = tmp_path / "om_weak" / "output"
    journal = output / "feishu-answers.json"
    group = FakeGroup()
    ask = ticket_ask(group, journal, source.name)

    def destination():
        return {"alpha3": "FRA", "name": "法国", "confirmation_needed": True}

    initial_model = lambda *_: call("ask_business", {"question": "目的国？"}, "confirm")
    assert cli.run_local([source], output, initial_model, ask=ask,
                         destination=destination())["status"] == "waiting_input"
    group.reply(reply, parent_id=group.questions[0][1])
    distribute_replies(group, tmp_path, [group.messages[-1]])

    def interrupt(messages, tools):
        assert messages[-1]["tool_call_id"] == "confirm"
        raise ConnectionError("simulated restart before submit")

    with pytest.raises(ConnectionError):
        cli.run_local([source], output, interrupt, ask=ask, destination=destination())

    def submit(messages, tools):
        document = parts_doc(source, "E11")
        document["destination_answer"] = json.loads(messages[-1]["content"])["answer_id"]
        return call("submit_standard", {"document": document}, "submit")

    assert cli.run_local([source], output, submit, ask=ask,
                         destination=destination())["status"] == "ready"
    assert len(group.questions) == 1
    _assert_country(output, country)


def test_changed_weak_candidate_evidence_requires_new_confirmation(tmp_path):
    source = make_workbook(tmp_path / "sample.xlsx")
    output = tmp_path / "om_weak" / "output"
    journal = output / "feishu-answers.json"
    group = FakeGroup()
    ask = ticket_ask(group, journal, source.name)

    def destination(evidence):
        return {"alpha3": "FRA", "name": "法国", "confirmation_needed": True,
                "evidence": [evidence]}

    def ask_destination(*_):
        return call("ask_business", {"question": "目的国？"}, "confirm")

    assert cli.run_local([source], output, ask_destination, ask=ask,
                         destination=destination("旧证据"))["status"] == "waiting_input"
    group.reply("确认", parent_id=group.questions[0][1])
    distribute_replies(group, tmp_path, [group.messages[-1]])

    def interrupt(*_):
        raise ConnectionError("simulated restart before submit")

    with pytest.raises(ConnectionError):
        cli.run_local([source], output, interrupt, ask=ask,
                      destination=destination("旧证据"))

    def submit_old_answer(messages, tools):
        if messages[-1].get("tool_call_id") == "stale":
            assert json.loads(messages[-1]["content"])["code"] == "DESTINATION_CONFIRMATION_REQUIRED"
            return call("ask_business", {"question": "目的国？"}, "confirm_new")
        return call("submit_standard", {"document": parts_doc(source, "E11")}, "stale")

    assert cli.run_local([source], output, submit_old_answer, ask=ask,
                         destination=destination("新证据"))["status"] == "waiting_input"
    assert not list(output.glob("*.xlsx"))
    assert len(group.questions) == 2
