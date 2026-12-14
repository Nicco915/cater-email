"""Offline checks for the Lite daemon's operations entries (phase one).

Covers the four acceptance scenarios from plan/lite/windows-ops-acceptance.md
without any network or Feishu access: normal scan, waiting for a business
reply, simulated disconnect with recovery, and process exit, plus log
rotation/retention and the on-disk task state derivation.
"""
import importlib.util
import json
import logging
import re
from argparse import Namespace
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "lite_daemon", Path(__file__).resolve().parents[2] / "scripts" / "lite-daemon.py")
lite_daemon = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lite_daemon)

TICKET = "CQLALB261103KHCB"
QUESTION_ID = "Q23FA652B9D"

READY_DOC = {
    "status": "ready", "issues": [], "artifacts": [{"filename": "出口台账表体.xlsx"}],
    "business_identity": TICKET,
    "delivery": {"feishu:oc_test:出口台账表体.xlsx:abc": "om_receipt", "mail": "飞书来件，无原邮件"},
}
WAITING_DOC = {
    "status": "waiting_input",
    "issues": [{"code": "INVOICE_DIFFERENCE", "message": "差额 0.05"}],
    "artifacts": [], "business_identity": TICKET,
}
BLOCKED_DOC = {
    "status": "waiting_input",
    "issues": [{"code": "STANDARD_CHECK", "message": "明细与发票合计不一致"}],
    "artifacts": [], "business_identity": TICKET,
}
NETWORK_STDERR = ('  File "urllib\\request.py", line 1322, in do_open\n'
                  "urllib.error.URLError: <urlopen error [WinError 10061] "
                  "由于目标计算机积极拒绝，无法连接。>")


def render(docs):
    """Mimic the CLI: prompt line ending with the JSON document, indent=2."""
    return "".join(
        "请确认本票目的国。\n答复（目的国请填中文名，可在前面加 ISO 三位代码）> "
        + json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
        for doc in docs)


def make_args(root, *, once=True, interval=1, log_days=30, config=None):
    return Namespace(root=root, reference=None, interval=interval, once=once,
                     log_days=log_days,
                     config=config or Path(root) / "no-mail-config.toml",
                     local_input=Path(root) / "local-input")


def read_heartbeat(root):
    return json.loads((root / "daemon-heartbeat.json").read_text(encoding="utf-8"))


def read_tasks(root):
    return {record["ticket"]: record
            for record in json.loads((root / "daemon-tasks.json")
                                     .read_text(encoding="utf-8"))["tasks"]}


def read_log(root):
    return (root / "daemon.log").read_text(encoding="utf-8")


def make_task_dir(root, name, *, done=None, question=None, standard=None):
    directory = root / name
    (directory / "output").mkdir(parents=True, exist_ok=True)
    if done is not None:
        (directory / "done.json").write_text(json.dumps(done, ensure_ascii=False),
                                             encoding="utf-8")
    if question is not None:
        (directory / "output" / "feishu-question.json").write_text(
            json.dumps(question, ensure_ascii=False), encoding="utf-8")
    if standard is not None:
        (directory / "output" / "standard.json").write_text(
            json.dumps(standard, ensure_ascii=False), encoding="utf-8")
    return directory


# --- 扫描输出解析与分类 ---------------------------------------------------------


def test_parse_results_reads_prompt_prefixed_documents():
    text = render([READY_DOC, WAITING_DOC]) + "其它输出\n"
    documents = lite_daemon.parse_results(text)
    assert [doc["status"] for doc in documents] == ["ready", "waiting_input"]
    assert documents[0]["delivery"]["mail"] == "飞书来件，无原邮件"


def test_parse_results_ignores_noise_and_broken_json():
    assert lite_daemon.parse_results("plain text\n{not json\n}\n") == []
    assert lite_daemon.parse_results("") == []


def test_classify_ok():
    result, detail, documents, tickets = lite_daemon.classify(0, render([READY_DOC]), "")
    assert result == "ok" and "processed=1" in detail
    assert tickets == [TICKET] and len(documents) == 1


def test_classify_empty_scan_is_ok():
    result, detail, _, _ = lite_daemon.classify(0, "", "")
    assert result == "ok" and "processed=0" in detail


def test_classify_waiting_difference_is_business_state():
    result, detail, _, _ = lite_daemon.classify(1, render([WAITING_DOC]), "")
    assert result == "waiting"
    assert TICKET in detail


