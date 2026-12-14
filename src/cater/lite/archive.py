"""Auto-archive of delivered Lite tasks: out of the active area, recoverably.

A delivered task directory (Feishu ticket, local ticket or a whole mail
group) moves into ``<root>/archive/<task-name>/`` — originals, standards,
workbooks, the model conversation, business answers, receipts and the
per-ticket event log all travel with the directory. A compact append-only
index (``archive/index.jsonl``) supports lookup by task key, ticket number
and source id, and answers "was this source already handled" without
loading the archive into every scan.

Every move runs under the task's cross-process lock and journals an
inflight marker first: a crash between the marker, the rename and the
index append is rolled forward by :func:`resume_interrupted` on the next
scan. Archiving never creates a second active task and never changes a
delivery outcome.
"""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from . import ops

ARCHIVE_DIR = "archive"
INFLIGHT_DIR = "_inflight"
INDEX_FILE = "index.jsonl"
KEYS_DIR = "keys"
RECENT_FILE = "recent.json"
RECENT_LIMIT = 50


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _read_index(root):
    """All compact index entries; tolerates a partial last line from a crash."""
    path = Path(root) / ARCHIVE_DIR / INDEX_FILE
    if not path.exists():
        return []
    entries = []
    with open(path, encoding="utf-8") as handle:
        for raw in handle:
            raw = raw.strip()
            if not raw:
                continue
            try:
                entries.append(json.loads(raw))
            except json.JSONDecodeError:
                continue
    return entries


def _key_path(root, kind, value):
    digest = hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:32]
    return Path(root) / ARCHIVE_DIR / KEYS_DIR / kind / f"{digest}.json"


def _write_keys(root, entry):
    """Persist O(1) point-lookup keys for task key, source id and ticket numbers."""
    pairs = [("task", entry["task"])]
    if entry.get("source_id"):
        pairs.append(("source", entry["source_id"]))
    pairs.extend(("ticket", ticket) for ticket in entry.get("tickets") or [])
    for kind, value in pairs:
        _write_json(_key_path(root, kind, value), {"key": value, "entry": entry})


def _read_key(root, kind, value):
    path = _key_path(root, kind, value)
    if not path.is_file():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if record.get("key") != str(value):
        return None  # 哈希撞桶保护：回退全量索引核对
    return record.get("entry")


def _key_owner_for_cleanup(root, kind, value):
    """Strict ownership lookup for index cleanup: raises OSError on read failure."""
    path = _key_path(root, kind, value)
    if not path.is_file():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    if record.get("key") != str(value):
        return None
    return (record.get("entry") or {}).get("task")


def _matches(entry, *, task, ticket, source_id):
    if task and entry.get("task") != task:
        return False
    if ticket and ticket not in (entry.get("tickets") or []):
        return False
    if source_id and entry.get("source_id") != source_id:
        return False
    return True


def find(root, *, task=None, ticket=None, source_id=None):
    """Look up archived tasks by task key, ticket number or source id.

    Point lookups hit ``archive/keys/<kind>/<sha256>.json`` directly, so scan
    cost stays O(1) regardless of how many tasks have been archived. Archives
    written before keyed lookup fall back to the append-only log once.
    """
    probes = []
    if task:
        probes.append(("task", task))
    if ticket:
        probes.append(("ticket", ticket))
    if source_id:
        probes.append(("source", source_id))
    if not probes:
        return _read_index(root)
    found = {}
    needs_log_fallback = False
    for kind, value in probes:
        entry = _read_key(root, kind, value)
        if entry is None:
            needs_log_fallback = True
        elif _matches(entry, task=task, ticket=ticket, source_id=source_id):
            found[entry["task"]] = entry
    if needs_log_fallback:
        for entry in _read_index(root):
            if _matches(entry, task=task, ticket=ticket, source_id=source_id):
                found[entry["task"]] = entry
    return list(found.values())


def is_archived(root, task_name):
    """True when this task identity was already archived (dedup on re-intake)."""
    return bool(find(root, task=task_name))


def _index_lock(root):
    """Serialize all writes to shared archive index/recent/keys across tasks.

    Lock order is always task lock -> archive-index lock; this helper never
    acquires a task lock, so concurrent archive/unarchive/delete cannot lose
    index updates.
    """
    return ops.task_lock(root, "archive-index", blocking=True)


