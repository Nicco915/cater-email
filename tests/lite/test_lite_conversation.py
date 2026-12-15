"""D1: persisted per-ticket tool-loop state and cross-restart resume.

Fully synthetic: stub model completions and stub tool handlers, tiny
openpyxl workbooks. No Feishu, mailbox, network or business originals.
Covers resume from the same pending tool call, zero model calls while
waiting, crash points around tool execution, two-ticket isolation (same
question text, same file name), input-version invalidation and the
invoice-difference wait.
"""
import json
from pathlib import Path

import pytest

from cater.lite.agent import ConversationSuspended, load_state, run_agent
from cater.lite.feishu import AwaitingAnswer


def call(name, args, key):
    return {"role": "assistant", "tool_calls": [
        {"id": key, "type": "function",
         "function": {"name": name, "arguments": json.dumps(args)}}]}


class ScriptedModel:
    """ask_business -> submit_standard, reacting to the resumed sequence."""

    def __init__(self):
        self.calls = 0

    def __call__(self, messages, tools):
        self.calls += 1
        last = messages[-1]
        if last["role"] == "user":
            return call("ask_business", {"question": "请确认本票目的国。"}, "ask-1")
        result = json.loads(last["content"])
        if last.get("tool_call_id") == "ask-1":
            return call("submit_standard", {"document": {"version": 1, "kind": "parts",
                                                         "answer": result["answer"]}},
                        "submit-1")
        return call("submit_standard", {"document": {"version": 1, "kind": "parts",
                                                     "answer": result["answer"]}},
                    "submit-2")


def business_gate():
    """ask_business handler parked until ``answered`` flips."""
    state = {"answered": None}

    def ask_business(question):
        if state["answered"] is None:
            raise ConversationSuspended(
                "AWAITING_ANSWER", f"等待答复：{question}",
                {"kind": "business_question", "question_id": "QWAIT000001"})
        return {"answer_id": "1", "answer": state["answered"]}

    return state, ask_business


def schemas():
    string = {"type": "string"}
    return {"ask_business": ("询问操作员", dict(question=string)),
            "submit_standard": ("提交标准件", dict(document={"type": "object"}))}


def test_waiting_ticket_resumes_same_call_with_zero_model_calls(tmp_path):
    gate, ask_business = business_gate()
    submitted = []

    def submit_standard(document):
        submitted.append(document)
        return {"status": "ready", "issues": [], "artifacts": [],
                "business_identity": "T-1"}

    model = ScriptedModel()
    handlers = dict(ask_business=ask_business, submit_standard=submit_standard)
    state_path = tmp_path / "agent-state.json"
    history = tmp_path / "conversation.json"

    waiting = run_agent(model, "prompt", handlers, schemas(), history,
                        state_path=state_path)
    assert waiting["status"] == "waiting_input"
    assert waiting["issues"][0]["code"] == "AWAITING_ANSWER"
    assert model.calls == 1 and submitted == []

    # 模拟进程重启再扫两轮：答复未到，只重查待答调用，不消耗模型调用
    for _ in range(2):
        again = run_agent(model, "prompt", handlers, schemas(), history,
                          state_path=state_path)
        assert again["status"] == "waiting_input"
    assert model.calls == 1

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["waiting"] == {"kind": "business_question",
                                "question_id": "QWAIT000001"}
    pending = state["messages"][-1]["tool_calls"][0]
    assert pending["function"]["name"] == "ask_business"  # 停在同一工具调用

    gate["answered"] = "KAZ 哈萨克斯坦"  # 答复落盘：从原调用接续
    result = run_agent(model, "prompt", handlers, schemas(), history,
                       state_path=state_path)
    assert result["status"] == "ready"
    assert submitted == [{"version": 1, "kind": "parts", "answer": "KAZ 哈萨克斯坦"}]
    assert model.calls == 2  # 等待期间零调用，接续只花一次
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["waiting"] is None