def test_classify_blocked_issues_are_failures():
    result, detail, _, _ = lite_daemon.classify(1, render([BLOCKED_DOC]), "")
    assert result == "error"
    assert "STANDARD_CHECK" in detail and TICKET in detail


def test_classify_send_pending_is_waiting_not_error():
    send_unknown = {"status": "waiting_input", "artifacts": [],
                    "business_identity": TICKET,
                    "issues": [{"code": "SEND_UNKNOWN", "message": "SMTP 结果不确定"}]}
    result, detail, _, _ = lite_daemon.classify(1, render([send_unknown]), "")
    assert result == "waiting" and "send pending" in detail
    send_disabled = {"status": "waiting_input", "artifacts": [],
                     "business_identity": TICKET,
                     "issues": [{"code": "SEND_DISABLED", "message": "发送未授权"}]}
    result, detail, _, _ = lite_daemon.classify(1, render([send_disabled]), "")
    assert result == "waiting" and TICKET in detail


def test_classify_simulated_disconnect():
    result, detail, documents, _ = lite_daemon.classify(1, "", NETWORK_STDERR)
    assert result == "error"
    assert detail.startswith("network:") and "WinError 10061" in detail
    assert documents == []


def test_classify_generic_failure_keeps_error_location():
    result, detail, _, _ = lite_daemon.classify(1, "", "Traceback...\nValueError: 缺少目的国答复")
    assert result == "error" and "ValueError" in detail


# --- 任务目录状态 ---------------------------------------------------------------


def test_task_states_from_disk(tmp_path):
    make_task_dir(tmp_path, "om_done", done=READY_DOC)
    make_task_dir(tmp_path, "om_waiting", question={
        "pending": {"ticket": TICKET}, "question_id": QUESTION_ID})
    make_task_dir(tmp_path, "om_answered", question={
        "pending": {"ticket": "CQLALB261104OHCB"}, "question_id": "QAAA",
        "confirmation": {"ticket": "CQLALB261104OHCB"}})
    make_task_dir(tmp_path, "om_failed", standard={"version": 1})
    make_task_dir(tmp_path, "om_new")

    tasks = lite_daemon.scan_tasks(tmp_path)
    assert tasks["om_done"]["state"] == "ready"
    assert tasks["om_done"]["ticket"] == TICKET
    assert "feishu=om_receipt" in tasks["om_done"]["detail"]
    assert tasks["om_waiting"]["state"] == "waiting_reply"
    assert tasks["om_waiting"]["question_id"] == QUESTION_ID
    assert tasks["om_answered"]["state"] == "answered"
    assert tasks["om_failed"]["state"] == "failed"
    assert tasks["om_new"]["state"] == "intake"


def test_merge_results_locates_failed_ticket():
    tasks = {"om_x": {"task": "om_x", "ticket": None, "state": "intake",
                      "question_id": None, "detail": "", "updated_at": None}}
    merged = lite_daemon.merge_results(tasks, [BLOCKED_DOC], "2026-12-07T00:00:00+00:00")
    record = merged["ticket:" + TICKET]
    assert record["state"] == "failed" and "STANDARD_CHECK" in record["detail"]


# --- 场景：正常 / 待答复 / 断网模拟 / 退出 --------------------------------------


def test_normal_cycle_records_ready_ticket(tmp_path):
    def scan(name):
        if name == "feishu":
            make_task_dir(tmp_path, "om_task1", done=READY_DOC)
            return 0, render([READY_DOC]), ""
        return 0, "", ""

    assert lite_daemon.run(make_args(tmp_path), run_scan=scan) == 0

    heartbeat = read_heartbeat(tmp_path)
    assert heartbeat["state"] == "exited" and heartbeat["exit_reason"] == "once"
    assert heartbeat["last_cycle"]["result"] == "ok"
    assert heartbeat["consecutive_errors"] == 0
    assert heartbeat["sources"]["feishu"]["last_result"] == "ok"
    assert heartbeat["sources"]["local"]["last_result"] == "ok"
    # 无邮箱配置时邮箱来源如实显示未接入
    assert heartbeat["sources"]["mail"]["connected"] is False
    assert "test" in heartbeat["sources"]["mail"]["note"] or "配置" in heartbeat["sources"]["mail"]["note"]

    tasks = read_tasks(tmp_path)
    assert tasks[TICKET]["state"] == "ready"
    assert tasks[TICKET]["task"] == "om_task1"

    log = read_log(tmp_path)
    assert "daemon start" in log and "scan done" in log and "daemon exit reason=once" in log
    assert "source=feishu" in log and "source=local" in log
    assert f"ticket {TICKET} task=om_task1 state=ready" in log
    assert "feishu=om_receipt" in log  # 回执随票号记录