def _append_index(root, entry):
    with _index_lock(root):
        path = Path(root) / ARCHIVE_DIR / INDEX_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:  # O_APPEND 单行原子追加
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        _write_keys(root, entry)
        recent_path = Path(root) / ARCHIVE_DIR / RECENT_FILE
        items = [item for item in _recent_unlocked(root) if item.get("task") != entry["task"]]
        items.append(entry)
        _write_json(recent_path, items[-RECENT_LIMIT:])


def _recent_unlocked(root, *, limit=RECENT_LIMIT, query=None):
    root = Path(root)
    if query:
        needle = query.casefold()
        return [entry for entry in _read_index(root)
                if needle in json.dumps(entry, ensure_ascii=False).casefold()]
    path = root / ARCHIVE_DIR / RECENT_FILE
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))[-limit:]
        except (OSError, json.JSONDecodeError):
            pass
    entries = _read_index(root)[-limit:]
    if entries:
        _write_json(path, entries)
        for entry in entries:
            _write_keys(root, entry)
    return entries


def recent(root, *, limit=RECENT_LIMIT, query=None):
    """Bounded recent list for the dashboard home page; full scan only on query."""
    if query:
        return _recent_unlocked(root, limit=limit, query=query)
    with _index_lock(root):
        return _recent_unlocked(root, limit=limit)


def _archive_locked(root, task_name, summary):
    """The move itself; the caller holds the task lock.

    Order: inflight marker -> archive event in the ticket log -> atomic
    same-volume rename -> index append -> marker removal. Any interruption
    leaves enough on disk to roll forward.
    """
    root = Path(root)
    archive = root / ARCHIVE_DIR
    inflight = archive / INFLIGHT_DIR
    marker_path = inflight / f"{task_name}.json"
    source = root / task_name
    target = archive / task_name
    if marker_path.exists():
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        if marker.get("op", "archive") != "archive" or marker.get("task") != task_name:
            raise ops.OpRefused(f"该任务存在其他未完成操作：{task_name}")
    else:
        marker = {"task": task_name, "location": f"{ARCHIVE_DIR}/{task_name}",
                  **summary, "archived_at": _utc_now()}
        _write_json(marker_path, marker)
    if source.exists() and not marker.get("event_recorded"):
        from . import events
        events.record(source, "task_auto_archived", location=marker["location"])
        marker["event_recorded"] = True
        _write_json(marker_path, marker)
    if source.exists():
        if target.exists():
            raise ops.OpRefused(
                f"归档目标已存在：{task_name}，保留标记待人工核对")
        source.rename(target)  # 同卷原子移动
    if not target.exists():
        raise ops.OpRefused(f"归档源与目标都不存在：{task_name}，待人工核对")
    if not find(root, task=task_name):  # 中断重试不重复入账
        entry = {key: marker.get(key) for key in
                 ("task", "kind", "tickets", "source_id", "subject",
                  "location", "archived_at")}
        _append_index(root, entry)
    marker_path.unlink(missing_ok=True)
    return target


def archive_task(root, task_name, summary):
    """Archive one delivered task under its own lock."""
    with ops.task_lock(root, task_name):
        return _archive_locked(Path(root), task_name, summary)


def archive_locked(root, task_name, summary):
    """Same move for callers already holding the task lock (mail groups)."""
    return _archive_locked(Path(root), task_name, summary)


def _marker_path(root, task_name):
    return Path(root) / ARCHIVE_DIR / INFLIGHT_DIR / f"{task_name}.json"


def _load_marker(root, task_name):
    path = _marker_path(root, task_name)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _task_identity(directory):
    """Stable identity of an archived directory for safe delete verification."""
    directory = Path(directory)
    done = directory / "done.json"
    if done.is_file():
        try:
            identity = json.loads(done.read_text(encoding="utf-8")).get("business_identity")
            if identity:
                return f"ticket:{identity}"
        except (OSError, json.JSONDecodeError):
            pass
    group = directory / "group.json"
    if group.is_file():
        try:
            data = json.loads(group.read_text(encoding="utf-8"))
            return f"mail:{data.get('message_id') or data.get('key')}"
        except (OSError, json.JSONDecodeError):
            pass
    return None