def test_facts_restore_keeps_answer_ids_consistent(tmp_path):
    """崩溃前已确认的业务事实随状态恢复，新答复沿用原编号序列。"""
    replies = {"请确认本票目的国。": "KAZ 哈萨克斯坦", "请确认发票号。": None}
    submitted = []

    def two_question_model(messages, tools):
        last = messages[-1]
        if last["role"] == "user":
            return call("ask_business", {"question": "请确认本票目的国。"}, "ask-1")
        if last.get("tool_call_id") == "ask-1":
            return call("ask_business", {"question": "请确认发票号。"}, "ask-2")
        if last.get("tool_call_id") == "ask-2":
            return call("submit_standard",
                        {"document": {"destination_answer": "1", "invoice_answer": "2"}},
                        "submit-1")
        raise AssertionError("模型不应被再次调用")

    def make_handlers(facts):
        def ask_business(question):
            answer = replies[question]
            if answer is None:
                raise ConversationSuspended(
                    "AWAITING_ANSWER", "等待答复",
                    {"kind": "business_question", "question_id": "QINV0000001"})
            key = str(len(facts) + 1)  # 与 run_local 的 answers 编号同规则
            facts[key] = {"name": answer}
            return {"answer_id": key, "answer": answer}

        def submit_standard(document):
            submitted.append(document)
            assert facts == {"1": {"name": "KAZ 哈萨克斯坦"}, "2": {"name": "INV-7"}}
            return {"status": "ready", "issues": [], "artifacts": []}

        return dict(ask_business=ask_business, submit_standard=submit_standard)

    state_path = tmp_path / "agent-state.json"
    facts = {}
    waiting = run_agent(two_question_model, "p", make_handlers(facts), schemas(),
                        tmp_path / "c.json", state_path=state_path, facts=facts)
    assert waiting["status"] == "waiting_input"
    assert facts == {"1": {"name": "KAZ 哈萨克斯坦"}}

    replies["请确认发票号。"] = "INV-7"
    fresh = {"stale": True}  # 新进程的新 facts 字典：由落盘状态整体恢复
    result = run_agent(two_question_model, "p", make_handlers(fresh), schemas(),
                       tmp_path / "c.json", state_path=state_path, facts=fresh)
    assert result["status"] == "ready"
    assert submitted == [{"destination_answer": "1", "invoice_answer": "2"}]
    assert fresh == {"1": {"name": "KAZ 哈萨克斯坦"}, "2": {"name": "INV-7"}}


def test_two_tickets_same_question_never_share_state(tmp_path):
    """同票号文件名同问题文本的两张票：各自的 agent-state 互不相通。"""
    gates = [business_gate(), business_gate()]
    models = [ScriptedModel(), ScriptedModel()]
    paths = [tmp_path / "t1" / "agent-state.json", tmp_path / "t2" / "agent-state.json"]

    def run(index):
        gate, ask_business = gates[index]

        def submit_standard(document):
            return {"status": "ready", "issues": [], "artifacts": []}

        return run_agent(models[index], "p",
                         dict(ask_business=ask_business, submit_standard=submit_standard),
                         schemas(), paths[index].parent / "conversation.json",
                         state_path=paths[index])

    assert run(0)["status"] == "waiting_input"
    assert run(1)["status"] == "waiting_input"  # 同问题文本也是两段对话
    gates[0][0]["answered"] = "KAZ 哈萨克斯坦"  # 只答第一票
    assert run(0)["status"] == "ready"
    assert run(1)["status"] == "waiting_input"  # 第二票仍等自己的答复
    assert models[1].calls == 1
    states = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    assert states[0]["waiting"] is None
    assert states[1]["waiting"]["question_id"] == "QWAIT000001"