def test_waiting_reply_is_not_counted_as_error(tmp_path):
    make_task_dir(tmp_path, "om_wait", question={
        "pending": {"ticket": TICKET}, "question_id": QUESTION_ID})

    def scan(name):
        if name == "feishu":
            return 1, render([WAITING_DOC]), ""
        return 0, "", ""

    assert lite_daemon.run(make_args(tmp_path), run_scan=scan) == 0

    heartbeat = read_heartbeat(tmp_path)
    assert heartbeat["last_cycle"]["result"] == "waiting"
    assert heartbeat["consecutive_errors"] == 0  # 待答复是业务状态

    tasks = read_tasks(tmp_path)
    assert tasks[TICKET]["state"] == "waiting_reply"
    assert tasks[TICKET]["question_id"] == QUESTION_ID

    log = read_log(tmp_path)
    assert f"ticket {TICKET} task=om_wait state=waiting_reply question={QUESTION_ID}" in log
    assert "ERROR" not in log


def test_disconnect_then_recovery_within_one_run(tmp_path):
    outcomes = iter([
        (1, "", NETWORK_STDERR),
        (0, render([READY_DOC]), ""),
    ])

    def scan(name):
        if name != "feishu":
            return 0, "", ""
        outcome = next(outcomes)
        if outcome[0] == 0:
            make_task_dir(tmp_path, "om_task1", done=READY_DOC)
        return outcome

    sleeps = iter([None])  # 第二次 sleep 触发退出，模拟运行中恢复后再人工停止

    def sleep(_seconds):
        try:
            next(sleeps)
        except StopIteration:
            raise KeyboardInterrupt

    assert lite_daemon.run(make_args(tmp_path, once=False), run_scan=scan,
                           sleep=sleep) == 0

    heartbeat = read_heartbeat(tmp_path)
    assert heartbeat["cycles"] == 2
    assert heartbeat["last_cycle"]["result"] == "ok"
    assert heartbeat["consecutive_errors"] == 0  # 恢复后清零
    assert heartbeat["state"] == "exited" and heartbeat["exit_reason"] == "interrupt"

    log = read_log(tmp_path)
    assert "result=error" in log and "WinError 10061" in log
    assert "result=ok" in log
    assert "daemon exit reason=interrupt cycles=2" in log


def test_completed_mail_group_logs_once_across_cycles(tmp_path):
    group = tmp_path / "mail-abc"
    (group / "subtasks" / "t1").mkdir(parents=True)
    (group / "group.json").write_text(json.dumps(
        {"key": "mail-abc", "subject": "第三批8台", "message_id": "<m@x>"}),
        encoding="utf-8")
    (group / "subtasks" / "t1" / "done.json").write_text(json.dumps(
        {"status": "ready", "business_identity": TICKET,
         "artifacts": [{"filename": "a.xlsx"}]}), encoding="utf-8")
    receipts = {"mail": {"message_id": "<r@x>", "accepted_at": "2026-12-07T00:00:00Z"}}
    (group / "delivery.json").write_text(json.dumps(receipts), encoding="utf-8")
    document = {"status": "ready", "issues": [], "artifacts": [],
                "business_identity": TICKET, "task": "mail-abc", "delivery": receipts}

    def scan(name):
        if name == "mail":
            return 0, render([document]), ""
        return 0, "", ""

    config = tmp_path / "mail.toml"
    config.write_text("[mail]\n", encoding="utf-8")
    sleeps = iter([None])

    def sleep(_seconds):
        try:
            next(sleeps)
        except StopIteration:
            raise KeyboardInterrupt

    lite_daemon.run(make_args(tmp_path, once=False, config=config),
                    run_scan=scan, sleep=sleep)

    # 每轮三路扫描各产生一次中间状态：合并后只记真实变化，
    # 已完成的邮件组不得每轮重复打印（票数多时不会放大日志）
    log = read_log(tmp_path)
    assert log.count(f"ticket {TICKET} task=mail-abc state=ready") == 1


