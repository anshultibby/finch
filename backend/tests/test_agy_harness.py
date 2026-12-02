"""Tests for the Antigravity (AGY) CLI harness integration and Gemini 4 Neon default."""
from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any, Dict, List

import aiohttp
import pytest

from core.config import Config
from core.constants import Models
from core.model_registry import (
    agy_model_slug,
    is_agy_model,
    is_selectable,
    resolve,
    selectable_models,
)
from modules.agent.agy_harness import (
    AgyMcpToolBridge,
    build_agent_markdown,
    build_agy_usage_namespace,
    format_conversation_prompt,
)
from modules.agent.base_agent import BaseAgent
from modules.agent.context import AgentContext
from modules.agent.llm_handler import LLMHandler
from modules.agent.sandbox_file_tracker import SandboxFileTracker
from schemas.chat_history import ChatHistory
from schemas.sse import SSEEvent, ToolsEndEvent
from services.credits import _get_model_pricing, calculate_cost_usd


# ── registry, defaults & pricing ─────────────────────────────────────────────

def test_default_agent_model_is_neon_high():
    assert Models.GEMINI_4_NEON == "gemini/gemini-4-neon"
    assert Models.AGY_GEMINI_4_NEON_HIGH == "agy/gemini-4-neon-high"
    assert Config.AGENT_LLM_MODEL == "gemini/gemini-4-neon"
    assert Config.AGY_USE_G1_CREDITS is True


def test_agy_model_helpers_and_spec():
    assert is_agy_model("agy/gemini-4-neon-high")
    assert is_agy_model("AGY/gemini-4-neon-xhigh")
    assert not is_agy_model("anthropic/claude-sonnet-5-5")
    assert not is_agy_model(None)
    assert agy_model_slug("agy/gemini-4-neon-high") == "gemini-4-neon-high"

    spec = resolve("agy/gemini-4-neon-high")
    assert spec.provider == "agy"
    assert spec.api_key_setting is None
    assert spec.default_effort == "high"
    assert spec.caching == "automatic"


def test_selectable_models_marks_neon_high_as_default():
    assert is_selectable("gemini/gemini-4-neon")
    assert is_selectable("agy/gemini-4-neon-high")
    assert is_selectable("agy/gemini-4-neon-xhigh")
    assert is_selectable("agy/gemini-4-neon-medium")

    models = selectable_models()
    defaults = [m for m in models if m.get("default")]
    assert len(defaults) == 1
    assert defaults[0]["id"] == "gemini/gemini-4-neon"
    assert defaults[0]["label"] == "Gemini 4 Neon (High)"

    direct_spec = resolve("gemini/gemini-4-neon")
    assert direct_spec.provider == "gemini"
    assert direct_spec.api_key_setting == "GEMINI_API_KEY"
    assert direct_spec.default_effort == "high"
    assert direct_spec.stream_usage is True

    # Rewritten LiteLLM transport model also resolves to the same Gemini 4 Neon spec
    assert resolve("openai/gemini-4-neon") == direct_spec

    from modules.agent.llm_config import LLMConfig
    cfg = LLMConfig.from_config(model="gemini/gemini-4-neon", stream=True)
    kw = cfg.to_litellm_kwargs()
    assert kw["model"] == "openai/gemini-4-neon"
    assert "generativelanguage.googleapis.com/v1beta/openai/" in kw["api_base"]
    assert kw["reasoning_effort"] == "high"
    assert "reasoning_effort" in kw["allowed_openai_params"]


