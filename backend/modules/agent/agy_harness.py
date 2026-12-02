"""
Antigravity (AGY) CLI harness adapter for Finch.

Routes `agy/<model-slug>` models (e.g. `agy/gemini-4-neon-high`) through the local
`agy` CLI binary in headless `stream-json` mode, using the user's Google Antigravity
authentication and Google AI (G1) credits (`useG1Credits: true`).

Architecture
------------
- **Agentic turns (`run_agy_harness_streaming`)**:
  Starts a loopback-only (`127.0.0.1:0`), Bearer-authenticated Streamable HTTP MCP
  server (`AgyMcpToolBridge`) exposing Finch's registered tools (`bash` E2B sandbox,
  `web_search`, `news_search`, `scrape_url`, `write_chat_file`, `read_chat_file`,
  `replace_in_chat_file`, brokerage tools, `delegate`, etc.).
  Every MCP `tools/call` executes through Finch's own `ToolExecutor` under an
  `asyncio.Lock`, emitting the exact SSE events (`tool_call_detected`,
  `tool_call_streaming`, `message_end`, `tool_call_start`, `tool_call_complete`,
  `tools_end`), updating `SandboxFileTracker`, preserving `[src:N]` provenance
  citations, and persisting cleanly through `ChatService`.
  Built-in host tools (`command`, `write_file`, `read_file`, `read_url`,
  `execute_url`, `download_url`) are explicitly denied in session-only `--settings`
  so `agy` never touches the host filesystem or runs host shell commands.

- **Single-shot completions (`agy_acompletion`)**:
  Provides a LiteLLM-compatible streaming / non-streaming adapter so direct
  `LLMHandler.acompletion(model="agy/...")` callers also work seamlessly.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple

from aiohttp import web

from core.config import Config
from core.model_registry import agy_model_slug
from schemas.chat_history import ChatHistory, ChatMessage as HistoryChatMessage
from schemas.sse import (
    AssistantMessageDeltaEvent,
    CancelledEvent,
    LLMEndEvent,
    LLMStartEvent,
    MessageEndEvent,
    SSEEvent,
    ThinkingEvent,
    ToolCallDetectedEvent,
    ToolCallStreamingEvent,
)
from utils.logger import get_logger

logger = get_logger(__name__)

# Tools whose file content should be streamed to the UI before execution starts
# (mirrors llm_stream.FILE_STREAMING_TOOLS).
_FILE_STREAMING_TOOLS = {"write_chat_file", "replace_in_chat_file"}

# Default host-side permission denies so the agy harness cannot touch the host
# machine and routes all work through Finch's MCP tools.
_DEFAULT_DENY_PERMISSIONS = [
    "command(*)",
    "write_file(*)",
    "read_file(*)",
    "read_url(*)",
    "execute_url(*)",
    "download_url(*)",
]

# Same deny list minus `read_file(*)` when image attachments are placed inside
# the isolated temporary workspace directory (request-review still blocks any
# outside-workspace reads in headless mode).
_DENY_PERMISSIONS_WITH_ATTACHMENTS = [
    "command(*)",
    "write_file(*)",
    "read_url(*)",
    "execute_url(*)",
    "download_url(*)",
]

_MCP_SERVER_NAME = "finch"


def _resolve_agy_binary() -> str:
    """Resolve the configured `agy` executable or raise an actionable error."""
    configured = (Config.AGY_CLI_BIN or "agy").strip()
    resolved = shutil.which(configured)
    if resolved:
        return resolved
    if os.path.isfile(configured) and os.access(configured, os.X_OK):
        return configured
    raise RuntimeError(
        f"Antigravity CLI ('{configured}') was not found on PATH. "
        "Install `agy` and authenticate once (`agy`) before using agy/* models."
    )


def _extract_text_from_content(content: Any) -> Tuple[str, List[Dict[str, str]]]:
    """Extract plain text and any base64 data-URL images from an OpenAI message content."""
    if content is None:
        return "", []
    if isinstance(content, str):
        return content, []
    if isinstance(content, list):
        parts: List[str] = []
        images: List[Dict[str, str]] = []
        for block in content:
            if not isinstance(block, dict):
                parts.append(str(block))
                continue
            btype = block.get("type")
            if btype == "text":
                text = block.get("text")
                if text:
                    parts.append(text)
            elif btype == "image_url":
                url = (block.get("image_url") or {}).get("url", "")
                if url.startswith("data:") and ";base64," in url:
                    header, b64_data = url.split(";base64,", 1)
                    media_type = header[5:] or "image/png"
                    images.append({"media_type": media_type, "data": b64_data})
        return "\n\n".join(parts), images
    return str(content), []


def _split_system_and_conversation(
    messages: List[Dict[str, Any]],
) -> Tuple[str, List[Dict[str, Any]]]:
    """Split leading system message(s) from conversation turns."""
    system_parts: List[str] = []
    conversation: List[Dict[str, Any]] = []
    for msg in messages:
        if msg.get("role") == "system":
            text, _ = _extract_text_from_content(msg.get("content"))
            if text:
                system_parts.append(text)
        else:
            conversation.append(msg)
    return "\n\n".join(system_parts), conversation


def _materialize_attachments(
    images: List[Dict[str, str]], workspace_dir: str
) -> List[str]:
    """Write base64 image attachments into `<workspace_dir>/attachments/`."""
    if not images:
        return []
    attach_dir = Path(workspace_dir) / "attachments"
    attach_dir.mkdir(parents=True, exist_ok=True)
    ext_map = {
        "image/png": "png",
        "image/jpeg": "jpg",
        "image/jpg": "jpg",
        "image/webp": "webp",
        "image/gif": "gif",
    }
    paths: List[str] = []
    for idx, img in enumerate(images, start=1):
        ext = ext_map.get(img.get("media_type", "").lower(), "png")
        path = attach_dir / f"attachment_{idx}.{ext}"
        try:
            path.write_bytes(base64.b64decode(img["data"]))
            paths.append(str(path))
        except Exception as exc:
            logger.warning(f"Failed to materialize image attachment #{idx}: {exc}")
    return paths


def format_conversation_prompt(
    conversation: List[Dict[str, Any]],
    workspace_dir: Optional[str] = None,
) -> Tuple[str, List[str]]:
    """
    Convert OpenAI-format conversation messages into a single prompt string for `agy`.

    Returns `(prompt_text, attachment_paths)`.
    - On turn 1 (a single user message), returns that user message directly.
    - On multi-turn chats, wraps prior history in `<conversation_history>` and
      places the latest user message in `<current_user_message>`.
    """
    if not conversation:
        return "", []

    all_attachment_paths: List[str] = []

    def _render_message(msg: Dict[str, Any]) -> str:
        role = msg.get("role", "user")
        text, imgs = _extract_text_from_content(msg.get("content"))
        if imgs and workspace_dir:
            paths = _materialize_attachments(imgs, workspace_dir)
            all_attachment_paths.extend(paths)
            if paths:
                note = "\n".join(f"[Attached image saved at: {p}]" for p in paths)
                text = f"{text}\n\n{note}" if text else note

        if role == "assistant":
            lines = []
            if text:
                lines.append(text)
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function") or {}
                lines.append(
                    f"[Tool call: {fn.get('name', 'unknown')}({fn.get('arguments', '{}')})]"
                )
            return "\n".join(lines)
        if role == "tool":
            tool_name = msg.get("name") or "tool"
            # Keep history concise if a prior tool result was huge
            clipped = text if len(text) <= 12_000 else (text[:12_000] + "\n... [truncated in history]")
            return f"[Tool result ({tool_name})]:\n{clipped}"
        return text

    # Fast path: single user message (turn 1)
    if len(conversation) == 1 and conversation[0].get("role") == "user":
        return _render_message(conversation[0]), all_attachment_paths

    # Multi-turn: include prior turns cleanly, then the current user message
    prior = conversation[:-1]
    latest = conversation[-1]

    history_blocks: List[str] = []
    for msg in prior:
        role = msg.get("role", "user").upper()
        rendered = _render_message(msg)
        if rendered:
            history_blocks.append(f"[{role}]\n{rendered}")

    latest_rendered = _render_message(latest)
    if not history_blocks:
        return latest_rendered, all_attachment_paths

    prompt = (
        "<conversation_history>\n"
        + "\n\n".join(history_blocks)
        + "\n</conversation_history>\n\n"
        "<current_user_message>\n"
        + latest_rendered
        + "\n</current_user_message>"
    )
    return prompt, all_attachment_paths


def build_agent_markdown(
    system_prompt: str,
    openai_tools: List[Dict[str, Any]],
) -> str:
    """Build `.agents/agents/finch/agent.md` with Finch's prompt and MCP tool guide."""
    tool_lines: List[str] = []
    for tool_schema in openai_tools:
        fn = tool_schema.get("function") or {}
        name = fn.get("name", "")
        params = (fn.get("parameters") or {}).get("properties") or {}
        required = set((fn.get("parameters") or {}).get("required") or [])
        if params:
            param_sig = ", ".join(
                f"{p}{'*' if p in required else ''}" for p in params.keys()
            )
            tool_lines.append(f"- `{name}({param_sig})`")
        else:
            tool_lines.append(f"- `{name}()`")

    harness_note = ""
    if openai_tools:
        tool_list_md = "\n".join(tool_lines)
        harness_note = (
            "\n\n<tool_harness>\n"
            f"All Finch tools are exposed via the `{_MCP_SERVER_NAME}` MCP server "
            f"(invoke them with `call_mcp_tool`, `ServerName=\"{_MCP_SERVER_NAME}\"`). "
            "Use ONLY these Finch MCP tools for code execution, file I/O, web/news search, "
            "portfolio/brokerage access, and delegation. NEVER invoke built-in host tools "
            "(`run_command`, `view_file`, `write_to_file`, `search_web`, `read_url_content`, etc.) — "
            "host tools are disabled in this environment.\n\n"
            "Available Finch MCP tools (`*` = required parameter):\n"
            f"{tool_list_md}\n"
            "</tool_harness>\n"
        )

    return (
        "---\n"
        "name: finch\n"
        "description: Finch AI financial research and trading assistant\n"
        "---\n"
        f"{system_prompt}{harness_note}"
    )


