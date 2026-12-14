"""Loop the Lite intake scans for unattended Windows operation.

The Feishu scan window start is captured once and persisted in
daemon-state.json so a restart resumes the same window. Phase two adds the
monitored mailbox (UID watermark in mail-state.json, enabled when the test
mail config exists) and a local drop folder (fingerprints in
local-state.json); each source records its own progress and the daemon stays
a single worker process. Business answers now live inside each ticket's own
directory (feishu-answers.json / feishu-question.json); the shared
answers.txt is no longer read, and a ticket parked on an answer never blocks
the next one.

Operations entries (plan/lite/windows-ops-acceptance.md):

- daemon.log records start, exit, every scan and errors, rotates daily and
  keeps --log-days days (default 30). Ticket lines thread intake, reply,
  verification, output and delivery receipts by business identity.
- daemon-heartbeat.json holds PID, liveness, phase and the last result per
  intake source; a source that is not configured is shown as disconnected.
- daemon-tasks.json holds the per-ticket state derived from the task
  directories, distinguishing business waits (waiting_reply) from failures
  and uncertain SMTP deliveries (send_unknown).

The console window (the scheduled-task terminal) mirrors the loop with
flushed status lines, each prefixed with a UTC timestamp so a stale screen is
easy to spot: startup context, each source's scan command and result with
return code and duration, the pause before the next cycle, and the exit
reason. The lines never carry subprocess stdout/stderr, environment values or
ticket detail; a closed console just skips the line and a line that cannot be
encoded falls back to ASCII, so terminal output can never stop the daemon or
change scan/heartbeat behavior.
daemon.log and daemon-heartbeat.json stay the records of note, unchanged.

scripts/lite-status.ps1 and scripts/lite-logs.ps1 render these files.
"""
import argparse
import json
import logging
import logging.handlers
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

# 目标机直连国内服务：绕过可能失效的系统代理（如代理客户端未自启）
os.environ.setdefault("no_proxy", "*")

ROOT = Path(__file__).resolve().parents[1]

NETWORK_MARKERS = (
    "URLError", "WinError", "ConnectionResetError", "ConnectionAbortedError",
    "ConnectionRefusedError", "TimeoutError", "timed out", "SSLError",
    "getaddrinfo", "gaierror", "RemoteDisconnected", "BrokenPipeError",
    "MailTransportError", "IMAP",
)
# 仅业务等待（发票差额确认、票内目的国答复）不算失败，其余 issue 视为该票失败
BUSINESS_ISSUES = {"INVOICE_DIFFERENCE", "AWAITING_ANSWER"}
# 技术重试是调度状态：退避期间不算失败也不反复运行
RETRY_ISSUES = {"RETRY_SCHEDULED"}
# 发送侧待处理：SMTP 不确定或授权未开启，等待人工核验/授权，不计入扫描错误
SEND_PENDING_ISSUES = {"SEND_UNKNOWN", "SEND_DISABLED"}
# 取消/归档是网页操作的稳定业务状态，不算扫描错误
OPERATOR_STATES = {"PARTIALLY_CANCELLED"}
SCAN_TIMEOUT = 1800


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def describe_command(command):
    """Console-safe rendering of one scan command.

    Shows the interpreter name and the literal CLI arguments (module, mode
    flags, local paths) so the operator can see which scan is running; the
    executable's full path, the environment and the child's own output never
    reach the console. list2cmdline keeps Windows paths with spaces, Chinese
    characters or trailing backslashes unambiguous.
    """
    if not command:
        return ""
    program = str(command[0]).replace("\\", "/").rsplit("/", 1)[-1]
    return subprocess.list2cmdline([program, *(str(part) for part in command[1:])])


def atomic_write_json(path, data):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def build_logger(log_path, days):
    logger = logging.getLogger("cater.lite.daemon")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    handler = logging.handlers.TimedRotatingFileHandler(
        str(log_path), when="midnight", backupCount=days, encoding="utf-8", utc=True)
    formatter = logging.Formatter(
        "[%(asctime)s] %(levelname)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S+00:00")
    formatter.converter = time.gmtime  # 与旧格式一致使用 UTC 时间戳
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    return logger


