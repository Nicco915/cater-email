"""Local drop-folder intake: stage files by content fingerprint, once.

Files dropped into the watched directory are grouped by stem (so a workbook
and its mail-body HTML land in one task) and copied into a task directory
named after their combined SHA-256. The state file records the fingerprint
of everything already staged, so rescans and restarts never create the same
task twice.
"""
import hashlib
import json
import shutil
from pathlib import Path

SUFFIXES = (".xlsx", ".xls", ".eml", ".html")
STATE_FILE = "local-state.json"


def stage_local(watch, root):
    """Stage new files from ``watch`` into ``root``/local-<sha> task dirs."""
    watch, root = Path(watch), Path(root)
    root.mkdir(parents=True, exist_ok=True)
    state_path = root / STATE_FILE
    state = (json.loads(state_path.read_text(encoding="utf-8"))
             if state_path.exists() else {"files": {}})
    groups = {}
    if watch.is_dir():
        for path in sorted(watch.iterdir()):
            if (path.is_file() and path.suffix.lower() in SUFFIXES
                    and not path.name.startswith((".", "~$"))):
                groups.setdefault(path.stem, []).append(path)
    staged = []
    for stem, paths in sorted(groups.items()):
        digests = sorted(hashlib.sha256(path.read_bytes()).hexdigest() for path in paths)
        fingerprint = hashlib.sha256("".join(digests).encode("ascii")).hexdigest()
        if fingerprint in state["files"]:
            continue
        directory = root / f"local-{fingerprint[:12]}"
        target_dir = directory / "input"
        target_dir.mkdir(parents=True, exist_ok=True)
        for path in paths:
            shutil.copyfile(path, target_dir / path.name)
        state["files"][fingerprint] = directory.name
        staged.append(directory)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return state


def pending_tasks(root):
    """Yield (task_dir, sources) for staged local tasks not yet done."""
    from .wakeup import ticket_wakeup

    root = Path(root)
    for directory in sorted(root.glob("local-*")):
        if not directory.is_dir() or (directory / "done.json").exists():
            continue
        if (directory / "blocked.json").exists() and not ticket_wakeup(directory):
            continue  # 核验拒绝已定格；明确更正、补件或恢复（ops.restore）才唤醒
        input_dir = directory / "input"
        if not input_dir.is_dir():
            continue  # 监视目录本身（root/local-input）也匹配 local-*，不是任务
        sources = sorted(path for path in input_dir.iterdir()
                         if path.suffix.lower() in SUFFIXES)
        if sources:
            yield directory, sources
