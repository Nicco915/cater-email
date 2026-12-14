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
    assert ("om_idx1", "unarchived") in settled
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


def test_model_path_ignores_stale_journal_when_current_destination_is_fra(tmp_path):
    """复审 1：模型路径下本轮资料明确 FRA，ask_business 返回本轮 FRA；直接引用旧 TGO 编号会被拦截。"""
    from cater.lite.standard import StandardRejected

    src = make_parts_workbook(tmp_path / "model.xlsx")
    out = tmp_path / "out"
    out.mkdir()
    (out / "feishu-answers.json").write_text(json.dumps({"entries": [{
        "question_id": "QOLD", "question": "目的国？", "field": "destination",
        "context": "old.xlsx", "answer": {"answer": "TGO 多哥", "consumed": True}}]}),
        encoding="utf-8")
    doc_fra = parts_doc(src)
    doc_fra["destination_answer"] = "2"  # 本轮确认后返回的编号
    stale_doc = parts_doc(src)  # 仍引用旧编号 1 (TGO)

    # 1) 模型跳过 ask_business 直接引用旧编号 1：被确定性拒绝，不出表
    stale_out = tmp_path / "out_stale"
    stale_out.mkdir()
    (stale_out / "feishu-answers.json").write_bytes((out / "feishu-answers.json").read_bytes())
    stale_script = iter([
        {"role": "assistant", "tool_calls": [{
            "id": "s0", "type": "function",
            "function": {"name": "submit_standard", "arguments": json.dumps({"document": stale_doc})}}]},
        {"role": "assistant", "content": "停止"},
    ])
    from cater.lite.agent import AgentStalled
    with pytest.raises(AgentStalled, match="与当前有效目的国 FRA 不一致"):
        run_local([src], stale_out, lambda m, t: next(stale_script),
                  ask=lambda _: "FRA 法国", destination={"alpha3": "FRA", "name": "法国"})
    assert not list(stale_out.glob("*.xlsx"))

    # 2) 正常模型路径：ask_business 走本轮 FRA 处理函数，返回编号 2，出表 FRA
    script = iter([
        {"role": "assistant", "tool_calls": [{
            "id": "a1", "type": "function",
            "function": {"name": "ask_business", "arguments": json.dumps(
                {"question": "目的国？", "field": "destination"})}}]},
        {"role": "assistant", "tool_calls": [{
            "id": "s1", "type": "function",
            "function": {"name": "submit_standard", "arguments": json.dumps({"document": doc_fra})}}]},
    ])
    result = run_local([src], out, lambda m, t: next(script),
                       ask=lambda _: "FRA 法国", destination={"alpha3": "FRA", "name": "法国"})
    assert result["status"] == "ready"
    wb = openpyxl.load_workbook(out / "出口台账表体.xlsx", data_only=True)
    assert wb.active["N6"].value == "FRA"


def test_latest_ambiguous_answer_stops_backward_search_and_invoice_no_not_reused(tmp_path):
    """复审 2：历史依次答过 TGO、刚果时，模型追问返回最新一条并触发新澄清，不回退到 TGO。"""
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

    src = make_parts_workbook(tmp_path / "congo2.xlsx")
    journal = tmp_path / "om_c2/output/feishu-answers.json"
    journal.parent.mkdir(parents=True)
    journal.write_text(json.dumps({"entries": [
        {"question_id": "Q1", "question": "目的国？", "field": "destination",
         "context": src.name, "answer": {"answer": "TGO 多哥", "consumed": True}},
        {"question_id": "Q2", "question": "目的国？", "field": "destination",
         "context": src.name, "answer": {"answer": "刚果", "consumed": True}},
        {"question_id": "Q3", "question": "发票号？", "field": "invoice_no",
         "context": src.name, "answer": {"answer": "待核实", "consumed": True}},
    ]}), encoding="utf-8")
    group = FakeGroup()
    for field, question in (("destination", "请确认 COG 还是 COD？"),
                            ("invoice_no", "请提供完整发票号。")):
        case_journal = tmp_path / f"om_{field}/output/feishu-answers.json"
        case_journal.parent.mkdir(parents=True)
        case_journal.write_bytes(journal.read_bytes())

        def model(messages, tools):
            if messages[-1]["role"] == "user":
                return {"role": "assistant", "tool_calls": [{
                    "id": "a1", "type": "function",
                    "function": {"name": "ask_business", "arguments": json.dumps(
                        {"question": question, "field": field})}}]}
            return {"role": "assistant", "content": "done"}

        before = len(group.sent)
        result = run_local([src], case_journal.parent, model,
                           ask=ticket_ask(group, case_journal, src.name))
        assert result["status"] == "waiting_input"
        assert len(group.sent) == before + 1  # 均发出一条新澄清，未复用旧答复