def parse_results(text):
    """Split the CLI's stdout into the indented JSON documents it prints.

    Each document starts on the operator prompt line (ending with "{") and
    closes with a "}" in column zero, which indented nested objects never do.
    """
    documents, buffer = [], None
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if buffer is None:
            if line.endswith("{"):
                buffer = ["{"]
        else:
            buffer.append(line)
            if line == "}":
                try:
                    documents.append(json.loads("\n".join(buffer)))
                except json.JSONDecodeError:
                    pass
                buffer = None
    return documents


def issue_codes(document):
    return sorted({str(issue.get("code", "?")) for issue in document.get("issues") or []})


def first_issue_message(document):
    """First issue message, truncated — codes alone hide the real cause in logs."""
    for issue in document.get("issues") or []:
        message = str(issue.get("message") or "").strip()
        if message:
            return message[:120]
    return ""


def last_line(text):
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    return lines[-1][:300] if lines else ""


def classify(returncode, stdout, stderr):
    """Classify one scan cycle as ok, waiting (business) or error."""
    documents = parse_results(stdout)
    tickets = [doc.get("business_identity") for doc in documents if doc.get("business_identity")]
    if returncode == 0:
        return "ok", f"processed={len(documents)}", documents, tickets
    if any(marker in stderr for marker in NETWORK_MARKERS):
        return "error", f"network: {last_line(stderr)}", documents, tickets
    blocked, waiting, send_pending = [], [], []
    for document in documents:
        identity = document.get("business_identity") or "?"
        if document.get("status") in ("cancelled", "archived"):
            continue  # 网页操作状态，磁盘状态已如实显示，不算阻塞也不算等待
        if document.get("status") == "waiting_input":
            codes = issue_codes(document)
            if set(codes) <= BUSINESS_ISSUES:
                waiting.append(identity)
            elif set(codes) <= RETRY_ISSUES:
                waiting.append(f"{identity}(技术重试)")
            elif set(codes) <= BUSINESS_ISSUES | SEND_PENDING_ISSUES:
                send_pending.append(identity)
            elif set(codes) <= OPERATOR_STATES:
                send_pending.append(identity)  # 部分取消等运维状态单列
            else:
                blocked.append(f"{identity}: issues={','.join(codes)}"
                               f" ({first_issue_message(document)})")
        elif document.get("status") != "ready":
            blocked.append(f"{identity}: status={document.get('status')}")
    if blocked:
        return "error", "blocked: " + "; ".join(blocked), documents, tickets
    if send_pending:
        return "waiting", "send pending: " + ", ".join(send_pending), documents, tickets
    if waiting:
        return "waiting", "awaiting business reply: " + ", ".join(waiting), documents, tickets
    return "error", f"rc={returncode}: {last_line(stderr)}", documents, tickets


def delivery_detail(delivery):
    if not delivery:
        return ""
    return "; ".join(f"{key.split(':', 1)[0]}={value}" for key, value in delivery.items())


