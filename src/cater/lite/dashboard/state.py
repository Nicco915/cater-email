"""Read the Lite intake root into dashboard view models.

The Lite executor's on-disk state is the only business source: mail groups
(``mail-*``), Feishu ticket directories and local intake directories. No
SQLite task flow is consulted. State derivation mirrors the daemon's
``dir_state`` plus queue/processing granularity and operator flags.
"""
import json
import time
from pathlib import Path

from .. import events, ops

STATE_NAMES = {
    "pending": "待处理", "processing": "处理中", "waiting_reply": "待答复",
    "answered": "已答复待恢复", "send_unknown": "发送不确定", "ready": "完成",
    "failed": "失败", "cancelled": "已取消", "archived": "已归档",
    "partially_cancelled": "部分取消", "retry": "技术重试",
}


def _read(path, default):
    path = Path(path)
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _question_pending(output):
    """(question_id, muted) of the ticket's open question, if any."""
    journal = _read(output / "feishu-answers.json", {})
    for entry in journal.get("entries", []):
        if not entry.get("answer") or entry.get("muted"):
            return entry.get("question_id"), bool(entry.get("muted"))
    question = _read(output / "feishu-question.json", {})
    if question and not question.get("confirmation"):
        return question.get("question_id"), False
    return None, False


def dir_state(directory):
    """State of one ticket directory (Feishu/local dir or one mail subtask)."""
    directory = Path(directory)
    record = {"state": "pending", "question_id": None,
              "detail": "", "updated_at": None}
    output = directory / "output"
    if ops.is_cancelled(directory):
        record.update(state="cancelled", detail="已取消（网页操作）")
        return record
    if ops.is_archived(directory):
        record.update(state="archived", detail="已归档（网页操作）")
        return record
    done = directory / "done.json"
    if done.exists():
        data = _read(done, {})
        record.update(state="ready",
                      detail=str(data.get("business_identity") or ""),
                      updated_at=data.get("finished_at"))
        return record
    question_id, muted = _question_pending(output)
    question = _read(output / "feishu-question.json", {})
    if question_id:
        if muted:
            record.update(state="waiting_reply",
                          detail="多次答复未解决，已暂停群内提醒，需人工关注")
        elif question and question.get("confirmation"):
            record.update(state="answered", detail="业务已答复，待恢复处理")
        else:
            record.update(state="waiting_reply", detail="等待业务答复")
        record["question_id"] = question_id
        return record
    blocked = directory / "blocked.json"
    if blocked.exists():
        data = _read(blocked, {})
        codes = sorted({str(issue.get("code", "?")) for issue in data.get("issues", [])})
        detail = "issues=" + ",".join(codes)
        messages = [str(issue.get("message", "")).strip()
                    for issue in data.get("issues", [])]
        messages = [m for m in messages if m]
        if messages:
            detail += "：" + messages[0][:120]
        record.update(state="failed", detail=detail)
        return record
    retry = _read(directory / "retry.json", None)
    if retry:
        record.update(state="retry",
                      detail=f"技术重试中（第 {retry.get('attempts', '?')} 次）："
                             f"{retry.get('last_error', '')}"[:140])
        return record
    if (output / "standard.json").exists():
        record.update(state="failed", detail="已提交标准件但未通过核验")
        return record
    if output.exists() and any(output.iterdir()):
        record.update(state="processing", detail="处理已开始，未落定")
        return record
    return record


def _artifacts(done, ticket_dir):
    """Artifact descriptors with paths relocated if the task moved to archive."""
    items = []
    for artifact in done.get("artifacts", []):
        path = Path(artifact.get("path") or "")
        if not path.is_file():
            candidate = Path(ticket_dir) / "output" / str(artifact.get("filename") or "")
            if candidate.is_file():
                artifact = {**artifact, "path": str(candidate)}
        items.append(artifact)
    return items


def _subtask_record(group_dir, subtask):
    record = dir_state(subtask)
    record.update(name=subtask.name,
                  workbook=_read(subtask / "subtask.json", {}).get("workbook"))
    done = _read(subtask / "done.json", {})
    record["ticket"] = done.get("business_identity")
    record["artifacts"] = _artifacts(done, subtask)
    # 已产出的子票被归档仍计入齐备（归档只影响展示）；取消始终阻断
    record["ready_eligible"] = record["state"] != "cancelled" and bool(done)
    question = _read(subtask / "output" / "feishu-question.json", {})
    if question and question.get("confirmation"):
        record["state"] = "answered" if record["state"] == "waiting_reply" \
            else record["state"]
    return record


