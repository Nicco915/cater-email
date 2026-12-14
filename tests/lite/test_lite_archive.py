"""D4: auto-archive of delivered tasks (acceptance A10).

Synthetic doubles only: no network, Feishu, SMTP or business originals.
Covers the merged-delivery archive of a multi-subtask mail group, index
lookup by task/ticket/source id, crash recovery of an interrupted move,
re-delivery dedup against the index, late supplements to an archived
group, and undelivered tasks staying active.
"""
import json
import sys
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace

import pytest

from cater.app.config import AllowlistConfig, MailConfig, SendingConfig
from cater.app.mail.gateway import RawMessage, ScanResult
from cater.lite import ops
from cater.lite.archive import (find, is_archived, resume_interrupted,
                                ARCHIVE_DIR, INDEX_FILE, INFLIGHT_DIR)
from cater.lite.mailintake import run_cycle

MONITOR = "monitor@test.example"
SENDER = "junjie@test.example"


class FakeMailbox:
    def __init__(self):
        self.messages = []
        self.uid_validity = 1
        self.sent = []
        self.send_attempts = 0

    def scan(self, account, folder, *, last_uid, uid_validity, include_history=False):
        if last_uid is None and not include_history:
            return ScanResult(messages=[], uid_validity=self.uid_validity,
                              last_uid=len(self.messages), first_scan=True)
        start = 1 if (last_uid is None or uid_validity != self.uid_validity) else last_uid + 1
        found = [RawMessage(account=account, folder=folder, uid_validity=self.uid_validity,
                            uid=uid, raw=raw, size=len(raw))
                 for uid, raw in enumerate(self.messages, 1) if uid >= start]
        return ScanResult(messages=found, uid_validity=self.uid_validity,
                          last_uid=len(self.messages))

    def send(self, message, *, from_address):
        self.send_attempts += 1
        self.sent.append(message)
        return SimpleNamespace(accepted_at="2026-12-10T00:00:00+00:00")

    def find_sent(self, account, sent_folder, message_id):
        return any(item.message_id == message_id for item in self.sent)


class FakeGroup:
    chat_id = "oc_test"

    def send(self, kind, content, *, request_id=None):
        return f"om_n{id(self)}"  # 送达通知，内容不在本文件断言

    def history(self, start_time):
        return iter([])


def config(*, sending=None):
    return SimpleNamespace(
        mail=MailConfig(account=MONITOR, imap_host="imap.test", smtp_host="smtp.test",
                        sent_folder="Sent"),
        allowlist=AllowlistConfig(mode="test", test=(SENDER,)),
        sending=sending or SendingConfig(enabled=True, dry_run=False))


def make_eml(subject, *, attachments=(), message_id="<m@test>", in_reply_to=None):
    message = EmailMessage()
    message["From"] = SENDER
    message["To"] = MONITOR
    message["Subject"] = subject
    message["Message-ID"] = message_id
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
    message.set_content("见附件。")
    for name, data in attachments:
        message.add_attachment(data, maintype="application",
                               subtype="octet-stream", filename=name)
    return message.as_bytes()


def make_workbook(path, label="合成票"):
    from openpyxl import Workbook

    book = Workbook()
    book.active["A1"] = label
    book.save(path)
    return path


def ready_ticket(ticket):
    def run(sources, output, complete, **kwargs):
        output = Path(output)
        output.mkdir(parents=True, exist_ok=True)
        (output / "conversation.json").write_text("[]", encoding="utf-8")  # 模型对话留档
        (output / "standard.json").write_text("{}", encoding="utf-8")  # 标准件留档
        artifact = output / "出口台账表体.xlsx"
        artifact.write_bytes(b"book")
        return {"status": "ready", "issues": [], "business_identity": ticket,
                "artifacts": [{"path": str(artifact), "filename": artifact.name,
                               "sha256": "x"}]}
    return run


