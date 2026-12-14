"""复审 lite-rerun-and-archive-f89fda1 的 5 项修复回归测试。

Synthetic workbooks, scripted models and FakeGroup only. No network or SMTP.
"""
import json
import threading
from pathlib import Path

import openpyxl
import pytest

from cater.lite import archive, ops
from cater.lite.agent import ConversationSuspended
from cater.lite.cli import run_local, run_scanned_ticket
from cater.lite.feishu import distribute_replies, ticket_ask
from cater.lite.standard import StandardCheckFailed


def make_parts_workbook(path, invoice_no="CQLALB261103FC03"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Invoice"
    ws["E10"] = f"INVOICE NO.: {invoice_no}"
    ws["B19"], ws["C19"], ws["D19"], ws["E19"], ws["F19"] = "1R0774", 2, 10, 0.5, 20
    ws["G19"] = "CN"
    ws["L19"], ws["M19"], ws["N19"] = "8421999090", "滤芯", "1||3|滤芯"
    ws["F20"] = 20
    pl = wb.create_sheet("Packing List")
    pl["G23"], pl["J23"] = 1, 20
    wb.save(path)
    return path


def parts_doc(source, cell="E10"):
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


def test_recipe_binds_to_new_destination_answer_not_stale_journal_id(tmp_path, monkeypatch):
    """复审 1：journal 有旧目的国 TGO，新原件确认为 FRA，配方核验与产物均用 FRA。"""
    from cater.lite import cli as cli_mod

    src = Path("input/邮件研究")
    workbook = next(p for p in src.glob("*/1435/*_QM30_*.xlsx")
                    if not p.name.startswith((".~", "~$")))
    out = tmp_path / "out"
    out.mkdir()
    (out / "feishu-answers.json").write_text(json.dumps({"entries": [{
        "question_id": "QOLD", "question": "目的国？", "field": "destination",
        "context": "old.xlsx", "answer": {"answer": "TGO 多哥", "consumed": True}}]}),
        encoding="utf-8")
    captured = {}
    real_read_recipe = cli_mod.read_recipe if hasattr(cli_mod, "read_recipe") else None

    def fake_run_standard(path, books, output_dir, **kwargs):
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        answers = kwargs["answers"]
        chosen = answers[doc["destination_answer"]]
        captured["alpha3"] = chosen.get("alpha3")
        return {"status": "ready", "issues": [], "artifacts": [],
                "business_identity": "CQLALB261103KHCB"}

    from cater.lite import standard
    monkeypatch.setattr(standard, "run_standard", fake_run_standard)
    result = run_local([workbook], out, None, ask=lambda _: "FRA 法国",
                       destination={"alpha3": "FRA", "name": "法国"})
    assert result["status"] == "ready"
    assert captured["alpha3"] == "FRA"


def test_ambiguous_congo_still_asks_real_clarification_and_unfielded_not_claimed(tmp_path):
    """复审 2：旧答复「刚果」不拦截 COG/COD 澄清；无 field 的其他答复不被认领为目的国。"""
    class FakeGroup:
        chat_id = "oc_test"

        def __init__(self):
            self.sent = []
            self.replies = []

        def send(self, kind, content, *, request_id=None):
            self.sent.append(content["text"])
            return f"om_q{len(self.sent)}"

        def history(self, start_time):
            return iter(self.replies)

    src = make_parts_workbook(tmp_path / "congo.xlsx")
    journal = tmp_path / "om_c/output/feishu-answers.json"
    journal.parent.mkdir(parents=True)
    journal.write_text(json.dumps({"entries": [
        {"question_id": "QINV", "question": "发票号？", "context": "other.xlsx",
         "answer": {"answer": "CQLUIL-1", "consumed": True}},
        {"question_id": "QCONGO", "question": "目的国？", "field": "destination",
         "context": src.name, "answer": {"answer": "刚果", "consumed": True}},
    ]}), encoding="utf-8")
    group = FakeGroup()

    def model(messages, tools):
        if messages[-1]["role"] == "user":
            return {"role": "assistant", "tool_calls": [{
                "id": "a1", "type": "function",
                "function": {"name": "ask_business", "arguments": json.dumps(
                    {"question": "请确认是 COG 刚果（布）还是 COD 刚果（金）？",
                     "field": "destination"})}}]}
        raise AssertionError("不应拿到旧答复继续")

    result = run_local([src], journal.parent, model, ask=ticket_ask(group, journal, src.name))
    assert result["status"] == "waiting_input"
    assert result["issues"][0]["code"] == "AWAITING_ANSWER"
    entries = json.loads(journal.read_text(encoding="utf-8"))["entries"]
    assert len(group.sent) == 1
    assert entries[-1]["previous"] == "QCONGO"  # 生成了关联旧问题的新澄清编号


def test_wrapped_invoice_total_cell_with_string_source_counts_submission(tmp_path):
    """复审 3：invoice_total_cell={'source': 'F20'} 返回结构化错误并计数，不走技术重试。"""
    src = make_parts_workbook(tmp_path / "p.xlsx")
    ticket = tmp_path / "om_wrap"
    (ticket / "input").mkdir(parents=True)
    bad = parts_doc(src)
    bad["invoice_total_cell"] = {"source": "F20"}
    script = iter([
        {"role": "assistant", "tool_calls": [{
            "id": "ask1", "type": "function",
            "function": {"name": "ask_business", "arguments": json.dumps(
                {"question": "目的国？", "field": "destination"})}}]},
        {"role": "assistant", "tool_calls": [{
            "id": "s1", "type": "function",
            "function": {"name": "submit_standard", "arguments": json.dumps({"document": bad})}}]},
        {"role": "assistant", "content": "仍失败"},
    ])
    frozen = run_scanned_ticket(
        ticket, lambda: run_local([src], ticket / "output", lambda m, t: next(script),
                                  ask=lambda _: "TGO 多哥"), source="feishu")
    assert frozen["status"] == "blocked"
    assert not (ticket / "retry.json").exists()
    state = json.loads((ticket / "output/agent-state.json").read_text(encoding="utf-8"))
    assert state["submissions"] == 1
    tool_msgs = [m for m in state["messages"] if m["role"] == "tool" and m["tool_call_id"] == "s1"]
    err = json.loads(tool_msgs[0]["content"])
    assert err["code"] == "TOTAL_CELL_INVALID" and err["field"] == "invoice_total_cell"


def test_unarchive_index_failure_is_idempotently_recoverable(tmp_path, monkeypatch):
    """复审 4a：移回活跃区后清索引失败，重试取消归档或 resume_interrupted 均可补完。"""
    root = tmp_path / "intake"
    archived = archive.root if False else root / "archive/om_idx1"
    (archived / "input").mkdir(parents=True)
    (archived / "done.json").write_text(json.dumps(
        {"status": "ready", "business_identity": "SYN-IDX1", "artifacts": []}), encoding="utf-8")
    archive.archive_task(root, "om_idx1", {"kind": "feishu", "tickets": ["SYN-IDX1"], "source_id": "om_idx1"})

    real_remove = archive._remove_from_index
    calls = {"n": 0}

    def fail_once(root_path, task_name):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError("simulated index lock")
        return real_remove(root_path, task_name)

    monkeypatch.setattr(archive, "_remove_from_index", fail_once)
    with pytest.raises(PermissionError):
        archive.unarchive(root, "om_idx1")
    active = root / "om_idx1"
    assert active.is_dir() and ops.is_archived(active) and archive.find(root, task="om_idx1")

    monkeypatch.setattr(archive, "_remove_from_index", real_remove)
    settled = archive.resume_interrupted(root)  # 重启/下轮扫描自动补完
    assert ("om_idx1", "unarchive_index_settled") in settled
    assert archive.find(root, task="om_idx1") == []
    assert active.is_dir()


def test_batch_delete_reports_partial_success_and_pending_items(tmp_path, monkeypatch):
    """复审 4b：批量删除中第二项被占用时，明确列出已删除项与待处理项。"""
    root = tmp_path / "intake"
    first = root / "om_del_a"
    second = root / "om_del_b"
    (first / "input").mkdir(parents=True)
    (second / "input").mkdir(parents=True)
    real_rmtree = ops.shutil.rmtree

    def flaky_rmtree(path, *args, **kwargs):
        if Path(path).name == "om_del_b":
            raise PermissionError("file in use")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(ops.shutil, "rmtree", flaky_rmtree)
    with pytest.raises(ops.BatchDeleteError) as exc_info:
        ops.batch_delete(root, ["om_del_a", "om_del_b"])
    assert exc_info.value.deleted == ["om_del_a"]
    assert "om_del_b" in exc_info.value.pending
    assert not first.exists() and second.exists()


def test_concurrent_archive_and_unarchive_keep_index_consistent(tmp_path):
    """复审 5：不同任务并发归档、取消归档与读取最近列表，索引、最近列表与按键查询一致。"""
    root = tmp_path / "intake"
    for i in range(6):
        task = f"om_cc{i}"
        archived = root / "archive" / task
        (archived / "input").mkdir(parents=True)
        (archived / "done.json").write_text(json.dumps(
            {"status": "ready", "business_identity": f"T-CC{i}", "artifacts": []}), encoding="utf-8")
        archive.archive_task(root, task, {"kind": "feishu", "tickets": [f"T-CC{i}"], "source_id": task})

    def worker(i):
        if i % 2 == 0:
            archive.unarchive(root, f"om_cc{i}")
        archive.recent(root)
        archive.archive_task(root, f"om_cc{i}", {"kind": "feishu", "tickets": [f"T-CC{i}"], "source_id": f"om_cc{i}"})

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    # worker 中偶数项先取消归档后重新归档；奇数项重复归档幂等
    entries = archive.find(root)
    indexed = {entry["task"] for entry in entries}
    recent_tasks = {entry["task"] for entry in archive.recent(root)}
    for i in range(6):
        assert f"om_cc{i}" in indexed
        assert archive.find(root, task=f"om_cc{i}")
    assert indexed <= recent_tasks
