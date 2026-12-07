"""Loop the Lite Feishu intake scan for unattended Windows operation.

The scan window start is captured once and persisted in daemon-state.json so a
restart resumes the same window. Business answers saved in answers.txt feed the
CLI's operator prompt via stdin, so no interactive console is required.

Operations entries (phase one of plan/lite/windows-ops-acceptance.md):

- daemon.log records start, exit, every scan and errors, rotates daily and
  keeps --log-days days (default 30). Ticket lines thread intake, reply,
  verification, output and delivery receipts by business identity.
- daemon-heartbeat.json holds PID, liveness, phase and the last scan outcome.
  Mailbox scanning is reported as not connected until phase two wires it in.
- daemon-tasks.json holds the per-ticket state derived from the task
  directories, distinguishing business waits (waiting_reply) from failures.

scripts/lite-status.ps1 and scripts/lite-logs.ps1 render these files.
"""
import argparse
import json
import logging
import logging.handlers
import os
import subprocess
import sys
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
)
# 仅由发票差额引起的待答复属于业务等待，其余 issue 视为该票失败
BUSINESS_ISSUES = {"INVOICE_DIFFERENCE"}
SCAN_TIMEOUT = 1800


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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
    blocked, waiting = [], []
    for document in documents:
        identity = document.get("business_identity") or "?"
        if document.get("status") == "waiting_input":
            codes = issue_codes(document)
            if set(codes) <= BUSINESS_ISSUES:
                waiting.append(identity)
            else:
                blocked.append(f"{identity}: issues={','.join(codes)}")
        elif document.get("status") != "ready":
            blocked.append(f"{identity}: status={document.get('status')}")
    if blocked:
        return "error", "blocked: " + "; ".join(blocked), documents, tickets
    if waiting:
        return "waiting", "awaiting business reply: " + ", ".join(waiting), documents, tickets
    return "error", f"rc={returncode}: {last_line(stderr)}", documents, tickets


def delivery_detail(delivery):
    if not delivery:
        return ""
    return "; ".join(f"{key.split(':', 1)[0]}={value}" for key, value in delivery.items())


def scan_tasks(root):
    """Derive per-ticket state from the task directories under the intake root."""
    tasks = {}
    for entry in sorted(root.iterdir()):
        if not entry.is_dir():
            continue
        record = {"task": entry.name, "ticket": None, "state": "intake",
                  "question_id": None, "detail": "", "updated_at": None}
        done = entry / "done.json"
        question = entry / "output" / "feishu-question.json"
        try:
            if done.exists():
                data = json.loads(done.read_text(encoding="utf-8"))
                record.update(ticket=data.get("business_identity"), state="ready",
                              detail=delivery_detail(data.get("delivery")))
            elif question.exists():
                data = json.loads(question.read_text(encoding="utf-8"))
                record.update(ticket=(data.get("pending") or {}).get("ticket"),
                              question_id=data.get("question_id"))
                if data.get("confirmation"):
                    record.update(state="answered", detail="业务已答复，待恢复处理")
                else:
                    record.update(state="waiting_reply", detail="等待业务答复")
            elif (entry / "output" / "standard.json").exists():
                record.update(state="failed", detail="已提交标准件但未通过核验，详见日志")
        except (OSError, json.JSONDecodeError) as exc:
            record.update(state="failed", detail=f"任务文件不可读: {type(exc).__name__}: {exc}")
        tasks[entry.name] = record
    return tasks


def merge_results(tasks, documents, stamp):
    """Fold this cycle's CLI results into the disk-derived task states."""
    by_ticket = {record["ticket"]: record for record in tasks.values() if record["ticket"]}
    for document in documents:
        identity = document.get("business_identity")
        if not identity:
            continue
        record = by_ticket.get(identity)
        if record is None:
            record = {"task": None, "ticket": identity, "state": "unknown",
                      "question_id": None, "detail": "", "updated_at": None}
            tasks[f"ticket:{identity}"] = record
            by_ticket[identity] = record
        if document.get("status") == "ready":
            record.update(state="ready", detail=delivery_detail(document.get("delivery")))
        else:
            codes = issue_codes(document)
            if set(codes) <= BUSINESS_ISSUES:
                record.update(state="waiting_reply", detail="等待业务答复: " + ",".join(codes))
            else:
                record.update(state="failed", detail="issues=" + ",".join(codes))
        record["updated_at"] = stamp
    return tasks


