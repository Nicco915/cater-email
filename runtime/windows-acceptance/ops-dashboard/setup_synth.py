"""Build the synthetic intake root for dashboard acceptance V1-V6.

Mirrors the builders in tests/lite/test_lite_ops.py. Synthetic only: no
daemon, mailbox, Feishu or SMTP is touched. Re-runnable: wipes and rebuilds.
"""
import json
import shutil
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "synth-root"
NOW = time.time()
DAY = 86400


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def make_group(name, subject, subtasks):
    group_dir = ROOT / name
    (group_dir / "attachments").mkdir(parents=True, exist_ok=True)
    for subtask in subtasks:
        directory = group_dir / "subtasks" / subtask
        directory.mkdir(parents=True, exist_ok=True)
        write_json(directory / "subtask.json", {"workbook": f"{subtask}.xlsx"})
        (group_dir / "attachments" / f"{subtask}.xlsx").write_bytes(b"data")
    write_json(group_dir / "group.json",
               {"key": name, "subject": subject, "from": "nikozhong1995@outlook.com",
                "message_id": f"<synth-{name}@cater.local>",
                "staged_at": "2026-12-07T08:00:00+00:00"})
    (group_dir / "original.eml").write_bytes(
        b"From: nikozhong1995@outlook.com\r\nSubject: synth\r\n\r\nbody\r\n")
    with (group_dir / "events.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"at": "2026-12-07T08:00:00+00:00", "type": "mail_staged",
                                 "subject": subject}, ensure_ascii=False) + "\n")
    return group_dir


def ready_subtask(group_dir, name, ticket):
    subtask = Path(group_dir) / "subtasks" / name
    artifact = subtask / "output" / "出口台账表体.xlsx"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_bytes(b"book")
    write_json(subtask / "done.json",
               {"status": "ready", "business_identity": ticket,
                "finished_at": "2026-12-07T08:30:00+00:00",
                "artifacts": [{"path": str(artifact), "filename": artifact.name,
                               "sha256": "x"}]})


def waiting_subtask(group_dir, name, question_id, days_ago):
    subtask = Path(group_dir) / "subtasks" / name
    (subtask / "output").mkdir(parents=True, exist_ok=True)
    write_json(subtask / "output" / "feishu-answers.json",
               {"entries": [{"question": "请确认本票目的国。",
                             "context": f"{name}.xlsx", "question_id": question_id,
                             "message_id": "om_synth", "start_time": int(NOW - days_ago * DAY)}]})


def processing_subtask(group_dir, name):
    subtask = Path(group_dir) / "subtasks" / name
    (subtask / "output").mkdir(parents=True, exist_ok=True)
    (subtask / "output" / "部分结果.tmp").write_bytes(b"partial")


def feishu_dir(name, question_id, days_ago):
    directory = ROOT / name
    (directory / "input").mkdir(parents=True, exist_ok=True)
    (directory / "input" / "样例.xlsx").write_bytes(b"data")
    write_json(directory / "output" / "feishu-answers.json",
               {"entries": [{"question": "请确认本票目的国。",
                             "context": "样例.xlsx", "question_id": question_id,
                             "message_id": "om_synth", "start_time": int(NOW - days_ago * DAY)}]})


def local_dir_ready(name, ticket):
    directory = ROOT / name
    (directory / "input").mkdir(parents=True, exist_ok=True)
    (directory / "input" / "样例.xlsx").write_bytes(b"data")
    write_json(directory / "done.json",
               {"status": "ready", "business_identity": ticket,
                "finished_at": "2026-12-07T08:40:00+00:00"})


def main():
    if ROOT.exists():
        shutil.rmtree(ROOT)
    (ROOT / "local-input").mkdir(parents=True)

    # V1: pending / processing / waiting + one multi-child parent
    make_group("mail-pend01", "合成V1：待处理单票", ["t1"])
    group = make_group("mail-proc02", "合成V1：处理中单票", ["t1"])
    processing_subtask(group, "t1")
    group = make_group("mail-wait03", "合成V1/V3/V4：待答复单票", ["t1"])
    waiting_subtask(group, "t1", "QNOW000003", days_ago=0)
    group = make_group("mail-multi04", "合成V1/V6：多票父邮件（四子票）",
                       ["t1", "t2", "t3", "t4"])
    ready_subtask(group, "t1", "SYN|M04-1")
    waiting_subtask(group, "t2", "QNOW000004", days_ago=0)
    processing_subtask(group, "t3")
    # t4 stays pending

    # V2: overdue vs under-threshold
    group = make_group("mail-over05", "合成V2：逾期待答复（5天）", ["t1"])
    waiting_subtask(group, "t1", "QOLD000005", days_ago=5)
    group = make_group("mail-young06", "合成V2：未逾期待答复（1天）", ["t1"])
    waiting_subtask(group, "t1", "QYNG000006", days_ago=1)

    # V1 sources coverage: feishu + local
    feishu_dir("om_synth07", "QFSH000007", days_ago=0)
    local_dir_ready("local-syn08", "SYN|L08-1")

    # V5: dedicated partial-cancel group, all ready
    group = make_group("mail-part09", "合成V5：部分取消（三子票齐备）", ["t1", "t2", "t3"])
    ready_subtask(group, "t1", "SYN|P09-1")
    ready_subtask(group, "t2", "SYN|P09-2")
    ready_subtask(group, "t3", "SYN|P09-3")

    # Dashboard metadata + per-ticket log lines
    write_json(ROOT / "daemon-heartbeat.json",
               {"state": "running", "pid": 424242, "beat_at": "2026-12-07T08:59:00+00:00",
                "phase": "idle", "cycles": 7, "consecutive_errors": 0,
                "log": {"file": str(ROOT / "daemon.log"), "rotation": "daily",
                        "keep_days": 30},
                "sources": {
                    "feishu": {"connected": True, "last_scan_at": "2026-12-07T08:58:00+00:00",
                               "last_result": "ok"},
                    "mail": {"connected": True, "last_scan_at": "2026-12-07T08:58:30+00:00",
                             "last_result": "ok"},
                    "local": {"connected": True, "last_scan_at": "2026-12-07T08:58:55+00:00",
                              "last_result": "ok"}}})
    write_json(ROOT / "daemon-tasks.json",
               {"updated_at": "2026-12-07T08:59:00+00:00", "tasks": []})
    write_json(ROOT / "lite-context.json",
               {"reference": r"D:\project\cater\database\整机HS CODE Review 2026-03.xlsx",
                "references_loaded": True,
                "reference_version": "mtime=1786511238000000000 size=17175"})
    log_lines = []
    for name, ticket in [("mail-pend01", "SYN|PD01"), ("mail-proc02", "SYN|PR02"),
                         ("mail-wait03", "SYN|WT03"), ("mail-multi04", "SYN|M04-1"),
                         ("mail-over05", "SYN|OV05"), ("mail-young06", "SYN|YG06"),
                         ("om_synth07", "SYN|FS07"), ("local-syn08", "SYN|L08-1"),
                         ("mail-part09", "SYN|P09-1")]:
        log_lines.append(f"2026-12-07T08:0{name[-1]}:00+00:00 INFO task {name} "
                         f"ticket {ticket} processed ok")
        log_lines.append(f"2026-12-07T08:0{name[-1]}:30+00:00 INFO task {name} scan ok")
    (ROOT / "daemon.log").write_text("\n".join(log_lines) + "\n", encoding="utf-8")
    print(f"synth root ready: {ROOT}")


if __name__ == "__main__":
    main()
