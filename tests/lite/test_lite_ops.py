"""Offline tests for Lite operator actions, event records and dashboard state.

Synthetic task directories stand in for real intake groups; no daemon,
mailbox, Feishu or SMTP is touched. Covers cancel/archive/restore/delete
guardrails, partial-cancel delivery pausing, restore question renumbering,
event emission during processing, and the state derivation the dashboard
renders.
"""
import json
import sys
import time
from pathlib import Path

import pytest

from cater.lite import events, ops
from cater.lite.dashboard import state
from cater.lite.mailintake import process_group

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lite_phase2 import FakeGroup, FakeMailbox, config, make_eml  # noqa: E402


def make_group(root, name="mail-aaa111", *, subtasks=("t1",)):
    group_dir = Path(root) / name
    (group_dir / "attachments").mkdir(parents=True)
    for subtask in subtasks:
        directory = group_dir / "subtasks" / subtask
        directory.mkdir(parents=True)
        (directory / "subtask.json").write_text(json.dumps({"workbook": f"{subtask}.xlsx"}),
                                                encoding="utf-8")
        (group_dir / "attachments" / f"{subtask}.xlsx").write_bytes(b"data")
    (group_dir / "group.json").write_text(json.dumps(
        {"key": name, "subject": "测试", "from": "a@b.c", "message_id": "m-1"}),
        encoding="utf-8")
    (group_dir / "original.eml").write_bytes(make_eml("测试", message_id="<m-1>"))
    return group_dir


def ready_subtask(group_dir, name, ticket="T-1"):
    subtask = Path(group_dir) / "subtasks" / name
    artifact = subtask / "output" / "出口台账表体.xlsx"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_bytes(b"book")
    (subtask / "done.json").write_text(json.dumps(
        {"status": "ready", "business_identity": ticket,
         "artifacts": [{"path": str(artifact), "filename": artifact.name, "sha256": "x"}]}),
        encoding="utf-8")


def waiting_subtask(group_dir, name):
    subtask = Path(group_dir) / "subtasks" / name
    (subtask / "output").mkdir(parents=True, exist_ok=True)
    (subtask / "output" / "feishu-answers.json").write_text(json.dumps(
        {"entries": [{"question": "请确认本票目的国。", "context": f"{name}.xlsx",
                      "question_id": "QOLD123456", "message_id": "om_1",
                      "start_time": int(time.time()) - 5 * 86400}]}), encoding="utf-8")


def run_group(group_dir, *, gateway=None, **kwargs):
    gateway = gateway or FakeMailbox()
    return process_group(group_dir, config(), gateway, FakeGroup(),
                         run_ticket=kwargs.pop("run_ticket", None), **kwargs)


def process_refusing(sources, output, complete, **kwargs):
    raise AssertionError("已取消/归档的子票不应再进入处理")


def test_cancel_writes_flag_skips_processing_and_stays_across_rescan(tmp_path):
    group_dir = make_group(tmp_path)
    waiting_subtask(group_dir, "t1")
    ops.cancel(tmp_path, group_dir.name, "t1", reason="用户要求")
    assert ops.is_cancelled(group_dir / "subtasks" / "t1")
    result = run_group(group_dir, run_ticket=process_refusing)
    assert result["status"] == "waiting_input"
    assert [issue["code"] for issue in result["issues"]] == ["PARTIALLY_CANCELLED"]
    assert result["partially_cancelled"] is True
    assert any(event["type"] == "ticket_cancelled" for event in events.read(group_dir))
    # 迟到答复：取消的任务从不进入处理，答复无法复活它
    journal = group_dir / "subtasks" / "t1" / "output" / "feishu-answers.json"
    state_ = json.loads(journal.read_text(encoding="utf-8"))
    state_["entries"][0]["answer"] = {"answer": "KAZ 哈萨克斯坦", "reply_id": "om_9"}
    journal.write_text(json.dumps(state_, ensure_ascii=False), encoding="utf-8")
    result = run_group(group_dir, run_ticket=process_refusing)
    assert result["partially_cancelled"] is True
    assert not (group_dir / "subtasks" / "t1" / "done.json").exists()