def build_agy_usage_namespace(usage_dict: Optional[Dict[str, Any]]) -> Optional[SimpleNamespace]:
    """
    Convert `agy`'s usage object to the LiteLLM/OpenAI-style usage object expected by
    `UsageTracker` and `CreditsService`.

    In `agy`, `input_tokens` represents uncached input tokens and `cache_read_tokens`
    represents cached prompt tokens (total input = `input_tokens + cache_read_tokens`).
    """
    if not usage_dict:
        return None
    input_tokens = int(usage_dict.get("input_tokens") or 0)
    output_tokens = int(usage_dict.get("output_tokens") or 0)
    cache_read_tokens = int(usage_dict.get("cache_read_tokens") or 0)
    thinking_tokens = int(usage_dict.get("thinking_tokens") or 0)
    prompt_tokens = input_tokens + cache_read_tokens
    return SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=output_tokens,
        total_tokens=prompt_tokens + output_tokens,
        cache_read_input_tokens=cache_read_tokens,
        cache_creation_input_tokens=0,
        thinking_tokens=thinking_tokens,
    )


class AgyMcpToolBridge:
    """
    Ephemeral loopback Streamable HTTP MCP server bridging `agy` -> Finch's `ToolExecutor`.

    Every `tools/call` executes inside Finch's live `AgentContext`, pushing SSE events
    directly onto `event_queue` in the exact sequence expected by `ChatService` and the UI:
      tool_call_detected -> [tool_call_streaming] -> message_end(tool_calls)
      -> tool_call_start -> ... -> tool_call_complete -> tools_end
    """

    def __init__(
        self,
        *,
        openai_tools: List[Dict[str, Any]],
        tool_executor: Any,
        context: Any,
        file_tracker: Any,
        event_queue: asyncio.Queue,
        state: Dict[str, Any],
        enable_tool_streaming: bool = True,
        chat_logger: Any = None,
        chat_history: Optional[ChatHistory] = None,
        new_messages: Optional[List[HistoryChatMessage]] = None,
        tool_calls_info: Optional[List[Dict[str, Any]]] = None,
    ):
        self._openai_tools = openai_tools
        self._tool_executor = tool_executor
        self._context = context
        self._file_tracker = file_tracker
        self._event_queue = event_queue
        self._state = state
        self._enable_tool_streaming = enable_tool_streaming
        self._chat_logger = chat_logger
        self._chat_history = chat_history
        self._new_messages = new_messages if new_messages is not None else []
        self._tool_calls_info = tool_calls_info if tool_calls_info is not None else []

        self._auth_token = secrets.token_urlsafe(24)
        self._tool_lock = asyncio.Lock()
        self._tool_counter = 0
        self._runner: Optional[web.AppRunner] = None
        self._port: Optional[int] = None

    @property
    def url(self) -> str:
        assert self._port is not None, "AgyMcpToolBridge not started"
        return f"http://127.0.0.1:{self._port}/mcp"

    @property
    def auth_header(self) -> str:
        return f"Bearer {self._auth_token}"

    def _mcp_tool_definitions(self) -> List[Dict[str, Any]]:
        mcp_tools: List[Dict[str, Any]] = []
        for schema in self._openai_tools:
            fn = schema.get("function") or {}
            mcp_tools.append({
                "name": fn.get("name", ""),
                "description": fn.get("description", ""),
                "inputSchema": fn.get(
                    "parameters", {"type": "object", "properties": {}}
                ),
            })
        return mcp_tools

    async def start(self) -> None:
        app = web.Application()
        app.router.add_post("/mcp", self._handle_mcp_request)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self._port = site._server.sockets[0].getsockname()[1]
        logger.debug(f"AGY MCP tool bridge listening on {self.url}")

    async def stop(self) -> None:
        if self._runner is not None:
            try:
                await self._runner.cleanup()
            except Exception as exc:
                logger.debug(f"AGY MCP bridge cleanup error (non-fatal): {exc}")
            self._runner = None
            self._port = None

    async def _handle_mcp_request(self, request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != self.auth_header:
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": "Unauthorized"}},
                status=401,
            )

        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                status=400,
            )

        method = body.get("method")
        req_id = body.get("id")

        if method == "initialize":
            return web.json_response({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": _MCP_SERVER_NAME, "version": "1.0.0"},
                },
            })

        if method == "notifications/initialized":
            return web.Response(status=202)

        if method == "tools/list":
            return web.json_response({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": self._mcp_tool_definitions()},
            })

        if method == "tools/call":
            params = body.get("params") or {}
            tool_name = params.get("name", "")
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict):
                arguments = {}
            text_result, is_error = await self._execute_finch_tool(tool_name, arguments)
            return web.json_response({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": text_result}],
                    "isError": is_error,
                },
            })

        # Gracefully reject optional/unsupported MCP probe methods (e.g. server/discover)
        return web.json_response({
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        })

    async def _execute_finch_tool(
        self, tool_name: str, arguments: Dict[str, Any]
    ) -> Tuple[str, bool]:
        """Run a Finch tool through `ToolExecutor` and emit Finch SSE events."""
        from modules.tools import ToolCallRequest

        if self._context.is_cancelled():
            return "Cancelled: user sent a new message.", True

        # Serialize tool execution emission so ChatService's single
        # `pending_assistant_msg` never interleaves across parallel MCP calls.
        async with self._tool_lock:
            idx = self._tool_counter
            self._tool_counter += 1
            tool_call_id = f"agy_tc_{uuid.uuid4().hex[:12]}"
            args_json = json.dumps(arguments, default=str)

            tool_call_dict = {
                "id": tool_call_id,
                "type": "function",
                "function": {"name": tool_name, "arguments": args_json},
            }

            # 1. Emit tool_call_detected
            await self._event_queue.put(
                SSEEvent(
                    event="tool_call_detected",
                    data=ToolCallDetectedEvent(
                        tool_call_id=tool_call_id,
                        tool_name=tool_name,
                        index=idx,
                    ).model_dump(),
                )
            )

            # 2. Stream file content chunks for file-writing tools (matches llm_stream)
            if tool_name in _FILE_STREAMING_TOOLS:
                filename = arguments.get("filename", "unknown")
                file_content = (
                    arguments.get("file_content", "")
                    if tool_name == "write_chat_file"
                    else arguments.get("new_str", "")
                )
                if file_content:
                    chunk_size = 500
                    for i in range(0, len(file_content), chunk_size):
                        await self._event_queue.put(
                            SSEEvent(
                                event="tool_call_streaming",
                                data=ToolCallStreamingEvent(
                                    tool_call_id=tool_call_id,
                                    tool_name=tool_name,
                                    arguments_delta="",
                                    filename=filename,
                                    file_content_delta=file_content[i : i + chunk_size],
                                ).model_dump(),
                            )
                        )

            # 3. Flush any pre-tool assistant text into message_end(tool_calls=[...])
            pre_tool_text = self._state.get("pending_text", "")
            self._state["pending_text"] = ""

            assistant_msg = {
                "role": "assistant",
                "content": pre_tool_text,
                "tool_calls": [tool_call_dict],
            }
            hist_assistant = HistoryChatMessage.from_dict(assistant_msg)
            self._new_messages.append(hist_assistant)
            if self._chat_history is not None:
                self._chat_history.add_message(hist_assistant)

            await self._event_queue.put(
                SSEEvent(
                    event="message_end",
                    data=MessageEndEvent(
                        content=pre_tool_text,
                        tool_calls=[tool_call_dict],
                        reasoning=None,
                    ).model_dump(),
                )
            )

            # 4. Execute through Finch's ToolExecutor and forward all SSE events
            tool_messages: List[Dict[str, Any]] = []
            execution_results: List[Dict[str, Any]] = []
            req = ToolCallRequest(id=tool_call_id, name=tool_name, arguments=arguments)

            async for event in self._tool_executor.execute_batch_streaming(
                tool_calls=[req],
                context=self._context,
                enable_tool_streaming=self._enable_tool_streaming,
            ):
                if event.event == "tools_end":
                    tool_messages = event.data.get("tool_messages", [])
                    execution_results = event.data.get("execution_results", [])
                    self._tool_calls_info.extend(execution_results)
                await self._event_queue.put(event)

            # 5. Track sandbox files (mirrors BaseAgent.run_tool_loop_streaming)
            self._file_tracker.next_turn()
            files_changed = False
            if tool_name == "bash":
                prev_count = self._file_tracker.file_count
                cmd = arguments.get("command") or arguments.get("cmd") or ""
                self._file_tracker.process_bash_command(cmd)
                if self._file_tracker.file_count != prev_count:
                    files_changed = True
            elif tool_name == "write_chat_file":
                filename = arguments.get("filename", "")
                file_content = arguments.get("file_content", "")
                if filename:
                    line_count = file_content.count("\n") + 1 if file_content else 0
                    self._file_tracker.track_file(filename, line_count, "write_chat_file")
                    files_changed = True

            if files_changed and tool_messages:
                manifest = self._file_tracker.get_manifest()
                if manifest:
                    raw_last = tool_messages[-1].get("content", "")
                    if isinstance(raw_last, list):
                        tool_messages[-1]["content"] = list(raw_last) + [
                            {"type": "text", "text": f"\n\n{manifest}"}
                        ]
                    else:
                        tool_messages[-1]["content"] = f"{raw_last}\n\n{manifest}"

            if self._chat_logger and tool_messages:
                self._chat_logger.add_tool_results(tool_messages)

            for tool_msg in tool_messages:
                hist_tool = HistoryChatMessage.from_dict(tool_msg)
                self._new_messages.append(hist_tool)
                if self._chat_history is not None:
                    self._chat_history.add_message(hist_tool)

            # 6. Show thinking indicator while agy processes the tool result
            await self._event_queue.put(
                SSEEvent(
                    event="thinking",
                    data=ThinkingEvent(
                        message="Processing results and formulating response..."
                    ).model_dump(),
                )
            )

            # Extract text payload to return to agy via MCP
            if tool_messages:
                llm_text, _ = _extract_text_from_content(tool_messages[0].get("content", ""))
            else:
                llm_text = json.dumps({"success": False, "error": "No tool output returned"})

            is_error = any(
                (r.get("status") == "error") or bool(r.get("error"))
                for r in execution_results
            )

            if "requires_user_input" in llm_text or "Waiting for user response" in llm_text:
                llm_text += (
                    "\n\n[Note: This tool requires user input. Stop calling tools and "
                    "wait for the user's reply.]"
                )

            return llm_text, is_error


