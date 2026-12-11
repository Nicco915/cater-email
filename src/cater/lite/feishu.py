"""Feishu transport, per-ticket question journals and intake matching.

Questions, answers, corrections and the invoice-difference confirmation all
live in the ticket's own directory; the group is only the transport."""
import json
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from uuid import uuid4


CURSOR_FILE = "feishu-cursor.json"
CURSOR_OVERLAP_SECONDS = 300  # 读取窗口短重叠，配合消息 ID 去重
CURSOR_SEEN_LIMIT = 500


def _message_seconds(message):
    """Message create_time in seconds (Feishu reports milliseconds)."""
    try:
        value = int(str(message.get("create_time") or 0))
    except ValueError:
        return 0
    return value // 1000 if value > 10**11 else value


def poll_group(client, root, *, since_fallback=None):
    """One incremental group read. Returns (messages, commit).

    The cursor only advances when the caller runs commit() — after replies
    have been journaled and new tasks staged — so a crash mid-cycle re-reads
    the short overlap and dedups by message id. The first poll seeds from
    ``since_fallback`` (the daemon's intake window) or the oldest open
    question, so restarts and reconnects never miss and never re-ingest.
    """
    root = Path(root)
    cursor = _read_journal(root / CURSOR_FILE)
    if cursor.get("chat_id") != client.chat_id:
        seed = since_fallback
        if seed is None:
            starts = [entry.get("start_time", 0) for path in _journal_paths(root)
                      for entry in _read_journal(path).get("entries", [])]
            seed = min(starts) if starts else 0
        cursor = {"chat_id": client.chat_id, "last_time": int(seed or 0), "seen": []}
    seen = set(cursor.get("seen") or [])
    start = max(0, int(cursor.get("last_time") or 0) - CURSOR_OVERLAP_SECONDS)
    latest = int(cursor.get("last_time") or 0)
    messages = []
    for message in client.history(start):
        message_id = message.get("message_id")
        if (not message_id or message_id in seen or message.get("deleted")
                or message.get("chat_id") != client.chat_id):
            continue
        messages.append(message)
        seen.add(message_id)
        latest = max(latest, _message_seconds(message))

    def commit():
        state = {"chat_id": client.chat_id, "last_time": latest,
                 "seen": list(seen)[-CURSOR_SEEN_LIMIT:]}
        _write_journal(root / CURSOR_FILE, state)

    return messages, commit


def _journal_paths(root):
    root = Path(root)
    yield from root.glob("*/output/feishu-answers.json")
    yield from root.glob("mail-*/subtasks/*/output/feishu-answers.json")


def _question_paths(root):
    root = Path(root)
    yield from root.glob("*/output/feishu-question.json")
    yield from root.glob("mail-*/subtasks/*/output/feishu-question.json")


def distribute_replies(client, root, messages):
    """Write one batch of group messages into per-ticket records.

    Business answers and corrections land in each ticket's own journal,
    difference confirmations in its confirmation file; intake commands are
    handled separately from the same batch. Tickets never read the group for
    each other, and a slow ticket cannot delay another ticket's answer
    being journaled.
    """
    for path in _journal_paths(root):
        state = _read_journal(path)
        if apply_replies(state, messages, chat_id=client.chat_id):
            _write_journal(path, state)
    for path in _question_paths(root):
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if state.get("confirmation") or state.get("chat_id") != client.chat_id:
            continue
        event = difference_confirmation(iter(messages), chat_id=client.chat_id,
                                        question_id=state["question_id"],
                                        message_id=state.get("message_id"),
                                        pending=state["pending"])
        if event:
            state["confirmation"] = event
            _write_journal(path, state)


class AwaitingAnswer(Exception):
    """A per-ticket business question was published but is not answered yet.

    ``question_id`` names the journal entry the ticket is parked on, so the
    persisted loop state can point at the exact wait condition.
    """

    def __init__(self, message, *, question_id=None):
        super().__init__(message)
        self.question_id = question_id