def run(args, *, run_scan=None, sleep=time.sleep):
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
    answers_path = root / "answers.txt"

    command = [sys.executable, "-X", "utf8", "-m", "cater.lite.cli",
               "--feishu", "--feishu-intake",
               "--scan-feishu-since", str(state["since"]),
               "--output", str(root)]
    if args.reference:
        command += ["--reference", str(args.reference.resolve())]
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")

    def scan():
        answers = answers_path.read_bytes() if answers_path.exists() else b""
        completed = subprocess.run(command, input=answers, capture_output=True,
                                   env=env, cwd=ROOT, timeout=SCAN_TIMEOUT)
        return (completed.returncode, completed.stdout.decode("utf-8", errors="replace"),
                completed.stderr.decode("utf-8", errors="replace"))

    invoke = run_scan or scan
    heartbeat = {
        "pid": os.getpid(), "started_at": utc_now(), "beat_at": utc_now(),
        "state": "running", "phase": "starting", "exit_reason": None,
        "interval": args.interval, "since": state["since"],
        "cycles": 0, "consecutive_errors": 0, "last_cycle": None,
        "sources": {
            "feishu": {"connected": True, "last_scan_at": None, "last_result": None},
            "mail": {"connected": False, "note": "监控邮箱扫描未接入常驻进程（阶段二接入）"},
        },
        "log": {"file": str(log_path), "rotation": "daily", "keep_days": args.log_days},
    }

    def beat():
        heartbeat["beat_at"] = utc_now()
        atomic_write_json(heartbeat_path, heartbeat)

    logger.info("daemon start pid=%s since=%s interval=%ss log_days=%s root=%s",
                os.getpid(), state["since"], args.interval, args.log_days, root)
    beat()
    reason = "once" if args.once else "stopped"
    previous = {}
    try:
        while True:
            cycle_started = utc_now()
            heartbeat["phase"] = "scanning"
            beat()
            logger.info("scan start cycle=%s", heartbeat["cycles"] + 1)
            began = time.monotonic()
            try:
                returncode, out, err = invoke()
            except Exception as exc:  # noqa: BLE001 — 周期错误不退出守护进程
                returncode, out, err = 1, "", f"{type(exc).__name__}: {exc}"
            duration = round(time.monotonic() - began, 1)
            result, detail, documents, _ = classify(returncode, out, err)
            heartbeat["cycles"] += 1
            heartbeat["consecutive_errors"] = (
                heartbeat["consecutive_errors"] + 1 if result == "error" else 0)
            heartbeat["last_cycle"] = {"at": cycle_started, "duration_s": duration,
                                       "rc": returncode, "result": result, "detail": detail}
            heartbeat["sources"]["feishu"].update(last_scan_at=cycle_started,
                                                  last_result=result)
            heartbeat["phase"] = "idle"
            logger.log(logging.ERROR if result == "error" else logging.INFO,
                       "scan done cycle=%s rc=%s result=%s duration=%ss %s",
                       heartbeat["cycles"], returncode, result, duration, detail)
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
            if args.once:
                break
            sleep(args.interval)
    except KeyboardInterrupt:
        reason = "interrupt"
    finally:
        heartbeat["state"] = "exited"
        heartbeat["phase"] = "exited"
        heartbeat["exit_reason"] = reason
        heartbeat["exited_at"] = utc_now()
        beat()
        logger.info("daemon exit reason=%s cycles=%s", reason, heartbeat["cycles"])
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, type=Path,
                        help="intake task root; holds daemon-state.json, answers.txt, daemon.log")
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--interval", type=int, default=60)
    parser.add_argument("--once", action="store_true", help="single scan cycle then exit")
    parser.add_argument("--log-days", type=int, default=30,
                        help="days of rotated daemon.log files to keep (default 30)")
    args = parser.parse_args()
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