def test_neon_credits_pricing_and_usage_conversion():
    pricing = _get_model_pricing("agy/gemini-4-neon-high")
    assert pricing["input"] == 1.25
    assert pricing["output"] == 10.0
    assert pricing["cache_read"] == 0.125

    usage = build_agy_usage_namespace({
        "input_tokens": 2_000,
        "output_tokens": 500,
        "thinking_tokens": 300,
        "cache_read_tokens": 8_000,
        "total_tokens": 2_500,
    })
    assert usage is not None
    # prompt_tokens = uncached input + cached input so credits.py subtracts cache_read cleanly
    assert usage.prompt_tokens == 10_000
    assert usage.completion_tokens == 500
    assert usage.cache_read_input_tokens == 8_000
    assert usage.cache_creation_input_tokens == 0

    usd = calculate_cost_usd(
        "agy/gemini-4-neon-high",
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        cache_read_tokens=usage.cache_read_input_tokens,
    )
    expected = (2_000 / 1e6) * 1.25 + (8_000 / 1e6) * 0.125 + (500 / 1e6) * 10.0
    assert pytest.approx(usd, rel=1e-6) == expected


# ── prompt formatting & agent markdown ───────────────────────────────────────

def test_format_conversation_prompt_single_and_multi_turn(tmp_path):
    # Single turn passes text directly
    prompt, attachments = format_conversation_prompt(
        [{"role": "user", "content": "Analyze NVDA"}],
        workspace_dir=str(tmp_path),
    )
    assert prompt == "Analyze NVDA"
    assert attachments == []

    # Multi-turn wraps prior history and preserves tool calls/results
    multi_prompt, _ = format_conversation_prompt(
        [
            {"role": "user", "content": "Price of AAPL?"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "tc1", "type": "function", "function": {"name": "bash", "arguments": "{\"command\": \"echo 1\"}"}}
                ],
            },
            {"role": "tool", "name": "bash", "tool_call_id": "tc1", "content": "210.50"},
            {"role": "assistant", "content": "AAPL is $210.50."},
            {"role": "user", "content": "Compare it with MSFT."},
        ],
        workspace_dir=str(tmp_path),
    )
    assert "<conversation_history>" in multi_prompt
    assert "AAPL is $210.50." in multi_prompt
    assert "<current_user_message>\nCompare it with MSFT.\n</current_user_message>" in multi_prompt


def test_format_conversation_prompt_materializes_images(tmp_path):
    b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii")
    prompt, attachments = format_conversation_prompt(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Read this chart"},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                ],
            }
        ],
        workspace_dir=str(tmp_path),
    )
    assert len(attachments) == 1
    assert Path(attachments[0]).is_file()
    assert attachments[0] in prompt


def test_build_agent_markdown_lists_mcp_tools():
    md = build_agent_markdown(
        "You are Finch.",
        [
            {
                "type": "function",
                "function": {
                    "name": "web_search",
                    "description": "Search the web",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
                        "required": ["query"],
                    },
                },
            }
        ],
    )
    assert "name: finch" in md
    assert "You are Finch." in md
    assert "`web_search(query*, limit)`" in md
    assert 'ServerName="finch"' in md


# ── MCP tool bridge ──────────────────────────────────────────────────────────

class _FakeToolExecutor:
    async def execute_batch_streaming(self, *, tool_calls, context, enable_tool_streaming=True):
        tc = tool_calls[0]
        yield SSEEvent(event="tool_call_start", data={"tool_call_id": tc.id, "tool_name": tc.name})
        yield SSEEvent(event="tool_call_complete", data={"tool_call_id": tc.id, "tool_name": tc.name, "status": "completed"})
        yield SSEEvent(
            event="tools_end",
            data=ToolsEndEvent(
                tool_messages=[
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": [
                            {
                                "type": "text",
                                "text": f'«SOURCE [^1]» (from {tc.name})\n{{"price": 424.2}}',
                            }
                        ],
                    }
                ],
                execution_results=[
                    {
                        "tool_call_id": tc.id,
                        "tool_name": tc.name,
                        "status": "completed",
                        "source_ref": 1,
                        "result_data": {"message": "ok"},
                    }
                ],
            ).model_dump(),
        )


