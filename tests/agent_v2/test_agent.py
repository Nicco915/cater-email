"""Synthetic-only tests for the P0 Claude Agent SDK adapter (no network/keys)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import threading
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from cater.agent_v2 import agent

HAS_REAL_SDK = importlib.util.find_spec("claude_agent_sdk") is not None


@dataclass
class _StubSystemMessage:
    subtype: str
    data: dict[str, Any]


@dataclass
class _StubAssistantMessage:
    content: list[Any]
    model: str = "deepseek-flash"
    message_id: str | None = None
    usage: dict[str, Any] | None = None
    error: str | None = None


@dataclass
class _StubResultMessage:
    subtype: str = "success"
    duration_ms: int = 10
    duration_api_ms: int = 8
    is_error: bool = False
    num_turns: int = 1
    session_id: str = "sess-1"
    result: str | None = ""
    usage: dict[str, Any] | None = None
    model_usage: dict[str, Any] | None = None
    stop_reason: str | None = "end_turn"
    terminal_reason: str | None = "completed"
    total_cost_usd: float | None = 0.0
    errors: list[str] | None = None
    api_error_status: int | None = None
    permission_denials: list[Any] | None = None


@dataclass
class _StubTextBlock:
    text: str


@dataclass
class _StubOptions:
    kwargs: dict[str, Any] = field(default_factory=dict)

    def __init__(self, **kwargs: Any):
        self.kwargs = kwargs
        for key, value in kwargs.items():
            setattr(self, key, value)


def _stub_tool(name: str, description: str, schema: dict[str, Any]):
    def decorator(handler: Any) -> Any:
        return types.SimpleNamespace(name=name, description=description, handler=handler)

    return decorator


@pytest.fixture
def sdk_module(monkeypatch):
    """Use the installed claude-agent-sdk, or a lightweight stub when absent."""
    if HAS_REAL_SDK:
        import claude_agent_sdk as real_sdk

        return real_sdk

    stub = types.ModuleType("claude_agent_sdk")
    stub.__version__ = agent.SDK_VERSION
    stub.SystemMessage = _StubSystemMessage
    stub.AssistantMessage = _StubAssistantMessage
    stub.ResultMessage = _StubResultMessage
    stub.TextBlock = _StubTextBlock
    stub.ClaudeAgentOptions = _StubOptions
    stub.query = None  # replaced per-test via monkeypatch.setattr
    stub.tool = _stub_tool
    stub.create_sdk_mcp_server = lambda name, version, tools: {
        "type": "sdk",
        "name": name,
        "tools": {t.name: t for t in tools},
    }
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", stub)
    return stub


def _text(text: str):
    if HAS_REAL_SDK:
        from claude_agent_sdk import TextBlock

        return TextBlock(text=text)
    return _StubTextBlock(text=text)


def _init_frame(session_id: str = "sess-1") -> Any:
    return _make_system(
        "init",
        {
            "session_id": session_id,
            "model": "deepseek-flash",
            "tools": [agent.RUN_PYTHON_TOOL],
            "mcp_servers": [{"name": agent.MCP_SERVER_NAME, "status": "connected"}],
            "claude_code_version": agent.CLI_VERSION,
            "apiKeySource": "none",
        },
    )


def _make_system(subtype: str, data: dict[str, Any]) -> Any:
    if HAS_REAL_SDK:
        from claude_agent_sdk import SystemMessage

        return SystemMessage(subtype=subtype, data=data)
    return _StubSystemMessage(subtype=subtype, data=data)


def _make_assistant(
    text: str = "",
    *,
    message_id: str | None = "msg-1",
    usage: dict[str, Any] | None = None,
    error: str | None = None,
) -> Any:
    content = [_text(text)] if text else []
    if HAS_REAL_SDK:
        from claude_agent_sdk import AssistantMessage

        return AssistantMessage(
            content=content,
            model="deepseek-flash",
            message_id=message_id,
            usage=usage,
            error=error,
        )
    return _StubAssistantMessage(
        content=content, message_id=message_id, usage=usage, error=error
    )


def _make_result(**kwargs: Any) -> Any:
    if HAS_REAL_SDK:
        from claude_agent_sdk import ResultMessage

        defaults: dict[str, Any] = {
            "subtype": "success",
            "duration_ms": 10,
            "duration_api_ms": 8,
            "is_error": False,
            "num_turns": 1,
            "session_id": "sess-1",
            "result": '{"invoice": "TEST-482", "total_usd": "55.90"}',
        }
        defaults.update(kwargs)
        return ResultMessage(**defaults)
    defaults = {
        "result": '{"invoice": "TEST-482", "total_usd": "55.90"}',
    }
    defaults.update(kwargs)
    return _StubResultMessage(**defaults)


def _install_fake_query(sdk_module: Any, monkeypatch: Any, frames: list[Any]):
    captured: dict[str, Any] = {}

    async def fake_query(*, prompt: str, options: Any):
        captured["prompt"] = prompt
        captured["options"] = options
        for frame in frames:
            yield frame

    monkeypatch.setattr(sdk_module, "query", fake_query)
    return captured


def _ok_python(code: str) -> dict[str, Any]:
    return {"ok": True, "output": "TEST-482 55.90", "error": ""}


def test_run_returns_normalized_usage_and_isolated_options(tmp_path, sdk_module, monkeypatch):
    frames = [
        _init_frame(),
        _make_assistant('{"invoice": "TEST-482", "total_usd": "55.90"}'),
        _make_result(
            usage={
                "input_tokens": 120,
                "output_tokens": 30,
                "cache_read_input_tokens": 400,
                "cache_creation_input_tokens": 15,
                "server_tool_use": {"web_search_requests": 0},
            },
        ),
    ]
    captured = _install_fake_query(sdk_module, monkeypatch, frames)
    api_key = "sk-synthetic-p0-key"

    result = asyncio.run(
        agent.run(tmp_path / "sdk" / "generator", "extract ticket a", None, _ok_python, api_key)
    )

    assert result["session_id"] == "sess-1"
    assert result["text"] == '{"invoice": "TEST-482", "total_usd": "55.90"}'
    assert result["usage"] == {
        "input_tokens": 120,
        "output_tokens": 30,
        "cache_creation_input_tokens": 15,
        "cache_read_input_tokens": 400,
    }
    assert result["usage_source"] == "result.usage"
    assert result["observed_responses"] == 1
    assert result["model"] == "deepseek-flash"
    assert result["sdk_version"] == agent.SDK_VERSION
    assert result["cli_version"] == agent.CLI_VERSION
    assert result["available_tools"] == [agent.RUN_PYTHON_TOOL]
    assert result["mcp_servers"] == [{"name": "cater", "status": "connected"}]

    options = captured["options"]
    assert "business confirmation explicitly supplied by CATER" in options.system_prompt
    assert "authoritative for the clarified field" in options.system_prompt
    assert options.model == "deepseek-flash"
    assert options.fallback_model is None
    assert options.tools == []
    assert options.allowed_tools == [agent.RUN_PYTHON_TOOL]
    assert options.permission_mode == "dontAsk"
    assert options.strict_mcp_config is True
    assert options.setting_sources == []
    assert options.skills == []
    assert options.plugins == []
    assert options.max_budget_usd is None
    assert options.max_turns == agent.DEFAULT_MAX_TURNS
    assert options.resume is None
    assert options.fork_session is False

    env = options.env
    assert env["ANTHROPIC_BASE_URL"] == "https://api.deepseek.com/anthropic"
    assert env["ANTHROPIC_AUTH_TOKEN"] == api_key
    assert env["ANTHROPIC_API_KEY"] == ""
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == ""
    assert env["CLAUDE_CODE_USE_BEDROCK"] == ""
    assert env["CLAUDE_CODE_USE_VERTEX"] == ""
    assert env["ANTHROPIC_MODEL"] == "deepseek-flash"
    config_dir = Path(env["CLAUDE_CONFIG_DIR"])
    assert config_dir == (tmp_path / "sdk" / "generator" / ".claude").resolve()
    assert config_dir.is_dir()
    assert api_key not in json.dumps(
        {k: v for k, v in result.items() if k != "model_usage"}, default=str
    )


def test_run_passes_resume_and_rejects_session_mismatch(tmp_path, sdk_module, monkeypatch):
    _install_fake_query(
        sdk_module, monkeypatch, [_init_frame("sess-2"), _make_result(session_id="sess-2")]
    )
    result = asyncio.run(agent.run(tmp_path, "continue", "sess-2", _ok_python, "sk-test"))
    assert result["session_id"] == "sess-2"

    _install_fake_query(
        sdk_module, monkeypatch, [_init_frame("sess-other"), _make_result(session_id="sess-other")]
    )
    with pytest.raises(agent.SdkRunError, match="instead of resumed"):
        asyncio.run(agent.run(tmp_path, "continue", "sess-2", _ok_python, "sk-test"))


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"prompt": "  "}, "prompt"),
        ({"run_python": None}, "run_python"),
        ({"api_key": ""}, "api_key"),
        ({"resume": ""}, "resume"),
        ({"timeout_seconds": 0}, "timeout_seconds"),
    ],
)
def test_run_validates_inputs_before_calling_sdk(tmp_path, sdk_module, monkeypatch, kwargs, match):
    called = False

    async def forbidden(**_):
        nonlocal called
        called = True
        yield

    monkeypatch.setattr(sdk_module, "query", forbidden)
    params = {
        "cwd": tmp_path,
        "prompt": "extract",
        "resume": None,
        "run_python": _ok_python,
        "api_key": "sk-test",
    }
    params.update(kwargs)
    with pytest.raises(ValueError, match=match):
        asyncio.run(agent.run(**params))
    assert called is False


def test_observed_responses_dedupes_split_frames_and_skips_errors(tmp_path, sdk_module, monkeypatch):
    frames = [
        _init_frame(),
        # One API response split into thinking/tool_use frames sharing message_id.
        _make_assistant("", message_id="msg-1", usage={"input_tokens": 10, "output_tokens": 2}),
        _make_assistant("checking", message_id="msg-1", usage={"input_tokens": 10, "output_tokens": 2}),
        _make_assistant("API overloaded", message_id="msg-err", error="overloaded"),
        _make_assistant('{"destination": "刚果"}', message_id=None),
        _make_result(
            session_id="sess-1",
            result='{"destination": "刚果"}',
            usage=None,
            model_usage=None,
        ),
    ]
    _install_fake_query(sdk_module, monkeypatch, frames)
    result = asyncio.run(agent.run(tmp_path, "extract", None, _ok_python, "sk-test"))

    assert result["observed_responses"] == 2
    assert result["assistant_errors"] == ["overloaded"]
    assert result["text"] == '{"destination": "刚果"}'
    assert result["usage"] == {
        "input_tokens": 10,
        "output_tokens": 2,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
    }
    assert result["usage_source"] == "assistant_messages"


def test_usage_falls_back_to_camel_case_model_usage(tmp_path, sdk_module, monkeypatch):
    frames = [
        _init_frame(),
        _make_result(
            usage=None,
            model_usage={
                "deepseek-flash": {
                    "inputTokens": 50,
                    "outputTokens": 20,
                    "cacheReadInputTokens": 200,
                    "cacheCreationInputTokens": 5,
                    "costUSD": 99.0,
                }
            },
        ),
    ]
    _install_fake_query(sdk_module, monkeypatch, frames)
    result = asyncio.run(agent.run(tmp_path, "extract", None, _ok_python, "sk-test"))

    assert result["usage"] == {
        "input_tokens": 50,
        "output_tokens": 20,
        "cache_creation_input_tokens": 5,
        "cache_read_input_tokens": 200,
    }
    assert result["usage_source"] == "result.model_usage"


def test_error_result_raises_with_partial_usage(tmp_path, sdk_module, monkeypatch):
    frames = [
        _init_frame(),
        _make_result(
            subtype="success",
            is_error=True,
            result="API Error: 401 invalid key sk-synthetic-p0-key",
            errors=[],
            api_error_status=401,
            usage={"input_tokens": 7, "output_tokens": 1},
        ),
    ]
    _install_fake_query(sdk_module, monkeypatch, frames)

    with pytest.raises(agent.SdkRunError, match="401") as excinfo:
        asyncio.run(agent.run(tmp_path, "extract", None, _ok_python, "sk-synthetic-p0-key"))

    partial = excinfo.value.result
    assert partial is not None
    assert partial["usage"]["input_tokens"] == 7
    assert partial["observed_responses"] == 0
    assert "sk-synthetic-p0-key" not in str(excinfo.value)


def test_stream_without_result_and_transport_errors_raise_sdk_run_error(
    tmp_path, sdk_module, monkeypatch
):
    _install_fake_query(sdk_module, monkeypatch, [_init_frame(), _make_assistant("half done")])
    with pytest.raises(agent.SdkRunError, match="without a result") as excinfo:
        asyncio.run(agent.run(tmp_path, "extract", None, _ok_python, "sk-test"))
    assert excinfo.value.result["text"] == "half done"

    async def broken_query(**_):
        raise ConnectionError("SSL EOF for sk-synthetic-p0-key")
        yield

    monkeypatch.setattr(sdk_module, "query", broken_query)
    with pytest.raises(agent.SdkRunError, match="network failure") as excinfo:
        asyncio.run(agent.run(tmp_path, "extract", None, _ok_python, "sk-synthetic-p0-key"))
    assert excinfo.value.reason == "network"
    assert isinstance(excinfo.value.__cause__, ConnectionError)
    assert "sk-synthetic-p0-key" not in str(excinfo.value)


def test_run_python_tool_uses_thread_and_maps_results(sdk_module):
    loop_thread = threading.get_ident()
    worker_threads: list[int] = []

    def sync_python(code: str) -> dict[str, Any]:
        worker_threads.append(threading.get_ident())
        if code == "ok":
            return {"ok": True, "output": "55.90", "error": ""}
        if code == "fail":
            return {"ok": False, "output": "partial", "error": "synthetic first failure"}
        if code == "bad-shape":
            return "not a dict"  # type: ignore[return-value]
        raise RuntimeError("container unavailable")

    sdk_tool = agent._make_run_python_tool(
        sdk_module.tool,
        sync_python,
        tool_stats := {"tool_calls": 0, "tool_errors": 0, "tool_error_summaries": []},
        "sk-test",
    )

    async def invoke(code: str) -> dict[str, Any]:
        return await sdk_tool.handler({"code": code})

    ok = asyncio.run(invoke("ok"))
    assert ok["is_error"] is False
    assert ok["isError"] is False
    assert ok["content"][0]["text"] == "55.90"

    failed = asyncio.run(invoke("fail"))
    assert failed["is_error"] is True
    assert failed["isError"] is True
    assert "synthetic first failure" in failed["content"][0]["text"]
    assert "partial" in failed["content"][0]["text"]

    bad_shape = asyncio.run(invoke("bad-shape"))
    assert bad_shape["is_error"] is True
    assert bad_shape["isError"] is True
    assert "TypeError" in bad_shape["content"][0]["text"]

    crashed = asyncio.run(invoke("boom"))
    assert crashed["is_error"] is True
    assert crashed["isError"] is True
    assert "container unavailable" in crashed["content"][0]["text"]

    assert worker_threads and all(tid != loop_thread for tid in worker_threads)
    assert tool_stats["tool_calls"] == 4
    assert tool_stats["tool_errors"] == 3
    assert len(tool_stats["tool_error_summaries"]) == 3


@pytest.mark.skipif(not HAS_REAL_SDK, reason="requires installed claude-agent-sdk==0.2.195")
def test_real_sdk_query_mcp_bridge_end_to_end(tmp_path, monkeypatch):
    """Drive the real SDK query() + SDK MCP bridge with an in-memory transport."""
    from claude_agent_sdk._internal import client as internal_client
    from claude_agent_sdk._internal.transport import Transport

    calls: list[str] = []

    def sync_python(code: str) -> dict[str, Any]:
        calls.append(code)
        if len(calls) == 1:
            return {"ok": False, "output": "", "error": "synthetic first failure; retry"}
        return {"ok": True, "output": "invoice=TEST-482 total_usd=55.90 destination=刚果", "error": ""}

    class FakeCliTransport(Transport):
        def __init__(self) -> None:
            self.incoming: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
            self.tool_results: list[dict[str, Any]] = []
            self._step = 0

        async def connect(self) -> None:
            pass

        def is_ready(self) -> bool:
            return True

        async def close(self) -> None:
            await self.incoming.put(None)

        async def end_input(self) -> None:
            # A real CLI exits and closes stdout once stdin closes after the run.
            await self.incoming.put(None)

        def _mcp_request(self, req_id: str, rpc: dict[str, Any]) -> dict[str, Any]:
            return {
                "type": "control_request",
                "request_id": req_id,
                "request": {
                    "subtype": "mcp_message",
                    "server_name": "cater",
                    "message": rpc,
                },
            }

        async def _finish_run(self) -> None:
            await self.incoming.put(
                {
                    "type": "assistant",
                    "session_id": "sess-e2e",
                    "message": {
                        "id": "msg-e2e",
                        "model": "deepseek-flash",
                        "content": [{"type": "text", "text": "TEST-482 55.90 刚果"}],
                        "usage": {"input_tokens": 20, "output_tokens": 6},
                    },
                }
            )
            await self.incoming.put(
                {
                    "type": "result",
                    "subtype": "success",
                    "duration_ms": 25,
                    "duration_api_ms": 20,
                    "is_error": False,
                    "num_turns": 3,
                    "session_id": "sess-e2e",
                    "result": "TEST-482 55.90 刚果",
                    "usage": {
                        "input_tokens": 20,
                        "output_tokens": 6,
                        "cache_read_input_tokens": 10,
                    },
                }
            )

        async def write(self, data: str) -> None:
            msg = json.loads(data)
            if msg.get("type") == "control_response":
                response = msg["response"]
                mcp_resp = response.get("response", {}).get("mcp_response", {})
                assert "result" in mcp_resp, f"MCP error: {mcp_resp}"
                if response.get("request_id") == "mcp-init":
                    await self.incoming.put(
                        self._mcp_request(
                            "mcp-init-done",
                            {"jsonrpc": "2.0", "method": "notifications/initialized"},
                        )
                    )
                elif response.get("request_id") == "mcp-init-done":
                    await self.incoming.put(
                        self._mcp_request(
                            "mcp-list",
                            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                        )
                    )
                elif response.get("request_id") == "mcp-list":
                    tools = mcp_resp["result"]["tools"]
                    assert [t["name"] for t in tools] == ["run_python"]
                    await self.incoming.put(
                        self._mcp_request(
                            "mcp-call-1",
                            {
                                "jsonrpc": "2.0",
                                "id": 2,
                                "method": "tools/call",
                                "params": {"name": "run_python", "arguments": {"code": "read workbook"}},
                            },
                        )
                    )
                elif response.get("request_id", "").startswith("mcp-call"):
                    self.tool_results.append(mcp_resp["result"])
                    if response["request_id"] == "mcp-call-1":
                        await self.incoming.put(
                            self._mcp_request(
                                "mcp-call-2",
                                {
                                    "jsonrpc": "2.0",
                                    "id": 3,
                                    "method": "tools/call",
                                    "params": {"name": "run_python", "arguments": {"code": "recompute"}},
                                },
                            )
                        )
                    else:
                        await self._finish_run()
                return

            if msg.get("type") == "control_request" and msg["request"]["subtype"] == "initialize":
                await self.incoming.put(
                    {
                        "type": "control_response",
                        "response": {"subtype": "success", "request_id": msg["request_id"], "response": {}},
                    }
                )
                return

            if msg.get("type") == "user" and self._step == 0:
                self._step = 1
                await self.incoming.put(
                    {
                        "type": "system",
                        "subtype": "init",
                        "session_id": "sess-e2e",
                        "model": "deepseek-flash",
                        "tools": [agent.RUN_PYTHON_TOOL],
                        "mcp_servers": [{"name": "cater", "status": "connected"}],
                        "claude_code_version": agent.CLI_VERSION,
                        "apiKeySource": "none",
                    }
                )
                await self.incoming.put(
                    self._mcp_request(
                        "mcp-init",
                        {
                            "jsonrpc": "2.0",
                            "id": 0,
                            "method": "initialize",
                            "params": {
                                "protocolVersion": "2024-11-05",
                                "capabilities": {},
                                "clientInfo": {"name": "fake-cli", "version": "0"},
                            },
                        },
                    )
                )

        async def read_messages(self):
            while True:
                item = await self.incoming.get()
                if item is None:
                    break
                yield item

    fake_transport = FakeCliTransport()
    monkeypatch.setattr(internal_client, "SubprocessCLITransport", lambda **_: fake_transport)

    result = asyncio.run(
        agent.run(tmp_path, "extract ticket a", None, sync_python, "sk-synthetic", timeout_seconds=5.0)
    )

    assert calls == ["read workbook", "recompute"]
    assert [r["isError"] for r in fake_transport.tool_results] == [True, False]
    assert "synthetic first failure" in fake_transport.tool_results[0]["content"][0]["text"]
    assert "55.90" in fake_transport.tool_results[1]["content"][0]["text"]
    assert result["session_id"] == "sess-e2e"
    assert result["text"] == "TEST-482 55.90 刚果"
    assert result["observed_responses"] == 1
    assert result["tool_calls"] == 2
    assert result["tool_errors"] == 1
    assert result["usage"]["input_tokens"] == 20
    assert result["usage"]["cache_read_input_tokens"] == 10


def test_run_enforces_overall_timeout_with_partial_telemetry(tmp_path, sdk_module, monkeypatch):
    async def hanging_query(*, prompt: str, options: Any):
        yield _init_frame()
        await asyncio.Event().wait()

    monkeypatch.setattr(sdk_module, "query", hanging_query)
    with pytest.raises(agent.SdkRunError, match="timed out after 0.05s") as excinfo:
        asyncio.run(
            agent.run(tmp_path, "extract", None, _ok_python, "sk-test", timeout_seconds=0.05)
        )
    assert excinfo.value.reason == "timeout"
    assert excinfo.value.result is not None
    assert excinfo.value.result["session_id"] == "sess-1"


def test_repeated_tool_calls_stop_at_turn_cap(tmp_path, sdk_module, monkeypatch):
    calls = []

    def run_python(code: str) -> dict[str, Any]:
        calls.append(code)
        return {"ok": True, "output": "ok", "error": ""}

    async def looping(*, prompt: str, options: Any):
        assert options.max_turns == agent.DEFAULT_MAX_TURNS
        yield _init_frame()
        for index in range(agent.DEFAULT_MAX_TURNS + 10):
            run_python(f"call-{index}")
            yield _make_assistant(f"tool {index}", message_id=f"msg-{index}")
        yield _make_result(subtype="error_max_turns", is_error=True, num_turns=99)

    monkeypatch.setattr(sdk_module, "query", looping)
    with pytest.raises(agent.SdkRunError, match="turn cap of") as excinfo:
        asyncio.run(agent.run(tmp_path, "extract", None, run_python, "sk-test"))

    assert excinfo.value.reason == "turn_cap"
    assert len(calls) == agent.DEFAULT_MAX_TURNS + 1
    assert excinfo.value.result["observed_responses"] == agent.DEFAULT_MAX_TURNS + 1
    assert excinfo.value.result["tool_calls"] == 0


def test_sdk_max_turns_result_names_the_turn_cap(tmp_path, sdk_module, monkeypatch):
    calls = []

    def run_python(code: str) -> dict[str, Any]:
        calls.append(code)
        return {"ok": True, "output": "ok", "error": ""}

    async def capped(*, prompt: str, options: Any):
        assert options.max_turns == agent.DEFAULT_MAX_TURNS
        yield _init_frame()
        for index in range(options.max_turns):
            run_python(f"call-{index}")
            yield _make_assistant("using tool", message_id=f"msg-{index}")
        yield _make_result(
            subtype="error_max_turns",
            is_error=True,
            num_turns=options.max_turns,
            stop_reason="tool_use",
        )

    monkeypatch.setattr(sdk_module, "query", capped)
    with pytest.raises(agent.SdkRunError, match="turn cap reached") as excinfo:
        asyncio.run(agent.run(tmp_path, "extract", None, run_python, "sk-test"))

    assert excinfo.value.reason == "turn_cap"
    assert f"max_turns={agent.DEFAULT_MAX_TURNS}" in str(excinfo.value)
    assert "stop_reason=tool_use" in str(excinfo.value)
    assert len(calls) == agent.DEFAULT_MAX_TURNS
    assert excinfo.value.result["subtype"] == "error_max_turns"
    assert excinfo.value.result["num_turns"] == agent.DEFAULT_MAX_TURNS


def test_network_failure_keeps_partial_text_and_closes_stream(tmp_path, sdk_module, monkeypatch):
    closed = {"count": 0}

    async def fail(*, prompt: str, options: Any):
        try:
            yield _init_frame()
            yield _make_assistant("partial text", message_id="msg-partial")
            raise ConnectionError("SSL EOF")
        finally:
            closed["count"] += 1

    monkeypatch.setattr(sdk_module, "query", fail)
    with pytest.raises(agent.SdkRunError, match="network failure") as excinfo:
        asyncio.run(agent.run(tmp_path, "extract", None, _ok_python, "sk-secret-value"))

    assert excinfo.value.reason == "network"
    assert isinstance(excinfo.value.__cause__, ConnectionError)
    assert excinfo.value.result["text"] == "partial text"
    assert excinfo.value.result["session_id"] == "sess-1"
    assert "sk-secret-value" not in str(excinfo.value)
    assert closed["count"] == 1


def test_timeout_shutdown_is_bounded(tmp_path, sdk_module, monkeypatch):
    import time

    monkeypatch.setattr(agent, "DEFAULT_SHUTDOWN_SECONDS", 0.05)

    class _HangingStream:
        def __init__(self) -> None:
            self.started = False

        def __aiter__(self) -> "_HangingStream":
            return self

        async def __anext__(self) -> Any:
            if not self.started:
                self.started = True
                return _init_frame()
            await asyncio.Event().wait()

        async def aclose(self) -> None:
            await asyncio.Event().wait()

    monkeypatch.setattr(sdk_module, "query", lambda **_: _HangingStream())
    started = time.monotonic()
    with pytest.raises(agent.SdkRunError, match="timed out after 0.05s") as excinfo:
        asyncio.run(
            agent.run(tmp_path, "extract", None, _ok_python, "sk-test", timeout_seconds=0.05)
        )
    assert time.monotonic() - started < 1.0
    assert excinfo.value.reason == "timeout"
    assert excinfo.value.result["session_id"] == "sess-1"