def group_record(group_dir):
    """Parent mail-group record plus per-subtask records."""
    group_dir = Path(group_dir)
    group = _read(group_dir / "group.json", {})
    receipts = _read(group_dir / "delivery.json", {})
    subtasks = sorted((group_dir / "subtasks").glob("t*"))
    children = [_subtask_record(group_dir, subtask) for subtask in subtasks]
    cancelled = [child for child in children if child["state"] == "cancelled"]
    group_flag = ops.operator_state(group_dir)
    if group_flag == "cancelled":
        state, detail = "cancelled", "已取消（网页操作）"
    elif group_flag == "archived":
        state, detail = "archived", "已归档（网页操作）"
    elif "mail" in receipts:
        state, detail = "ready", "已在原线程合并回复"
    elif (group_dir / "supplement-conflict.json").exists():
        state, detail = "failed", "补件冲突待人工处理"
    elif cancelled:
        state = "partially_cancelled"
        detail = "部分取消：" + ",".join(child["name"] for child in cancelled)
    elif "mail_unknown" in receipts or "sending" in receipts:
        state, detail = "send_unknown", "SMTP 投递状态不确定，待核验"
    elif children and all(child.get("ready_eligible") for child in children):
        state, detail = "pending", "全部子票齐备，待合并发送"
    elif any(child["state"] == "failed" for child in children):
        state, detail = "failed", "有子票未通过核验"
    elif any(child["state"] in ("waiting_reply", "answered") for child in children):
        state, detail = "waiting_reply", "等待子票业务答复"
    else:
        state, detail = "pending", "子票处理中"
    return {
        "name": group_dir.name, "kind": "mail", "key": group.get("key", group_dir.name),
        "subject": group.get("subject", ""), "source": "mail",
        "from": group.get("from", ""), "staged_at": group.get("staged_at"),
        "state": state, "detail": detail, "children": children,
        "delivery": receipts or None,
        "overdue": any(child.get("overdue") for child in children),
    }


def iter_tasks(root):
    """Yield (record, directory) for every task under the intake root."""
    root = Path(root)
    if not root.is_dir():
        return
    for directory in sorted(root.iterdir()):
        if not directory.is_dir() or directory.suffix == ".part":
            continue
        if (directory / "group.json").exists():
            yield group_record(directory), directory
        elif (directory / "input").is_dir():  # feishu om_* 与 local-*
            source = "local" if directory.name.startswith("local-") else "feishu"
            record = dir_state(directory)
            record.update(name=directory.name, kind=source, key=directory.name,
                          subject="", source=source,
                          staged_at=None, children=[],
                          delivery=_read(directory / "output" / "delivery.json", {}) or None)
            yield record, directory


def mark_overdue(records, overdue_days):
    """Attach ``overdue``/``waiting_seconds`` to waiting subtasks and tasks."""
    now = time.time()
    limit = overdue_days * 86400

    def stamp(record):
        output = record.get("_output")
        waiting = record["state"] in ("waiting_reply", "answered")
        seconds = None
        if waiting and output:
            journal = _read(Path(output) / "feishu-answers.json", {})
            starts = [entry.get("start_time", 0) for entry in journal.get("entries", [])
                      if not entry.get("answer")]
            question = _read(Path(output) / "feishu-question.json", {})
            if question and not question.get("confirmation"):
                starts.append(question.get("start_time", 0))
            if starts:
                seconds = max(0, int(now - min(starts)))
                record["waiting_seconds"] = seconds
                record["overdue"] = seconds >= limit
        return record

    for record in records:
        for child in record.get("children", []):
            child["_output"] = record["_dir"] / "subtasks" / child["name"] / "output"
            stamp(child)
        if record.get("children"):
            record["overdue"] = any(child.get("overdue") for child in record["children"])
            waits = [child.get("waiting_seconds") for child in record["children"]
                     if child.get("waiting_seconds") is not None]
            if waits:
                record["waiting_seconds"] = max(waits)
        else:
            record["_output"] = record["_dir"] / "output"
            stamp(record)


def collect(root, overdue_days=3):
    """All dashboard view models for the intake root."""
    records = []
    for record, directory in iter_tasks(root) or []:
        record["_dir"] = directory
        records.append(record)
    mark_overdue(records, overdue_days)
    return records


