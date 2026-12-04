import json

from cater.lite.agent import run_agent


def test_tool_loop_retries_invalid_submission(tmp_path):
    def call(name, args, key):
        return {"role": "assistant", "tool_calls": [
            {"id": key, "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}]}

    responses = iter([call("submit_standard", {"document": {}}, "first"),
                      call("submit_standard", {"document": {"version": 1}}, "second")])

    def submit(document):
        if not document:
            raise ValueError("缺少版本")
        return {"status": "ready"}

    history = tmp_path / "conversation.json"
    result = run_agent(lambda messages, tools: next(responses), "test",
                       {"submit_standard": submit},
                       {"submit_standard": ("submit", {"document": {"type": "object"}})}, history)
    assert result["status"] == "ready"
    messages = json.loads(history.read_text())
    assert json.loads(messages[3]["content"]) == {"error": "缺少版本"}
