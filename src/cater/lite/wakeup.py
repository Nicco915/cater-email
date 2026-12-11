"""Processing gating for Lite tickets: only tickets that can progress run.

A ticket enters the model (or recipe verification) only when local state
shows a wake condition: never attempted, interrupted mid-loop, a business
answer or correction landed, a difference got confirmed, an operator
restored it, or a scheduled technical retry came due. Everything else —
waiting on the group, muted no-progress loops, blocked, cancelled, archived
or done — is skipped without spending a model call or a group read.
"""
import json
import time
from pathlib import Path

from . import ops

BUSINESS_ISSUES = {"INVOICE_DIFFERENCE", "AWAITING_ANSWER"}
RETRY_FILE = "retry.json"
RETRY_DELAYS = (60, 300, 900)  # 逐步拉长：第 1/2/3 次额外重试的间隔（秒）
RETRY_MAX_EXTRA = 3  # 首次失败之外最多额外自动重试三次
TECHNICAL_ISSUES = {"RETRY_SCHEDULED"}
SEND_PENDING_ISSUES = {"SEND_UNKNOWN", "SEND_DISABLED"}
OPERATOR_ISSUES = {"PARTIALLY_CANCELLED"}
PARKED_ISSUES = BUSINESS_ISSUES | TECHNICAL_ISSUES | SEND_PENDING_ISSUES | OPERATOR_ISSUES


def is_deterministic_failure(result):
    """True when a normally-returned failure must freeze instead of rerunning.

    Deterministic verification/data failures returned as a result dict (rather
    than raised as StandardRejected/AgentStalled) must stop the ticket just
    the same: only business waits, scheduled technical retries and send-pending
    holds remain active without freezing.
    """
    if result.get("status") in ("ready", "cancelled", "archived"):
        return False
    codes = {str(issue.get("code")) for issue in result.get("issues", [])}
    if "RETRY_EXHAUSTED" in codes:
        return True
    return bool(codes) and not codes <= PARKED_ISSUES


def freeze_result(result):
    """Normalize a deterministic failure to the frozen ``blocked`` status."""
    if is_deterministic_failure(result):
        return {**result, "status": "blocked"}
    return result


def _read_json(path, default):
    path = Path(path)
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path, data):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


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


def note_failure(directory, message, *, now=None):
    """Record one transient failure and return the ticket's parked result.

    Intervals grow per attempt and persist across restarts; during the wait
    the group gets no reminders. After the extra retries are exhausted the
    ticket freezes as needing a human (caller stores the blocked result).
    """
    now = time.time() if now is None else now
    directory = Path(directory)
    state = _read_json(directory / RETRY_FILE, {})
    attempts = int(state.get("attempts", 0)) + 1
    if attempts > RETRY_MAX_EXTRA:
        _write_json(directory / RETRY_FILE,
                    {"attempts": attempts, "last_error": message, "at": now})
        return {"status": "blocked", "artifacts": [],
                "issues": [{"code": "RETRY_EXHAUSTED",
                            "message": f"连续临时失败 {attempts} 次，需人工处理：{message}"}]}
    delay = RETRY_DELAYS[min(attempts - 1, len(RETRY_DELAYS) - 1)]
    _write_json(directory / RETRY_FILE,
                {"attempts": attempts, "next_at": now + delay,
                 "last_error": message, "at": now})
    return {"status": "waiting_input", "artifacts": [],
            "issues": [{"code": "RETRY_SCHEDULED",
                        "message": f"临时失败，{delay} 秒后第 {attempts} 次额外重试：{message}"}]}


def clear_retry(directory):
    """A definitive outcome (ready, business wait, frozen) ends the backoff."""
    (Path(directory) / RETRY_FILE).unlink(missing_ok=True)


def retry_state(directory):
    """The persisted backoff record, or None."""
    return _read_json(Path(directory) / RETRY_FILE, None)


def _correction_pending(directory):
    entries = _read_json(Path(directory) / "output" / "feishu-answers.json",
                         {}).get("entries", [])
    return any(entry.get("correction_pending") for entry in entries)


def ticket_wakeup(directory):
    """True when the ticket may make progress this cycle (local files only)."""
    directory = Path(directory)
    if (directory / "done.json").exists():
        return False
    if (directory / "blocked.json").exists():
        # 确定性停票：普通重扫不复活；有效补件（解冻时已移走 blocked）、
        # 人工恢复（ops.restore 清除）与明确更正可以唤醒
        return _correction_pending(directory)
    if ops.operator_state(directory):
        return False
    retry = _read_json(directory / RETRY_FILE, None)
    if retry is not None:
        if int(retry.get("attempts", 0)) > RETRY_MAX_EXTRA:
            return False  # 重试耗尽：需人工处理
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
        question = _read_json(output / "feishu-question.json", None)
        if question is None:
            return True  # 差额确认已被换编号（如取消后恢复）：重跑以新编号发问
        return bool(question.get("confirmation"))
    return _business_wait_resolved(output, waiting.get("question_id"))


def parked_result(directory):
    """The waiting document a gated ticket would report, derived from disk.

    Returns None for tickets that are not parked on a business or technical
    wait: done, blocked, operator-flagged (their state files speak for
    themselves) or retry-exhausted.
    """
    directory = Path(directory)
    if ((directory / "done.json").exists() or (directory / "blocked.json").exists()
            or ops.operator_state(directory)):
        return None
    retry = _read_json(directory / RETRY_FILE, None)
    if retry is not None and int(retry.get("attempts", 0)) <= RETRY_MAX_EXTRA:
        return {"status": "waiting_input", "artifacts": [], "business_identity": None,
                "issues": [{"code": "RETRY_SCHEDULED",
                            "message": f"技术重试待到期（第 {retry.get('attempts')} 次）："
                                       f"{retry.get('last_error', '')}"}]}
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