def _archived_ticket(root, task, ticket):
    archived = root / "archive" / task
    (archived / "input").mkdir(parents=True)
    (archived / "done.json").write_text(json.dumps(
        {"status": "ready", "business_identity": ticket, "artifacts": []}), encoding="utf-8")
    archive.archive_task(root, task, {"kind": "feishu", "tickets": [ticket], "source_id": task})


@pytest.mark.parametrize("stage", ["index", "recent", "key"])
def test_unarchive_mid_index_failure_recovers_all_lookups(tmp_path, monkeypatch, stage):
    """复审 3：在主索引、最近列表、独立键各阶段注入失败，重启恢复后所有查询一致。"""
    root = tmp_path / "intake"
    _archived_ticket(root, "om_mid1", "SYN-MID1")
    real_write_json = archive._write_json
    real_write_text = Path.write_text
    real_unlink = Path.unlink
    state = {"failed": False}

    def flaky_write_text(self, data, *args, **kwargs):
        if stage == "index" and not state["failed"] and self.name == "index.tmp":
            state["failed"] = True
            raise PermissionError("index write failed")
        return real_write_text(self, data, *args, **kwargs)

    def flaky_write_json(path, data):
        if not state["failed"] and stage == "recent" and Path(path).name == "recent.json":
            state["failed"] = True
            raise PermissionError("recent write failed")
        return real_write_json(path, data)

    def flaky_unlink(self, *args, **kwargs):
        if stage == "key" and not state["failed"] and self.parent.name == "task":
            state["failed"] = True
            raise PermissionError("key unlink failed")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", flaky_write_text)
    monkeypatch.setattr(archive, "_write_json", flaky_write_json)
    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    with pytest.raises(PermissionError):
        archive.unarchive(root, "om_mid1")
    assert state["failed"]

    monkeypatch.setattr(Path, "write_text", real_write_text)
    monkeypatch.setattr(archive, "_write_json", real_write_json)
    monkeypatch.setattr(Path, "unlink", real_unlink)
    archive.resume_interrupted(root)
    assert archive.find(root, task="om_mid1") == []
    assert archive.find(root, ticket="SYN-MID1") == []
    assert archive.recent(root) == []
    assert (root / "om_mid1").is_dir()
    archive.resume_interrupted(root)  # 幂等


def test_batch_delete_index_failure_retry_and_idle_resume_reads_no_full_index(tmp_path, monkeypatch):
    """复审 4、5：归档票已删目录但索引失败后可重试收尾；无待办时 resume_interrupted 不读全量索引。"""
    root = tmp_path / "intake"
    _archived_ticket(root, "om_bidx", "SYN-BIDX")
    real_remove = archive._remove_from_index
    calls = {"n": 0}

    def fail_once(root_path, entry):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError("index busy")
        return real_remove(root_path, entry)

    monkeypatch.setattr(archive, "_remove_from_index", fail_once)
    with pytest.raises(ops.BatchDeleteError, match="文件已删、索引待清理"):
        ops.batch_delete(root, ["om_bidx"])
    assert not (root / "archive/om_bidx").exists()
    assert archive.find(root, task="om_bidx")

    # 人工重试同一删除（目录已不存在）也能完成索引清理
    ops.batch_delete(root, ["om_bidx"])
    assert archive.find(root, task="om_bidx") == []

    # 无待完成记录时，空闲恢复不读取全量索引
    monkeypatch.setattr(archive, "_read_index",
                        lambda *_: pytest.fail("空闲恢复不应读取全量索引"))
    assert archive.resume_interrupted(root) == []


