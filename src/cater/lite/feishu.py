"""Feishu transport and matching for a ticket-specific amount confirmation."""
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from uuid import uuid4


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


def business_question(question, context, question_id):
    return (f"【{question_id} | {context}】{question}\n"
            f"目的国请填中文名，可在前面加 ISO 三位代码。"
            f"请引用本消息回复本票答复，或发送“{question_id} <答复>”。")


def ask_business_question(client, journal, question, *, context):
    """Publish one per-ticket question once and check its answer without waiting.

    The journal lives inside the ticket's own output directory, so restarts and
    rescans resume the same question and one ticket's answer can never fill
    another ticket.
    """
    import time

    journal = Path(journal)
    if journal.exists():
        state = json.loads(journal.read_text(encoding="utf-8"))
    else:
        state = {"entries": []}
    same = [item for item in state["entries"] if item["context"] == context]
    entry = next((item for item in same if item["question"] == question), None)
    if entry is not None and entry.get("answer"):
        return entry["answer"]
    # 每票只保留一个业务疑问：已有答复直接复用，不再向群里发新消息
    answered = [item for item in same if item.get("answer")]
    if answered:
        return answered[-1]["answer"]
    outstanding = [item for item in same if not item.get("answer")]
    if entry is None:
        if outstanding:
            # 模型路径每轮从头重跑、换措辞重问同一疑问：复用未答复的
            # 问题（取最新一条）继续等，不再向群里发新消息
            entry = outstanding[-1]
        else:
            question_id = "Q" + uuid4().hex[:10].upper()
            entry = dict(question=question, context=context, question_id=question_id,
                         start_time=int(time.time()))
            entry["message_id"] = client.send(
                "text", {"text": business_question(question, context, question_id)},
                request_id=question_id)
            state["entries"].append(entry)
            same.append(entry)
            outstanding = [entry]
            journal.parent.mkdir(parents=True, exist_ok=True)
            journal.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    if entry.get("answer"):
        return entry["answer"]
    # 同票可能遗留多条未答复的重复问题：引用哪一条都算本票答复
    messages = list(client.history(min(item["start_time"] for item in outstanding)))
    for candidate in outstanding:
        found = question_answer(messages, chat_id=client.chat_id,
                                question_id=candidate["question_id"],
                                message_id=candidate["message_id"])
        if found:
            candidate["answer"] = found
            journal.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            return found
    return None


def open_question_id(journal, context):
    """The question_id of the ticket's latest unanswered entry, if any."""
    try:
        state = json.loads(Path(journal).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    for entry in reversed(state.get("entries", [])):
        if entry.get("context") == context and not entry.get("answer"):
            return entry.get("question_id")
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

    ``timeout=0`` checks the group exactly once, letting a daemon park the
    ticket and move on instead of holding the scan loop.
    """
    import time

    journal = Path(journal)
    if journal.exists():
        state = json.loads(journal.read_text(encoding="utf-8"))
        if state["pending"] != pending or state["chat_id"] != client.chat_id:
            raise ValueError("差额或测试群已变更，请使用新的任务目录")
    else:
        question_id = "Q" + uuid4().hex[:10].upper()
        state = dict(pending=pending, chat_id=client.chat_id, start_time=int(time.time()),
                     question_id=question_id)
        state["message_id"] = client.send("text", {"text": difference_question(pending, question_id)},
                                          request_id=question_id)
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


def intake_tasks(client, start_time, root, *, command="CATER 建单"):
    """Stage attachments from user messages explicitly submitted to the bot."""
    import re

    messages = {m["message_id"]: m for m in client.history(start_time)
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
        file = messages.get(message_id)
        if not file or file.get("msg_type") != "file" or not re.fullmatch(r"om_[A-Za-z0-9_]+", message_id):
            continue
        content = json.loads(file["body"]["content"])
        name = content.get("file_name", "")
        if (not name or name in (".", "..") or any(char in name for char in '/\\:\r\n')
                or Path(name).suffix.lower() not in (".xlsx", ".xls", ".eml")):
            continue
        directory = Path(root) / message_id
        source = directory / "input" / name
        if not source.exists():
            source.parent.mkdir(parents=True, exist_ok=True)
            data = client.download_attachment(message_id, content["file_key"])
            temporary = source.with_suffix(".part")
            temporary.write_bytes(data)
            temporary.replace(source)
        yield directory, source