def test_crash_after_tool_result_never_reexecutes_that_tool(tmp_path):
    executions = []

    def read_rows(file, sheet, first, last):
        executions.append("read_rows")
        return [{"row": 1, "cells": {"A1": "x"}}]

    submit_calls = []

    def submit_standard(document):
        executions.append("submit_standard")
        submit_calls.append(document)
        return {"status": "ready", "issues": [], "artifacts": []}

    def two_call_model(messages, tools):
        if messages[-1]["role"] == "user":
            return {"role": "assistant", "tool_calls": [
                {"id": "read-1", "type": "function",
                 "function": {"name": "read_rows",
                              "arguments": json.dumps({"file": "a.xlsx", "sheet": "S",
                                                       "first": 1, "last": 2})}},
                {"id": "submit-1", "type": "function",
                 "function": {"name": "submit_standard",
                              "arguments": json.dumps({"document": {"v": 1}})}}]}
        return call("submit_standard", {"document": {"v": 1}}, "submit-2")

    handlers = dict(read_rows=read_rows, submit_standard=submit_standard)
    state_path = tmp_path / "agent-state.json"
    schema = dict(schemas())
    integer = {"type": "integer"}
    schema["read_rows"] = ("读行", dict(file={"type": "string"}, sheet={"type": "string"},
                                       first=integer, last=integer))

    class Crash(Exception):
        pass

    # 制造“read_rows 结果已落盘、submit 尚未执行”的现场：在第二个工具前崩溃
    def interrupted_submit(document):
        raise Crash("进程在第二个工具前退出")

    with pytest.raises(Crash):
        run_agent(two_call_model, "p", dict(handlers, submit_standard=interrupted_submit),
                  schema, tmp_path / "c.json", state_path=state_path)
    assert executions == ["read_rows"]

    result = run_agent(two_call_model, "p", handlers, schema, tmp_path / "c.json",
                       state_path=state_path)
    assert result["status"] == "ready"
    assert executions == ["read_rows", "submit_standard"]  # 已确认结果不重复执行
    assert submit_calls == [{"v": 1}]


def test_model_request_crash_allows_retrying_unconfirmed_call(tmp_path):
    attempts = {"n": 0}

    def flaky_model(messages, tools):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise ConnectionResetError("响应未落盘即断线")
        return call("submit_standard", {"document": {"v": 1}}, "submit-1")

    def submit_standard(document):
        return {"status": "ready", "issues": [], "artifacts": []}

    state_path = tmp_path / "agent-state.json"
    with pytest.raises(ConnectionResetError):
        run_agent(flaky_model, "p", {"submit_standard": submit_standard}, schemas(),
                  tmp_path / "c.json", state_path=state_path)
    result = run_agent(flaky_model, "p", {"submit_standard": submit_standard}, schemas(),
                       tmp_path / "c.json", state_path=state_path)
    assert result["status"] == "ready"
    assert attempts["n"] == 2  # 未确认的模型调用允许重试


def test_input_version_change_discards_conversation(tmp_path):
    state_path = tmp_path / "agent-state.json"
    gate, ask_business = business_gate()
    run_agent(ScriptedModel(), "p",
              dict(ask_business=ask_business,
                   submit_standard=lambda document: {"status": "ready", "issues": [],
                                                     "artifacts": []}),
              schemas(), tmp_path / "c.json", state_path=state_path,
              input_version="v1")
    assert load_state(state_path, "v1") is not None
    assert load_state(state_path, "v2") is None  # 补件/替换后旧对话失效

    model = ScriptedModel()
    run_agent(model, "p", dict(ask_business=ask_business,
                               submit_standard=lambda document: {"status": "ready",
                                                                 "issues": [], "artifacts": []}),
              schemas(), tmp_path / "c.json", state_path=state_path, input_version="v2")
    assert model.calls == 1  # 输入变更后重新对话（答复仍由票内 journal 复用）