def test_mail_group_auto_archives_after_merged_delivery(tmp_path):
    """全部子票齐备、合并回执确认后：整体归档，原件与记录随档，重扫不重发。"""
    mailbox = FakeMailbox()
    root = tmp_path / "intake"
    run_cycle(config(), mailbox, FakeGroup(), root)
    wb_a = make_workbook(tmp_path / "a.xlsx", "甲")
    wb_b = make_workbook(tmp_path / "b.xlsx", "乙")
    raw = make_eml("两票配件", message_id="<arch@test>",
                   attachments=[("a.xlsx", wb_a.read_bytes()),
                                ("b.xlsx", wb_b.read_bytes())])
    mailbox.messages.append(raw)

    calls = {"n": 0}

    def counting(sources, output, complete, **kwargs):
        calls["n"] += 1
        return ready_ticket(f"SYN-{Path(sources[0]).stem}")(sources, output, complete,
                                                            **kwargs)

    results = run_cycle(config(), mailbox, FakeGroup(), root, run_ticket=counting)
    task = results[0]["task"]
    assert results[0]["status"] == "ready" and results[0]["auto_archived"] is True
    assert len(mailbox.sent) == 1

    active = root / task
    archived = root / ARCHIVE_DIR / task
    assert not active.exists()  # 移出活跃区
    # 原件、工作簿、模型对话、标准件、回执与票级日志随档保留
    assert (archived / "original.eml").read_bytes() == raw
    assert (archived / "subtasks" / "t1" / "output" / "conversation.json").exists()
    assert (archived / "subtasks" / "t1" / "output" / "standard.json").exists()
    assert json.loads((archived / "delivery.json").read_text(encoding="utf-8"))["mail"]
    assert any(event["type"] == "task_auto_archived"
               for event in (json.loads(line) for line in
                             (archived / "events.jsonl").read_text(
                                 encoding="utf-8").splitlines()))
    # 紧凑索引：按任务键、票号、来源标识、归档位置可查
    entry = find(root, task=task)[0]
    assert entry["location"] == f"archive/{task}" and entry["kind"] == "mail"
    assert find(root, ticket="SYN-a")[0]["task"] == task
    assert find(root, source_id="arch@test")[0]["task"] == task  # parse_mail 去尖括号

    again = run_cycle(config(), mailbox, FakeGroup(), root, run_ticket=counting)
    assert again == []  # 常规扫描不再遍历已归档任务
    assert calls["n"] == 2 and len(mailbox.sent) == 1  # 不重跑、不重发


def test_redelivered_source_mail_is_not_rebuilt(tmp_path):
    """重投相同来件：索引命中即跳过，不产生第二份活跃任务。"""
    mailbox = FakeMailbox()
    root = tmp_path / "intake"
    run_cycle(config(), mailbox, FakeGroup(), root)
    raw = make_eml("一票", message_id="<redeliver@test>",
                   attachments=[("t.xlsx", make_workbook(tmp_path / "t.xlsx").read_bytes())])
    mailbox.messages.append(raw)
    results = run_cycle(config(), mailbox, FakeGroup(), root,
                        run_ticket=ready_ticket("SYN-1"))
    assert results[0]["status"] == "ready"
    assert is_archived(root, results[0]["task"])

    mailbox.messages.append(raw)  # 同一封信再次投递（新 UID）
    mailbox.messages.append(make_eml("Re: 一票", message_id="<late-sup@test>",
                                     in_reply_to="<redeliver@test>"))  # 晚到补件
    results = run_cycle(config(), mailbox, FakeGroup(), root,
                        run_ticket=ready_ticket("SYN-1"))
    assert results == []  # 没有新任务被处理
    assert not [d for d in root.glob("mail-*") if d.is_dir()]  # 活跃区无重建
    assert len(mailbox.sent) == 1  # 不重发
    # 晚到补件写回归档目录留档，不重开任务
    archived = root / ARCHIVE_DIR / find(root, source_id="redeliver@test")[0]["task"]
    index = json.loads((archived / "supplements.json").read_text(encoding="utf-8"))
    assert index[0]["status"] == "ignored_completed"
    assert "归档" in index[0]["note"]