@pytest.mark.asyncio
async def test_mcp_tool_bridge_auth_and_event_ordering():
    queue: asyncio.Queue = asyncio.Queue()
    state: Dict[str, Any] = {"pending_text": "Checking quote..."}
    new_messages: List[Any] = []
    tool_calls_info: List[Dict[str, Any]] = []
    history = ChatHistory()
    ctx = AgentContext(agent_id="a1", user_id="u1", chat_id="c1")

    bridge = AgyMcpToolBridge(
        openai_tools=[
            {
                "type": "function",
                "function": {
                    "name": "get_quote",
                    "description": "Fetch quote",
                    "parameters": {
                        "type": "object",
                        "properties": {"symbol": {"type": "string"}},
                        "required": ["symbol"],
                    },
                },
            }
        ],
        tool_executor=_FakeToolExecutor(),
        context=ctx,
        file_tracker=SandboxFileTracker(),
        event_queue=queue,
        state=state,
        chat_history=history,
        new_messages=new_messages,
        tool_calls_info=tool_calls_info,
    )
    await bridge.start()
    try:
        async with aiohttp.ClientSession() as session:
            # Unauthorized request is rejected
            async with session.post(bridge.url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) as resp:
                assert resp.status == 401

            headers = {"Authorization": bridge.auth_header}

            # initialize
            async with session.post(bridge.url, headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}) as resp:
                assert resp.status == 200
                data = await resp.json()
                assert data["result"]["serverInfo"]["name"] == "finch"

            # tools/list
            async with session.post(bridge.url, headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) as resp:
                data = await resp.json()
                assert [t["name"] for t in data["result"]["tools"]] == ["get_quote"]

            # tools/call
            async with session.post(
                bridge.url,
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "get_quote", "arguments": {"symbol": "NVDA"}},
                },
            ) as resp:
                data = await resp.json()
                assert data["result"]["isError"] is False
                assert "424.2" in data["result"]["content"][0]["text"]
    finally:
        await bridge.stop()

    events: List[SSEEvent] = []
    while not queue.empty():
        events.append(queue.get_nowait())

    event_names = [e.event for e in events]
    assert event_names == [
        "tool_call_detected",
        "message_end",
        "tool_call_start",
        "tool_call_complete",
        "tools_end",
        "thinking",
    ]
    # Pre-tool text was flushed into message_end(tool_calls=[...])
    msg_end = events[1]
    assert msg_end.data["content"] == "Checking quote..."
    assert msg_end.data["tool_calls"][0]["function"]["name"] == "get_quote"
    assert state["pending_text"] == ""
    assert len(new_messages) == 2  # assistant(tool_calls) + tool result
    assert len(tool_calls_info) == 1


# ── BaseAgent & LLMHandler dispatch (mocked subprocess) ──────────────────────

class _FakeStreamReader:
    def __init__(self, lines: List[bytes]):
        self._lines = list(lines)

    async def readline(self) -> bytes:
        if not self._lines:
            return b""
        return self._lines.pop(0)

    async def read(self) -> bytes:
        data = b"".join(self._lines)
        self._lines.clear()
        return data


class _FakeStreamWriter:
    def __init__(self):
        self.written = bytearray()
        self.closed = False

    def write(self, data: bytes) -> None:
        self.written.extend(data)

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class _FakeProc:
    def __init__(self, stdout_lines: List[bytes], stderr_lines: List[bytes] = None, returncode: int = 0):
        self.stdin = _FakeStreamWriter()
        self.stdout = _FakeStreamReader(stdout_lines)
        self.stderr = _FakeStreamReader(stderr_lines or [])
        self.returncode = returncode
        self.terminated = False

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15

    def kill(self) -> None:
        self.terminated = True
        self.returncode = -9

    async def wait(self) -> int:
        return self.returncode