def test_difference_wait_resumes_on_confirmation_without_model(tmp_path):
    confirmed = {"ok": False}

    def submit_standard(document):
        if not confirmed["ok"]:
            raise ConversationSuspended(
                "INVOICE_DIFFERENCE", "差额 0.05", {"kind": "invoice_difference"},
                business_identity="T-9")
        return {"status": "ready", "issues": [], "artifacts": [],
                "business_identity": "T-9"}

    model = ScriptedModel()
    gate, ask_business = business_gate()
    gate["answered"] = "ARE 阿联酋"
    handlers = dict(ask_business=ask_business, submit_standard=submit_standard)
    state_path = tmp_path / "agent-state.json"

    waiting = run_agent(model, "p", handlers, schemas(), tmp_path / "c.json",
                        state_path=state_path)
    assert waiting["status"] == "waiting_input"
    assert waiting["issues"][0]["code"] == "INVOICE_DIFFERENCE"
    assert waiting["business_identity"] == "T-9"
    calls_after_wait = model.calls

    again = run_agent(model, "p", handlers, schemas(), tmp_path / "c.json",
                      state_path=state_path)
    assert again["issues"][0]["code"] == "INVOICE_DIFFERENCE"
    assert model.calls == calls_after_wait  # 待确认期间零模型调用

    confirmed["ok"] = True
    result = run_agent(model, "p", handlers, schemas(), tmp_path / "c.json",
                       state_path=state_path)
    assert result["status"] == "ready"
    assert model.calls == calls_after_wait  # 用保存的标准件直接复核，不再问模型


# --- run_local 集成：小工作簿 + 打桩核验，走完整的挂起/接续 ----------------------------


def make_workbook(path):
    from openpyxl import Workbook

    book = Workbook()
    book.active["A1"] = "合成票"
    book.save(path)
    return path


def test_run_local_persists_state_and_resumes_after_answer(tmp_path, monkeypatch):
    import cater.lite.standard as standard
    from cater.lite.cli import run_local

    source = make_workbook(tmp_path / "ticket.xlsx")

    def fake_run_standard(path, books, output_dir, **kwargs):
        document = json.loads(Path(path).read_text(encoding="utf-8"))
        assert document["answer"] == "KAZ 哈萨克斯坦"  # 恢复后答复进入同一提交
        return {"status": "ready", "issues": [], "artifacts": [],
                "business_identity": "SYN-1"}

    monkeypatch.setattr(standard, "run_standard", fake_run_standard)
    model = ScriptedModel()

    class Parked:
        question_id = "QPARK00001"

        def __call__(self, question):
            raise AwaitingAnswer(f"等待：{question}", question_id=self.question_id)

    waiting = run_local([source], tmp_path / "out", model, ask=Parked())
    assert waiting["status"] == "waiting_input"
    assert waiting["issues"][0]["code"] == "AWAITING_ANSWER"
    assert model.calls == 1
    state = json.loads((tmp_path / "out" / "agent-state.json").read_text(encoding="utf-8"))
    assert state["waiting"] == {"kind": "business_question",
                                "question_id": "QPARK00001"}

    waiting = run_local([source], tmp_path / "out", model, ask=Parked())
    assert waiting["status"] == "waiting_input"
    assert model.calls == 1  # 同票等待重扫：零模型调用

    result = run_local([source], tmp_path / "out", model,
                       ask=lambda question: "KAZ 哈萨克斯坦")
    assert result["status"] == "ready"
    assert result["business_identity"] == "SYN-1"
    assert model.calls == 2
    state = json.loads((tmp_path / "out" / "agent-state.json").read_text(encoding="utf-8"))
    assert state["waiting"] is None
    assert state["facts"] == {"1": {"alpha3": "KAZ", "name": "哈萨克斯坦", "raw": "KAZ 哈萨克斯坦"}}