class Feishu:
    def __init__(self, app_id, secret, chat_id):
        if not app_id or not secret or not chat_id.startswith("oc_"):
            raise ValueError("配置飞书应用凭据和测试群 chat_id")
        self.chat_id = chat_id
        self.token = self._request("/auth/v3/tenant_access_token/internal",
                                   {"app_id": app_id, "app_secret": secret})["tenant_access_token"]

    def _request(self, path, body=None, *, content_type="application/json"):
        headers = {"Content-Type": content_type}
        if getattr(self, "token", None):
            headers["Authorization"] = f"Bearer {self.token}"
        if isinstance(body, dict):
            body = json.dumps(body, ensure_ascii=False).encode()
        request = Request("https://open.feishu.cn/open-apis" + path, data=body, headers=headers)
        try:
            with urlopen(request, timeout=30) as response:
                payload = json.load(response)
        except HTTPError as exc:
            try:
                with exc:
                    payload = json.load(exc)
            except (ValueError, UnicodeError):
                raise RuntimeError(f"飞书 HTTP {exc.code}") from exc
        if payload["code"] != 0:
            raise RuntimeError(f"飞书 API {payload['code']}: {payload.get('msg', '')}")
        return payload

    def send(self, kind, content, *, request_id=None):
        body = dict(receive_id=self.chat_id, msg_type=kind,
                    content=json.dumps(content, ensure_ascii=False))
        if request_id:
            body["uuid"] = request_id
        return self._request("/im/v1/messages?receive_id_type=chat_id", body)["data"]["message_id"]

    def send_file(self, path, *, request_id=None):
        path = Path(path)
        boundary = uuid4().hex
        filename = path.name.replace('"', "_").replace("\r", "_").replace("\n", "_")
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file_type"\r\n\r\nstream\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="file_name"\r\n\r\n{filename}\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            'Content-Type: application/octet-stream\r\n\r\n'
        ).encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        key = self._request("/im/v1/files", body,
                            content_type=f"multipart/form-data; boundary={boundary}")["data"]["file_key"]
        return self.send("file", {"file_key": key}, request_id=request_id)

    def download_attachment(self, message_id, file_key):
        path = f"/im/v1/messages/{quote(message_id, safe='')}/resources/{quote(file_key, safe='')}"
        request = Request("https://open.feishu.cn/open-apis" + path + "?type=file",
                          headers={"Authorization": f"Bearer {self.token}"})
        try:
            with urlopen(request, timeout=30) as response:
                return response.read()
        except HTTPError as exc:
            try:
                with exc:
                    payload = json.load(exc)
            except ValueError:
                raise RuntimeError(f"飞书下载 HTTP {exc.code}") from exc
            raise RuntimeError(f"飞书下载 {payload.get('code')}: {payload.get('msg', '')}") from exc

    def history(self, start_time):
        query = dict(container_id_type="chat", container_id=self.chat_id,
                     start_time=start_time, sort_type="ByCreateTimeAsc", page_size=50)
        while True:
            data = self._request("/im/v1/messages?" + urlencode(query))["data"]
            yield from data.get("items", [])
            if not data.get("has_more"):
                break
            query["page_token"] = data["page_token"]

    def get_message(self, message_id):
        """One message by id, or None (e.g. deleted or outside permissions)."""
        path = f"/im/v1/messages/{quote(message_id, safe='')}"
        items = self._request(path)["data"].get("items", [])
        return items[0] if items else None


def difference_question(pending, question_id):
    return (f"【{question_id} | {pending['ticket']}】请确认按最终单价申报。\n"
            f"明细合计 {pending['currency']} {pending['final_total']}，"
            f"发票总额 {pending['currency']} {pending['invoice_total']}，"
            f"差额 {pending['currency']} {pending['difference']}。\n"
            f"请引用本消息回复“确认”，或发送“{question_id} 确认”。")


def _user_reply(message, chat_id):
    """Return the mention-stripped text of a user text message, or None."""
    if (message.get("chat_id") != chat_id or message.get("deleted")
            or message.get("msg_type") != "text"
            or message.get("sender", {}).get("sender_type") != "user"
            or not message.get("message_id")):
        return None
    text = json.loads(message["body"]["content"]).get("text", "").strip()
    mention_keys = {item.get("key") for item in message.get("mentions", [])}
    words = text.split()
    while words and words[0] in mention_keys:
        words.pop(0)
    return " ".join(words)