def test_interrupted_archive_rolls_forward(tmp_path):
    """归档移动中断：按 inflight 标记补完；重试不产生第二份活跃任务。"""
    mailbox = FakeMailbox()
    root = tmp_path / "intake"
    run_cycle(config(), mailbox, FakeGroup(), root)
    mailbox.messages.append(make_eml("一票", message_id="<crash@test>",
                                     attachments=[("t.xlsx", make_workbook(
                                         tmp_path / "t.xlsx").read_bytes())]))
    results = run_cycle(config(), mailbox, FakeGroup(), root,
                        run_ticket=ready_ticket("SYN-2"))
    task = results[0]["task"]
    archived = root / ARCHIVE_DIR / task
    assert archived.exists()

    # 场景一：标记在、源未动（崩溃在移动前）——补完移动
    mailbox2 = FakeMailbox()
    root2 = tmp_path / "intake2"
    run_cycle(config(), mailbox2, FakeGroup(), root2)
    mailbox2.messages.append(make_eml("另一票", message_id="<crash2@test>",
                                      attachments=[("t.xlsx", make_workbook(
                                          tmp_path / "u.xlsx").read_bytes())]))
    results = run_cycle(config(), mailbox2, FakeGroup(), root2,
                        run_ticket=ready_ticket("SYN-3"))
    task2 = results[0]["task"]
    # 手工还原“归档中断”现场：把目录移回活跃区、删索引、留标记
    marker = json.loads((root2 / ARCHIVE_DIR / INFLIGHT_DIR / f"{task2}.json")
                        .read_text(encoding="utf-8")) if (root2 / ARCHIVE_DIR / INFLIGHT_DIR
                                                          / f"{task2}.json").exists() else None
    assert marker is None  # 正常完成后标记已清
    # 构造中断现场：目录在活跃区、标记在、索引无
    (root2 / ARCHIVE_DIR / task2).rename(root2 / task2)
    index = root2 / ARCHIVE_DIR / INDEX_FILE
    lines = index.read_text(encoding="utf-8").splitlines()
    index.write_text("\n".join(line for line in lines if task2 not in line) + "\n",
                     encoding="utf-8")
    inflight = root2 / ARCHIVE_DIR / INFLIGHT_DIR
    inflight.mkdir(parents=True, exist_ok=True)
    (inflight / f"{task2}.json").write_text(json.dumps(
        {"task": task2, "location": f"archive/{task2}", "kind": "mail",
         "tickets": ["SYN-3"], "source_id": "<crash2@test>",
         "archived_at": "2026-12-10T00:00:00+00:00", "event_recorded": True}),
        encoding="utf-8")

    resumed = resume_interrupted(root2)
    assert (task2, "archived") in resumed
    assert not (root2 / task2).exists()  # 移动补完
    assert (root2 / ARCHIVE_DIR / task2).exists()
    assert find(root2, task=task2)  # 索引补齐
    assert not (inflight / f"{task2}.json").exists()

    # 场景二：移动已完成、索引未写（崩溃在两者之间）——只补索引
    (root2 / ARCHIVE_DIR / task2).rename(root2 / ARCHIVE_DIR / task2)  # no-op sanity
    (inflight / f"{task2}.json").write_text(json.dumps(
        {"task": task2, "location": f"archive/{task2}", "kind": "mail",
         "tickets": ["SYN-3"], "source_id": "<crash2@test>",
         "archived_at": "2026-12-10T00:00:00+00:00"}), encoding="utf-8")
    lines = index.read_text(encoding="utf-8").splitlines()
    index.write_text("\n".join(line for line in lines if task2 not in line) + "\n",
                     encoding="utf-8")
    for key_file in (root2 / ARCHIVE_DIR / "keys").glob("*/*.json"):
        if task2 in key_file.read_text(encoding="utf-8"):
            key_file.unlink()  # 模拟移动完成、按键索引尚未写入即崩溃
    resumed = resume_interrupted(root2)
    assert (task2, "archived") in resumed
    assert len(find(root2, task=task2)) == 1  # 索引不重复
    assert not (inflight / f"{task2}.json").exists()

    results = run_cycle(config(), mailbox2, FakeGroup(), root2,
                        run_ticket=ready_ticket("SYN-3"))
    assert results == []  # 中断恢复不产生第二份活跃任务
    assert len(mailbox2.sent) == 1  # 交付结果不变