def test_busy_guard_refuses_cancel_while_sending(tmp_path):
    # processing.json 是显示标记，崩溃遗留不阻塞（见 stale marker 测试）；发送中仍拒绝
    group_dir = make_group(tmp_path)
    (group_dir / "delivery.json").write_text(json.dumps(
        {"sending": {"message_id": "m"}}), encoding="utf-8")
    with pytest.raises(ops.OpRefused, match="发送"):
        ops.cancel(tmp_path, group_dir.name, "t1")
    with pytest.raises(ops.OpRefused, match="发送"):
        ops.archive(tmp_path, group_dir.name, "t1")


def test_archive_hides_and_restore_resumes_without_renumber_when_not_cancelled(tmp_path):
    group_dir = make_group(tmp_path)
    waiting_subtask(group_dir, "t1")
    ops.archive(tmp_path, group_dir.name, "t1")
    assert ops.is_archived(group_dir / "subtasks" / "t1")
    record = next(item for item in state.collect(tmp_path) if item["name"] == group_dir.name)
    assert record["children"][0]["state"] == "archived"
    ops.restore(tmp_path, group_dir.name, "t1")
    journal = json.loads((group_dir / "subtasks" / "t1" / "output"
                          / "feishu-answers.json").read_text(encoding="utf-8"))
    assert journal["entries"][0]["question_id"] == "QOLD123456"  # 未取消恢复不换编号
    assert not journal.get("superseded")


def test_restore_after_cancel_supersedes_unanswered_questions(tmp_path):
    group_dir = make_group(tmp_path)
    waiting_subtask(group_dir, "t1")
    question = group_dir / "subtasks" / "t1" / "output" / "feishu-question.json"
    question.write_text(json.dumps(
        {"pending": {"ticket": "T"}, "question_id": "QDIFFOLD1",
         "start_time": int(time.time())}), encoding="utf-8")
    ops.cancel(tmp_path, group_dir.name, "t1")
    ops.restore(tmp_path, group_dir.name, "t1")
    journal = json.loads((group_dir / "subtasks" / "t1" / "output"
                          / "feishu-answers.json").read_text(encoding="utf-8"))
    assert journal["entries"] == []  # 未决问题移出，等下一轮换新编号发问
    assert journal["superseded"][0]["question_id"] == "QOLD123456"
    superseded = json.loads((group_dir / "subtasks" / "t1" / "output"
                             / "superseded-question.json").read_text(encoding="utf-8"))
    assert superseded[0]["question_id"] == "QDIFFOLD1"
    assert not question.exists()


def test_archive_does_not_mask_cancelled_in_parent_check(tmp_path):
    group_dir = make_group(tmp_path, subtasks=("t1", "t2"))
    ops.cancel(tmp_path, group_dir.name, "t1")
    ops.archive(tmp_path, group_dir.name, "t1")
    record = next(item for item in state.collect(tmp_path) if item["name"] == group_dir.name)
    assert record["state"] == "partially_cancelled"


def test_partial_cancel_pauses_merged_reply_until_restored(tmp_path):
    group_dir = make_group(tmp_path, subtasks=("t1", "t2"))
    ready_subtask(group_dir, "t1", "T-1")
    ready_subtask(group_dir, "t2", "T-2")
    from test_lite_phase2 import ready_ticket
    gateway = FakeMailbox()
    result = run_group(group_dir, gateway=gateway, run_ticket=ready_ticket)
    assert result["status"] == "ready"
    assert len(gateway.sent) == 1  # 对照：齐备即回一封

    group2 = make_group(tmp_path, name="mail-bbb222", subtasks=("t1", "t2"))
    ops.cancel(tmp_path, group2.name, "t1")
    result = run_group(group2, gateway=gateway, run_ticket=ready_ticket)
    assert result["status"] == "waiting_input"
    assert result["partially_cancelled"] is True
    assert len(gateway.sent) == 1  # 部分取消：不再多发
    ops.restore(tmp_path, group2.name, "t1")
    result = run_group(group2, gateway=gateway, run_ticket=ready_ticket)
    assert result["status"] == "ready"
    assert len(gateway.sent) == 2  # 恢复并齐备后重新具备合并回执资格