def difference_confirmation(messages, *, chat_id, question_id, message_id, pending):
    for message in messages:
        text = _user_reply(message, chat_id)
        if text is None:
            continue
        if ((text == "确认" and message.get("parent_id") == message_id)
                or text == f"{question_id} 确认"):
            return dict(pending, type="invoice_difference_confirmed", channel="feishu",
                        reply_id=message["message_id"])
    return None


def question_answer(messages, *, chat_id, question_id, message_id):
    """Match a free-text per-ticket answer to its own question only."""
    for message in messages:
        text = _user_reply(message, chat_id)
        if not text:
            continue
        if message.get("parent_id") == message_id:
            return dict(answer=text, reply_id=message["message_id"])
        if text.startswith(question_id) and text[len(question_id):].strip():
            return dict(answer=text[len(question_id):].strip(),
                        reply_id=message["message_id"])
    return None


def business_question(question, context, question_id, *, previous=None):
    text = (f"【{question_id} | {context}】{question}\n"
            f"目的国请填中文名，可在前面加 ISO 三位代码。"
            f"请引用本消息回复本票答复，或发送“{question_id} <答复>”。")
    if previous:
        text += f"\n（本条是对 {previous} 的澄清，请按本条编号答复。）"
    return text


def _write_journal(journal, state):
    journal = Path(journal)
    journal.parent.mkdir(parents=True, exist_ok=True)
    temporary = journal.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    temporary.replace(journal)


def _read_journal(journal):
    journal = Path(journal)
    if journal.exists():
        try:
            return json.loads(journal.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"entries": []}


def effective_answer(entry):
    """The answer the ticket should use: the latest correction, else the reply."""
    corrections = entry.get("corrections") or []
    if corrections:
        return corrections[-1]
    return entry.get("answer")


def _normalized(text):
    return " ".join(str(text or "").split()).casefold()


def _reply_ids(state):
    ids = set()
    for entry in state.get("entries", []):
        answer = entry.get("answer") or {}
        if answer.get("reply_id"):
            ids.add(answer["reply_id"])
        for correction in entry.get("corrections", []):
            if correction.get("reply_id"):
                ids.add(correction["reply_id"])
    return ids


def _mark_consumed(entry):
    """Mark the entry's effective answer as handed to the model.

    The display text of a question is not its identity: an answer that has
    been delivered to the ticket once is never handed back as the reply to a
    differently worded follow-up — a fresh ask after that is a clarification.
    """
    answer = effective_answer(entry)
    if answer is not None:
        answer["consumed"] = True


def _unconsumed_answer(answered):
    """The latest entry whose effective answer the model has not seen yet.

    Skips shared sibling entries and answers identical in content to one
    already handed over, so a repeated insufficient answer is never
    re-delivered as if it were new.
    """
    spent = set()
    for item in answered:
        answer = effective_answer(item) or {}
        # 只有真正交付给模型过的答复才算“已看过”；共享标记从未交付
        if answer.get("consumed") and not answer.get("shared"):
            spent.add(_normalized(answer.get("answer")))
    for entry in reversed(answered):
        answer = effective_answer(entry)
        if not answer or answer.get("consumed") or answer.get("shared"):
            continue
        if _normalized(answer.get("answer")) in spent:
            continue
        return entry
    return None