def unanswered_question(output):
    """(question_id, muted) of the open question in output/feishu-answers.json."""
    journal = output / "feishu-answers.json"
    if not journal.exists():
        return None, False
    try:
        state = json.loads(journal.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, False
    for entry in state.get("entries", []):
        if not entry.get("answer") or entry.get("muted"):
            return entry.get("question_id"), bool(entry.get("muted"))
    return None, False


def dir_state(entry):
    """State of one ticket directory (Feishu, local or mail subtask)."""
    record = {"ticket": None, "state": "intake", "question_id": None, "detail": ""}
    done = entry / "done.json"
    output = entry / "output"
    if (entry / "cancelled.json").exists():
        record.update(state="cancelled", detail="已取消（网页操作）")
        return record
    if (entry / "archived.json").exists():
        record.update(state="archived", detail="已归档（网页操作）")
        return record
    question = output / "feishu-question.json"
    if done.exists():
        data = json.loads(done.read_text(encoding="utf-8"))
        record.update(ticket=data.get("business_identity"), state="ready",
                      detail=delivery_detail(data.get("delivery")))
        return record
    pending_question, muted = unanswered_question(output)
    if question.exists():
        data = json.loads(question.read_text(encoding="utf-8"))
        record.update(ticket=(data.get("pending") or {}).get("ticket"),
                      question_id=data.get("question_id"))
        if data.get("confirmation"):
            record.update(state="answered", detail="业务已答复，待恢复处理")
        else:
            record.update(state="waiting_reply", detail="等待业务答复")
        return record
    if pending_question:
        record.update(state="waiting_reply", question_id=pending_question,
                      detail=("多次答复未解决，已暂停群内提醒，需人工关注" if muted
                              else "等待票内飞书答复"))
        return record
    blocked = entry / "blocked.json"
    if blocked.exists():
        data = json.loads(blocked.read_text(encoding="utf-8"))
        codes = sorted({str(issue.get("code", "?")) for issue in data.get("issues", [])})
        record.update(state="failed", detail="issues=" + ",".join(codes))
        return record
    retry = entry / "retry.json"
    if retry.exists():
        try:
            data = json.loads(retry.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
        record.update(state="retry",
                      detail=f"技术重试中（第 {data.get('attempts', '?')} 次）："
                             f"{data.get('last_error', '')}"[:140])
        return record
    if (output / "standard.json").exists():
        record.update(state="failed", detail="已提交标准件但未通过核验，详见日志")
    return record


def scan_mail_group(entry):
    """Records for one mail task group: the group itself plus its subtasks."""
    records = {}
    group = json.loads((entry / "group.json").read_text(encoding="utf-8"))
    sub_states = []
    for subtask in sorted((entry / "subtasks").glob("t*")):
        try:
            record = dir_state(subtask)
        except (OSError, json.JSONDecodeError) as exc:
            record = {"ticket": None, "state": "failed", "question_id": None,
                      "detail": f"任务文件不可读: {type(exc).__name__}: {exc}"}
        records[f"{entry.name}/{subtask.name}"] = {
            "task": f"{entry.name}/{subtask.name}", "updated_at": None, **record}
        sub_states.append(record)
    receipts = {}
    delivery = entry / "delivery.json"
    if delivery.exists():
        try:
            receipts = json.loads(delivery.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            receipts = {}
    if (entry / "cancelled.json").exists():
        state, detail = "cancelled", "已取消（网页操作）"
    elif (entry / "archived.json").exists():
        state, detail = "archived", "已归档（网页操作）"
    elif "mail" in receipts:
        state, detail = "ready", delivery_detail(receipts)
    elif (entry / "supplement-conflict.json").exists():
        try:
            reason = json.loads((entry / "supplement-conflict.json")
                                .read_text(encoding="utf-8")).get("reason", "")
        except (OSError, json.JSONDecodeError):
            reason = ""
        state, detail = "failed", f"补件冲突待人工处理：{reason}"
    elif any(record["state"] == "cancelled" for record in sub_states):
        cancelled = [name for name, record in zip(
            sorted(p.name for p in (entry / "subtasks").glob("t*")), sub_states)
            if record["state"] == "cancelled"]
        state, detail = "partially_cancelled", "部分取消，合并回执暂停： " + ",".join(cancelled)
    elif "mail_unknown" in receipts or "sending" in receipts:
        marker = receipts.get("mail_unknown") or receipts.get("sending") or {}
        state = "send_unknown"
        detail = f"SMTP 投递状态不确定：{marker.get('error') or '发送中断，待核验'}"
    elif any(record["state"] == "failed" for record in sub_states):
        state, detail = "failed", "有子票未通过核验"
    elif any(record["state"] in ("waiting_reply", "answered") for record in sub_states):
        state, detail = "waiting_reply", "等待子票业务答复"
    else:
        state, detail = "intake", "子票处理中"
    tickets = [record["ticket"] for record in sub_states if record["ticket"]]
    records[entry.name] = {
        "task": entry.name, "ticket": tickets[0] if tickets else None,
        "state": state, "question_id": None,
        "detail": f"{group.get('subject', '')} | {detail}".strip(" |"),
        "updated_at": None}
    return records


def scan_tasks(root):
    """Derive per-ticket state from the task directories under the intake root."""
    tasks = {}
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry.suffix == ".part":
            continue  # .part 为邮件任务组的原子暂存目录，尚未落地
        try:
            if (entry / "group.json").exists():
                tasks.update(scan_mail_group(entry))
                continue
            if not ((entry / "input").is_dir() or (entry / "output").is_dir()
                    or (entry / "done.json").exists()):
                continue  # 非任务目录（如 local-input 监视目录）
            record = dir_state(entry)
        except (OSError, json.JSONDecodeError) as exc:
            record = {"ticket": None, "state": "failed", "question_id": None,
                      "detail": f"任务文件不可读: {type(exc).__name__}: {exc}"}
        tasks[entry.name] = {"task": entry.name, "updated_at": None, **record}
    return tasks


def merge_results(tasks, documents, stamp):
    """Fold this cycle's CLI results into the disk-derived task states."""
    by_ticket = {record["ticket"]: record for record in tasks.values() if record["ticket"]}
    for document in documents:
        identity = document.get("business_identity")
        task_name = document.get("task")
        record = tasks.get(task_name) if task_name else None
        if record is None and identity:
            record = by_ticket.get(identity)
        if record is None:
            if not identity:
                continue
            record = {"task": None, "ticket": identity, "state": "unknown",
                      "question_id": None, "detail": "", "updated_at": None}
            tasks[f"ticket:{identity}"] = record
            by_ticket[identity] = record
        if document.get("status") in ("cancelled", "archived"):
            record.update(state=document["status"],
                          detail="已取消（网页操作）" if document["status"] == "cancelled"
                          else "已归档（网页操作）")
        elif document.get("status") == "ready":
            record.update(state="ready",
                          detail=delivery_detail(document.get("delivery")) or record["detail"])
        else:
            codes = issue_codes(document)
            if set(codes) <= BUSINESS_ISSUES:
                record.update(state="waiting_reply",
                              detail="等待业务答复: " + ",".join(codes))
            elif set(codes) <= RETRY_ISSUES:
                record.update(state="retry",
                              detail="技术重试待到期: " + first_issue_message(document))
            elif "SEND_DISABLED" in codes:
                record.update(state="send_unknown",
                              detail="发送未授权（sending 开关未启用），出表已就绪待授权发送")
            elif set(codes) <= BUSINESS_ISSUES | {"SEND_UNKNOWN"}:
                record.update(state="send_unknown", detail="SMTP 投递状态不确定")
            elif set(codes) <= OPERATOR_STATES:
                record.update(state="partially_cancelled",
                              detail="部分取消，合并回执暂停，恢复并齐备后重新发送")
            else:
                record.update(state="failed", detail="issues=" + ",".join(codes))
        if identity and not record.get("ticket"):
            record["ticket"] = identity
        record["updated_at"] = stamp
    return tasks


def build_scanners(args, root, since):
    """One CLI scan command per intake source; each keeps its own progress."""
    base = [sys.executable, "-X", "utf8", "-m", "cater.lite.cli", "--feishu"]
    if args.reference:
        base += ["--reference", str(args.reference.resolve())]
    scanners = {
        "feishu": base + ["--feishu-intake", "--scan-feishu-since", str(since),
                          "--output", str(root)],
    }
    config = args.config or (ROOT / "config" / "test.local.toml")
    mail_note = None
    if config.is_file():
        scanners["mail"] = base + ["--scan-mail", "--config", str(config.resolve()),
                                   "--group-since", str(since), "--output", str(root)]
    else:
        mail_note = f"未找到邮箱配置 {config}，监控邮箱扫描停用"
    local_input = (args.local_input or root / "local-input").resolve()
    local_input.mkdir(parents=True, exist_ok=True)
    scanners["local"] = base + ["--scan-local", str(local_input),
                                "--group-since", str(since), "--output", str(root)]
    return scanners, mail_note


def default_collect_once(root, since):
    """Lightweight Feishu-only collector used between/while model scans run.

    Returns None when Feishu credentials are not configured. Each call opens
    one incremental poll and stages replies + intake commands via sync_group;
    the cross-process collect lock deduplicates with the scan subprocesses.
    """
    from cater.app.config import _mail_environment
    from cater.lite.feishu import Feishu, sync_group

    environment = _mail_environment()
    credentials = tuple(environment.get(f"CATER_FEISHU_{key}", "")
                        for key in ("APP_ID", "APP_SECRET", "RECEIVE_ID"))
    if not all(credentials):
        return None

    def collect():
        client = Feishu(*credentials)
        messages, staged = sync_group(client, root, since_fallback=since)
        return len(messages), len(staged)

    return collect


def run(args, *, run_scan=None, sleep=time.sleep, console=None, collect_once=None):
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    state_path = root / "daemon-state.json"
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
    else:
        state = {"since": int(time.time())}
        state_path.write_text(json.dumps(state), encoding="utf-8")

    log_path = root / "daemon.log"
    logger = build_logger(log_path, args.log_days)
    heartbeat_path = root / "daemon-heartbeat.json"
    tasks_path = root / "daemon-tasks.json"
    scanners, mail_note = build_scanners(args, root, state["since"])

    if collect_once is None:
        try:
            collect_once = default_collect_once(root, state["since"])
        except Exception as exc:  # noqa: BLE001 — 凭据/网络问题不阻止扫描子进程启动
            logger.warning("group collector disabled: %s", exc)
            collect_once = None

    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")

    def scan(name):
        completed = subprocess.run(scanners[name], capture_output=True,
                                   env=env, cwd=ROOT, timeout=SCAN_TIMEOUT)
        return (completed.returncode, completed.stdout.decode("utf-8", errors="replace"),
                completed.stderr.decode("utf-8", errors="replace"))

    invoke = (lambda name: run_scan(name)) if run_scan else scan
    sources = {}
    for name in scanners:
        sources[name] = {"connected": True, "last_scan_at": None, "last_result": None}
    if mail_note:
        sources["mail"] = {"connected": False, "note": mail_note}
    heartbeat = {
        "pid": os.getpid(), "started_at": utc_now(), "beat_at": utc_now(),
        "state": "running", "phase": "starting", "exit_reason": None,
        "interval": args.interval, "since": state["since"],
        "cycles": 0, "consecutive_errors": 0, "last_cycle": None,
        "collector": {"enabled": collect_once is not None, "last_at": None,
                      "last_result": None},
        "sources": sources,
        "log": {"file": str(log_path), "rotation": "daily", "keep_days": args.log_days},
    }
    beat_lock = threading.Lock()

    def beat():
        with beat_lock:
            heartbeat["beat_at"] = utc_now()
            atomic_write_json(heartbeat_path, heartbeat)

    stop_collecting = threading.Event()
    collector_thread = None

    def collect_loop():
        # 慢票制单期间仍按短间隔收取并落盘其他票的答复与建单命令（A8）
        interval = max(1, int(getattr(args, "collect_interval", 10)))
        while not stop_collecting.wait(interval):
            try:
                outcome = collect_once()
            except Exception as exc:  # noqa: BLE001 — 临时网络失败下轮再收，游标未推进
                logger.warning("group collect failed: %s", exc)
                heartbeat["collector"].update(last_at=utc_now(),
                                              last_result=f"error: {exc}")
            else:
                if outcome is not None:
                    seen_count, staged_count = outcome
                    heartbeat["collector"].update(
                        last_at=utc_now(),
                        last_result=f"messages={seen_count} staged={staged_count}")
            beat()

    if collect_once is not None:
        collector_thread = threading.Thread(target=collect_loop, name="feishu-collect",
                                            daemon=True)
        collector_thread.start()

    stream = console if console is not None else sys.stdout

    def emit(message):
        # 控制台即时状态行：UTC 时间戳、逐行 flush，长扫描期间最后一行即当前
        # 来源。编码失败降级为 ASCII；终端关闭/断管只跳过该行，绝不影响扫描与心跳。
        line = f"[daemon {utc_now()}] {message}"
        try:
            print(line, file=stream, flush=True)
        except UnicodeEncodeError:
            try:
                print(line.encode("ascii", errors="replace").decode("ascii"),
                      file=stream, flush=True)
            except OSError:
                pass
        except OSError:  # BrokenPipeError / 控制台已关闭：跳过该行
            pass

    logger.info("daemon start pid=%s since=%s interval=%ss log_days=%s sources=%s root=%s",
                os.getpid(), state["since"], args.interval, args.log_days,
                ",".join(scanners), root)
    emit(f"start pid={os.getpid()} root={root} interval={args.interval}s "
         f"sources={','.join(scanners)} since={state['since']} once={args.once}")
    if mail_note:
        emit("source mail disconnected: mail config not found, scan disabled")
    beat()
    reason = "once" if args.once else "stopped"
    previous = {}
    try:
        while True:
            cycle_started = utc_now()
            heartbeat["phase"] = "scanning"
            beat()
            heartbeat["cycles"] += 1
            cycle = heartbeat["cycles"]
            emit(f"cycle {cycle} begin")
            results = {}
            documents = []
            for name in scanners:
                logger.info("scan start cycle=%s source=%s", cycle, name)
                emit(f"cycle={cycle} scan {name}: {describe_command(scanners[name])}")
                began = time.monotonic()
                try:
                    returncode, out, err = invoke(name)
                except Exception as exc:  # noqa: BLE001 — 周期错误不退出守护进程
                    returncode, out, err = 1, "", f"{type(exc).__name__}: {exc}"
                duration = round(time.monotonic() - began, 1)
                result, detail, found, _ = classify(returncode, out, err)
                results[name] = result
                documents.extend(found)
                heartbeat["sources"][name].update(last_scan_at=utc_now(),
                                                  last_result=result)
                logger.log(logging.ERROR if result == "error" else logging.INFO,
                           "scan done cycle=%s source=%s rc=%s result=%s duration=%ss %s",
                           cycle, name, returncode, result, duration, detail)
                emit(f"cycle={cycle} {name} done rc={returncode} result={result} "
                     f"duration={duration}s")
                beat()
            # 三路扫描合并后再比较状态：同一任务在单轮内会被不同来源以不同
            # detail 覆盖，逐来源比较会让已完成任务每轮重复打印并随票数放大
            tasks = merge_results(scan_tasks(root), documents, cycle_started)
            for record in sorted(tasks.values(),
                                 key=lambda item: (item["task"] or "", item["ticket"] or "")):
                key = record["task"] or f"ticket:{record['ticket']}"
                marker = (record["state"], record["detail"])
                if previous.get(key) != marker:
                    previous[key] = marker
                    logger.info("ticket %s task=%s state=%s question=%s %s",
                                record["ticket"] or "?", record["task"] or "?",
                                record["state"], record["question_id"] or "-",
                                record["detail"] or "")
            atomic_write_json(tasks_path, {
                "updated_at": cycle_started,
                "tasks": sorted(tasks.values(),
                                key=lambda item: (item["task"] or "", item["ticket"] or "")),
            })
            beat()
            order = {"error": 2, "waiting": 1, "ok": 0}
            worst = max(results.values(), key=lambda item: order.get(item, 0))
            heartbeat["consecutive_errors"] = (
                heartbeat["consecutive_errors"] + 1 if worst == "error" else 0)
            heartbeat["last_cycle"] = {
                "at": cycle_started,
                "result": worst,
                "detail": " ".join(f"{name}={result}" for name, result in results.items()),
            }
            heartbeat["phase"] = "idle"
            beat()
            if args.once:
                emit(f"cycle {cycle} done result={worst}")
                break
            emit(f"cycle {cycle} done result={worst}; next scan in {args.interval}s "
                 f"(Ctrl+C to stop)")
            sleep(args.interval)
    except KeyboardInterrupt:
        reason = "interrupt"
    finally:
        stop_collecting.set()
        if collector_thread is not None:
            collector_thread.join(timeout=5)
        heartbeat["state"] = "exited"
        heartbeat["phase"] = "exited"
        heartbeat["exit_reason"] = reason
        heartbeat["exited_at"] = utc_now()
        beat()
        logger.info("daemon exit reason=%s cycles=%s", reason, heartbeat["cycles"])
        emit(f"exit reason={reason} cycles={heartbeat['cycles']}")
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, type=Path,
                        help="intake task root; holds daemon-state.json, daemon.log and task dirs")
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--interval", type=int, default=60)
    parser.add_argument("--collect-interval", type=int, default=10,
                        help="seconds between background Feishu group collects while scanning")
    parser.add_argument("--once", action="store_true", help="single scan cycle then exit")
    parser.add_argument("--log-days", type=int, default=30,
                        help="days of rotated daemon.log files to keep (default 30)")
    parser.add_argument("--config", type=Path,
                        help="test mail TOML for monitored-mailbox intake "
                             "(default config/test.local.toml when present)")
    parser.add_argument("--local-input", type=Path,
                        help="drop folder for local intake (default <root>/local-input)")
    args = parser.parse_args()
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
