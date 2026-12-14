"""Quote-anchored model destination normalization with kernel verification."""
import json
from pathlib import Path

import openpyxl
import pytest

from cater.lite import cli, wakeup
from cater.lite.feishu import distribute_replies, ticket_ask
from test_lite_acceptance_fixes import FakeGroup
from test_lite_submission_feedback import call, make_workbook, parts_doc


def _country(output):
    wb = openpyxl.load_workbook(Path(output) / "出口台账表体.xlsx", read_only=True)
    try:
        return wb.active["N6"].value
    finally:
        wb.close()


def test_colloquial_reply_paraphrased_with_quote_anchor_delivers_fra(tmp_path):
    source = make_workbook(tmp_path / "sample.xlsx")
    output = tmp_path / "om_quote" / "output"
    group = FakeGroup()
    ask = ticket_ask(group, output / "feishu-answers.json", source.name)
    doc = parts_doc(source, "E11")
    doc["destination_normalized"] = {"quote": "法国", "alpha3": "FRA", "name": "法国"}

    def model(messages, tools):
        if messages[-1]["role"] == "user":
            return call("ask_business", {"question": "目的国？", "field": "destination"}, "ask1")
        if messages[-1]["tool_call_id"] == "ask1":
            return call("submit_standard", {"document": doc}, "sub1")
        return {"role": "assistant", "content": "done"}

    # 首轮挂起等业务
    assert cli.run_local([source], output, model, ask=ask)["status"] == "waiting_input"
    group.reply("这票发法国", parent_id=group.questions[0][1])
    distribute_replies(group, tmp_path, [group.messages[-1]])

    def resumed(messages, tools):
        if messages[-1]["tool_call_id"] == "sub1":
            return {"role": "assistant", "content": "done"}
        return call("submit_standard", {"document": doc}, "sub2")

    assert cli.run_local([source], output, resumed, ask=ask)["status"] == "ready"
    assert len(group.questions) == 1  # 未再追问
    assert _country(output) == "FRA"


def test_ambiguous_congo_cannot_be_guessed_via_quote_anchor(tmp_path):
    source = make_workbook(tmp_path / "sample.xlsx")
    output = tmp_path / "om_congo_quote" / "output"
    group = FakeGroup()
    ask = ticket_ask(group, output / "feishu-answers.json", source.name)
    doc = parts_doc(source, "E11")
    doc["destination_normalized"] = {"quote": "刚果", "alpha3": "COD", "name": "刚果（金）"}

    def first(messages, tools):
        if messages[-1]["role"] == "user":
            return call("ask_business", {"question": "目的国？", "field": "destination"}, "a1")
        if messages[-1]["tool_call_id"] == "a1":
            return call("submit_standard", {"document": doc}, "s1")
        err = json.loads(messages[-1]["content"])
        assert err["code"] == "DESTINATION_NORMALIZED_MISMATCH"
        return call("ask_business", {"question": "请确认 COG 还是 COD？", "field": "destination"}, "a2")

    # 先回复「刚果」，模型尝试猜测 COD 被内核拒绝，随后才发出真实澄清
    assert cli.run_local([source], output, first, ask=ask)["status"] == "waiting_input"
    assert len(group.questions) == 1
    group.reply("刚果", parent_id=group.questions[0][1])
    distribute_replies(group, tmp_path, [group.messages[-1]])
    assert cli.run_local([source], output, first, ask=ask)["status"] == "waiting_input"
    assert len(group.questions) == 2  # 猜测被拒后发出一条真实澄清
    assert not list(output.glob("*.xlsx"))
    assert not wakeup.ticket_wakeup(output.parent)

    group.reply("COD 刚果民主共和国", parent_id=group.questions[1][1])
    distribute_replies(group, tmp_path, [group.messages[-1]])
    doc["destination_answer"] = "2"
    doc.pop("destination_normalized")

    def resumed(messages, tools):
        return call("submit_standard", {"document": doc}, "s2")

    assert cli.run_local([source], output, resumed, ask=ask)["status"] == "ready"
    assert _country(output) == "COD"


@pytest.mark.parametrize(("normalized", "code"), [
    ({"quote": "法国", "alpha3": "DEU", "name": "德国"}, "DESTINATION_NORMALIZED_MISMATCH"),
    ({"quote": "德国", "alpha3": "DEU", "name": "德国"}, "DESTINATION_QUOTE_NOT_IN_REPLY"),
])
def test_forged_or_unanchored_quote_is_rejected(tmp_path, normalized, code):
    source = make_workbook(tmp_path / "sample.xlsx")
    output = tmp_path / "om_forge" / "output"
    group = FakeGroup()
    ask = ticket_ask(group, output / "feishu-answers.json", source.name)
    doc = parts_doc(source, "E11")
    doc["destination_normalized"] = normalized
    seen = []

    def model(messages, tools):
        if messages[-1]["role"] == "user":
            return call("ask_business", {"question": "目的国？", "field": "destination"}, "a1")
        if messages[-1]["tool_call_id"] == "a1":
            return call("submit_standard", {"document": doc}, "s1")
        seen.append(json.loads(messages[-1]["content"]))
        return {"role": "assistant", "content": "stop"}

    from cater.lite.agent import AgentStalled
    assert cli.run_local([source], output, model, ask=ask)["status"] == "waiting_input"
    group.reply("目的国法国", parent_id=group.questions[0][1])
    distribute_replies(group, tmp_path, [group.messages[-1]])
    with pytest.raises(AgentStalled, match="stop"):
        cli.run_local([source], output, model, ask=ask)
    assert seen and seen[0]["code"] == code
    assert not list(output.glob("*.xlsx"))
