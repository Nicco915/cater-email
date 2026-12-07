"""Operator actions on Lite tasks: cancel, archive, restore, permanent delete.

The Lite daemon keeps executing tasks exactly as before; these helpers only
write small atomic state files that the executor honours (skipped processing,
paused merged delivery) plus an audit event. Rules (plan/lite/web-dashboard.md):

- cancel/archive/restore act on one subtask (or a whole single-ticket group);
- in-process or mid-send work is refused until the round finishes;
- cancel keeps all files and survives rescans and late answers;
- restore re-asks unresolved business questions under a NEW question number;
- permanent delete is only available for a whole parent mail group (never a
  subtask, never a Feishu/local directory), removes only that task's local
  files (the directory is the dedup record, so a re-scanned original can be
  staged again) and needs an explicit confirmation naming the task.

Concurrency: every state modification and every executor section that changes
task state (start processing, write results, deliver, delete) runs under a
cross-process task lock (``.task.lock``, flock/msvcrt). A web operation
either runs before the executor's section — the executor then sees the flag —
or fails fast with :class:`OpRefused` while the executor owns the task. The OS
releases the lock when a holder crashes, so an abnormal exit never wedges the
task. The busy-file checks in :func:`guard_busy` remain as a second layer.
"""
import json
import os
import re
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

from . import events

CANCELLED = "cancelled.json"
ARCHIVED = "archived.json"
LOCK_FILE = ".task.lock"
_PROCESSING = "processing.json"
_SUBTASK_NAME = re.compile(r"t[0-9]+")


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