@pytest.mark.asyncio
async def test_base_agent_routes_agy_model_and_tracks_usage(monkeypatch):
    captured: Dict[str, Any] = {}

    stdout_events = [
        json.dumps({"event": "init", "conversation_id": "conv-1", "init": {"model": "gemini-4-neon-high"}}).encode() + b"\n",
        json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "ACTIVE", "text_delta": "NVDA is "}}).encode() + b"\n",
        json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE", "text_delta": "strong.\n"}}).encode() + b"\n",
        json.dumps({
            "event": "result",
            "result": {
                "conversation_id": "conv-1",
                "status": "SUCCESS",
                "response": "NVDA is strong.\n",
                "usage": {
                    "input_tokens": 1200,
                    "output_tokens": 50,
                    "thinking_tokens": 30,
                    "cache_read_tokens": 800,
                    "total_tokens": 1250,
                },
            },
        }).encode() + b"\n",
    ]
    fake_proc = _FakeProc(stdout_events)

    async def _fake_exec(*cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["cwd"] = kwargs.get("cwd")
        # Read settings.json before temp dir is deleted
        settings_idx = cmd.index("--settings") + 1
        captured["settings"] = json.loads(Path(cmd[settings_idx]).read_text())
        return fake_proc

    monkeypatch.setattr("modules.agent.agy_harness._resolve_agy_binary", lambda: "/usr/local/bin/agy")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    chat_id = "test-agy-chat-1"
    LLMHandler.finalize_session(chat_id)
    ctx = AgentContext(agent_id="a1", user_id="u1", chat_id=chat_id)
    agent = BaseAgent(
        context=ctx,
        system_prompt="You are Finch.",
        model=Models.AGY_GEMINI_4_NEON_HIGH,
        tool_names=[],
    )
    history = ChatHistory()
    history.add_user_message("How is NVDA?")

    events: List[SSEEvent] = []
    async for ev in agent.process_message_stream("How is NVDA?", history):
        events.append(ev)

    assert "--model" in captured["cmd"]
    assert captured["cmd"][captured["cmd"].index("--model") + 1] == "gemini-4-neon-high"
    assert captured["settings"]["useG1Credits"] is True
    assert "command(*)" in captured["settings"]["permissions"]["deny"]

    deltas = [e.data["delta"] for e in events if e.event == "assistant_message_delta"]
    assert "".join(deltas) == "NVDA is strong.\n"

    msg_ends = [e for e in events if e.event == "message_end"]
    assert len(msg_ends) == 1
    assert msg_ends[0].data["content"] == "NVDA is strong."

    tracker = LLMHandler.get_session_usage(chat_id)
    assert tracker is not None
    assert tracker.model == "agy/gemini-4-neon-high"
    assert tracker.total_prompt_tokens == 2000  # 1200 + 800
    assert tracker.total_cache_read_tokens == 800
    assert tracker.total_completion_tokens == 50
    LLMHandler.finalize_session(chat_id)


@pytest.mark.asyncio
async def test_llm_handler_direct_acompletion_routes_agy(monkeypatch):
    stdout_events = [
        json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE", "text_delta": "Summary text\n"}}).encode() + b"\n",
        json.dumps({
            "event": "result",
            "result": {
                "status": "SUCCESS",
                "response": "Summary text\n",
                "usage": {"input_tokens": 100, "output_tokens": 10, "cache_read_tokens": 0, "total_tokens": 110},
            },
        }).encode() + b"\n",
    ]
    fake_proc = _FakeProc(stdout_events)

    async def _fake_exec(*cmd, **kwargs):
        return fake_proc

    monkeypatch.setattr("modules.agent.agy_harness._resolve_agy_binary", lambda: "/usr/local/bin/agy")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    handler = LLMHandler(user_id="u1", chat_id="c2")
    resp = await handler.acompletion(
        model="agy/gemini-4-neon-high",
        messages=[{"role": "user", "content": "Summarize."}],
        stream=False,
    )
    assert resp.choices[0].message.content == "Summary text"
    assert resp.usage.prompt_tokens == 100
    assert resp.usage.completion_tokens == 10