def test_run_local_difference_suspends_and_recipes_convert_wait(tmp_path, monkeypatch):
    import cater.lite.standard as standard
    from cater.lite.cli import run_local

    source = make_workbook(tmp_path / "ticket.xlsx")
    confirmations = []

    def fake_run_standard(path, books, output_dir, **kwargs):
        result = {"status": "waiting_input", "artifacts": [],
                  "business_identity": "SYN-2",
                  "issues": [{"code": "INVOICE_DIFFERENCE", "message": "差额 0.05"}]}
        if kwargs.get("confirmations"):
            confirmations.append(kwargs["confirmations"][0])
            return {"status": "ready", "issues": [], "artifacts": [],
                    "business_identity": "SYN-2"}
        result["invoice_difference"] = {"ticket": "SYN-2", "difference": "0.05"}
        return result

    monkeypatch.setattr(standard, "run_standard", fake_run_standard)
    model = ScriptedModel()
    ask = lambda question: "ARE 阿联酋"  # noqa: E731

    waiting = run_local([source], tmp_path / "out", model, ask=ask,
                        confirm_difference=lambda pending: None)
    assert waiting["status"] == "waiting_input"
    assert waiting["issues"][0]["code"] == "INVOICE_DIFFERENCE"
    assert waiting["business_identity"] == "SYN-2"
    calls_after_wait = model.calls

    again = run_local([source], tmp_path / "out", model, ask=ask,
                      confirm_difference=lambda pending: None)
    assert again["issues"][0]["code"] == "INVOICE_DIFFERENCE"
    assert model.calls == calls_after_wait  # 差额待确认重扫：零模型调用

    event = {"type": "invoice_difference_confirmed", "reply_id": "om_x"}
    result = run_local([source], tmp_path / "out", model, ask=ask,
                       confirm_difference=lambda pending: dict(event))
    assert result["status"] == "ready"
    assert confirmations == [event]  # 用保存的标准件带确认直接复核
    assert model.calls == calls_after_wait


def test_hidden_sheets_annotated_in_list_files_and_prompt(tmp_path, monkeypatch):
    """生产首单回归：list_files 标注 Sheet 可见性，提示词要求同名发票以可见页为准。"""
    import openpyxl
    from cater.lite import standard
    from cater.lite.cli import PROMPT, run_local

    wb = openpyxl.Workbook()
    hidden = wb.active
    hidden.title = "CI-For Dealer"
    hidden["E10"] = "INVOICE NO.: STALE-OLD"
    hidden.sheet_state = "hidden"
    visible = wb.create_sheet("CI-For Dealer (2)")
    visible["E10"] = "INVOICE NO.: LIVE-NEW"
    source = tmp_path / "mixed.xlsx"
    wb.save(source)

    steps = iter([
        call("list_files", {}, "s1"),
        call("read_rows", {"file": "mixed.xlsx", "sheet": "CI-For Dealer (2)",
                           "first": 10, "last": 10}, "s2"),
        call("read_rows", {"file": "mixed.xlsx", "sheet": "CI-For Dealer",
                           "first": 10, "last": 10}, "s3"),
        call("submit_standard", {"document": {
            "version": 1, "kind": "parts",
            "invoice_no": {"source": {"type": "workbook", "file": "mixed.xlsx",
                                      "sheet": "CI-For Dealer (2)", "cell": "E10"}},
            "destination_answer": "1"}}, "s4"),
    ])
    results = {}

    class ProbeModel:
        def __call__(self, messages, tools):
            last = messages[-1]
            if last["role"] == "tool":
                results[last["tool_call_id"]] = json.loads(last["content"])
            return next(steps)

    def fake_run_standard(path, books, output_dir, **kwargs):
        return {"status": "ready", "issues": [], "artifacts": [],
                "business_identity": "SYN-HIDDEN"}

    monkeypatch.setattr(standard, "run_standard", fake_run_standard)
    result = run_local([source], tmp_path / "out", ProbeModel(), ask=lambda _: "COD 刚果（金）")
    assert result["status"] == "ready"
    listed = results["s1"]["workbooks"]["mixed.xlsx"]
    assert {row["sheet"]: row["state"] for row in listed} == {
        "CI-For Dealer": "hidden", "CI-For Dealer (2)": "visible"}
    assert results["s2"][0]["cells"]["E10"] == "INVOICE NO.: LIVE-NEW"
    assert results["s3"][0]["cells"]["E10"] == "INVOICE NO.: STALE-OLD"  # 正常隐藏辅助页仍可读
    assert "优先以 visible 页为正式发票依据" in PROMPT