def begin_index_removal(root, task_name, *, op, reason=None):
    """Persist the index entry BEFORE moving/deleting an archived directory.

    Caller must hold ``ops.task_lock(root, task_name)``. Returns the original
    operation and index entry, even if the main index row was already removed.
    """
    existing = _load_marker(root, task_name)
    if existing is not None:
        if existing.get("op", "archive") != op or existing.get("task") != task_name:
            raise ops.OpRefused(f"该任务存在其他未完成操作：{task_name}")
        return existing
    if _marker_path(root, task_name).exists():
        raise ops.OpRefused(f"无法读取任务操作记录：{task_name}")
    found = find(root, task=task_name)
    entry = found[0] if found else {"task": task_name, "kind": None,
                                    "tickets": [], "source_id": None}
    target = Path(root) / ARCHIVE_DIR / task_name
    marker = {"op": op, "task": task_name, "entry": entry,
              "identity": _task_identity(target),
              "created_at": _utc_now()}
    if op == "delete":
        marker["directory_id"] = _directory_id(target)
    if reason is not None:
        marker["reason"] = reason
    _write_json(_marker_path(root, task_name), marker)
    return marker


def finish_index_removal(root, task_name, entry):
    """Clean all index structures from the saved entry, then clear the marker."""
    _remove_from_index(root, entry)
    _marker_path(root, task_name).unlink(missing_ok=True)


def _directory_id(target):
    metadata = target.stat()
    return [metadata.st_dev, metadata.st_ino]


def _delete_locked(root, task_name, marker):
    """Delete an archived directory only when its identity matches the marker."""
    import shutil

    target = Path(root).resolve() / ARCHIVE_DIR / task_name
    if marker.get("op") != "delete" or marker.get("task") != task_name:
        raise ops.OpRefused(f"删除操作记录与任务不符：{task_name}")
    try:
        target.lstat()
    except FileNotFoundError:
        pass  # Directory removal completed before this retry.
    else:
        if not target.is_dir() or ops._is_link(target):
            raise ops.OpRefused(f"删除目标目录异常：{task_name}")
        expected = marker.get("identity")
        current = _task_identity(target)
        directory_id = marker.get("directory_id")
        if directory_id is None:
            # Older markers only have a business identity.
            matches = bool(expected and expected == current)
        else:
            matches = directory_id == _directory_id(target) and (
                not expected or not current or expected == current)
        if not matches:
            raise ops.OpRefused(f"无法确认待删除目录仍为原任务：{task_name}")
        shutil.rmtree(target)
    finish_index_removal(root, task_name, marker["entry"])


def resume_interrupted(root):
    """Roll forward pending archive/unarchive/delete markers only.

    Lists marker names outside the lock and re-reads each marker inside the
    task lock, so a completed operation followed by a same-name new task is
    never deleted from a stale marker. Retryable OSErrors on one item keep
    its marker and never block remaining items or intake scans.
    """
    root = Path(root)
    inflight = root / ARCHIVE_DIR / INFLIGHT_DIR
    if not inflight.is_dir():
        return []
    resumed = []
    for marker_path in sorted(inflight.glob("*.json")):
        task_name = marker_path.stem
        try:
            with ops.task_lock(root, task_name):
                marker = _load_marker(root, task_name)  # 锁内重读，已完成则跳过
                if not marker or marker.get("task") != task_name:
                    continue
                op = marker.get("op", "archive")
                if op == "archive":
                    _archive_locked(root, task_name, marker)
                    resumed.append((task_name, "archived"))
                elif op == "unarchive":
                    _unarchive_locked(root, task_name, marker)
                    resumed.append((task_name, "unarchived"))
                elif op == "delete":
                    _delete_locked(root, task_name, marker)
                    resumed.append((task_name, "deleted"))
        except ops.OpRefused:
            resumed.append((task_name, "conflict"))  # 保留标记，人工核对
        except OSError as exc:
            # 单票文件占用/读写失败：保留待办，不阻断后续待办与正常扫描
            resumed.append((task_name, f"retry_later: {exc}"))
    return resumed


