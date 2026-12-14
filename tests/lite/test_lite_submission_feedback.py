"""一期票级核验失败反馈、提交计数停票与修复后重跑验收测试。

Fully synthetic: tiny openpyxl workbooks and scripted models. No network,
Feishu or SMTP access.
"""
import json
from pathlib import Path

import openpyxl
import pytest

from cater.lite import ops, wakeup
from cater.lite.agent import AgentStalled, run_agent
from cater.lite.cli import run_local, run_scanned_ticket
from cater.lite.dashboard.state import dir_state


def call(name, args, key):
    return {"role": "assistant", "tool_calls": [
        {"id": key, "type": "function",
         "function": {"name": name, "arguments": json.dumps(args)}}]}


def make_workbook(path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Invoice"
    ws["E10"] = "NO LABEL HERE"
    ws["E11"] = "INVOICE NO.: CQLTEST-1"
    ws["B19"], ws["C19"], ws["D19"], ws["E19"], ws["F19"] = "1R0774", 2, 10, 0.5, 20
    ws["G19"] = "CN"
    ws["L19"], ws["M19"], ws["N19"] = "8421999090", "滤芯", "1||3|滤芯"
    ws["F20"] = 20
    pl = wb.create_sheet("Packing List")
    pl["G23"], pl["J23"] = 1, 20
    wb.save(path)
    return path


def parts_doc(source, cell):
    return {
        "version": 1, "kind": "parts",
        "invoice_no": {"source": {"type": "workbook", "file": source.name,
                                  "sheet": "Invoice", "cell": cell}},
        "destination_answer": "1",
        "gross_weight": {"source": {"type": "workbook", "file": source.name,
                                    "sheet": "Packing List", "cell": "J23"}},
        "packages": {"source": {"type": "workbook", "file": source.name,
                                "sheet": "Packing List", "cell": "G23"}},
        "invoice_total_cell": "F20",
        "coverage": {"first": 19, "last": 19, "key_column": "B",
                     "amount_column": "F", "total_cell": "F20"},
        "records": [{"row": 19, "fields": {
            key: {"source": {"type": "workbook", "file": source.name,
                             "sheet": "Invoice", "cell": cell_ref}}
            for key, cell_ref in [("part_code", "B19"), ("qty", "C19"), ("unit_price", "D19"),
                                  ("net_weight", "E19"), ("coo", "G19"), ("hs_code", "L19"),
                                  ("product_name", "M19"), ("spec", "N19")]}}],
    }


def test_submission_failure_reports_field_source_and_observation_then_recovers(tmp_path):
    """能纠正：错误反馈含字段、来源与内核观察原因；模型改对后同一票交付。"""
    source = make_workbook(tmp_path / "sample.xlsx")
    seen_tool_results = []
    steps = iter([
        call("ask_business", {"question": "请确认本票目的国。"}, "ask1"),
        call("submit_standard", {"document": parts_doc(source, "E10")}, "s1"),
        call("submit_standard", {"document": parts_doc(source, "E11")}, "s2"),
    ])

    class Model:
        def __call__(self, messages, tools):
            if messages[-1]["role"] == "tool" and messages[-1]["tool_call_id"] != "ask1":
                seen_tool_results.append(json.loads(messages[-1]["content"]))
            return next(steps)

    result = run_local([source], tmp_path / "out", Model(), ask=lambda _: "TGO 多哥")
    assert result["status"] == "ready", result["issues"]
    assert result["business_identity"] == "CQLTEST-1"
    first = seen_tool_results[0]
    assert first["code"] == "INVOICE_NO_FORMAT"
    assert first["field"] == "invoice_no"
    assert first["source"]["sheet"] == "Invoice" and first["source"]["cell"] == "E10"
    assert "NO LABEL HERE" in first["observed"]["line_1"]
    assert first["error"] == "发票号来源缺少 INVOICE NO. 标记"
    state = json.loads((tmp_path / "out/agent-state.json").read_text(encoding="utf-8"))
    assert state["submissions"] == 2
    assert state["last_submission"]["status"] == "ready"


def test_submission_count_persists_and_fourth_failure_freezes_across_restart(tmp_path):
    """能停住：前 2 次失败后重启，计数不丢；第 4 次失败立即定格，不再调用模型。"""
    state_path = tmp_path / "out/agent-state.json"
    handlers = {"submit_standard": lambda document: (_ for _ in ()).throw(
        ValueError("发票号来源缺少 INVOICE NO. 标记"))}
    schemas = {"submit_standard": ("提交", {"document": {"type": "object"}})}
    script = iter([
        call("submit_standard", {"document": {"v": 1}}, "s1"),
        call("submit_standard", {"document": {"v": 2}}, "s2"),
        {"role": "assistant", "content": "无法通过"},
    ])

    def model(messages, tools):
        return next(script)

    with pytest.raises(AgentStalled, match="最后一次核验失败：发票号来源缺少 INVOICE NO. 标记"):
        run_agent(model, "p", handlers, schemas, tmp_path / "out/conversation.json",
                  state_path=state_path)
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved["submissions"] == 2  # 修复前此处落盘为 1
    assert saved["last_submission"]["status"] == "failed"

    resumed_calls = {"n": 0}

    def resumed_model(messages, tools):
        resumed_calls["n"] += 1
        return call("submit_standard", {"document": {"v": resumed_calls["n"] + 2}},
                    f"s{resumed_calls['n'] + 2}")

    frozen = run_agent(resumed_model, "p", handlers, schemas,
                       tmp_path / "out/conversation.json", state_path=state_path)
    assert frozen["status"] == "blocked"
    assert frozen["issues"][0]["code"] == "SUBMISSION_LIMIT_EXCEEDED"
    assert "发票号来源缺少 INVOICE NO. 标记" in frozen["issues"][0]["message"]
    assert resumed_calls["n"] == 2  # 第 3、4 次后停止，不再发起第 5 次模型调用
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved["submissions"] == 4

    # 崩溃在写 blocked.json 前：再次恢复不再消耗任何模型调用
    again = run_agent(lambda *_: pytest.fail("不应再调用模型"), "p", handlers, schemas,
                      tmp_path / "out/conversation.json", state_path=state_path)
    assert again["status"] == "blocked"

    # 扫描层写入 blocked.json 后，重扫零模型调用，看板可读到最后失败摘要
    ticket = tmp_path / "om_1"
    ticket.mkdir()
    scanned = run_scanned_ticket(ticket, lambda: frozen, source="feishu")
    assert scanned["status"] == "blocked"
    (ticket / "blocked.json").write_text(json.dumps(scanned, ensure_ascii=False), encoding="utf-8")
    assert wakeup.ticket_wakeup(ticket) is False
    view = dir_state(ticket)
    assert view["state"] == "failed"
    assert "SUBMISSION_LIMIT_EXCEEDED" in view["detail"]
    assert "发票号来源缺少 INVOICE NO. 标记" in view["detail"]


def test_fourth_submission_can_still_succeed_or_wait_for_business(tmp_path):
    """第 4 次提交成功仍正常交付；第 4 次触发真实差额确认时按业务待答挂起而非定格。"""
    schemas = {"submit_standard": ("提交", {"document": {"type": "object"}})}
    ok_model = iter([
        call("submit_standard", {"document": {"v": i}}, f"f{i}") for i in range(1, 4)
    ] + [call("submit_standard", {"document": {"v": 4}}, "ok")])
    ok = run_agent(lambda m, t: next(ok_model), "p", {
        "submit_standard": lambda document: (
            {"status": "ready", "issues": [], "artifacts": []}
            if document["v"] == 4 else {"error": "bad"})
    }, schemas, tmp_path / "ok/conversation.json", state_path=tmp_path / "ok/agent-state.json")
    assert ok["status"] == "ready"

    diff_model = iter([
        call("submit_standard", {"document": {"v": i}}, f"d{i}") for i in range(1, 4)
    ] + [call("submit_standard", {"document": {"v": 4}}, "diff")])
    diff = run_agent(lambda m, t: next(diff_model), "p", {
        "submit_standard": lambda document: (
            {"status": "waiting_input", "artifacts": [],
             "issues": [{"code": "INVOICE_DIFFERENCE", "message": "差额 0.05"}]}
            if document["v"] == 4 else {"error": "bad"})
    }, schemas, tmp_path / "diff/conversation.json", state_path=tmp_path / "diff/agent-state.json")
    assert diff["status"] == "waiting_input"
    assert diff["issues"][0]["code"] == "INVOICE_DIFFERENCE"


def test_restore_reset_conversation_keeps_confirmed_answers_and_previous_records(tmp_path):
    """能恢复：普通恢复保留旧会话；显式 reset_conversation=True 才归档旧断点并清零重跑。"""
    root = tmp_path / "intake"
    ticket = root / "om_blocked"
    (ticket / "input").mkdir(parents=True)
    output = ticket / "output"
    output.mkdir(parents=True)
    (ticket / "blocked.json").write_text('{"status": "blocked", "issues": []}', encoding="utf-8")
    old_state = {"version": 1, "input_version": "v1", "submissions": 4,
                 "messages": [{"role": "assistant", "content": "校验器有问题，拒绝提交"}],
                 "waiting": None}
    (output / "agent-state.json").write_text(json.dumps(old_state), encoding="utf-8")
    (output / "conversation.json").write_text("[]", encoding="utf-8")
    journal = {"entries": [{"question_id": "Q1", "question": "目的国？", "context": "a.xlsx",
                            "answer": {"answer": "TGO 多哥", "consumed": True}}]}
    (output / "feishu-answers.json").write_text(json.dumps(journal), encoding="utf-8")

    # 普通恢复：不重置会话
    ops.restore(root, "om_blocked", reason="普通恢复")
    assert (output / "agent-state.json").exists()
    assert not (output / "agent-state.previous.json").exists()

    # 显式修复后重跑：旧执行记录留档，业务答复原样保留
    ops.restore(root, "om_blocked", reason="内核修复后重跑", reset_conversation=True)
    assert not (output / "agent-state.json").exists()
    assert json.loads((output / "agent-state.previous.json").read_text(encoding="utf-8")) == old_state
    assert (output / "conversation.previous.json").exists()
    assert json.loads((output / "feishu-answers.json").read_text(encoding="utf-8")) == journal
    assert not (ticket / "blocked.json").exists()
    event_types = [json.loads(line)["type"]
                   for line in (ticket / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert "ticket_conversation_reset" in event_types

    # 新一轮执行从零计数开始，保留的旧答复可直接复用，完成交付
    source = make_workbook(tmp_path / "sample.xlsx")
    state_path = output / "agent-state.json"
    script = iter([call("submit_standard", {"document": parts_doc(source, "E11")}, "new1")])
    result = run_agent(lambda m, t: next(script), "p", {
        "submit_standard": lambda document: {"status": "ready", "issues": [],
                                             "artifacts": [], "business_identity": "CQLTEST-1"}
    }, {"submit_standard": ("提交", {"document": {"type": "object"}})},
        output / "conversation.json", state_path=state_path)
    assert result["status"] == "ready"
    fresh = json.loads(state_path.read_text(encoding="utf-8"))
    assert fresh["submissions"] == 1
