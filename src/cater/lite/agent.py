"""Bounded DeepSeek tool loop for one local ticket."""
import json
from urllib.request import Request, urlopen


class AgentStalled(RuntimeError):
    """The model exhausted the step budget without a terminal submission.

    Quasi-deterministic: same prompt, tools and inputs send the model down the
    same loop, so retrying every scan cycle only burns API calls. Frozen like a
    rejection until an operator restores the ticket or a supplement lands.
    """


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


def run_agent(complete, prompt, handlers, schemas, history_path, *, max_steps=24):
    messages = [{"role": "system", "content": prompt},
                {"role": "user", "content": "读取本票，提交带原件引用的标准件。"}]
    tools = [{"type": "function", "function": dict(name=name, description=description,
              parameters=dict(type="object", properties=properties, required=list(properties)))}
             for name, (description, properties) in schemas.items()]
    submissions = 0
    for _ in range(max_steps):
        message = complete(messages, tools)
        messages.append(message)
        calls = message.get("tool_calls") or []
        if not calls:
            content = (message.get("content") or "").strip()
            if content:
                # 模型主动收手（如问答通道死循环给不出所需数据）：同轮数耗尽，
                # 定格而非当临时错误重试
                raise AgentStalled(content)
            raise ValueError("模型未提交标准件")
        for call in calls:
            function = call["function"]
            name = function["name"]
            try:
                result = handlers[name](**json.loads(function["arguments"]))
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                result = {"error": str(exc)}
            messages.append(dict(role="tool", tool_call_id=call["id"],
                                 content=json.dumps(result, ensure_ascii=False, default=str)))
            history_path.write_text(json.dumps(messages, ensure_ascii=False), encoding="utf-8")
            if name == "submit_standard":
                submissions += 1
                if result.get("status") == "ready":
                    return result
                if submissions == 4 or any(issue["code"] == "INVOICE_DIFFERENCE"
                                           for issue in result.get("issues", [])):
                    return {"status": "waiting_input", **result}
    raise AgentStalled("模型调用轮数已达上限")
