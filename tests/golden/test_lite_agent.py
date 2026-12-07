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
    messages = json.loads(history.read_text(encoding="utf-8"))
    assert json.loads(messages[3]["content"]) == {"error": "缺少版本"}


def test_lite_reads_project_env(tmp_path, monkeypatch):
    from cater.app.config import _mail_environment
    from cater.lite.cli import deepseek_settings

    path = tmp_path / ".env"
    path.write_text('DEEPSEEK_API_KEY="test-key"\nCATER_IMAP_PASSWORD=mail-test\n')
    monkeypatch.setenv("CATER_ENV_FILE", str(path))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("CATER_IMAP_PASSWORD", raising=False)
    assert deepseek_settings()["DEEPSEEK_API_KEY"] == "test-key"
    assert _mail_environment()["CATER_IMAP_PASSWORD"] == "mail-test"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "override")
    assert deepseek_settings()["DEEPSEEK_API_KEY"] == "override"