def test_submit_without_source_country_uses_latest_answer_and_requires_weak_confirm(tmp_path):
    """复审 1a/1b：无原件国家时拒绝旧 TGO 用最新 COD；弱候选 FRA 未确认时拒绝直接提交。"""
    from cater.lite.agent import AgentStalled

    # (a) 历史依次 TGO -> COD，无明确原件国家：直接引用旧编号 1 被拒，改用 2 (COD) 交付
    src_a = make_parts_workbook(tmp_path / "a.xlsx")
    out_a = tmp_path / "oa"
    out_a.mkdir()
    (out_a / "feishu-answers.json").write_text(json.dumps({"entries": [
        {"question_id": "Q1", "question": "目的国？", "field": "destination",
         "context": src_a.name, "answer": {"answer": "TGO 多哥", "consumed": True}},
        {"question_id": "Q2", "question": "目的国？", "field": "destination",
         "context": src_a.name, "answer": {"answer": "COD 刚果（金）", "consumed": True}},
    ]}), encoding="utf-8")
    stale = parts_doc(src_a)
    stale_script = iter([
        {"role": "assistant", "tool_calls": [{
            "id": "s0", "type": "function",
            "function": {"name": "submit_standard", "arguments": json.dumps({"document": stale})}}]},
        {"role": "assistant", "content": "stop"},
    ])
    with pytest.raises(AgentStalled, match="与当前有效目的国 COD 不一致"):
        run_local([src_a], out_a, lambda m, t: next(stale_script), ask=lambda _: "COD 刚果（金）")
    assert not list(out_a.glob("*.xlsx"))

    # (b) 弱候选 FRA 未确认：直接引用旧 TGO 编号被拒，先确认后交付 FRA
    src_b = make_parts_workbook(tmp_path / "b.xlsx")
    out_b = tmp_path / "ob"
    out_b.mkdir()
    (out_b / "feishu-answers.json").write_bytes((out_a / "feishu-answers.json").read_bytes())
    weak_script = iter([
        {"role": "assistant", "tool_calls": [{
            "id": "s0", "type": "function",
            "function": {"name": "submit_standard", "arguments": json.dumps({"document": stale})}}]},
        {"role": "assistant", "content": "stop"},
    ])
    with pytest.raises(AgentStalled, match="尚待业务确认"):
        run_local([src_b], out_b, lambda m, t: next(weak_script), ask=lambda _: "FRA 法国",
                  destination={"alpha3": "FRA", "name": "法国", "confirmation_needed": True})
    assert not list(out_b.glob("*.xlsx"))


def test_resume_delete_toctou_preserves_same_name_new_ticket(tmp_path, monkeypatch):
    """复审 2：恢复读标记与取锁之间旧票已删且同名新票入档，锁内重读保护新票不被误删。"""
    root = tmp_path / "intake"
    _archived_ticket(root, "om_toctou", "SYN-OLD")
    ops.batch_delete(root, ["om_toctou"])  # 正常删除后，模拟恢复线程已缓存旧标记
    stale_marker = {"op": "delete", "task": "om_toctou",
                    "entry": {"task": "om_toctou", "source_id": "om_toctou", "tickets": ["SYN-OLD"]},
                    "identity": "ticket:SYN-OLD"}
    archive._write_json(root / "archive/_inflight/om_toctou.json", stale_marker)

    real_lock = ops.task_lock
    injected = {"done": False}

    import contextlib

    @contextlib.contextmanager
    def racing_lock(root_path, task_name, *, blocking=False):
        if task_name == "om_toctou" and not injected["done"]:
            injected["done"] = True
            # 另一调用已完成旧票删除并清理标记，随后同名新票正常入档
            (root / "archive/_inflight/om_toctou.json").unlink(missing_ok=True)
            _archived_ticket(root, "om_toctou", "SYN-NEW")
        with real_lock(root_path, task_name, blocking=blocking):
            yield

    monkeypatch.setattr(ops, "task_lock", racing_lock)
    archive.resume_interrupted(root)
    new_dir = root / "archive/om_toctou"
    assert new_dir.is_dir()
    assert json.loads((new_dir / "done.json").read_text(encoding="utf-8"))["business_identity"] == "SYN-NEW"
    assert archive.find(root, ticket="SYN-NEW")


def test_persistent_lock_on_one_item_does_not_block_other_items(tmp_path, monkeypatch):
    """复审 3：A 票持续文件占用跨两轮恢复均不中断循环，B 票正常收尾，释放后 A 自动完成。"""
    root = tmp_path / "intake"
    _archived_ticket(root, "om_err_a", "SYN-EA")
    _archived_ticket(root, "om_err_b", "SYN-EB")
    archive.begin_index_removal(root, "om_err_a", op="delete")
    archive.begin_index_removal(root, "om_err_b", op="delete")
    real_rmtree = archive.shutil.rmtree if hasattr(archive, "shutil") else __import__("shutil").rmtree
    import shutil

    def locked_a(path, *args, **kwargs):
        if Path(path).name == "om_err_a":
            raise PermissionError("held by another process")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", locked_a)
    first_result = None
    for _ in range(2):
        result = dict(archive.resume_interrupted(root))
        if first_result is None:
            first_result = result
        assert result.get("om_err_a", "").startswith("retry_later")
    assert first_result.get("om_err_b") == "deleted"
    assert (root / "archive/om_err_a").is_dir()
    assert not (root / "archive/om_err_b").exists()

    monkeypatch.setattr(shutil, "rmtree", real_rmtree)
    assert dict(archive.resume_interrupted(root)).get("om_err_a") == "deleted"
    assert not (root / "archive/om_err_a").exists()