def test_delete_requires_double_confirm_and_drops_dir(tmp_path):
    # 多票父邮件允许整组永久删除；子票一律拒绝；飞书/本地整票须正确确认后删除
    multi = make_group(tmp_path, name="mail-multi1", subtasks=("t1", "t2"))
    ops.delete(tmp_path, multi.name, confirm=multi.name)
    assert not multi.exists()  # 不留下任何去重标记

    single = make_group(tmp_path, name="mail-single")
    with pytest.raises(ops.OpRefused, match="二次确认"):
        ops.delete(tmp_path, single.name, confirm="错误")
    with pytest.raises(ops.OpRefused, match="子票"):
        ops.delete(tmp_path, single.name, confirm=single.name, subtask_name="t1")
    feishu_dir = tmp_path / "om_x1"
    (feishu_dir / "input").mkdir(parents=True)
    with pytest.raises(ops.OpRefused, match="二次确认"):
        ops.delete(tmp_path, feishu_dir.name, confirm="错误")
    assert single.exists() and feishu_dir.exists()
    ops.delete(tmp_path, feishu_dir.name, confirm="DELETE")
    assert not feishu_dir.exists() and single.exists()


def test_target_dir_rejects_non_tasks_traversal_and_links(tmp_path):
    group_dir = make_group(tmp_path)
    watch = tmp_path / "local-input"  # 守护的本地监视目录，不是任务
    watch.mkdir()
    plain = tmp_path / "notes"
    plain.mkdir()
    for name in (watch.name, plain.name, "..", ".", "mail-x.part", "a/b", "a\\b", ""):
        with pytest.raises(ops.OpRefused):
            ops.cancel(tmp_path, name, "t1")
    link = tmp_path / ("mail-" + "f" * 16)
    link.symlink_to(group_dir, target_is_directory=True)
    with pytest.raises(ops.OpRefused):
        ops.cancel(tmp_path, link.name, "t1")
    ops.cancel(tmp_path, group_dir.name, "t1")  # 真任务不受影响


def test_subtask_name_must_be_legal_tn(tmp_path):
    group_dir = make_group(tmp_path)
    for name in ("../../x", "t1/../../x", "evil", "T1", "t", ".."):
        with pytest.raises(ops.OpRefused):
            ops.cancel(tmp_path, group_dir.name, name)
    ops.cancel(tmp_path, group_dir.name, "t1")
    assert ops.is_cancelled(group_dir / "subtasks" / "t1")


def test_delete_lock_lives_outside_removed_tree_and_never_recreates_it(tmp_path):
    group_dir = make_group(tmp_path, name="mail-tree1")
    lock_file = tmp_path / ".locks" / (group_dir.name + ".lock")
    ops.delete(tmp_path, group_dir.name, confirm=group_dir.name)
    assert not group_dir.exists()
    assert lock_file.exists()  # 锁不在被删树内，删除不受打开句柄影响（Windows）
    assert not (group_dir / ".task.lock").exists()  # 旧位置的锁已不存在
    with pytest.raises(ops.OpRefused, match="任务不存在"):
        ops.cancel(tmp_path, group_dir.name, "t1")
    assert not group_dir.exists()  # 对已删除任务的加锁尝试不会重新创建任务目录
    with ops.task_lock(tmp_path, group_dir.name):  # 同名锁仍可用于再建单后的新任务
        pass