def test_undelivered_tasks_stay_active(tmp_path):
    """待授权发送的票留在活跃区，不归档。"""
    mailbox = FakeMailbox()
    root = tmp_path / "intake"
    offline = config(sending=SendingConfig())  # 未授权发送
    run_cycle(offline, mailbox, FakeGroup(), root)
    mailbox.messages.append(make_eml("一票", message_id="<keep@test>",
                                     attachments=[("t.xlsx", make_workbook(
                                         tmp_path / "t.xlsx").read_bytes())]))
    results = run_cycle(offline, mailbox, FakeGroup(), root,
                        run_ticket=ready_ticket("SYN-4"))
    assert [issue["code"] for issue in results[0]["issues"]] == ["SEND_DISABLED"]
    task = results[0]["task"]
    assert (root / task).exists()  # 仍在活跃区
    assert not (root / ARCHIVE_DIR).exists()  # 归档分区未创建
    assert not is_archived(root, task)


def test_archived_record_and_timeline_readable_from_dashboard_state(tmp_path):
    """已归档任务可按需查阅完整记录（不进入活跃扫描）。"""
    from cater.lite.dashboard import state

    mailbox = FakeMailbox()
    root = tmp_path / "intake"
    run_cycle(config(), mailbox, FakeGroup(), root)
    mailbox.messages.append(make_eml("查阅票", message_id="<view@test>",
                                     attachments=[("t.xlsx", make_workbook(
                                         tmp_path / "t.xlsx").read_bytes())]))
    results = run_cycle(config(), mailbox, FakeGroup(), root,
                        run_ticket=ready_ticket("SYN-5"))
    task = results[0]["task"]

    names = [record["name"] for record in state.collect(root)]
    assert task not in names  # 活跃列表不含已归档任务
    archived = state.archived_records(root)
    assert [entry["task"] for entry in archived] == [task]
    record = state.archived_record(root, task)
    assert record["state"] == "archived" and record["auto_archived"] is True
    assert [child["name"] for child in record["children"]] == ["t1"]
    assert record["children"][0]["state"] == "ready"
    assert record["delivery"]["mail"]  # 回执可查
    timeline = state.timeline(root, task)
    assert any(item["type"] == "mail_staged" for item in timeline)  # 票级日志可查
    assert any(item["type"] == "task_auto_archived" for item in timeline)


def test_archive_conflict_keeps_marker_for_a_human(tmp_path):
    """目标位置已有同名目录：保留标记待人工核对，不产生第二份。"""
    from cater.lite.archive import archive_task

    root = tmp_path / "intake"
    task = "om_conflict"
    (root / task / "input").mkdir(parents=True)
    (root / task / "input" / "t.xlsx").write_bytes(b"new")
    (root / ARCHIVE_DIR / task).mkdir(parents=True)  # 归档目标已存在

    with pytest.raises(ops.OpRefused, match="已存在"):
        archive_task(root, task, {"kind": "feishu", "tickets": [], "source_id": task})
    assert (root / task).exists()  # 源未动
    assert (root / ARCHIVE_DIR / INFLIGHT_DIR / f"{task}.json").exists()  # 标记保留
    assert not find(root, task=task)  # 未入账
    assert resume_interrupted(root) == [(task, "conflict")]  # 重试仍停人工