def test_disconnect_streak_counts_consecutive_errors(tmp_path):
    def scan(name):
        if name == "feishu":
            return 1, "", NETWORK_STDERR
        return 0, "", ""

    def sleep(_seconds):
        raise KeyboardInterrupt

    assert lite_daemon.run(make_args(tmp_path, once=False), run_scan=scan,
                           sleep=sleep) == 0
    heartbeat = read_heartbeat(tmp_path)
    assert heartbeat["cycles"] == 1 and heartbeat["consecutive_errors"] == 1
    assert heartbeat["state"] == "exited" and heartbeat["exit_reason"] == "interrupt"


def test_scan_exception_does_not_kill_daemon(tmp_path):
    def scan(name):
        if name == "feishu":
            raise OSError("socket closed")
        return 0, "", ""

    assert lite_daemon.run(make_args(tmp_path), run_scan=scan) == 0
    heartbeat = read_heartbeat(tmp_path)
    assert heartbeat["cycles"] == 1  # --once 在首个周期后退出
    assert heartbeat["sources"]["feishu"]["last_result"] == "error"
    assert heartbeat["sources"]["local"]["last_result"] == "ok"  # 单源故障不拖垮其他源
    log = read_log(tmp_path)
    assert "OSError" in log


def test_window_start_preserved_and_answers_txt_ignored(tmp_path):
    (tmp_path / "daemon-state.json").write_text(json.dumps({"since": 1796608029}),
                                                encoding="utf-8")
    (tmp_path / "answers.txt").write_bytes("ARE 阿联酋\n".encode("utf-8"))
    seen = {}

    def scan(name):
        seen["state"] = json.loads((tmp_path / "daemon-state.json")
                                   .read_text(encoding="utf-8"))
        return 0, "", ""

    lite_daemon.run(make_args(tmp_path), run_scan=scan)
    assert seen["state"] == {"since": 1796608029}  # 重启沿用原扫描起点
    # 共享 answers.txt 不再进入任何扫描命令，票内答复只存任务目录
    scanners, _ = lite_daemon.build_scanners(make_args(tmp_path), tmp_path, 1796608029)
    for command in scanners.values():
        assert not any("answers" in part for part in command)


def test_build_scanners_enables_mail_only_with_config(tmp_path):
    config = tmp_path / "test.local.toml"
    config.write_text("[mail]\n", encoding="utf-8")
    scanners, note = lite_daemon.build_scanners(
        make_args(tmp_path, config=config), tmp_path, 123)
    assert note is None
    assert set(scanners) == {"feishu", "mail", "local"}
    assert "--scan-mail" in scanners["mail"] and str(config) in scanners["mail"]
    assert "--scan-local" in scanners["local"]

    scanners, note = lite_daemon.build_scanners(make_args(tmp_path), tmp_path, 123)
    assert set(scanners) == {"feishu", "local"}
    assert note and "邮箱" in note


# --- 日志轮转与保留 -------------------------------------------------------------


def test_log_rotates_daily_and_keeps_configured_days(tmp_path):
    log_path = tmp_path / "daemon.log"
    logger = lite_daemon.build_logger(log_path, days=2)
    handler = logger.handlers[0]
    assert handler.backupCount == 2
    assert handler.when.upper().startswith("MIDNIGHT")

    logger.info("today line")
    for day in ("2026-11-01", "2026-11-02", "2026-11-03"):
        (tmp_path / f"daemon.log.{day}").write_text("old\n", encoding="utf-8")
    handler.doRollover()

    rotated = sorted(path.name for path in tmp_path.glob("daemon.log.*"))
    # 轮转文件按日期命名，超出保留天数的旧文件被清理
    assert all(name.startswith("daemon.log.20") for name in rotated)
    assert "daemon.log.2026-11-01" not in rotated
    assert len(rotated) <= 2
    assert log_path.exists()  # 新一天的 daemon.log 继续写入
    logger.removeHandler(handler)
    handler.close()


def test_heartbeat_file_is_valid_json_during_run(tmp_path):
    observed = {}

    def scan(name):
        if name == "feishu":
            observed["during"] = read_heartbeat(tmp_path)
        return 0, "", ""

    lite_daemon.run(make_args(tmp_path), run_scan=scan)
    during = observed["during"]
    assert during["state"] == "running" and during["phase"] == "scanning"
    assert during["pid"] > 0 and during["beat_at"]


