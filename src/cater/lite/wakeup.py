"""Processing gating for Lite tickets: only tickets that can progress run.

A ticket enters the model (or recipe verification) only when local state
shows a wake condition: never attempted, interrupted mid-loop, a business
answer or correction landed, a difference got confirmed, an operator
restored it, or a scheduled technical retry came due. Everything else —
waiting on the group, muted no-progress loops, blocked, cancelled, archived
or done — is skipped without spending a model call or a group read.
"""
import json
from pathlib import Path

from . import ops

BUSINESS_ISSUES = {"INVOICE_DIFFERENCE", "AWAITING_ANSWER"}


def _read_json(path, default):
    path = Path(path)
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _entry_by_id(journal, question_id):
    for entry in _read_json(journal, {}).get("entries", []):
        if entry.get("question_id") == question_id:
            return entry
    return None


def _business_wait_resolved(output, question_id):
    """True when the parked business question can move forward."""
    entry = _entry_by_id(Path(output) / "feishu-answers.json", question_id)
    if entry is None:
        return True  # 问题已被换编号（如取消后恢复）：重跑以新编号发问
    if entry.get("correction_pending"):
        return True  # 明确更正到达：重新核验
    if entry.get("muted"):
        return False  # 反复无进展：停在原问题，等有效答复或人工恢复
    return bool(entry.get("answer"))


def ticket_wakeup(directory):
    """True when the ticket may make progress this cycle (local files only)."""
    directory = Path(directory)
    if (directory / "done.json").exists() or (directory / "blocked.json").exists():
        return False
    if ops.operator_state(directory):
        return False
    retry = _read_json(directory / "retry.json", None)
    if retry is not None:
        import time
        return time.time() >= retry.get("next_at", 0)
    output = directory / "output"
    state = _read_json(output / "agent-state.json", None)
    if state is None:
        # 无模型会话（如配方路径）：按票内问题记录判断是否仍在等待
        entries = _read_json(output / "feishu-answers.json", {}).get("entries", [])
        if any(entry.get("correction_pending") for entry in entries):
            return True
        if any(not entry.get("answer") or entry.get("muted") for entry in entries):
            return False  # 未答复或反复无进展：停在原问题
        question = _read_json(output / "feishu-question.json", {})
        if question:
            return bool(question.get("confirmation"))
        return True
    waiting = state.get("waiting")
    if not waiting:
        return True  # 中断在工具循环中：从落盘位置继续
    if waiting.get("kind") == "invoice_difference":
        return bool(_read_json(output / "feishu-question.json", {}).get("confirmation"))
    return _business_wait_resolved(output, waiting.get("question_id"))


def parked_result(directory):
    """The waiting document a gated ticket would report, derived from disk.

    Returns None for tickets that are not parked on a business wait (done,
    blocked, operator-flagged or retry-scheduled — callers report those).
    """
    directory = Path(directory)
    output = directory / "output"
    question = _read_json(output / "feishu-question.json", {})
    if question and not question.get("confirmation"):
        pending = question.get("pending") or {}
        return {"status": "waiting_input", "artifacts": [],
                "business_identity": pending.get("ticket"),
                "issues": [{"code": "INVOICE_DIFFERENCE",
                            "message": "等待发票差额确认"}]}
    for entry in _read_json(output / "feishu-answers.json", {}).get("entries", []):
        if entry.get("answer") and not entry.get("correction_pending"):
            continue
        note = "（多次答复未解决，已暂停群内提醒）" if entry.get("muted") else ""
        return {"status": "waiting_input", "artifacts": [], "business_identity": None,
                "issues": [{"code": "AWAITING_ANSWER",
                            "message": f"等待业务答复{note}：{entry.get('question', '')}"}]}
    return None