def _remove_from_index(root, entry):
    """Remove a saved index entry from index.jsonl, recent.json and keys/.

    Key files are only unlinked when they still belong to this task, so a
    newer ticket reusing a source/ticket id is never unindexed.
    """
    task_name = entry["task"]
    with _index_lock(root):
        root = Path(root)
        entries = _read_index(root)
        kept = [item for item in entries if item.get("task") != task_name]
        index_path = root / ARCHIVE_DIR / INDEX_FILE
        if len(kept) != len(entries) or index_path.exists():
            temporary = index_path.with_suffix(".tmp")
            temporary.write_text(
                "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in kept),
                encoding="utf-8")
            temporary.replace(index_path)
        recent_path = root / ARCHIVE_DIR / RECENT_FILE
        if recent_path.is_file():
            _write_json(recent_path, [item for item in _recent_unlocked(root)
                                      if item.get("task") != task_name])
        pairs = [("task", task_name)]
        if entry.get("source_id"):
            pairs.append(("source", entry["source_id"]))
        pairs.extend(("ticket", ticket) for ticket in entry.get("tickets") or [])
        for kind, value in pairs:
            owner = _key_owner_for_cleanup(root, kind, value)
            if owner == task_name:
                _key_path(root, kind, value).unlink(missing_ok=True)


def _unarchive_locked(root, task_name, marker):
    from . import events

    root = Path(root)
    source = root / ARCHIVE_DIR / task_name
    target = root / task_name
    if source.exists():
        if target.exists():
            raise ops.OpRefused(f"活跃区已存在同名任务：{task_name}，请先人工核对")
        _write_json(source / ops.ARCHIVED, {"by": "ops",
                                            "reason": marker.get("reason") or "取消自动归档",
                                            "at": _utc_now()})
        source.rename(target)
    if not target.is_dir() or not ops.is_archived(target):
        raise ops.OpRefused(f"取消归档目标状态异常：{task_name}，待人工核对")
    finish_index_removal(root, task_name, marker["entry"])
    events.record(target, "task_unarchived",
                  from_location=f"{ARCHIVE_DIR}/{task_name}")
    return target


def unarchive(root, task_name, *, reason="取消自动归档"):
    """Move an auto-archived task back to the active area as manually archived.

    Journals a pending ``unarchive`` record (including the index entry)
    before moving anything, so a failure in any index stage is completed by
    a retry or by ``resume_interrupted``.
    """
    root = Path(root)
    with ops.task_lock(root, task_name):
        marker = _load_marker(root, task_name)
        if marker is None:
            if (root / task_name).exists():
                raise ops.OpRefused(f"活跃区已存在同名任务：{task_name}，请先人工核对")
            if not (root / ARCHIVE_DIR / task_name).is_dir():
                raise ops.OpRefused(f"未找到已归档任务：{task_name}")
            marker = begin_index_removal(root, task_name, op="unarchive", reason=reason)
        elif marker.get("op") != "unarchive":
            raise ops.OpRefused(f"该任务存在未完成的 {marker.get('op')} 操作，请先恢复收尾")
        return _unarchive_locked(root, task_name, marker)


def _is_archive_conflict(source):
    """Refuse to move out if a staging/inflight conflict marker exists."""
    return (Path(source).parent / INFLIGHT_DIR / f"{Path(source).name}.json").exists()


def archive_delivered(root, directory, *, kind):
    """Archive a done Feishu/local ticket directory; None when not delivered.

    Idempotent: safe to call every cycle for a done ticket that failed to
    move earlier. The summary is rebuilt from the ticket's done.json.
    """
    root = Path(root)
    directory = Path(directory)
    done = directory / "done.json"
    if (not done.exists() or is_archived(root, directory.name)
            or ops.is_archived(directory)):
        return None
    try:
        result = json.loads(done.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if result.get("status") != "ready":
        return None
    tickets = [result["business_identity"]] if result.get("business_identity") else []
    summary = {"kind": kind, "tickets": tickets, "source_id": directory.name}
    try:
        return archive_task(root, directory.name, summary)
    except ops.OpRefused as exc:
        # 归档冲突（目标已存在等）：票留在活跃区，标记保留待人工核对
        from . import events
        events.record(directory, "auto_archive_refused", reason=str(exc))
        return None