def test_scan_tasks_reads_mail_groups_and_send_unknown(tmp_path):
    group = tmp_path / "mail-abc123"
    (group / "subtasks" / "t1" / "output").mkdir(parents=True)
    (group / "subtasks" / "t2" / "output").mkdir(parents=True)
    (group / "group.json").write_text(json.dumps(
        {"key": "mail-abc123", "subject": "两票配件"}), encoding="utf-8")
    (group / "subtasks" / "t1" / "done.json").write_text(json.dumps(
        {"business_identity": "CQLALB261103KHCB", "artifacts": []}), encoding="utf-8")
    (group / "subtasks" / "t2" / "output" / "feishu-answers.json").write_text(json.dumps(
        {"entries": [{"question": "请确认本票目的国。", "context": "b.xlsx",
                      "question_id": "QBBB", "message_id": "om_q2",
                      "start_time": 1}]}), encoding="utf-8")

    tasks = lite_daemon.scan_tasks(tmp_path)
    assert tasks["mail-abc123"]["state"] == "waiting_reply"  # 子票待答复
    assert tasks["mail-abc123/t1"]["state"] == "ready"
    assert tasks["mail-abc123/t1"]["ticket"] == "CQLALB261103KHCB"
    assert tasks["mail-abc123/t2"]["state"] == "waiting_reply"
    assert tasks["mail-abc123/t2"]["question_id"] == "QBBB"

    (group / "delivery.json").write_text(json.dumps(
        {"mail_unknown": {"message_id": "<x@cater.local>", "error": "连接中断"}}),
        encoding="utf-8")
    tasks = lite_daemon.scan_tasks(tmp_path)
    assert tasks["mail-abc123"]["state"] == "send_unknown"  # SMTP 不确定单独可见
    assert "连接中断" in tasks["mail-abc123"]["detail"]

    (group / "delivery.json").write_text(json.dumps(
        {"mail": {"message_id": "<x@cater.local>", "accepted_at": "t"}}), encoding="utf-8")
    tasks = lite_daemon.scan_tasks(tmp_path)
    assert tasks["mail-abc123"]["state"] == "ready"


def test_scan_tasks_shows_sending_marker_and_skips_part_dirs(tmp_path):
    group = tmp_path / "mail-def456"
    (group / "subtasks" / "t1").mkdir(parents=True)
    (group / "group.json").write_text(json.dumps(
        {"key": "mail-def456", "subject": "单票"}), encoding="utf-8")
    (group / "delivery.json").write_text(json.dumps(
        {"sending": {"message_id": "<y@cater.local>", "at": "t"}}), encoding="utf-8")
    staging = tmp_path / "mail-ghi789.part"  # 原子暂存目录不参与状态
    staging.mkdir()
    (staging / "group.json").write_text("{}", encoding="utf-8")

    tasks = lite_daemon.scan_tasks(tmp_path)
    assert tasks["mail-def456"]["state"] == "send_unknown"  # 发送中断待核验
    assert "mail-ghi789.part" not in tasks
    assert not any(record["task"] == "mail-ghi789.part" for record in tasks.values())


def test_scan_mail_group_shows_supplement_conflict(tmp_path):
    group = tmp_path / "mail-confl"
    (group / "subtasks" / "t1").mkdir(parents=True)
    (group / "group.json").write_text(json.dumps(
        {"key": "mail-confl", "subject": "两票"}), encoding="utf-8")
    (group / "supplement-conflict.json").write_text(json.dumps(
        {"reason": "补件带工作簿附件，但任务组有 2 个子票，无法唯一归属"}), encoding="utf-8")
    tasks = lite_daemon.scan_tasks(tmp_path)
    assert tasks["mail-confl"]["state"] == "failed"  # 补件冲突停住并可见
    assert "补件冲突" in tasks["mail-confl"]["detail"]


# --- 控制台状态行（计划任务窗口） -----------------------------------------------


class RecordingConsole:
    """Collects printed lines and counts flush calls, like a live terminal."""

    def __init__(self):
        self.lines = []
        self.flushes = 0
        self._buffer = ""

    def write(self, text):
        self._buffer += text
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self.lines.append(line)

    def flush(self):
        self.flushes += 1

    def text(self):
        return "\n".join(self.lines)


