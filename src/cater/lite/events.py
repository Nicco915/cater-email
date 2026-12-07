"""Append-only per-ticket event records for the Lite dashboard timeline.

Events are written when work starts or a state changes (intake, processing,
verification, delivery, business questions, operator actions) so the timeline
reflects what actually happened instead of being inferred from the daemon's
end-of-cycle snapshot. Lines are appended with O_APPEND; readers tolerate a
partial last line from a crash mid-write.
"""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

EVENTS_FILE = "events.jsonl"


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def record(group_dir, event_type, **data):
    """Append one event line to ``<group_dir>/events.jsonl``."""
    path = Path(group_dir) / EVENTS_FILE
    line = json.dumps({"at": utc_now(), "type": event_type, **data},
                      ensure_ascii=False)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def read(group_dir):
    """Read all complete event lines, oldest first."""
    path = Path(group_dir) / EVENTS_FILE
    if not path.exists():
        return []
    events = []
    with open(path, encoding="utf-8") as handle:
        for raw in handle:
            raw = raw.strip()
            if not raw:
                continue
            try:
                events.append(json.loads(raw))
            except json.JSONDecodeError:
                continue  # 崩溃写入的残行，跳过
    return events