def test_busy_guard_blocks_sending_but_ignores_stale_processing_markers(tmp_path):
    group_dir = make_group(tmp_path, subtasks=("t1", "t2"))
    # processing.json 只是显示标记：崩溃遗留不得阻塞已拿到真实任务锁的操作
    (group_dir / "processing.json").write_text("{}", encoding="utf-8")
    (group_dir / "subtasks" / "t2" / "processing.json").write_text("{}", encoding="utf-8")
    ops.cancel(tmp_path, group_dir.name, "t1")
    ops.archive(tmp_path, group_dir.name, "t2")
    ops.restore(tmp_path, group_dir.name)
    ops.delete(tmp_path, group_dir.name, confirm=group_dir.name)
    assert not group_dir.exists()

    group_dir = make_group(tmp_path, name="mail-send1", subtasks=("t1",))
    (group_dir / "delivery.json").write_text(json.dumps(
        {"sending": {"message_id": "m"}}), encoding="utf-8")
    with pytest.raises(ops.OpRefused, match="发送"):
        ops.cancel(tmp_path, group_dir.name, "t1")
    with pytest.raises(ops.OpRefused, match="发送"):
        ops.delete(tmp_path, group_dir.name, confirm=group_dir.name)
    feishu_dir = tmp_path / "om_busy1"
    (feishu_dir / "input").mkdir(parents=True)
    (feishu_dir / "output").mkdir()
    (feishu_dir / "output" / "delivery.json").write_text(
        json.dumps({"sending": {"message_id": "m"}}), encoding="utf-8")
    with pytest.raises(ops.OpRefused, match="发送"):
        ops.archive(tmp_path, feishu_dir.name)


def test_events_written_at_processing_start_state_change_and_delivery(tmp_path):
    group_dir = make_group(tmp_path)
    result = run_group(group_dir, run_ticket=None)  # run_local: 假工作簿必然报错
    assert result["status"] == "waiting_input"
    types = [event["type"] for event in events.read(group_dir)]
    assert "mail_staged" not in types  # 合成目录不经 stage_message
    assert "subtask_processing_started" in types
    assert "subtask_waiting" in types

    ready_group = make_group(tmp_path, name="mail-ready1")
    from test_lite_phase2 import ready_ticket
    run_group(ready_group, run_ticket=ready_ticket)
    # 合并回执确认后自动归档：票级日志随档移入归档分区
    types = [event["type"] for event in events.read(tmp_path / "archive" / ready_group.name)]
    assert "subtask_ready" in types and "delivery_sent" in types


def test_state_derivation_pending_processing_overdue(tmp_path):
    group_dir = make_group(tmp_path, subtasks=("t1", "t2"))
    record = next(item for item in state.collect(tmp_path) if item["name"] == group_dir.name)
    assert record["state"] == "pending"
    assert {child["state"] for child in record["children"]} == {"pending"}

    waiting_subtask(group_dir, "t1")  # 5 天前发问
    records = state.collect(tmp_path, overdue_days=3)
    record = next(item for item in records if item["name"] == group_dir.name)
    assert record["children"][0]["state"] == "waiting_reply"
    assert record["children"][0]["overdue"] is True
    assert record["children"][1]["state"] == "pending"
    records = state.collect(tmp_path, overdue_days=7)
    record = next(item for item in records if item["name"] == group_dir.name)
    assert record["children"][0]["overdue"] is False  # 阈值可配置

    (group_dir / "subtasks" / "t2" / "output").mkdir(exist_ok=True)
    (group_dir / "subtasks" / "t2" / "output" / "conversation.json").write_text("{}", encoding="utf-8")
    record = next(item for item in state.collect(tmp_path) if item["name"] == group_dir.name)
    assert record["children"][1]["state"] == "processing"


