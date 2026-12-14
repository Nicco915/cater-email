"""Operator actions on Lite tasks: cancel, archive, restore, permanent delete.

The Lite daemon keeps executing tasks exactly as before; these helpers only
write small atomic state files that the executor honours (skipped processing,
paused merged delivery) plus an audit event. Rules (plan/lite/web-dashboard.md):

- cancel/archive/restore act on one subtask (or a whole single-ticket group);
- a merged reply that is mid-send (or interrupted, pending verification) blocks
  operations until the daemon's recovery pass settles it;
- cancel keeps all files and survives rescans and late answers;
- restore re-asks unresolved business questions under a NEW question number,
  or archives the old conversation when ``reset_conversation=True``;
- permanent delete supports whole tasks (mail groups, Feishu, local and
  auto-archived tickets) with explicit confirmation, or ``batch_delete``
  (``confirm="DELETE"``) which pre-checks all locks/busy markers first;
  auto-archived tasks can also be moved back via ``archive.unarchive``;

Concurrency: every state modification and every executor section that changes
task state (start processing, write results, deliver, delete) runs under a
cross-process task lock addressed by task identity. The lock files live in a
separate ``<root>/.locks/<task-name>.lock`` directory — never inside the task
directory — so holding a lock cannot keep an open handle inside a tree being
deleted (Windows refuses to delete files that are still open), a failed lock
acquisition never recreates a deleted task directory, and leftover lock files
are not dedup records and never make a directory look like a task. The OS
releases the lock when a holder crashes, so an abnormal exit never wedges the
task.

``processing.json`` markers are display-only: a crash can leave one behind, so
operator actions must never be refused by a marker once they hold the real
lock — genuine concurrent processing is refused by the lock itself.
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
LOCKS_DIR = ".locks"
LOCK_SUFFIX = ".lock"
_PROCESSING = "processing.json"
_SUBTASK_NAME = re.compile(r"t[0-9]+")


class OpRefused(Exception):
    """The operation is rejected (backend protection or invalid target)."""


class BatchDeleteError(OpRefused):
    """Partial batch deletion: reports which tasks succeeded and which remain."""

    def __init__(self, deleted, pending):
        self.deleted = list(deleted)
        self.pending = dict(pending)
        done_text = "、".join(self.deleted) or "无"
        pending_text = "；".join(f"{name}（{reason}）" for name, reason in self.pending.items())
        super().__init__(f"批量删除部分完成——已删除：{done_text}；待处理：{pending_text}")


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


def lock_path(root, task_name):
    """Lock file for one task identity; lives outside the task directory."""
    return Path(root).resolve() / LOCKS_DIR / (task_name + LOCK_SUFFIX)


@contextmanager
def task_lock(root, task_name, *, blocking=False):
    """Exclusive, cross-process lock on one task identity.

    The executor holds this while it owns the task (processing, delivery,
    delete); operator actions take the same lock so the check-and-act race
    between the dashboard and the daemon cannot interleave. Non-blocking by
    default; ``blocking=True`` waits briefly for short shared-index writes.
    """
    task_name = str(task_name or "")
    if (not task_name or task_name in (".", "..")
            or "/" in task_name or "\\" in task_name or Path(task_name).name != task_name):
        raise OpRefused(f"非法任务名：{task_name}")
    path = lock_path(root, task_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:  # msvcrt.locking 至少要锁一个字节
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(),
                           msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(),
                        fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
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
            pass  # 锁文件清理失败不影响：句柄关闭即彻底释放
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
    ``local-input`` watch folder and the ``.locks`` directory must never be
    cancellable or deletable.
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
    """Refuse operations while a merged reply is mid-send or interrupted.

    Only the sending marker gates operations: it is written before the SMTP
    call and normally cleared right after, and when a crash leaves it behind
    the daemon's next cycle resolves it against the Sent folder (send-unknown
    recovery). ``processing.json`` markers are display-only and never refuse
    an operation — genuine concurrent processing is refused by the task lock,
    which the caller must already hold.
    """
    group_dir = Path(group_dir)
    for receipts_path in (group_dir / "delivery.json", group_dir / "output" / "delivery.json"):
        if "sending" in _read_json(receipts_path, {}):
            raise OpRefused("合并回执正在发送或发送中断待核验，本轮结束后再操作")


def cancel(root, task_name, subtask_name=None, *, reason=""):
    group_dir = target_dir(root, task_name)
    with task_lock(root, task_name):
        guard_busy(group_dir, subtask_name)
        directory = _subtask_dir(group_dir, subtask_name) if subtask_name else group_dir
        _write_json(directory / CANCELLED, {"by": "web", "reason": reason,
                                            "at": events.utc_now()})
        events.record(group_dir, "ticket_cancelled",
                      subtask=subtask_name, reason=reason)


def archive(root, task_name, subtask_name=None, *, reason=""):
    group_dir = target_dir(root, task_name)
    with task_lock(root, task_name):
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


def restore(root, task_name, subtask_name=None, *, reason="", reset_conversation=False):
    """Restore a cancelled/blocked ticket.

    Ordinary restore keeps the persisted conversation and its submission
    count. ``reset_conversation=True`` is an explicit post-fix rerun: it moves
    the old loop state and audit log into a fresh per-reset directory
    (``output/history/<utc-timestamp>/``) so every rerun stays traceable, and
    the next scan starts a fresh conversation with zero submissions while
    keeping confirmed business answers in ``feishu-answers.json`` untouched.
    """
    group_dir = target_dir(root, task_name)
    with task_lock(root, task_name):
        guard_busy(group_dir, subtask_name)
        directory = _subtask_dir(group_dir, subtask_name) if subtask_name else group_dir
        was_cancelled = (directory / CANCELLED).exists()
        (directory / CANCELLED).unlink(missing_ok=True)
        (directory / ARCHIVED).unlink(missing_ok=True)
        if was_cancelled or reset_conversation:
            # 取消恢复或修复后重跑：旧会话遗留的未决问题移入 superseded，
            # 避免已重置的会话仍被旧未答问题挡在门外
            _supersede_unresolved_questions(directory)
        if reset_conversation:
            output = directory / "output"
            if any((output / name).exists()
                   for name in ("agent-state.json", "conversation.json")):
                history = output / "history"
                stamp = events.utc_now().replace(":", "").replace("+00:00", "Z")
                target = history / stamp
                counter = 1
                while target.exists():
                    counter += 1
                    target = history / f"{stamp}-{counter}"
                target.mkdir(parents=True)
                for name in ("agent-state.json", "conversation.json"):
                    current = output / name
                    if current.exists():
                        current.rename(target / name)
                events.record(group_dir, "ticket_conversation_reset",
                              subtask=subtask_name, reason=reason,
                              history=str(target.relative_to(directory)))
        (directory / "blocked.json").unlink(missing_ok=True)  # 恢复后重新核验
        (directory / "retry.json").unlink(missing_ok=True)  # 退避计数一并清零
        (directory / _PROCESSING).unlink(missing_ok=True)  # 崩溃遗留的显示标记一并清掉
        events.record(group_dir, "ticket_restored",
                      subtask=subtask_name, was_cancelled=was_cancelled,
                      reset_conversation=reset_conversation, reason=reason)


def _delete_target_dir(root, task_name):
    """Resolve an active or auto-archived Lite task directory for deletion."""
    from . import archive as lite_archive

    archived = Path(root).resolve() / lite_archive.ARCHIVE_DIR / task_name
    marker = lite_archive._load_marker(root, task_name)
    if marker is not None:
        if marker.get("op", "archive") != "delete" or marker.get("task") != task_name:
            raise OpRefused(f"该任务存在其他未完成操作：{task_name}")
        # A retry may only complete the archived operation, even if a new
        # active task has since appeared under the same name.
        return archived
    if lite_archive._marker_path(root, task_name).exists():
        raise OpRefused(f"无法读取任务操作记录：{task_name}")
    try:
        return target_dir(root, task_name)
    except OpRefused:
        if not task_name.endswith(".part") and archived.is_dir() and not _is_link(archived):
            _classify(archived, task_name)
            return archived
        raise


def batch_delete(root, task_names, *, confirm="DELETE"):
    """Permanently delete multiple whole tasks (mail, Feishu, local, archived).

    Requires ``confirm == "DELETE"``. Acquires all task locks in sorted order
    and checks every task is idle before deleting anything: if any task is
    busy or invalid, the whole batch is refused without partial deletion.
    Auto-archived tasks journal their index entry before deletion; partial
    failures distinguish locked files from pending index cleanup.
    """
    from contextlib import ExitStack
    from . import archive as lite_archive

    names = sorted(set(str(name or "") for name in task_names))
    if not names or any(not name for name in names):
        raise OpRefused("批量删除需要至少一个有效任务")
    if confirm != "DELETE":
        raise OpRefused("批量永久删除需输入 DELETE 二次确认")
    targets = []
    with ExitStack() as stack:
        for name in names:
            if _SUBTASK_NAME.fullmatch(name):
                raise OpRefused("永久删除仅限整个任务，子票不支持删除")
            stack.enter_context(task_lock(root, name))
            directory = _delete_target_dir(root, name)
            if directory.is_dir():
                guard_busy(directory)
            targets.append((name, directory))
        deleted, pending = [], {}
        for name, directory in targets:
            archived = directory.parent.name == lite_archive.ARCHIVE_DIR
            try:
                if archived:
                    marker = lite_archive.begin_index_removal(root, name, op="delete")
                    lite_archive._delete_locked(root, name, marker)
                elif directory.is_dir():
                    shutil.rmtree(directory)
            except OpRefused as exc:
                pending[name] = str(exc)
                continue
            except OSError as exc:
                if archived and not directory.is_dir():
                    pending[name] = f"文件已删、索引待清理（{exc}）"
                else:
                    pending[name] = f"文件未删完（{exc}）"
                continue
            deleted.append(name)
        if pending:
            raise BatchDeleteError(deleted, pending)
    return deleted


def delete(root, task_name, *, confirm, subtask_name=None):
    """Permanently remove one whole task (mail group, Feishu, local or archived).

    Only local files are removed; no dedup marker survives, so the original
    source mail or Feishu message can stage a fresh task when scanned again.
    Requires ``confirm == "DELETE"`` for non-mail or auto-archived tasks, and
    the task key (or ``DELETE``) for a single active mail group. Auto-archived
    tasks journal their index entry first so a failed index cleanup can be
    retried or settled by ``resume_interrupted``.
    """
    if subtask_name:
        raise OpRefused("永久删除仅限整个任务，子票不支持删除")
    with task_lock(root, task_name):
        group_dir = _delete_target_dir(root, task_name)
        if group_dir.is_dir():
            guard_busy(group_dir)
        key = _read_json(group_dir / "group.json", {}).get("key") or task_name
        if confirm not in (key, "DELETE"):
            raise OpRefused("永久删除需要二次确认：请输入任务键或 DELETE")
        from . import archive as lite_archive
        if group_dir.parent.name == lite_archive.ARCHIVE_DIR:
            marker = lite_archive.begin_index_removal(root, task_name, op="delete")
            lite_archive._delete_locked(root, task_name, marker)
        elif group_dir.is_dir():
            shutil.rmtree(group_dir)