def _question_items(directory, subtask=None):
    """Business question/answer timeline items from one ticket's output dir.

    Covers both per-ticket free-text journals (feishu-answers.json) and the
    invoice-difference confirmation (feishu-question.json), for mail
    subtasks, Feishu intake dirs and local intake dirs alike.
    """
    output = Path(directory) / "output"
    items = []
    prefix = {"subtask": subtask} if subtask else {}
    for entry in _read(output / "feishu-answers.json", {}).get("entries", []):
        items.append({"at": _epoch(entry.get("start_time")), "type": "question_published",
                      "question_id": entry.get("question_id"),
                      "context": entry.get("context"), "question": entry.get("question"),
                      **prefix})
        if entry.get("answer"):
            items.append({"at": "", "type": "question_answered",
                          "question_id": entry.get("question_id"),
                          "answer": entry["answer"].get("answer"), **prefix})
    question = _read(output / "feishu-question.json", {})
    if question:
        items.append({"at": _epoch(question.get("start_time")), "type": "question_published",
                      "question_id": question.get("question_id"),
                      "context": (question.get("pending") or {}).get("ticket"),
                      "question": "发票差额确认", **prefix})
        if question.get("confirmation"):
            items.append({"at": "", "type": "question_answered",
                          "question_id": question.get("question_id"),
                          "answer": "确认", **prefix})
    return items


def archived_records(root, *, limit=50, query=None):
    """Bounded recent auto-archived entries, or a full scan when ``query`` is given."""
    from ..archive import recent
    return recent(root, limit=limit, query=query)


def archived_record(root, name):
    """Dashboard record for one auto-archived task, read on demand."""
    from ..archive import find
    entry = next((item for item in find(root, task=name)), None)
    if entry is None:
        return None
    directory = Path(root) / entry.get("location", "")
    record = {"name": entry["task"], "kind": entry.get("kind"), "key": entry["task"],
              "subject": entry.get("subject") or "", "source": entry.get("kind"),
              "from": "", "staged_at": None, "state": "archived",
              "detail": f"已交付并自动归档（{entry.get('archived_at') or '?'}），"
                        "完整记录保留在归档分区",
              "children": [], "delivery": None, "auto_archived": True,
              "overdue": False, "_dir": directory}
    if (directory / "group.json").is_file():
        record["children"] = [_subtask_record(directory, subtask)
                              for subtask in sorted((directory / "subtasks").glob("t*"))]
        record["delivery"] = _read(directory / "delivery.json", {}) or None
    else:
        record["delivery"] = _read(directory / "output" / "delivery.json", {}) or None
        record["artifacts"] = _artifacts(_read(directory / "done.json", {}), directory)
    return record


def timeline(root, task_name):
    """Event timeline of one task, enriched with current question journals."""
    root = Path(root)
    directory = (root / task_name).resolve()
    if not (directory.parent == root.resolve() and directory.is_dir()):
        from ..archive import ARCHIVE_DIR
        archived = (root / ARCHIVE_DIR / task_name).resolve()
        if archived.parent == (root / ARCHIVE_DIR).resolve() and archived.is_dir():
            directory = archived  # 已交付归档的任务：只读查阅其完整记录
        else:
            return None
    items = events.read(directory)
    items += _question_items(directory)
    if (directory / "group.json").exists():
        for child in sorted((directory / "subtasks").glob("t*")):
            items += _question_items(child, subtask=child.name)
    order = {"mail_staged": 0, "subtask_processing_started": 1, "task_processing_started": 1,
             "question_published": 2}
    items.sort(key=lambda item: (order.get(item.get("type"), 5), item.get("at") or ""))
    return items


def ticket_log(root, record, limit=200):
    """Last daemon.log lines mentioning this task or its tickets, if any.

    The dashboard renders these read-only under the ticket detail; when no
    log file is known the caller must show the lite-logs.ps1 fallback instead
    of claiming the field is covered.
    """
    path = (_read(Path(root) / "daemon-heartbeat.json", {}).get("log") or {}).get("file")
    if not path or not Path(path).is_file():
        return None
    needles = {record["name"], record.get("key") or ""}
    needles |= {str(child.get("ticket") or "") for child in record.get("children", [])}
    needles.discard("")
    lines = []
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if any(needle in line for needle in needles):
                    lines.append(line.rstrip())
    except OSError:
        return None
    return lines[-limit:]


def _epoch(value):
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(float(value)))
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def daemon_status(root):
    heartbeat = _read(Path(root) / "daemon-heartbeat.json", {})
    tasks_snapshot = _read(Path(root) / "daemon-tasks.json", {})
    context = _read(Path(root) / "lite-context.json", {})
    return {"heartbeat": heartbeat, "snapshot_updated_at": tasks_snapshot.get("updated_at"),
            "context": context}