def test_whole_group_cancel_freezes_mail_group(tmp_path):
    group_dir = make_group(tmp_path, subtasks=("t1", "t2"))
    waiting_subtask(group_dir, "t1")
    ops.cancel(tmp_path, group_dir.name)
    result = run_group(group_dir, run_ticket=process_refusing)  # 整组取消后不再处理
    assert result["status"] == "cancelled"
    assert any(event["type"] == "ticket_skipped" for event in events.read(group_dir))
    record = next(item for item in state.collect(tmp_path) if item["name"] == group_dir.name)
    assert record["state"] == "cancelled"
    ops.restore(tmp_path, group_dir.name)
    assert run_group(group_dir, run_ticket=process_refusing)["status"] == "waiting_input"


def test_archived_subtask_with_output_stays_ready_but_cancelled_blocks(tmp_path):
    from test_lite_phase2 import ready_ticket
    gateway = FakeMailbox()
    group_dir = make_group(tmp_path, subtasks=("t1", "t2"))
    ready_subtask(group_dir, "t1", "T-1")
    ready_subtask(group_dir, "t2", "T-2")
    ops.archive(tmp_path, group_dir.name, "t1")
    result = run_group(group_dir, gateway=gateway, run_ticket=ready_ticket)
    assert result["status"] == "ready" and len(gateway.sent) == 1  # 归档票产物仍随合并回执交付

    group2 = make_group(tmp_path, name="mail-blk222", subtasks=("t1", "t2"))
    ready_subtask(group2, "t1", "T-1")
    ready_subtask(group2, "t2", "T-2")
    ops.cancel(tmp_path, group2.name, "t1")
    result = run_group(group2, gateway=gateway, run_ticket=ready_ticket)
    assert result["partially_cancelled"] is True
    assert len(gateway.sent) == 1  # 取消仍阻断，未多发