TIMESTAMP = re.compile(r"^\[daemon \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00\] ")


def test_console_shows_startup_scan_result_and_exit(tmp_path):
    console = RecordingConsole()

    def scan(name):
        if name == "feishu":
            return 0, render([READY_DOC]), ""
        return 0, "", ""

    lite_daemon.run(make_args(tmp_path), run_scan=scan, console=console)

    text = console.text()
    # 每行带 UTC 时间戳，操作员能区分陈旧画面与最新一轮扫描
    for line in console.lines:
        assert TIMESTAMP.match(line), line
    start = next(line for line in console.lines if " start " in line)
    assert f"pid=" in start and f"root={tmp_path}" in start
    assert "interval=1s" in start and "sources=feishu,local" in start
    # 长扫描期间最后一行须指向当前来源及其 CLI 模式参数
    scan_line = next(line for line in console.lines
                     if "scan feishu:" in line)
    assert "-m cater.lite.cli" in scan_line and "--feishu-intake" in scan_line
    done = next(line for line in console.lines if "feishu done" in line)
    assert "rc=0" in done and "result=ok" in done and "duration=" in done
    assert "cycle 1 done result=ok" in text
    assert " exit reason=once cycles=1" in console.lines[-1]
    # 无邮箱配置时控制台如实提示该来源未接入
    assert "source mail disconnected" in text


def test_console_flushes_every_status_line(tmp_path):
    console = RecordingConsole()
    lite_daemon.run(make_args(tmp_path), run_scan=lambda name: (0, "", ""),
                    console=console)
    assert console.lines
    assert console.flushes == len(console.lines)  # 每行立即 flush，无缓冲滞留


def test_console_never_leaks_subprocess_output_or_ticket_detail(tmp_path):
    console = RecordingConsole()
    sensitive_stderr = ("Traceback...\nPermissionError: 读取 CQLALB261103KHCB 工作簿失败\n"
                        + NETWORK_STDERR)

    def scan(name):
        if name == "feishu":
            return 1, render([BLOCKED_DOC]), sensitive_stderr
        return 0, "", ""

    lite_daemon.run(make_args(tmp_path), run_scan=scan, console=console)

    text = console.text()
    assert "feishu done rc=1 result=error" in text  # 结果行只带结果码与耗时
    assert TICKET not in text
    assert "Traceback" not in text and "PermissionError" not in text
    assert "blocked" not in text  # 详细原因只进 daemon.log，不进终端


def test_console_shows_pause_before_next_scan_and_interrupt_exit(tmp_path):
    console = RecordingConsole()
    sleeps = iter([None])

    def sleep(_seconds):
        try:
            next(sleeps)
        except StopIteration:
            raise KeyboardInterrupt

    lite_daemon.run(make_args(tmp_path, once=False, interval=30),
                    run_scan=lambda name: (0, "", ""),
                    sleep=sleep, console=console)

    pause = next(line for line in console.lines if "next scan in" in line)
    assert "next scan in 30s" in pause and "cycle 1 done" in pause
    assert " exit reason=interrupt cycles=2" in console.lines[-1]


class BrokenConsole:
    """Terminal whose pipe is closed: every write and flush fails."""

    def write(self, text):
        raise BrokenPipeError("console closed")

    def flush(self):
        raise BrokenPipeError("console closed")


def test_broken_console_never_stops_daemon_or_changes_state(tmp_path):
    def scan(name):
        if name == "feishu":
            make_task_dir(tmp_path, "om_task1", done=READY_DOC)
            return 0, render([READY_DOC]), ""
        return 0, "", ""

    assert lite_daemon.run(make_args(tmp_path), run_scan=scan,
                           console=BrokenConsole()) == 0

    heartbeat = read_heartbeat(tmp_path)  # 终端失效不改变扫描与心跳结果
    assert heartbeat["state"] == "exited" and heartbeat["exit_reason"] == "once"
    assert heartbeat["last_cycle"]["result"] == "ok"
    assert read_tasks(tmp_path)[TICKET]["state"] == "ready"
    assert "scan done" in read_log(tmp_path)


class AsciiOnlyConsole(RecordingConsole):
    """Redirected stream that rejects non-ASCII (e.g. cp1252 code page)."""

    def write(self, text):
        text.encode("ascii")  # 非 ASCII 触发 UnicodeEncodeError
        super().write(text)


