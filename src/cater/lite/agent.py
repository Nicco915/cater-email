"""Bounded DeepSeek tool loop for one local ticket, persisted for resume."""
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen


class AgentStalled(RuntimeError):
    """The model exhausted the step budget without a terminal submission.

    Quasi-deterministic: same prompt, tools and inputs send the model down the
    same loop, so retrying every scan cycle only burns API calls. Frozen like a
    rejection until an operator restores the ticket or a supplement lands.
    """


class ConversationSuspended(Exception):
    """A tool handler parked the ticket on an outside answer.

    The triggering tool call stays unresolved in the persisted loop state;
    resuming re-executes that same call (handlers are idempotent) without
    spending a model call, and only returns to the model once the answer has
    landed. ``waiting`` is persisted for wakeup checks; ``code`` is the issue
    code surfaced to the dashboard for the parked state.
    """

    def __init__(self, code, message, waiting, business_identity=None):
        super().__init__(message)
        self.code = code
        self.waiting = waiting
        self.business_identity = business_identity


def deepseek(key, model):
    def complete(messages, tools):
        body = json.dumps(dict(model=model, messages=messages, tools=tools,
                               thinking={"type": "disabled"}, max_tokens=16384)).encode()
        request = Request("https://api.deepseek.com/chat/completions", data=body,
                          headers={"Content-Type": "application/json",
                                   "Authorization": f"Bearer {key}"})
        with urlopen(request, timeout=120) as response:
            return json.load(response)["choices"][0]["message"]
    return complete


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_state(state_path, input_version=None):
    """The ticket's persisted loop state, or None to start a fresh conversation.

    A version mismatch or changed inputs (supplement/replacement landed)
    discards the old conversation: its reads and verdicts are stale. Business
    answers live in the per-ticket question journal, not here, so they carry
    over.
    """
    if state_path is None or not Path(state_path).exists():
        return None
    try:
        state = json.loads(Path(state_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if state.get("version") != 1 or not state.get("messages"):
        return None
    if input_version is not None and state.get("input_version") != input_version:
        return None
    return state


def run_agent(complete, prompt, handlers, schemas, history_path, *, max_steps=24,
              state_path=None, facts=None, input_version=None):
    """Run the tool loop, persisting resumable state at every safe point.

    ``state_path`` holds the recovery point (model messages, unresolved tool
    calls, submission count, confirmed business facts, wait marker, input
    version); ``history_path`` stays the human-readable audit log. A crash
    after the model request but before its response lands simply re-asks the
    model; a crash after a tool result landed never re-executes that tool.
    ``facts`` is the caller-owned mutable dict of business facts (e.g. parsed
    answers) snapshotted into the state and restored on resume.
    """
    history_path = Path(history_path)
    state = load_state(state_path, input_version)
    if state is not None:
        messages = state["messages"]
        submissions = state.get("submissions", 0)
        if facts is not None:
            facts.clear()
            facts.update(state.get("facts") or {})
    else:
        messages = [{"role": "system", "content": prompt},
                    {"role": "user", "content": "读取本票，提交带原件引用的标准件。"}]
        submissions = 0
    def tool_schema(name, description, properties):
        optional = {key for key, spec in properties.items() if spec.pop("optional", False)}
        return {"type": "function", "function": dict(
            name=name, description=description,
            parameters=dict(type="object", properties=properties,
                            required=[key for key in properties if key not in optional]))}

    tools = [tool_schema(name, description, {key: dict(value) for key, value in properties.items()})
             for name, (description, properties) in schemas.items()]

    def persist(waiting=None):
        if state_path is not None:
            record = {"version": 1, "input_version": input_version,
                      "messages": messages, "submissions": submissions,
                      "facts": dict(facts) if facts is not None else {},
                      "waiting": waiting, "updated_at": _utc_now()}
            Path(state_path).parent.mkdir(parents=True, exist_ok=True)
            temporary = Path(state_path).with_suffix(".tmp")
            temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            temporary.replace(state_path)
        history_path.write_text(json.dumps(messages, ensure_ascii=False), encoding="utf-8")

    def execute(call):
        """Run one tool call; return a terminal/waiting result or None."""
        nonlocal submissions
        function = call["function"]
        name = function["name"]
        try:
            result = handlers[name](**json.loads(function["arguments"]))
        except ConversationSuspended as suspended:
            persist(waiting=suspended.waiting)
            outcome = {"status": "waiting_input", "artifacts": [],
                       "issues": [{"code": suspended.code, "message": str(suspended)}]}
            if suspended.business_identity:
                outcome["business_identity"] = suspended.business_identity
            return outcome
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            result = {"error": str(exc)}
        messages.append(dict(role="tool", tool_call_id=call["id"],
                             content=json.dumps(result, ensure_ascii=False, default=str)))
        persist()
        if name == "submit_standard":
            submissions += 1
            if result.get("status") == "ready":
                return result
            if submissions == 4 or any(issue["code"] == "INVOICE_DIFFERENCE"
                                       for issue in result.get("issues", [])):
                return {"status": "waiting_input", **result}
        return None

    # 恢复点：找到最近一批含工具调用的助手消息（挂起时 messages[-1] 可能是
    # 同批前一个已完成的 tool 结果），把该批结果未落盘的调用按原 ID 依次补齐——
    # 已确认的工具结果不重复执行，等待中的同一个调用按原样接续，补齐前不调用模型
    batch_index = next(
        (index for index in range(len(messages) - 1, -1, -1)
         if messages[index].get("role") == "assistant" and messages[index].get("tool_calls")),
        None)
    if batch_index is not None:
        answered = {msg.get("tool_call_id") for msg in messages[batch_index + 1:]
                    if msg.get("role") == "tool"}
        for call in messages[batch_index]["tool_calls"]:
            if call["id"] in answered:
                continue
            outcome = execute(call)
            if outcome is not None:
                return outcome

    for _ in range(max_steps):
        message = complete(messages, tools)
        messages.append(message)
        persist()
        calls = message.get("tool_calls") or []
        if not calls:
            content = (message.get("content") or "").strip()
            if content:
                # 模型主动收手（如问答通道死循环给不出所需数据）：同轮数耗尽，
                # 定格而非当临时错误重试
                raise AgentStalled(content)
            raise ValueError("模型未提交标准件")
        for call in calls:
            outcome = execute(call)
            if outcome is not None:
                return outcome
    raise AgentStalled("模型调用轮数已达上限")