@contextmanager
def task_lock(directory):
    """Exclusive, non-blocking, cross-process lock on one task directory.

    The executor holds this while it owns the task (processing, delivery,
    delete); operator actions take the same lock so the check-and-act race
    between the dashboard and the daemon cannot interleave. ``OSError`` from
    a contended lock is surfaced as :class:`OpRefused`.
    """
    path = Path(directory) / LOCK_FILE
    handle = open(path, "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:  # msvcrt.locking 至少要锁一个字节
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise OpRefused("该票正被守护进程处理，本轮结束后再操作") from exc
    try:
        yield
    finally:
        try:
            if sys.platform == "win32":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass  # 锁文件可能已随目录删除；句柄关闭即彻底释放
        handle.close()


def is_cancelled(directory):
    return (Path(directory) / CANCELLED).exists()


def is_archived(directory):
    return (Path(directory) / ARCHIVED).exists()


def operator_state(directory):
    """Operator flag of one task directory: 'cancelled', 'archived' or None."""
    if is_cancelled(directory):
        return "cancelled"
    if is_archived(directory):
        return "archived"
    return None


def _is_link(directory):
    """True for symlinks and (on Windows) junctions."""
    directory = Path(directory)
    if directory.is_symlink():
        return True
    resolved = directory.resolve()
    if sys.platform == "win32":  # 同一目录的大小写可能不同，统一比较
        return os.path.normcase(str(resolved)) != os.path.normcase(str(directory))
    return resolved != directory


def _classify(directory, task_name):
    """Strictly identify a Lite task directory; refuse anything else."""
    directory = Path(directory)
    if (directory / "group.json").is_file():
        return "mail"
    if task_name.startswith("om_") and (directory / "input").is_dir():
        return "feishu"
    if task_name.startswith("local-") and (directory / "input").is_dir():
        return "local"
    raise OpRefused(f"不是 Lite 任务目录：{task_name}")


def target_dir(root, task_name):
    """Resolve one Lite task directory under the root, refusing anything else.

    Rejects path traversal, staging (``.part``) directories, symlinks and
    junctions, and directories that are not Lite tasks — e.g. the
    ``local-input`` watch folder must never be cancellable or deletable.
    """
    task_name = str(task_name or "")
    if (not task_name or task_name in (".", "..")
            or "/" in task_name or "\\" in task_name
            or Path(task_name).name != task_name):
        raise OpRefused(f"非法任务名：{task_name}")
    root = Path(root).resolve()
    directory = root / task_name
    if task_name.endswith(".part") or not directory.is_dir() or _is_link(directory):
        raise OpRefused(f"任务不存在：{task_name}")
    _classify(directory, task_name)
    return directory


def _subtask_dir(group_dir, subtask_name):
    subtask_name = str(subtask_name or "")
    if not _SUBTASK_NAME.fullmatch(subtask_name):
        raise OpRefused(f"非法子票名：{subtask_name}")
    if not (Path(group_dir) / "group.json").is_file():
        raise OpRefused("该任务没有子票")
    directory = Path(group_dir) / "subtasks" / subtask_name
    if not directory.is_dir() or _is_link(directory):
        raise OpRefused(f"子票不存在：{subtask_name}")
    return directory


def guard_busy(group_dir, subtask_name=None):
    """Refuse operations while the executor owns (part of) this task.

    A subtask-scoped operation checks that subtask's processing marker plus
    any sending marker; a whole-task operation (restore, delete) refuses when
    ANY subtask is processing or a reply is mid-send.
    """
    group_dir = Path(group_dir)
    if subtask_name:
        markers = [group_dir / "subtasks" / subtask_name / _PROCESSING]
    else:
        markers = [group_dir / _PROCESSING,
                   *sorted((group_dir / "subtasks").glob(f"*/{_PROCESSING}"))]
    for marker in markers:
        if marker.exists():
            raise OpRefused("该票正在处理中，本轮结束后再操作")
    for receipts_path in (group_dir / "delivery.json", group_dir / "output" / "delivery.json"):
        if "sending" in _read_json(receipts_path, {}):
            raise OpRefused("合并回执正在发送，本轮结束后再操作")


def cancel(root, task_name, subtask_name=None, *, reason=""):
    group_dir = target_dir(root, task_name)
    with task_lock(group_dir):
        guard_busy(group_dir, subtask_name)
        directory = _subtask_dir(group_dir, subtask_name) if subtask_name else group_dir
        _write_json(directory / CANCELLED, {"by": "web", "reason": reason,
                                            "at": events.utc_now()})
        events.record(group_dir, "ticket_cancelled",
                      subtask=subtask_name, reason=reason)


def archive(root, task_name, subtask_name=None, *, reason=""):
    group_dir = target_dir(root, task_name)
    with task_lock(group_dir):
        guard_busy(group_dir, subtask_name)
        directory = _subtask_dir(group_dir, subtask_name) if subtask_name else group_dir
        _write_json(directory / ARCHIVED, {"by": "web", "reason": reason,
                                           "at": events.utc_now()})
        events.record(group_dir, "ticket_archived",
                      subtask=subtask_name, reason=reason)


def _supersede_unresolved_questions(task_directory):
    """Move unanswered business questions aside so a restore republishes them
    under a new question number; old answers then cannot revive the ticket."""
    journal = Path(task_directory) / "output" / "feishu-answers.json"
    if journal.exists():
        state = _read_json(journal, {"entries": []})
        outstanding = [entry for entry in state.get("entries", [])
                       if not entry.get("answer")]
        if outstanding:
            state["entries"] = [entry for entry in state.get("entries", [])
                                if entry.get("answer")]
            state.setdefault("superseded", []).extend(outstanding)
            _write_json(journal, state)
    question = Path(task_directory) / "output" / "feishu-question.json"
    if question.exists():
        state = _read_json(question, {})
        if not state.get("confirmation"):
            superseded = _read_json(Path(task_directory) / "output" / "superseded-question.json", [])
            superseded.append(state)
            _write_json(Path(task_directory) / "output" / "superseded-question.json", superseded)
            question.unlink()


def restore(root, task_name, subtask_name=None, *, reason=""):
    group_dir = target_dir(root, task_name)
    with task_lock(group_dir):
        guard_busy(group_dir, subtask_name)
        directory = _subtask_dir(group_dir, subtask_name) if subtask_name else group_dir
        was_cancelled = (directory / CANCELLED).exists()
        (directory / CANCELLED).unlink(missing_ok=True)
        (directory / ARCHIVED).unlink(missing_ok=True)
        if was_cancelled:
            # 取消后恢复：未决业务问题一律换新编号（含无子票的飞书/本地目录）
            _supersede_unresolved_questions(directory)
        (directory / "blocked.json").unlink(missing_ok=True)  # 恢复后重新核验
        events.record(group_dir, "ticket_restored",
                      subtask=subtask_name, was_cancelled=was_cancelled, reason=reason)


def delete(root, task_name, *, confirm, subtask_name=None):
    """Permanently remove one whole parent mail group after a confirmation.

    Only mail task groups can be permanently deleted — never a subtask and
    never a Feishu/local directory (those have no group.json). Only local
    files are removed; no dedup marker survives, so the original source mail
    can stage a fresh task when scanned again.
    """
    if subtask_name:
        raise OpRefused("永久删除仅限整个父邮件任务，子票不支持删除")
    group_dir = target_dir(root, task_name)
    if not (group_dir / "group.json").is_file():
        raise OpRefused("永久删除仅支持邮件任务组")
    with task_lock(group_dir):
        guard_busy(group_dir)
        key = _read_json(group_dir / "group.json", {}).get("key") or group_dir.name
        if confirm != key:
            raise OpRefused("永久删除需要二次确认：请输入任务键")
        shutil.rmtree(group_dir)