async def _terminate_process(proc: asyncio.subprocess.Process) -> None:
    """Gracefully terminate a subprocess, escalating to kill if needed."""
    if proc.returncode is not None:
        return
    try:
        proc.terminate()
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=2.0)
    except asyncio.TimeoutError:
        try:
            proc.kill()
            await proc.wait()
        except ProcessLookupError:
            pass


async def run_agy_harness_streaming(
    *,
    messages: List[Dict[str, Any]],
    openai_tools: List[Dict[str, Any]],
    model: str,
    context: Any,
    tool_executor: Any,
    file_tracker: Any,
    enable_tool_streaming: bool = True,
    chat_logger: Any = None,
    chat_history: Optional[ChatHistory] = None,
    new_messages: Optional[List[HistoryChatMessage]] = None,
    tool_calls_info: Optional[List[Dict[str, Any]]] = None,
) -> AsyncGenerator[SSEEvent, None]:
    """
    Execute an agent turn through the Antigravity CLI (`agy`) harness.

    Yields Finch `SSEEvent`s matching `BaseAgent.run_tool_loop_streaming`.
    """
    from .llm_handler import LLMHandler

    agy_bin = _resolve_agy_binary()
    model_slug = agy_model_slug(model)
    system_prompt, conversation = _split_system_and_conversation(messages)

    yield SSEEvent(
        event="llm_start",
        data=LLMStartEvent(message_count=len(messages)).model_dump(),
    )

    event_queue: asyncio.Queue = asyncio.Queue()
    state: Dict[str, Any] = {
        "pending_text": "",
        "any_delta_emitted": False,
        "result_event": None,
        "error": None,
        "cancelled": False,
    }

    bridge: Optional[AgyMcpToolBridge] = None
    if openai_tools:
        bridge = AgyMcpToolBridge(
            openai_tools=openai_tools,
            tool_executor=tool_executor,
            context=context,
            file_tracker=file_tracker,
            event_queue=event_queue,
            state=state,
            enable_tool_streaming=enable_tool_streaming,
            chat_logger=chat_logger,
            chat_history=chat_history,
            new_messages=new_messages,
            tool_calls_info=tool_calls_info,
        )
        await bridge.start()

    start_time = time.time()
    first_chunk_time: Optional[float] = None
    stderr_lines: List[str] = []

    try:
        with tempfile.TemporaryDirectory(prefix="finch_agy_") as tmpdir:
            prompt_text, attachment_paths = format_conversation_prompt(
                conversation, workspace_dir=tmpdir
            )

            agents_root = Path(tmpdir) / ".agents"
            agent_dir = agents_root / "agents" / _MCP_SERVER_NAME
            agent_dir.mkdir(parents=True, exist_ok=True)

            # Write custom Finch agent system prompt
            (agent_dir / "agent.md").write_text(
                build_agent_markdown(system_prompt, openai_tools),
                encoding="utf-8",
            )

            # Write workspace MCP config pointing at our ephemeral bridge
            if bridge is not None:
                mcp_cfg = {
                    "mcpServers": {
                        _MCP_SERVER_NAME: {
                            "serverUrl": bridge.url,
                            "headers": {"Authorization": bridge.auth_header},
                            "timeoutSeconds": 600,
                        }
                    }
                }
                (agents_root / "mcp_config.json").write_text(
                    json.dumps(mcp_cfg), encoding="utf-8"
                )

            # Write session-only settings JSON (Google AI credits + tool scoping)
            deny_rules = (
                list(_DENY_PERMISSIONS_WITH_ATTACHMENTS)
                if attachment_paths
                else list(_DEFAULT_DENY_PERMISSIONS)
            )
            allow_rules = [f"mcp({_MCP_SERVER_NAME}/*)"] if bridge is not None else []
            settings_payload = {
                "useG1Credits": bool(Config.AGY_USE_G1_CREDITS),
                "toolPermission": "request-review",
                "permissions": {
                    "allow": allow_rules,
                    "deny": deny_rules,
                },
            }
            settings_path = Path(tmpdir) / "settings.json"
            settings_path.write_text(json.dumps(settings_payload), encoding="utf-8")

            cmd = [
                agy_bin,
                "--input-format", "stream-json",
                "--output-format", "stream-json",
                "--model", model_slug,
                "--agent", _MCP_SERVER_NAME,
                "--disable-slash-commands",
                "--settings", str(settings_path),
            ]
            if Config.AGY_PRINT_TIMEOUT:
                cmd.extend(["--print-timeout", Config.AGY_PRINT_TIMEOUT])

            logger.info(
                f"🚀 Launching AGY harness: model={model_slug} "
                f"(useG1Credits={Config.AGY_USE_G1_CREDITS}, tools={len(openai_tools)})"
            )

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=tmpdir,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            # Send prompt over stdin NDJSON (avoids OS ARG_MAX limits) and close stdin
            user_msg_line = (
                json.dumps({"event": "user", "message": {"content": prompt_text}}) + "\n"
            )
            assert proc.stdin is not None
            proc.stdin.write(user_msg_line.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()

            async def _read_stderr() -> None:
                assert proc.stderr is not None
                while True:
                    raw = await proc.stderr.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").rstrip()
                    if line:
                        stderr_lines.append(line)
                        logger.debug(f"[agy stderr] {line}")

            async def _read_stdout() -> None:
                nonlocal first_chunk_time
                assert proc.stdout is not None
                try:
                    while True:
                        raw = await proc.stdout.readline()
                        if not raw:
                            break
                        line = raw.decode("utf-8", errors="replace").strip()
                        if not line:
                            continue
                        try:
                            evt = json.loads(line)
                        except json.JSONDecodeError:
                            logger.debug(f"[agy non-json stdout] {line[:200]}")
                            continue

                        evt_type = evt.get("event")
                        if evt_type == "step_update":
                            su = evt.get("step_update") or {}
                            if su.get("step_type") == "agent_response":
                                delta = su.get("text_delta")
                                if delta:
                                    if first_chunk_time is None:
                                        first_chunk_time = time.time()
                                    state["pending_text"] += delta
                                    state["any_delta_emitted"] = True
                                    await event_queue.put(
                                        SSEEvent(
                                            event="assistant_message_delta",
                                            data=AssistantMessageDeltaEvent(
                                                delta=delta
                                            ).model_dump(),
                                        )
                                    )
                        elif evt_type == "result":
                            state["result_event"] = evt.get("result") or {}
                except Exception as exc:
                    state["error"] = exc
                finally:
                    await event_queue.put(None)  # Sentinel: stdout stream closed

            async def _watch_cancel() -> None:
                cancel_event = getattr(context, "cancel_event", None)
                if cancel_event is None:
                    return
                await cancel_event.wait()
                state["cancelled"] = True
                logger.info("🛑 AGY harness cancelled by user — terminating subprocess")
                await _terminate_process(proc)

            stderr_task = asyncio.create_task(_read_stderr())
            stdout_task = asyncio.create_task(_read_stdout())
            cancel_task = asyncio.create_task(_watch_cancel())

            try:
                while True:
                    item = await event_queue.get()
                    if item is None:
                        break
                    yield item
            finally:
                cancel_task.cancel()
                try:
                    await cancel_task
                except asyncio.CancelledError:
                    pass
                await _terminate_process(proc)
                await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)

            if state["cancelled"] or context.is_cancelled():
                yield SSEEvent(
                    event="cancelled",
                    data=CancelledEvent(reason="User sent a new message").model_dump(),
                )
                return

            if state["error"] is not None:
                raise state["error"]

            result = state["result_event"] or {}
            status = result.get("status")
            if status and status != "SUCCESS":
                err_msg = result.get("error") or "\n".join(stderr_lines[-5:]) or f"AGY exited with status {status}"
                raise RuntimeError(f"AGY harness error ({status}): {err_msg}")
            if not result and proc.returncode not in (0, None):
                err_msg = "\n".join(stderr_lines[-5:]) or f"agy exited with code {proc.returncode}"
                raise RuntimeError(f"AGY harness failed: {err_msg}")

            if result.get("denied_actions"):
                logger.warning(
                    f"⚠️ AGY harness reported denied built-in actions: {result['denied_actions']}"
                )

            # Finalize text response
            final_text = state["pending_text"]
            if not final_text and result.get("response"):
                final_text = result["response"]
                yield SSEEvent(
                    event="assistant_message_delta",
                    data=AssistantMessageDeltaEvent(delta=final_text).model_dump(),
                )

            # Strip trailing single newline added by CLI formatting if desired?
            # Keep exact model text except leading/trailing whitespace-only noise
            final_text = final_text.rstrip("\n") if final_text.endswith("\n") else final_text

            # Record usage in LLMHandler's session tracker so CreditsService deducts credits
            usage_ns = build_agy_usage_namespace(result.get("usage"))
            if usage_ns is not None:
                duration_ms = (time.time() - start_time) * 1000
                handler = LLMHandler(
                    user_id=context.user_id,
                    chat_id=context.chat_id,
                    chat_logger=chat_logger,
                )
                handler._log_usage_stats(
                    usage_ns,
                    duration_ms=duration_ms,
                    first_chunk_time=first_chunk_time,
                    start_time=start_time,
                    model=model,
                )

            # Emit llm_end + final message_end so ChatService enforces citations & saves to DB
            yield SSEEvent(
                event="llm_end",
                data=LLMEndEvent(
                    content=final_text,
                    tool_calls=[],
                    reasoning=None,
                ).model_dump(),
            )
            if final_text:
                yield SSEEvent(
                    event="message_end",
                    data=MessageEndEvent(
                        content=final_text,
                        tool_calls=None,
                        reasoning=None,
                    ).model_dump(),
                )

            assistant_msg = {"role": "assistant", "content": final_text}
            hist_msg = HistoryChatMessage.from_dict(assistant_msg)
            if new_messages is not None:
                new_messages.append(hist_msg)
            if chat_history is not None:
                chat_history.add_message(hist_msg)

    finally:
        if bridge is not None:
            await bridge.stop()