def _stage_archived_feishu(root, name, ticket, tmp_path):
    from cater.lite.archive import archive_task

    ticket_dir = root / name
    (ticket_dir / "input").mkdir(parents=True)
    (ticket_dir / "input" / "t.xlsx").write_bytes(b"src")
    result = ready_ticket(ticket)([], ticket_dir / "output", None)
    result["delivery"] = {"feishu:oc_test:出口台账表体.xlsx:x": "om_rcpt"}
    (ticket_dir / "done.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    archive_task(root, name, {"kind": "feishu", "tickets": [ticket], "source_id": name})
    return root / ARCHIVE_DIR / name


def test_unarchive_restores_active_task_without_reautoarchive_or_resend(tmp_path):
    """取消自动归档：移回活跃区并打手动归档标记，清理索引，恢复前不自动回归档、不重发。"""
    from cater.lite.archive import archive_delivered, unarchive

    root = tmp_path / "intake"
    archived = _stage_archived_feishu(root, "om_unarc1", "SYN-UA1", tmp_path)
    assert find(root, task="om_unarc1") and find(root, ticket="SYN-UA1")

    target = unarchive(root, "om_unarc1")
    assert target == root / "om_unarc1" and target.is_dir()
    assert not archived.exists()
    assert find(root, task="om_unarc1") == []
    assert find(root, ticket="SYN-UA1") == []
    assert ops.is_archived(target)  # 手动归档标记：活跃区展示为已归档
    done = json.loads((target / "done.json").read_text(encoding="utf-8"))
    assert done["delivery"]  # 交付回执原样保留

    # 下一轮扫描：手动归档标记阻止立即自动回归档
    assert archive_delivered(root, target, kind="feishu") is None
    assert target.exists()

    # 用户点击恢复后回到已交付状态，下轮可正常回到自动归档分区，仍不重发
    ops.restore(root, "om_unarc1")
    assert archive_delivered(root, target, kind="feishu") is not None
    assert not target.exists() and find(root, task="om_unarc1")


def test_batch_delete_removes_active_and_archived_tasks_and_cleans_index(tmp_path):
    """批量删除：支持邮件父组、飞书、本地与已归档票，同步清理归档索引。"""
    root = tmp_path / "intake"
    archived = _stage_archived_feishu(root, "om_bdel1", "SYN-BD1", tmp_path)
    mail = root / "mail-bdel2"
    (mail / "subtasks" / "t1").mkdir(parents=True)
    (mail / "group.json").write_text('{"key": "mail-bdel2"}', encoding="utf-8")
    local = root / "local-bdel3"
    (local / "input").mkdir(parents=True)

    with pytest.raises(ops.OpRefused, match="DELETE"):
        ops.batch_delete(root, ["om_bdel1", "mail-bdel2"], confirm="wrong")
    assert archived.exists() and mail.exists()  # 确认错误时不删任何任务

    deleted = ops.batch_delete(root, ["om_bdel1", "mail-bdel2", "local-bdel3"], confirm="DELETE")
    assert deleted == ["local-bdel3", "mail-bdel2", "om_bdel1"]
    assert not archived.exists() and not mail.exists() and not local.exists()
    assert find(root, task="om_bdel1") == []
    assert find(root, ticket="SYN-BD1") == []


def test_batch_delete_refuses_entire_batch_when_one_task_is_busy(tmp_path):
    """批量删除预检：任一任务正在发送或持锁，整批拒绝且不产生部分删除。"""
    root = tmp_path / "intake"
    archived = _stage_archived_feishu(root, "om_busy0", "SYN-BUSY0", tmp_path)
    busy = root / "mail-busy1"
    (busy / "subtasks" / "t1").mkdir(parents=True)
    (busy / "group.json").write_text('{"key": "mail-busy1"}', encoding="utf-8")
    (busy / "delivery.json").write_text('{"sending": {"message_id": "<x>"}}', encoding="utf-8")

    with pytest.raises(ops.OpRefused):
        ops.batch_delete(root, ["om_busy0", "mail-busy1"], confirm="DELETE")
    assert archived.exists() and busy.exists()

    (busy / "delivery.json").unlink()
    with ops.task_lock(root, "mail-busy1"):
        with pytest.raises(ops.OpRefused):
            ops.batch_delete(root, ["om_busy0", "mail-busy1"], confirm="DELETE")
    assert archived.exists() and busy.exists()