def test_console_encoding_failure_falls_back_to_ascii_line(tmp_path):
    console = AsciiOnlyConsole()
    root = tmp_path / "生产根目录"  # 中文任务根路径出现在启动与命令行里

    lite_daemon.run(make_args(root), run_scan=lambda name: (0, "", ""),
                    console=console)

    assert console.lines  # 编码失败的行以 ASCII 降级形式仍然可见
    for line in console.lines:
        line.encode("ascii")
    assert any(" start " in line and "pid=" in line for line in console.lines)
    assert any("exit reason=once" in line for line in console.lines)
    assert read_heartbeat(root)["state"] == "exited"  # 编码失败不影响守护


def test_describe_command_hides_executable_path_keeps_flags():
    command = ["C:\\cater\\.venv\\Scripts\\python.exe", "-X", "utf8", "-m",
               "cater.lite.cli", "--feishu", "--scan-mail",
               "--config", "D:\\cater\\config\\production.local.toml",
               "--output", "D:\\任务 根\\production-intake\\"]
    described = lite_daemon.describe_command(command)
    assert lite_daemon.describe_command(command).startswith("python.exe -X utf8 -m cater.lite.cli")
    assert "--scan-mail" in described and "--config" in described
    assert "Scripts" not in described  # 解释器完整路径不上终端
    # list2cmdline：含空格/中文/结尾反斜杠的路径加引号且结尾反斜杠 doubling
    assert '"D:\\任务 根\\production-intake\\\\"' in described
    assert lite_daemon.describe_command([]) == ""


# --- 默认飞书后台 collector 接线（A8/A9） -----------------------------------------


def test_default_collect_once_returns_callable(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from cater.lite import feishu as feishu_mod

    monkeypatch.setattr(
        "cater.app.config._mail_environment",
        lambda: {"CATER_FEISHU_APP_ID": "app", "CATER_FEISHU_APP_SECRET": "sec",
                 "CATER_FEISHU_RECEIVE_ID": "oc_test"})
    monkeypatch.setattr(
        feishu_mod, "Feishu",
        lambda app_id, secret, chat_id: SimpleNamespace(chat_id=chat_id))
    calls = []

    def fake_sync(client, root, *, since_fallback=None):
        calls.append((client.chat_id, root, since_fallback))
        return [{"message_id": "om_1"}, {"message_id": "om_2"}], ["om_2"]

    monkeypatch.setattr(feishu_mod, "sync_group", fake_sync)
    collector = lite_daemon.default_collect_once(tmp_path, 1796971197)
    assert callable(collector)
    assert collector() == (2, 1)
    assert calls == [("oc_test", tmp_path, 1796971197)]


def test_default_collect_once_disabled_without_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr("cater.app.config._mail_environment", lambda: {})
    assert lite_daemon.default_collect_once(tmp_path, 1) is None


def test_run_wires_default_collector_and_records_heartbeat(tmp_path, monkeypatch):
    import time
    from types import SimpleNamespace
    from cater.lite import feishu as feishu_mod

    monkeypatch.setattr(
        "cater.app.config._mail_environment",
        lambda: {"CATER_FEISHU_APP_ID": "app", "CATER_FEISHU_APP_SECRET": "sec",
                 "CATER_FEISHU_RECEIVE_ID": "oc_test"})
    monkeypatch.setattr(
        feishu_mod, "Feishu",
        lambda app_id, secret, chat_id: SimpleNamespace(chat_id=chat_id))
    monkeypatch.setattr(
        feishu_mod, "sync_group",
        lambda client, root, *, since_fallback=None: ([{"message_id": "om_1"}], []))

    def scan(name):
        if name == "feishu":
            time.sleep(0.15)  # 慢扫描期间给后台 collector 留出真实并发窗口
        return 0, "", ""

    args = make_args(tmp_path, once=True)
    args.collect_interval = 1
    original_wait = lite_daemon.threading.Event.wait
    monkeypatch.setattr(
        lite_daemon.threading.Event, "wait",
        lambda self, timeout=None: original_wait(self, 0.03))
    lite_daemon.run(args, run_scan=scan)

    heartbeat = read_heartbeat(tmp_path)
    assert heartbeat["collector"]["enabled"] is True
    assert heartbeat["collector"]["last_result"] == "messages=1 staged=0"
    assert "group collect failed" not in read_log(tmp_path)
