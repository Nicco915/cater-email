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
                            "answer": {"answer": "TGO 多哥", "consumed": True}},
                           {"question_id": "Q2", "question": "再确认目的国？", "context": "a.xlsx"}]}
    (output / "feishu-answers.json").write_text(json.dumps(journal), encoding="utf-8")
    assert wakeup.ticket_wakeup(ticket) is False  # 未答问题 Q2 阻挡门控

    # 普通恢复：不重置会话
    ops.restore(root, "om_blocked", reason="普通恢复")
    assert (output / "agent-state.json").exists()
    assert not (output / "history").exists()

    # 显式修复后重跑：旧执行记录按轮次留档，业务答复原样保留
    ops.restore(root, "om_blocked", reason="内核修复后重跑", reset_conversation=True)
    assert not (output / "agent-state.json").exists()
    runs = list((output / "history").iterdir())
    assert len(runs) == 1
    assert json.loads((runs[0] / "agent-state.json").read_text(encoding="utf-8")) == old_state
    assert (runs[0] / "conversation.json").exists()
    saved_journal = json.loads((output / "feishu-answers.json").read_text(encoding="utf-8"))
    assert saved_journal["entries"] == journal["entries"][:1]  # 已确认答复原样保留
    assert saved_journal["superseded"] == journal["entries"][1:]  # 旧未答问题移出，不再阻挡
    assert wakeup.ticket_wakeup(ticket) is True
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


def test_reset_rerun_reuses_confirmed_facts_without_reasking_group(tmp_path):
    """审核 1：真实 run_local + 内核 + 模拟飞书：显式重跑后复用已确认事实与编号，群发次数为 0。"""
    from cater.lite.feishu import AwaitingAnswer, distribute_replies, ticket_ask

    class FakeGroup:
        chat_id = "oc_test"

        def __init__(self):
            self.sent = []
            self.replies = []

        def send(self, kind, content, *, request_id=None):
            self.sent.append((kind, content))
            return f"om_q{len(self.sent)}"

        def history(self, start_time):
            return iter(self.replies)

    source = make_workbook(tmp_path / "sample.xlsx")
    ticket = tmp_path / "om_rerun"
    (ticket / "input").mkdir(parents=True)
    output = ticket / "output"
    group = FakeGroup()
    journal = output / "feishu-answers.json"

    # 首轮：业务确认 TGO 多哥，模型提交错误单元格后收手定格
    def first_model(messages, tools):
        if messages[-1]["role"] == "user":
            return call("ask_business", {"question": "目的国？", "field": "destination"}, "a1")
        if messages[-1]["tool_call_id"] == "a1":
            return call("submit_standard", {"document": parts_doc(source, "E10")}, "s1")
        return {"role": "assistant", "content": "无法继续"}

    first = run_local([source], output, first_model,
                      ask=ticket_ask(group, journal, source.name))
    assert len(group.sent) == 1
    reply = {"chat_id": "oc_test", "msg_type": "text", "deleted": False,
             "message_id": "om_r1", "parent_id": "om_q1", "create_time": "1797200000000",
             "sender": {"sender_type": "user", "id": "ou_biz"},
             "body": {"content": json.dumps({"text": "TGO 多哥"})}}
    group.replies.append(reply)
    distribute_replies(group, tmp_path, [reply])
    resumed = run_scanned_ticket(
        ticket, lambda: run_local([source], output, first_model,
                                  ask=ticket_ask(group, journal, source.name)),
        source="feishu")
    assert resumed["status"] == "blocked"

    # 内核修复后显式重跑：模型换措辞问目的国并直接用 answer_id=1 提交
    ops.restore(tmp_path, "om_rerun", reason="修复后重跑", reset_conversation=True)
    sent_after_reset = len(group.sent)

    def second_model(messages, tools):
        if messages[-1]["role"] == "user":
            return call("ask_business", {"question": "请再次确认目的国。", "field": "destination"}, "a2")
        if messages[-1]["tool_call_id"] == "a2":
            return call("submit_standard", {"document": parts_doc(source, "E11")}, "s2")
        return {"role": "assistant", "content": "done"}

    delivered = run_local([source], output, second_model,
                          ask=ticket_ask(group, journal, source.name))
    assert delivered["status"] == "ready", delivered["issues"]
    assert len(group.sent) == sent_after_reset  # 未向群里重复发问