def test_source_key_read_failure_keeps_pending_marker(tmp_path, monkeypatch):
    """复审 4：清理时读取来源键抛 PermissionError，待办保留；恢复后任务/来源/票号键均清理干净。"""
    root = tmp_path / "intake"
    _archived_ticket(root, "om_keyread", "SYN-KR")
    real_read_text = Path.read_text
    failed = {"done": False}

    def flaky_read(self, *args, **kwargs):
        if not failed["done"] and self.parent.name == "source":
            failed["done"] = True
            raise PermissionError("source key locked")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky_read)
    with pytest.raises(PermissionError):
        archive.unarchive(root, "om_keyread")
    assert (root / "archive/_inflight/om_keyread.json").exists()

    monkeypatch.setattr(Path, "read_text", real_read_text)
    archive.resume_interrupted(root)
    assert archive.find(root, task="om_keyread") == []
    assert archive.find(root, source_id="om_keyread") == []
    assert archive.find(root, ticket="SYN-KR") == []


@pytest.mark.parametrize("reply", ["法国", "目的国法国", "目的国 法国", "目的国：法国",
                                   "目的国: 法国", "目的国为法国", "更正：目的国法国"])
def test_destination_label_without_separator_still_resolves_fra(reply):
    """生产运维实测：回复「目的国法国」等连写形式也应规范映射为 FRA，不再误触发澄清。"""
    from cater.lite.cli import _parse_business_answer

    parsed = _parse_business_answer(reply)
    assert parsed.get("alpha3") == "FRA", parsed
    assert parsed.get("name") == "法国"


def test_intake_command_with_note_stages_ticket_and_passes_note_to_model(tmp_path):
    """生产运维实测：引用文件发送「CATER建单\\n目的国:美国」应建单并把备注传入模型。"""
    import json as _json
    from cater.lite.agent import run_agent
    from cater.lite.feishu import _parse_intake_command, intake_tasks

    assert _parse_intake_command("建单\n目的国:美国") == "目的国:美国"
    assert _parse_intake_command("建单") == ""
    assert _parse_intake_command("建单 目的国:美国") == "目的国:美国"
    assert _parse_intake_command("CATER 建单\n目的国:美国") == "目的国:美国"
    assert _parse_intake_command("CATER 建单") == ""
    assert _parse_intake_command("CATER建单\n目的国:美国") == "目的国:美国"
    assert _parse_intake_command("建单测试") is None
    assert _parse_intake_command("请帮忙建单") is None

    class FakeClient:
        chat_id = "oc_test"

        def download_attachment(self, mid, key):
            return b"book"

    root = tmp_path / "intake"
    messages = [
        {"message_id": "om_file1", "msg_type": "file", "chat_id": "oc_test",
         "sender": {"sender_type": "user"},
         "body": {"content": _json.dumps({"file_name": "t.xlsx", "file_key": "fk1"})}},
        {"message_id": "om_cmd1", "msg_type": "text", "chat_id": "oc_test", "parent_id": "om_file1",
         "sender": {"sender_type": "user"}, "mentions": [],
         "body": {"content": _json.dumps({"text": "建单\n目的国:美国"})}},
    ]
    staged = list(intake_tasks(FakeClient(), 0, root, messages=messages))
    assert len(staged) == 1
    directory, source = staged[0]
    assert source.read_bytes() == b"book"
    assert (directory / "intake-note.txt").read_text(encoding="utf-8") == "目的国:美国"

    seen = {}

    def probe(messages, tools):
        if not seen:
            seen["user"] = messages[1]["content"]
            return {"role": "assistant", "content": "ok"}
        return {"role": "assistant", "content": "ok"}

    with pytest.raises(Exception):
        run_agent(probe, "p", {}, {}, directory / "output/conversation.json",
                  state_path=directory / "output/agent-state.json",
                  note=(directory / "intake-note.txt").read_text(encoding="utf-8"))
    assert "目的国:美国" in seen["user"]