async def agy_acompletion(**kwargs) -> Any:
    """
    LiteLLM-compatible single-shot completion via the `agy` CLI harness.

    Used when a caller invokes `LLMHandler.acompletion(model="agy/...", ...)`
    directly (outside `BaseAgent`). Supports both `stream=False` and `stream=True`.
    """
    model = kwargs.get("model", "")
    model_slug = agy_model_slug(model)
    messages = kwargs.get("messages") or []
    is_streaming = bool(kwargs.get("stream", False))

    agy_bin = _resolve_agy_binary()
    system_prompt, conversation = _split_system_and_conversation(messages)

    async def _run_stream() -> AsyncGenerator[Any, None]:
        with tempfile.TemporaryDirectory(prefix="finch_agy_llm_") as tmpdir:
            prompt_text, attachment_paths = format_conversation_prompt(
                conversation, workspace_dir=tmpdir
            )

            agents_root = Path(tmpdir) / ".agents"
            agent_dir = agents_root / "agents" / _MCP_SERVER_NAME
            agent_dir.mkdir(parents=True, exist_ok=True)
            (agent_dir / "agent.md").write_text(
                build_agent_markdown(
                    system_prompt or "You are a helpful AI assistant.", []
                ),
                encoding="utf-8",
            )

            deny_rules = (
                list(_DENY_PERMISSIONS_WITH_ATTACHMENTS)
                if attachment_paths
                else list(_DEFAULT_DENY_PERMISSIONS)
            )
            settings_path = Path(tmpdir) / "settings.json"
            settings_path.write_text(
                json.dumps({
                    "useG1Credits": bool(Config.AGY_USE_G1_CREDITS),
                    "toolPermission": "request-review",
                    "permissions": {"allow": [], "deny": deny_rules},
                }),
                encoding="utf-8",
            )

            cmd = [
                agy_bin,
                "--input-format", "stream-json",
                "--output-format", "stream-json",
                "--model", model_slug,
                "--agent", _MCP_SERVER_NAME,
                "--disable-slash-commands",
                "--settings", str(settings_path),
            ]
            if Config.AGY_PRINT_TIMEOUT:
                cmd.extend(["--print-timeout", Config.AGY_PRINT_TIMEOUT])

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=tmpdir,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            assert proc.stdin is not None
            proc.stdin.write(
                (json.dumps({"event": "user", "message": {"content": prompt_text}}) + "\n").encode("utf-8")
            )
            await proc.stdin.drain()
            proc.stdin.close()

            result_event: Dict[str, Any] = {}
            emitted_any = False

            try:
                assert proc.stdout is not None
                while True:
                    raw = await proc.stdout.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        evt = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    evt_type = evt.get("event")
                    if evt_type == "step_update":
                        su = evt.get("step_update") or {}
                        if su.get("step_type") == "agent_response" and su.get("text_delta"):
                            emitted_any = True
                            yield SimpleNamespace(
                                choices=[
                                    SimpleNamespace(
                                        delta=SimpleNamespace(
                                            content=su["text_delta"],
                                            reasoning_content=None,
                                            tool_calls=None,
                                        ),
                                        finish_reason=None,
                                    )
                                ],
                                usage=None,
                            )
                    elif evt_type == "result":
                        result_event = evt.get("result") or {}
            finally:
                stderr_data = await proc.stderr.read() if proc.stderr else b""
                await proc.wait()

            status = result_event.get("status")
            if status and status != "SUCCESS":
                err = result_event.get("error") or stderr_data.decode("utf-8", errors="replace")
                raise RuntimeError(f"AGY completion error ({status}): {err}")
            if not result_event and proc.returncode not in (0, None):
                raise RuntimeError(
                    f"AGY completion failed (exit {proc.returncode}): "
                    f"{stderr_data.decode('utf-8', errors='replace')}"
                )

            if not emitted_any and result_event.get("response"):
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(
                                content=result_event["response"],
                                reasoning_content=None,
                                tool_calls=None,
                            ),
                            finish_reason=None,
                        )
                    ],
                    usage=None,
                )

            usage_ns = build_agy_usage_namespace(result_event.get("usage"))
            yield SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(
                            content=None,
                            reasoning_content=None,
                            tool_calls=None,
                        ),
                        finish_reason="stop",
                    )
                ],
                usage=usage_ns,
            )

    if is_streaming:
        return _run_stream()

    # Non-streaming: collect stream into a single LiteLLM-like response object
    content_parts: List[str] = []
    usage_ns = None
    async for chunk in _run_stream():
        if chunk.choices and chunk.choices[0].delta.content:
            content_parts.append(chunk.choices[0].delta.content)
        if chunk.usage is not None:
            usage_ns = chunk.usage

    full_text = "".join(content_parts)
    if full_text.endswith("\n"):
        full_text = full_text[:-1]

    return SimpleNamespace(
        model=model,
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    role="assistant",
                    content=full_text,
                    tool_calls=None,
                ),
                finish_reason="stop",
            )
        ],
        usage=usage_ns,
    )