def test_strong_destination_candidate_second_ask_reaches_business_and_allows_override(
        tmp_path, monkeypatch):
    """生产回归（mail-a11fee697589b9fd）：正文强标签「目的国：中国」与菲律宾买方冲突时，
    首问自动标注来源，模型二次追问必须发给业务，业务更正为菲律宾后按 PHL 出表。"""
    import cater.lite.standard as standard
    from cater.lite.cli import run_local

    source = make_workbook(tmp_path / "castle.xlsx")
    out = tmp_path / "out"
    strong = {"alpha3": "CHN", "name": "中国", "confirmation_needed": False,
              "evidence": [{"rule": "label_zh", "text": "中国", "alpha3": "CHN", "source": "body"}]}

    def fake_run_standard(path, books, output_dir, **kwargs):
        answers = kwargs["answers"]
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        chosen = answers[doc["destination_answer"]]
        assert chosen["alpha3"] == "PHL"
        return {"status": "ready", "issues": [], "artifacts": [],
                "business_identity": "SYN-CASTLE"}

    monkeypatch.setattr(standard, "run_standard", fake_run_standard)
    steps = iter([
        call("ask_business", {"question": "请确认目的国？", "field": "destination"}, "ask-1"),
        call("ask_business", {"question": "买方为菲律宾公司，与正文中国矛盾，请确认？", "field": "destination"}, "ask-2"),
        call("submit_standard", {"document": {
            "version": 1, "kind": "parts", "invoice_no": "X", "destination_answer": "1"}}, "sub-1"),
    ])
    seen = []

    class ConflictModel:
        def __call__(self, messages, tools):
            last = messages[-1]
            if last["role"] == "tool":
                seen.append(json.loads(last["content"]))
            return next(steps)

    # 第一次运行：二次追问挂起等待业务答复
    waiting = run_local([source], out, ConflictModel(), destination=strong,
                        ask=lambda q, **kw: (_ for _ in ()).throw(
                            AwaitingAnswer("等待飞书答复", question_id="QPHL")))
    assert waiting["status"] == "waiting_input"
    assert waiting["issues"][0]["code"] == "AWAITING_ANSWER"
    assert "非人工答复" in seen[0]["answer"]  # 首问来自资料标注；二次追问进入业务通道并挂起

    # 业务在飞书答复「菲律宾」后重跑：内核按最新人工答复 PHL 放行
    from cater.lite.feishu import ticket_ask
    class Group:
        chat_id = "oc_test"
        def send(self, kind, content, *, request_id=None):
            return "om_q_phl"
        def history(self, start_time):
            return iter([])
    (out / "feishu-answers.json").write_text(json.dumps({"entries": [{
        "question_id": "QPHL", "question": "买方为菲律宾公司，与正文中国矛盾，请确认？",
        "field": "destination", "context": "castle.xlsx", "message_id": "om_q_phl",
        "answer": {"answer": "菲律宾", "reply_id": "om_r_phl"}}]}, ensure_ascii=False),
        encoding="utf-8")
    steps2 = iter([
        call("submit_standard", {"document": {
            "version": 1, "kind": "parts", "invoice_no": "X", "destination_answer": "2"}}, "sub-1"),
    ])
    ConflictModel.__call__ = lambda self, messages, tools: (
        seen.append(json.loads(messages[-1]["content"])) if messages[-1]["role"] == "tool" else None
    ) or next(steps2)
    result = run_local([source], out, ConflictModel(), destination=strong,
                       ask=ticket_ask(Group(), out / "feishu-answers.json", "castle.xlsx"))
    assert result["status"] == "ready", result["issues"]
