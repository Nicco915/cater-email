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


def test_busy_guard_refuses_cancel_while_processing_or_sending(tmp_path):
    group_dir = make_group(tmp_path)
    (group_dir / "subtasks" / "t1" / "processing.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ops.OpRefused, match="处理中"):
        ops.cancel(tmp_path, group_dir.name, "t1")
    (group_dir / "subtasks" / "t1" / "processing.json").unlink()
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


def test_delete_requires_single_parent_double_confirm_and_drops_dir(tmp_path):
    multi = make_group(tmp_path, name="mail-multi1", subtasks=("t1", "t2"))
    with pytest.raises(ops.OpRefused, match="父任务"):
        ops.delete(tmp_path, multi.name, confirm=multi.name)
    single = make_group(tmp_path, name="mail-single")
    with pytest.raises(ops.OpRefused, match="二次确认"):
        ops.delete(tmp_path, single.name, confirm="错误")
    ops.delete(tmp_path, single.name, confirm=single.name)
    assert not single.exists()  # 不留下任何去重标记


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
    types = [event["type"] for event in events.read(ready_group)]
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