def apply_replies(state, messages, *, chat_id):
    """Match user replies against the journal's entries; True on any change.

    - A reply quoting an unanswered entry's message, or text starting with
      its question number, records the answer (with the answerer). Sibling
      wordings of the same question share it. An answer repeating an earlier
      round's answer mutes the entry: the group stops getting reminders
      while the question stays displayed.
    - A reply quoting an answered entry (or starting with its number) whose
      text begins with 更正 records a correction — the old answer is kept —
      and flags it pending so the ticket re-verifies with the new answer.
    - Chat without a reference or number, replies from other groups and
      replies already recorded change nothing.
    """
    changed = False
    entries = state.get("entries", [])
    seen = _reply_ids(state)
    for message in messages:
        text = _user_reply(message, chat_id)
        if not text or message["message_id"] in seen:
            continue
        target = None
        remainder = text
        for entry in entries:
            if entry.get("message_id") and message.get("parent_id") == entry["message_id"]:
                target = entry
                break
        if target is None:
            for entry in entries:
                qid = entry.get("question_id", "")
                if qid and text.startswith(qid) and text[len(qid):].strip():
                    target, remainder = entry, text[len(qid):].strip()
                    break
        if target is None:
            continue  # 本群普通聊天、无引用无编号：不推进任何票
        seen.add(message["message_id"])
        sender = (message.get("sender") or {}).get("id")
        context = target.get("context")
        earlier = [_normalized((item.get("answer") or {}).get("answer"))
                   for item in entries
                   if item is not target and item.get("context") == context
                   and item.get("answer")]
        if target.get("answer"):
            # 已答复的问题：明确的“更正”保留旧答复并重新核验；
            # 已定格问题收到不同内容的新答复，同样按更正解围
            explicit = remainder.startswith("更正") and remainder.removeprefix("更正").strip()
            relief = (target.get("muted") and remainder
                      and _normalized(remainder) not in earlier
                      and _normalized(remainder)
                      != _normalized((target.get("answer") or {}).get("answer")))
            correction = (remainder.removeprefix("更正").strip() if explicit
                          else remainder if relief else None)
            if correction:
                target.setdefault("corrections", []).append(
                    {"answer": correction, "reply_id": message["message_id"],
                     "answerer": sender, "at": int(time.time())})
                target["correction_pending"] = True
                target.pop("muted", None)
                changed = True
            continue
        answer = {"answer": remainder, "reply_id": message["message_id"],
                  "answerer": sender}
        target["answer"] = answer
        changed = True
        if _normalized(remainder) in earlier:
            target["muted"] = True  # 重复收到同样答复：停止群内重复提醒
        for sibling in entries:
            if (sibling is not target and sibling.get("context") == context
                    and not sibling.get("answer")):
                # 同一疑问的遗留问法共享答复，且不算待交付的新答复
                sibling["answer"] = dict(answer, shared=True, consumed=True)
    return changed


def _locate_question_message(client, entry):
    """Find the group copy of a question whose send outcome was uncertain.

    The entry was journaled before sending, so after a crash we first look
    for the bot message carrying the question number; only a genuine miss
    resends (with the same request id, so Feishu can dedup).
    """
    for message in client.history(entry.get("start_time", 0)):
        if (message.get("msg_type") != "text" or message.get("deleted")
                or not message.get("message_id")):
            continue
        try:
            text = json.loads((message.get("body") or {}).get("content") or "{}").get("text", "")
        except json.JSONDecodeError:
            continue
        if entry["question_id"] in text:
            return message["message_id"]
    return None


def _ensure_published(client, journal, state, entry):
    """Send the entry's question once; the journal leads the group message."""
    if entry.get("muted") or entry.get("message_id"):
        return
    found = _locate_question_message(client, entry)
    if found:
        entry["message_id"] = found
        _write_journal(journal, state)
        return
    entry["message_id"] = client.send(
        "text", {"text": business_question(entry["question"], entry["context"],
                                           entry["question_id"],
                                           previous=entry.get("previous"))},
        request_id=entry["question_id"])
    _write_journal(journal, state)