def test_invalid_record_structure_counts_submission_and_never_retries(tmp_path):
    """审核 2：records=[null] 等结构错误计入提交次数并返回定位，不进入技术重试。"""
    source = make_workbook(tmp_path / "sample.xlsx")
    ticket = tmp_path / "om_badrec"
    (ticket / "input").mkdir(parents=True)
    bad = parts_doc(source, "E11")
    bad["records"] = [None]
    script = iter([
        call("ask_business", {"question": "目的国？", "field": "destination"}, "ask1"),
        call("submit_standard", {"document": bad}, "s1"),
        call("submit_standard", {"document": bad}, "s2"),
        {"role": "assistant", "content": "格式仍不对"},
    ])
    frozen = run_scanned_ticket(
        ticket, lambda: run_local([source], ticket / "output", lambda m, t: next(script),
                                  ask=lambda _: "TGO 多哥"), source="feishu")
    assert frozen["status"] == "blocked"
    assert not (ticket / "retry.json").exists()
    state = json.loads((ticket / "output/agent-state.json").read_text(encoding="utf-8"))
    assert state["submissions"] == 2
    tool_msgs = [m for m in state["messages"]
                 if m["role"] == "tool" and m["tool_call_id"] != "ask1"]
    first_result = json.loads(tool_msgs[0]["content"])
    assert first_result["code"] == "DOCUMENT_STRUCTURE_INVALID"
    assert first_result["field"] == "records[0]"


def test_fourth_business_wait_resumes_after_confirmation_without_false_freeze(tmp_path):
    """审核 3：第 4 次以结果字典返回差额待答，重启等待零调用，确认后可继续交付。"""
    state_path = tmp_path / "om_diff/output/agent-state.json"
    schemas = {"submit_standard": ("提交", {"document": {"type": "object"}})}
    confirmed = {"ok": False}
    script = iter([
        call("submit_standard", {"document": {"v": i}}, f"f{i}") for i in range(1, 4)
    ] + [call("submit_standard", {"document": {"v": 4}}, "d4")])

    def handler(document):
        if document["v"] == 4 and confirmed["ok"]:
            return {"status": "ready", "issues": [], "artifacts": []}
        if document["v"] == 4:
            return {"status": "waiting_input", "artifacts": [],
                    "issues": [{"code": "INVOICE_DIFFERENCE", "message": "差额 0.05"}]}
        return {"error": "bad cell"}

    first = run_agent(lambda m, t: next(script), "p", {"submit_standard": handler},
                      schemas, tmp_path / "om_diff/output/conversation.json", state_path=state_path)
    assert first["status"] == "waiting_input"
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved["submissions"] == 3  # 业务待答不计入失败次数
    assert saved["last_submission"]["status"] == "waiting"

    # 守护门控：差额未确认时 ticket_wakeup=False，不进入 run_agent，模型调用为 0
    ticket_dir = tmp_path / "om_diff"
    out_dir = ticket_dir / "output"
    (out_dir / "feishu-question.json").write_text(json.dumps(
        {"pending": {"ticket": "T-1", "difference": "0.05"}, "question_id": "QDIFF1"}),
        encoding="utf-8")
    assert wakeup.ticket_wakeup(ticket_dir) is False

    confirmed["ok"] = True
    (out_dir / "feishu-question.json").write_text(json.dumps(
        {"pending": {"ticket": "T-1", "difference": "0.05"}, "question_id": "QDIFF1",
         "confirmation": {"reply_id": "om_r1"}}), encoding="utf-8")
    assert wakeup.ticket_wakeup(ticket_dir) is True
    done = run_agent(lambda m, t: call("submit_standard", {"document": {"v": 4}}, "d4r"),
                     "p", {"submit_standard": handler}, schemas,
                     out_dir / "conversation.json", state_path=state_path)
    assert done["status"] == "ready"