def test_task_lock_is_cross_process(tmp_path):
    import subprocess
    import sys as _sys
    group_dir = make_group(tmp_path)
    lock_file = tmp_path / ".locks" / (group_dir.name + ".lock")
    holder = (
        "import sys, time, os\n"
        "os.makedirs(os.path.dirname(sys.argv[1]), exist_ok=True)\n"
        "f = open(sys.argv[1], 'a+b')\n"
        "if sys.platform == 'win32':\n"
        "    import msvcrt\n"
        "    f.seek(0, 2)\n"
        "    if f.tell() == 0:\n"
        "        f.write(b'\\0'); f.flush()\n"
        "    f.seek(0)\n"
        "    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)\n"
        "else:\n"
        "    import fcntl\n"
        "    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "print('locked', flush=True)\n"
        "time.sleep(30)\n")
    process = subprocess.Popen([_sys.executable, "-c", holder, str(lock_file)],
                               stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == "locked"
        with pytest.raises(ops.OpRefused, match="守护进程"):
            ops.cancel(tmp_path, group_dir.name, "t1")
        with pytest.raises(ops.OpRefused):  # 执行侧同样看得到外部持锁
            run_group(group_dir)
    finally:
        process.terminate()
        process.wait(timeout=15)
    ops.cancel(tmp_path, group_dir.name, "t1")  # 持锁进程退出后操作成功（异常退出可恢复）
    assert ops.is_cancelled(group_dir / "subtasks" / "t1")


def test_operator_action_races_processing_and_lock(tmp_path):
    group_dir = make_group(tmp_path)
    seen = []

    def run_ticket(sources, output, complete, **kwargs):
        with pytest.raises(ops.OpRefused):  # 处理持锁期间操作被拒绝
            ops.cancel(tmp_path, group_dir.name, "t1")
        seen.append("ran")
        from test_lite_phase2 import ready_ticket
        return ready_ticket(sources, output, complete, **kwargs)

    assert run_group(group_dir, run_ticket=run_ticket)["status"] == "ready"
    assert seen == ["ran"]
    # 交付确认即自动归档：任务移出活跃区，操作入口按不存在拒绝，更正走人工
    assert not group_dir.exists()
    assert (tmp_path / "archive" / group_dir.name).exists()
    with pytest.raises(ops.OpRefused):
        ops.cancel(tmp_path, group_dir.name, "t1")


def make_feishu_dir(root, name="om_test1"):
    directory = Path(root) / name
    (directory / "input").mkdir(parents=True)
    (directory / "input" / "票.xlsx").write_bytes(b"data")
    return directory


def test_scanned_ticket_skips_operator_flagged_dirs_with_event(tmp_path):
    from cater.lite.cli import run_scanned_ticket
    directory = make_feishu_dir(tmp_path)
    ops.cancel(tmp_path, directory.name)
    called = []
    assert run_scanned_ticket(directory, lambda: called.append(1), source="feishu") is None
    assert called == []  # 取消的飞书目录不再处理，迟到答复不能复活
    journal = directory / "output" / "feishu-answers.json"
    journal.parent.mkdir(exist_ok=True)
    journal.write_text(json.dumps({"entries": [
        {"question": "?", "context": "票.xlsx", "question_id": "QLATE1",
         "answer": {"answer": "KAZ 哈萨克斯坦", "reply_id": "om_9"}}]}), encoding="utf-8")
    assert run_scanned_ticket(directory, lambda: called.append(1), source="feishu") is None
    assert called == []
    skipped = [e for e in events.read(directory) if e["type"] == "ticket_skipped"]
    assert skipped and skipped[-1]["state"] == "cancelled"


def test_scanned_ticket_runs_under_lock_with_marker_and_events(tmp_path):
    from cater.lite.cli import run_scanned_ticket
    directory = make_feishu_dir(tmp_path)
    seen_marker = []

    def work():
        seen_marker.append((directory / "processing.json").exists())
        return {"status": "ready", "business_identity": "T-F1"}

    result = run_scanned_ticket(directory, work, source="local")
    assert result["status"] == "ready"
    assert seen_marker == [True]  # 逐票处理标记在处理期间存在
    assert not (directory / "processing.json").exists()  # 结束后清除
    types = [event["type"] for event in events.read(directory)]
    assert "task_processing_started" in types and "task_ready" in types


def test_scanned_ticket_work_exception_schedules_retry_and_clears_marker(tmp_path):
    from cater.lite.cli import run_scanned_ticket
    directory = make_feishu_dir(tmp_path)

    def work():
        raise RuntimeError("boom")

    result = run_scanned_ticket(directory, work, source="feishu")
    # 临时错误不再逐轮重跑：记录退避位置（跨重启保留），到期才重试
    assert result["issues"][0]["code"] == "RETRY_SCHEDULED"
    assert "boom" in result["issues"][0]["message"]
    retry = json.loads((directory / "retry.json").read_text(encoding="utf-8"))
    assert retry["attempts"] == 1 and retry["next_at"] > 0
    assert not (directory / "processing.json").exists()  # 异常退出可恢复
    ops.cancel(tmp_path, directory.name)  # 锁也已释放


def test_restore_after_cancel_renumbers_questions_without_subtasks(tmp_path):
    # 无子票的飞书/本地目录：取消后恢复同样把未决问题换新编号
    directory = make_feishu_dir(tmp_path)
    (directory / "output").mkdir(exist_ok=True)
    journal = directory / "output" / "feishu-answers.json"
    journal.write_text(json.dumps({"entries": [
        {"question": "请确认本票目的国。", "context": "票.xlsx", "question_id": "QOLD123456",
         "start_time": int(time.time()) - 60}]}), encoding="utf-8")
    ops.cancel(tmp_path, directory.name)
    ops.restore(tmp_path, directory.name)
    state_ = json.loads(journal.read_text(encoding="utf-8"))
    assert state_["entries"] == []
    assert state_["superseded"][0]["question_id"] == "QOLD123456"
