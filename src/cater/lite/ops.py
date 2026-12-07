"""Operator actions on Lite tasks: cancel, archive, restore, permanent delete.

The Lite daemon keeps executing tasks exactly as before; these helpers only
write small atomic state files that the executor honours (skipped processing,
paused merged delivery) plus an audit event. Rules (plan/lite/web-dashboard.md):

- cancel/archive/restore act on one subtask (or a whole single-ticket group);
- in-process or mid-send work is refused until the round finishes;
- cancel keeps all files and survives rescans and late answers;
- restore re-asks unresolved business questions under a NEW question number;
- permanent delete removes only this task's local files (the directory is the
  dedup record, so a re-scanned original can be staged again) and needs an
  explicit confirmation naming the task.
"""
import json
import shutil
from pathlib import Path

from . import events

CANCELLED = "cancelled.json"
ARCHIVED = "archived.json"


class OpRefused(Exception):
    """The operation is rejected (backend protection or invalid target)."""


def _read_json(path, default):
    path = Path(path)
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path, data):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def target_dir(root, task_name):
    """Resolve a task directory without accepting paths outside the root."""
    root = Path(root).resolve()
    directory = (root / task_name).resolve()
    if directory.parent != root or not directory.is_dir():
        raise OpRefused(f"任务不存在：{task_name}")
    return directory


def _subtask_dir(group_dir, subtask_name):
    directory = Path(group_dir) / "subtasks" / subtask_name
    if not (Path(group_dir) / "group.json").exists() or not directory.is_dir():
        raise OpRefused(f"子票不存在：{subtask_name}")
    return directory


def guard_busy(group_dir, subtask_name=None):
    """Refuse operations while the executor owns the task this round."""
    if subtask_name and (Path(group_dir) / "subtasks" / subtask_name
                         / "processing.json").exists():
        raise OpRefused("该票正在处理中，本轮结束后再操作")
    receipts = _read_json(Path(group_dir) / "delivery.json", {})
    if "sending" in receipts:
        raise OpRefused("合并回执正在发送，本轮结束后再操作")


def cancel(root, task_name, subtask_name=None, *, reason=""):
    group_dir = target_dir(root, task_name)
    guard_busy(group_dir, subtask_name)
    directory = _subtask_dir(group_dir, subtask_name) if subtask_name else group_dir
    _write_json(directory / CANCELLED, {"by": "web", "reason": reason,
                                        "at": events.utc_now()})
    events.record(group_dir, "ticket_cancelled",
                  subtask=subtask_name, reason=reason)


def archive(root, task_name, subtask_name=None, *, reason=""):
    group_dir = target_dir(root, task_name)
    guard_busy(group_dir, subtask_name)
    directory = _subtask_dir(group_dir, subtask_name) if subtask_name else group_dir
    _write_json(directory / ARCHIVED, {"by": "web", "reason": reason,
                                       "at": events.utc_now()})
    events.record(group_dir, "ticket_archived",
                  subtask=subtask_name, reason=reason)


def _supersede_unresolved_questions(subtask_dir):
    """Move unanswered business questions aside so a restore republishes them
    under a new question number; old answers then cannot revive the ticket."""
    journal = Path(subtask_dir) / "output" / "feishu-answers.json"
    if journal.exists():
        state = _read_json(journal, {"entries": []})
        outstanding = [entry for entry in state.get("entries", [])
                       if not entry.get("answer")]
        if outstanding:
            state["entries"] = [entry for entry in state.get("entries", [])
                                if entry.get("answer")]
            state.setdefault("superseded", []).extend(outstanding)
            _write_json(journal, state)
    question = Path(subtask_dir) / "output" / "feishu-question.json"
    if question.exists():
        state = _read_json(question, {})
        if not state.get("confirmation"):
            superseded = _read_json(Path(subtask_dir) / "output" / "superseded-question.json", [])
            superseded.append(state)
            _write_json(Path(subtask_dir) / "output" / "superseded-question.json", superseded)
            question.unlink()


def restore(root, task_name, subtask_name=None, *, reason=""):
    group_dir = target_dir(root, task_name)
    guard_busy(group_dir, subtask_name)
    directory = _subtask_dir(group_dir, subtask_name) if subtask_name else group_dir
    was_cancelled = (directory / CANCELLED).exists()
    (directory / CANCELLED).unlink(missing_ok=True)
    (directory / ARCHIVED).unlink(missing_ok=True)
    if subtask_name:
        if was_cancelled:
            _supersede_unresolved_questions(directory)
        (directory / "blocked.json").unlink(missing_ok=True)  # 恢复后重新核验
    events.record(group_dir, "ticket_restored",
                  subtask=subtask_name, was_cancelled=was_cancelled, reason=reason)


def delete(root, task_name, *, confirm):
    """Permanently remove one task directory after an explicit confirmation.

    Only local files are removed; no dedup marker survives, so the original
    source mail (mailbox/server) can stage a fresh task when scanned again.
    """
    group_dir = target_dir(root, task_name)
    if (group_dir / "group.json").exists():
        subtasks = sorted((group_dir / "subtasks").glob("t*"))
        if len(subtasks) > 1:
            raise OpRefused("多票邮件仅支持整个父任务的永久删除")
    guard_busy(group_dir)
    key = _read_json(group_dir / "group.json", {}).get("key") or group_dir.name
    if confirm != key:
        raise OpRefused("永久删除需要二次确认：请输入任务键")
    shutil.rmtree(group_dir)


def is_cancelled(directory):
    return (Path(directory) / CANCELLED).exists()


def is_archived(directory):
    return (Path(directory) / ARCHIVED).exists()