def test_two_consecutive_resets_keep_both_history_runs(tmp_path):
    """审核 4：连续两次显式重跑，两轮旧执行记录均独立保留。"""
    root = tmp_path / "intake"
    ticket = root / "om_twice"
    (ticket / "input").mkdir(parents=True)
    output = ticket / "output"
    output.mkdir()
    for round_no in (1, 2):
        (output / "agent-state.json").write_text(json.dumps({"round": round_no}), encoding="utf-8")
        (output / "conversation.json").write_text(json.dumps([round_no]), encoding="utf-8")
        ops.restore(root, "om_twice", reason=f"第 {round_no} 次修复", reset_conversation=True)
    runs = sorted((output / "history").iterdir())
    assert len(runs) == 2
    rounds = [json.loads((run / "agent-state.json").read_text(encoding="utf-8"))["round"]
              for run in runs]
    assert rounds == [1, 2]


def test_early_exit_and_empty_reply_freeze_with_location_no_technical_retry(tmp_path):
    """审核 5：有正文与空正文的提前结束均定格并保留 field/source；仅网络异常走技术重试。"""
    from urllib.error import URLError

    ticket = tmp_path / "om_empty"
    (ticket / "input").mkdir(parents=True)
    from cater.lite.standard import StandardCheckFailed
    handlers = {"submit_standard": lambda document: (_ for _ in ()).throw(
        StandardCheckFailed("INVOICE_NO_FORMAT", "invoice_no", "发票号来源缺少 INVOICE NO. 标记",
                            source={"sheet": "Invoice", "cell": "E10"}))}
    schemas = {"submit_standard": ("提交", {"document": {"type": "object"}})}

    for label, ending in (("text", {"role": "assistant", "content": "放弃"}),
                          ("empty", {"role": "assistant", "content": None})):
        sub = tmp_path / label
        sub.mkdir()
        script = iter([call("submit_standard", {"document": {"v": 1}}, "s1"), ending])
        with pytest.raises(AgentStalled) as exc_info:
            run_agent(lambda m, t: next(script), "p", handlers, schemas,
                      sub / "conversation.json", state_path=sub / "agent-state.json")
        assert exc_info.value.field is not None or label == "text"
        scanned = run_scanned_ticket(sub, lambda: (_ for _ in ()).throw(exc_info.value), source="feishu")
        assert scanned["status"] == "blocked"
        assert not (sub / "retry.json").exists()

    # 网络异常仍走技术重试
    def offline(messages, tools):
        raise URLError("connection reset")
    net_ticket = tmp_path / "om_net"
    net_ticket.mkdir()
    net_result = run_scanned_ticket(
        net_ticket, lambda: run_agent(offline, "p", handlers, schemas,
                                      net_ticket / "conversation.json",
                                      state_path=net_ticket / "agent-state.json"),
        source="feishu")
    assert net_result["issues"][0]["code"] == "RETRY_SCHEDULED"


def test_machine_mail_coordinate_error_keeps_table_row_column(tmp_path):
    """审核 6：整机邮件来源坐标错误时，反馈保留字段名及 table/row/column。"""
    import openpyxl
    from cater.lite.standard import run_standard

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Invoice"
    ws["E6"] = "INVOICE NO.: CQLMIT-9"
    ws["C19"] = "S5515191"
    src = tmp_path / "machine.xlsx"
    wb.save(src)
    from cater.core.parsing.workbook import load_workbook_pair
    loaded, _ = load_workbook_pair(str(src))
    doc = {
        "version": 1, "kind": "machine",
        "invoice_no": {"source": {"type": "workbook", "file": src.name, "sheet": "Invoice", "cell": "E6"}},
        "destination_answer": "1",
        "records": [{
            "row": 19,
            "invoice_fields": {"loader": {"source": {"type": "workbook", "file": src.name,
                                                     "sheet": "Invoice", "cell": "C19"}}},
            "mail_fields": {"mso": {"source": {"type": "mail_html", "file": "body.html",
                                               "table": 0, "row": 2, "column": 99}}},
        }],
        "weight_groups": [],
    }
    path = tmp_path / "doc.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        run_standard(path, {src.name: loaded}, str(tmp_path / "out"),
                     mail_tables={"body.html": [[["A", "B"], ["x", "y"]]]},
                     answers={"1": {"alpha3": "KAZ", "name": "哈萨克斯坦"}})
    exc = exc_info.value
    assert exc.field == "records[19].mail_fields.mso"
    assert exc.source == {"file": "body.html", "type": "mail_html",
                          "table": 0, "row": 2, "column": 99}