def ask_business_question(client, journal, question, *, context):
    """Publish one per-ticket question once and check its answer without waiting.

    The journal lives inside the ticket's own output directory, so restarts and
    rescans resume the same question and one ticket's answer can never fill
    another ticket. Re-asking with the exact text of an answered entry reuses
    that answer; a differently worded ask after an answer is a clarification —
    published once with a new number linked to the previous round. A muted
    context (repeated identical answers) stops publishing and parks on the
    latest entry until a real correction or restore arrives.
    """
    journal = Path(journal)
    state = _read_journal(journal)
    same = [item for item in state["entries"] if item["context"] == context]
    if same:
        # 先收集群侧回复：未决问题的答复、已答复问题的明确更正
        starts = [item.get("start_time", 0) for item in same]
        if apply_replies(state, list(client.history(min(starts))),
                         chat_id=client.chat_id):
            _write_journal(journal, state)
    entry = next((item for item in same if item["question"] == question), None)
    if entry is not None and effective_answer(entry):
        # 原文重问：有效答复（含更正）直接交给模型判断，并标记已交付
        _mark_consumed(entry)
        _write_journal(journal, state)
        return effective_answer(entry)
    parked_on_muted = False
    outstanding = [item for item in same if not item.get("answer")]
    created = False
    if entry is None:
        if outstanding:
            # 同一个未解决的问题换措辞、重扫或重启：复用原编号，不再发问
            entry = outstanding[-1]
        else:
            answered = [item for item in same if item.get("answer")]
            fresh = _unconsumed_answer(answered)
            if fresh is not None:
                # 答复落盘后的首次接续：换过措辞也把刚到的答复交回模型，
                # 只交付一次；之后再换措辞才算新一轮澄清
                _mark_consumed(fresh)
                _write_journal(journal, state)
                return effective_answer(fresh)
            latest = answered[-1] if answered else None
            if latest is not None and latest.get("muted"):
                entry, parked_on_muted = latest, True  # 停在原问题，看板保留待答
            else:
                question_id = "Q" + uuid4().hex[:10].upper()
                entry = dict(question=question, context=context, question_id=question_id,
                             start_time=int(time.time()),
                             round=(latest or {}).get("round", 0) + 1)
                if latest is not None:
                    entry["previous"] = latest["question_id"]  # 澄清关联上一轮
                state["entries"].append(entry)
                same.append(entry)
                _write_journal(journal, state)  # 先落盘待发问题，再向群里发送
                created = True
    if not entry.get("muted"):
        _ensure_published(client, journal, state, entry)
    if created:
        # 新发的问题补一次即时回复扫描（发送与落盘之间可能已有答复）
        if apply_replies(state, list(client.history(entry["start_time"])),
                         chat_id=client.chat_id):
            _write_journal(journal, state)
    if parked_on_muted and not entry.get("corrections"):
        return None  # 停在原问题：等更正
    return effective_answer(entry)


def answers_digest(journal):
    """Stable digest of the journal's effective answers, for version checks.

    Only the effective answer per entry counts (answer or latest
    correction), so a new correction changes the digest while bookkeeping
    (muting, reply ids) does not.
    """
    entries = _read_journal(journal).get("entries", [])
    return [[entry.get("question_id"), (effective_answer(entry) or {}).get("answer")]
            for entry in entries]


def consume_corrections(journal):
    """Clear ``correction_pending`` flags; True when any correction was pending.

    The caller drops the persisted conversation so the ticket re-reads and
    re-verifies with the corrected answer, which the journal keeps. A
    delivered ticket never gets here (it is gated off), so corrections on
    delivered tickets stay recorded for manual handling only.
    """
    journal = Path(journal)
    if not journal.exists():
        return False
    state = _read_journal(journal)
    pending = [entry for entry in state.get("entries", [])
               if entry.pop("correction_pending", None)]
    if not pending:
        return False
    _write_journal(journal, state)
    return True