def test_machine_weight_group_accepts_unit_suffix_quantity(tmp_path, monkeypatch):
    """生产回归（mail-a11fee697589b9fd）：箱单数量单元格为 '2 UNITS' / '1 UNIT' 时可解析。"""
    import openpyxl
    from cater.lite import standard as standard_mod

    wb = openpyxl.Workbook()
    inv, pl = wb.active, wb.create_sheet("Packing list")
    inv.title = "Invoice"
    inv["E6"] = "INVOICE NO.: CQLCPS-1"
    for row, (mso, serial) in [(21, ("BGEMF", "H8R00556")), (22, ("BGEMC", "H8R00557")),
                               (23, ("BGEME", "Y2400451"))]:
        inv[f"B{row}"], inv[f"C{row}"], inv[f"D{row}"], inv[f"E{row}"], inv[f"F{row}"] = (
            "818F", serial, f"PIN-{serial}", f"ENG-{serial}", mso)
    pl["E9"], pl["F9"], pl["G9"] = "2 UNITS", 36770, 36770
    pl["E10"], pl["F10"], pl["G10"] = "1 UNIT", 26175, 26175
    src = tmp_path / "machine.xlsx"
    wb.save(src)
    from cater.core.parsing.workbook import load_workbook_pair
    loaded, _ = load_workbook_pair(str(src))

    def wb_ref(sheet, cell):
        return {"source": {"type": "workbook", "file": src.name, "sheet": sheet, "cell": cell}}

    def mail_ref(row, col):
        return {"source": {"type": "mail_html", "file": "body.html", "table": 0,
                           "row": row, "column": col}}

    mail_rows = [[["MSO", "SN", "MODEL", "PIN", "ENG", "INV"]]]
    records = []
    for idx, (mso, serial) in enumerate([("BGEMF", "H8R00556"), ("BGEMC", "H8R00557"),
                                         ("BGEME", "Y2400451")], 2):
        mail_rows[0].append([mso, serial, "818F", f"PIN-{serial}", f"ENG-{serial}",
                             "CQLCPS-1" if idx == 2 else ""])
        wb_row = 21 + idx - 2
        inv_fields = {k: wb_ref("Invoice", f"{c}{wb_row}")
                      for k, c in [("model", "B"), ("loader", "C"), ("pin", "D"),
                                   ("engine", "E"), ("mso", "F")]}
        mail_fields = {k: mail_ref(idx, c) for k, c in
                       [("mso", 1), ("serial_number", 2), ("invoice_no", 6)]}
        if idx > 2:
            mail_fields.pop("invoice_no")
        records.append({"invoice_fields": inv_fields, "mail_fields": mail_fields})
    doc = {
        "version": 1, "kind": "machine",
        "invoice_no": wb_ref("Invoice", "E6"), "destination_answer": "1",
        "records": records,
        "weight_groups": [
            {"qty": wb_ref("Packing list", "E9"), "net": wb_ref("Packing list", "F9"),
             "gross": wb_ref("Packing list", "G9"),
             "msos": [mail_ref(2, 1), mail_ref(3, 1)]},
            {"qty": wb_ref("Packing list", "E10"), "net": wb_ref("Packing list", "F10"),
             "gross": wb_ref("Packing list", "G10"), "msos": [mail_ref(4, 1)]},
        ],
    }
    path = tmp_path / "doc.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(standard_mod, "process_standard",
                        lambda *a, **kw: {"status": "ready", "issues": [], "artifacts": []})
    result = standard_mod.run_standard(
        path, {src.name: loaded}, str(tmp_path / "out"),
        mail_tables={"body.html": mail_rows},
        answers={"1": {"alpha3": "PHL", "name": "菲律宾"}})
    assert result["status"] == "ready", result["issues"]