def open_question_id(journal, context):
    """The question_id the ticket is parked on: latest unanswered, else muted."""
    try:
        state = json.loads(Path(journal).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    entries = [entry for entry in state.get("entries", [])
               if entry.get("context") == context]
    for entry in reversed(entries):
        if not entry.get("answer"):
            return entry.get("question_id")
    for entry in reversed(entries):
        if entry.get("muted"):
            return entry.get("question_id")  # 定格问题仍是唤醒条件的锚点
    return None


def ticket_ask(client, journal, context):
    """An ``ask(question)`` callable for run_local backed by the ticket journal.

    Raises AwaitingAnswer while the group reply is outstanding so the caller
    can park this ticket and keep processing the next one.
    """
    def ask(question):
        found = ask_business_question(client, journal, question, context=context)
        if not found:
            raise AwaitingAnswer(f"等待飞书答复【{context}】：{question}",
                                 question_id=open_question_id(journal, context))
        return found["answer"]

    return ask


def confirm_difference(client, pending, journal, *, timeout=180):
    """Publish one question and resume waiting from its saved message ID.

    The journal leads the group message (write first, then send), so a
    crash mid-publish reconciles against the group instead of duplicating
    the question. ``timeout=0`` checks the group exactly once, letting a
    daemon park the ticket and move on instead of holding the scan loop.
    """
    journal = Path(journal)
    if journal.exists():
        state = json.loads(journal.read_text(encoding="utf-8"))
        if state["pending"] != pending or state["chat_id"] != client.chat_id:
            raise ValueError("差额或测试群已变更，请使用新的任务目录")
    else:
        state = dict(pending=pending, chat_id=client.chat_id, start_time=int(time.time()),
                     question_id="Q" + uuid4().hex[:10].upper())
        journal.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    if not state.get("message_id"):
        # 发送结果不确定：先按请求标识核对群侧原消息，查不到才补发
        state["message_id"] = _locate_question_message(client, state) or client.send(
            "text", {"text": difference_question(pending, state["question_id"])},
            request_id=state["question_id"])
        journal.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    if state.get("confirmation"):
        return state["confirmation"]
    deadline = time.monotonic() + timeout
    while True:
        event = difference_confirmation(client.history(state["start_time"]), chat_id=client.chat_id,
                                        question_id=state["question_id"],
                                        message_id=state["message_id"], pending=pending)
        if event:
            state["confirmation"] = event
            journal.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            return event
        if time.monotonic() >= deadline:
            return None
        time.sleep(3)


def intake_tasks(client, start_time, root, *, command="CATER 建单", messages=None):
    """Stage attachments from user messages explicitly submitted to the bot.

    ``messages`` is the incremental batch from poll_group when the caller
    collects once per cycle; a quoted file message older than the batch is
    fetched on demand by message id.
    """
    import re

    if messages is None:
        messages = client.history(start_time)
    messages = {m["message_id"]: m for m in messages
                if m.get("message_id") and not m.get("deleted")
                and m.get("chat_id") == client.chat_id
                and m.get("sender", {}).get("sender_type") == "user"}
    for reply in messages.values():
        if reply.get("msg_type") != "text":
            continue
        content = json.loads(reply["body"]["content"])
        words = content.get("text", "").split()
        mentions = {item.get("key") for item in reply.get("mentions", [])}
        while words and words[0] in mentions:
            words.pop(0)
        if "".join(words) != "".join(command.split()):
            continue
        message_id = reply.get("parent_id")
        if not message_id or not re.fullmatch(r"om_[A-Za-z0-9_]+", message_id):
            continue
        file = messages.get(message_id)
        if file is None:
            fetch = getattr(client, "get_message", None)
            if fetch is not None:
                try:
                    file = fetch(message_id)  # 建单命令引用早于窗口的文件消息：按引用补取
                except Exception:  # noqa: BLE001 — 取不到下一轮再试
                    file = None
        if not file or file.get("msg_type") != "file":
            continue
        content = json.loads(file["body"]["content"])
        name = content.get("file_name", "")
        if (not name or name in (".", "..") or any(char in name for char in '/\\:\r\n')
                or Path(name).suffix.lower() not in (".xlsx", ".xls", ".eml")):
            continue
        directory = Path(root) / message_id
        from .archive import is_archived
        if is_archived(root, directory.name):
            continue  # 旧来件已处理并归档：不重建
        source = directory / "input" / name
        if not source.exists():
            source.parent.mkdir(parents=True, exist_ok=True)
            data = client.download_attachment(message_id, content["file_key"])
            temporary = source.with_suffix(".part")
            temporary.write_bytes(data)
            temporary.replace(source)
        yield directory, source
