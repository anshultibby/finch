"""
Standalone LLM streaming functions - clean separation from agent logic

**Streaming Architecture:**

Event Flow: LLM Stream → Agent → Chat Service → Client
            
Phase 1: LLM Response
  - assistant_message_delta (text content streams as LLM generates)
  
Phase 2: File Content (AFTER LLM completes)
  - tool_call_streaming (file content streams for write_chat_file/replace_in_chat_file)
  
Phase 3: Tool Execution (handled by agent/executor)
  - tool_call_start
  - tool_call_complete
  - tools_end

This ordering is critical to prevent message reordering bugs where file content
interleaves with assistant messages during multi-turn conversations.
"""
from typing import List, Dict, Any, Optional, AsyncGenerator, Callable
import json
import asyncio
import time
import traceback as traceback_module
from pathlib import Path
from datetime import datetime, timezone
from schemas.sse import SSEEvent, LLMStartEvent, LLMEndEvent, AssistantMessageDeltaEvent, ThinkingDeltaEvent, ToolCallStreamingEvent, ToolCallDetectedEvent
from .llm_handler import LLMHandler
from .llm_config import LLMConfig
from .message_processor import validate_and_fix_tool_calls, enforce_tool_call_sequence
from utils.logger import get_logger

logger = get_logger(__name__)

# Tools that should have their file content streamed to the UI
# These are streamed AFTER LLM completes to prevent interleaving with message deltas
FILE_STREAMING_TOOLS = {'write_chat_file', 'replace_in_chat_file'}


from core.model_registry import caching_style, wants_stream_usage, extract_cache_tokens




# Track call index per chat for cache diagnostics
_call_counters: Dict[str, int] = {}


def _msg_tokens(msg: Dict[str, Any]) -> int:
    """Rough token estimate for a single message."""
    chars = 0
    content = msg.get("content") or ""
    if isinstance(content, str):
        chars += len(content)
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, dict):
                chars += len(block.get("text", ""))
    for tc in msg.get("tool_calls") or []:
        args = tc.get("function", {}).get("arguments", "")
        chars += len(args) if isinstance(args, str) else 0
    return chars // 4


def _log_cache_diagnostics(
    chat_id: Optional[str],
    call_idx: int,
    messages: List[Dict[str, Any]],
    tools: List[Dict[str, Any]],
    usage_info: Any,
) -> None:
    """Write per-call cache diagnostics to chat_logs for offline analysis."""
    if not chat_id:
        return
    # Same gate as every other chat_logs writer. Without it this walks the whole
    # chat_logs tree and appends a jsonl file on every single LLM call in prod.
    from core.config import Config
    if not Config.DEBUG_CHAT_LOGS:
        return
    try:
        from .chat_logger import get_chat_log_dir
        backend_dir = Path(__file__).resolve().parent.parent.parent
        log_dir = get_chat_log_dir(chat_id, backend_dir)
        cache_log = log_dir / "cache_diagnostics.jsonl"

        breakpoint_positions = []
        for i, msg in enumerate(messages):
            content = msg.get("content")
            has_bp = False
            if isinstance(content, list):
                has_bp = any(
                    isinstance(b, dict) and "cache_control" in b
                    for b in content
                )
            if has_bp:
                breakpoint_positions.append({
                    "index": i,
                    "role": msg.get("role", "?"),
                    "est_tokens": _msg_tokens(msg),
                    "prefix_tokens": sum(_msg_tokens(messages[j]) for j in range(i + 1)),
                })

        tool_bp = None
        for i, t in enumerate(tools or []):
            if "cache_control" in t:
                tool_bp = {"tool_index": i, "tool_name": t.get("function", {}).get("name", "?")}

        per_msg = [
            {"i": i, "role": m.get("role", "?"), "tokens": _msg_tokens(m)}
            for i, m in enumerate(messages)
        ]

        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "call_idx": call_idx,
            "cache_mode": "automatic",
            "msg_count": len(messages),
            "tool_count": len(tools or []),
            "breakpoints": breakpoint_positions,
            "tool_breakpoint": tool_bp,
            "messages": per_msg,
        }

        if usage_info:
            cache_read, cache_creation = extract_cache_tokens(usage_info)
            entry["usage"] = {
                "prompt_tokens": getattr(usage_info, "prompt_tokens", 0),
                "completion_tokens": getattr(usage_info, "completion_tokens", 0),
                "cache_read": cache_read,
                "cache_creation": cache_creation,
            }

        cache_log.parent.mkdir(parents=True, exist_ok=True)
        with open(cache_log, "a") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception as exc:
        logger.debug(f"Cache diagnostics log failed (non-fatal): {exc}")


def _to_openai_image_block(block: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Convert Anthropic or OpenAI image content blocks to OpenAI `image_url` format."""
    if not isinstance(block, dict):
        return None
    btype = block.get("type")
    if btype == "image_url" and isinstance(block.get("image_url"), dict):
        return block
    if btype == "image" and isinstance(block.get("source"), dict):
        src = block["source"]
        if src.get("type") == "base64" and src.get("data"):
            mt = src.get("media_type") or "image/png"
            return {"type": "image_url", "image_url": {"url": f"data:{mt};base64,{src['data']}"}}
        if src.get("type") == "url" and src.get("url"):
            return {"type": "image_url", "image_url": {"url": src["url"]}}
    return None


_THOUGHT_ID_SEPARATOR = "__thought__"


def _is_native_gemini(model_name: str) -> bool:
    """True when `model_name` routes through LiteLLM's native Gemini adapter
    (as opposed to an explicit `openai/` OpenAI-compatible proxy route)."""
    from core.model_registry import resolve as _resolve_model

    return (
        _resolve_model(model_name).provider == "gemini"
        and not (model_name or "").lower().startswith("openai/")
    )


def normalize_tool_calls_for_provider(
    messages: List[Dict[str, Any]],
    model_name: str,
) -> List[Dict[str, Any]]:
    """Normalize provider-specific tool_call metadata across Gemini and non-Gemini models.

    1. **Targeting native Gemini:** Existing chats created while Gemini 4 Neon used
       Google's `/v1beta/openai/` endpoint stored `thought_signature` under
       `extra_content.google.thought_signature`, whereas LiteLLM's native Gemini
       adapter reads `provider_specific_fields.thought_signature` (or `__thought__`
       embedded in `id`). Promote legacy `extra_content` signatures into
       `provider_specific_fields` so in-flight chats resume cleanly.
    2. **Targeting non-Gemini (Anthropic, OpenAI, Z.ai):** Strip Gemini-only
       `extra_content` / `provider_specific_fields` keys AND strip LiteLLM's
       `__thought__<base64>` suffix from `tc["id"]` and matching `role="tool"`
       `tool_call_id` values (base64 contains `+`, `/`, `=`, which Anthropic rejects
       with HTTP 400 because `tool_use.id` must match `^[a-zA-Z0-9_-]+$`).
    """
    from core.model_registry import resolve as _resolve_model

    provider = _resolve_model(model_name).provider
    if provider == "gemini":
        if not _is_native_gemini(model_name):
            return messages
        out: List[Dict[str, Any]] = []
        for m in messages:
            if m.get("role") == "assistant" and m.get("tool_calls"):
                updated_tcs = []
                changed = False
                for tc in m["tool_calls"]:
                    psf = tc.get("provider_specific_fields")
                    has_psf_sig = isinstance(psf, dict) and bool(psf.get("thought_signature"))
                    extra = tc.get("extra_content")
                    legacy_sig = (
                        extra.get("google", {}).get("thought_signature")
                        if isinstance(extra, dict) and isinstance(extra.get("google"), dict)
                        else None
                    )
                    if legacy_sig and not has_psf_sig:
                        merged_psf = {**(psf if isinstance(psf, dict) else {}), "thought_signature": legacy_sig}
                        tc = {**tc, "provider_specific_fields": merged_psf}
                        changed = True
                    updated_tcs.append(tc)
                if changed:
                    m = {**m, "tool_calls": updated_tcs}
            out.append(m)
        return out

    # Non-Gemini target: strip thought metadata & sanitize `__thought__...` IDs.
    id_map: Dict[str, str] = {}
    used_ids: set[str] = {
        tc["id"]
        for m in messages
        if m.get("role") == "assistant"
        for tc in (m.get("tool_calls") or [])
        if isinstance(tc.get("id"), str) and _THOUGHT_ID_SEPARATOR not in tc["id"]
    }

    def _clean_id(raw_id: Any) -> Any:
        if not isinstance(raw_id, str) or _THOUGHT_ID_SEPARATOR not in raw_id:
            return raw_id
        if raw_id in id_map:
            return id_map[raw_id]
        base = raw_id.split(_THOUGHT_ID_SEPARATOR, 1)[0] or "call"
        candidate = base
        suffix = 2
        while candidate in used_ids:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used_ids.add(candidate)
        id_map[raw_id] = candidate
        return candidate

    cleaned: List[Dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            new_tcs = []
            for tc in m["tool_calls"]:
                stripped = {
                    k: v
                    for k, v in tc.items()
                    if k not in ("extra_content", "provider_specific_fields")
                }
                if "id" in stripped:
                    stripped["id"] = _clean_id(stripped["id"])
                new_tcs.append(stripped)
            cleaned.append({**m, "tool_calls": new_tcs})
        elif role == "tool" and isinstance(m.get("tool_call_id"), str) and _THOUGHT_ID_SEPARATOR in m["tool_call_id"]:
            cleaned.append({**m, "tool_call_id": _clean_id(m["tool_call_id"])})
        else:
            cleaned.append(m)
    return cleaned


def normalize_images_for_provider(
    messages: List[Dict[str, Any]],
    model_name: str,
) -> List[Dict[str, Any]]:
    """Normalize multimodal image blocks for providers that reject images in `role="tool"`.

    Tool execution (e.g. `read_chat_file` on a generated chart PNG) stores
    images as `{"type": "image", "source": {"type": "base64", ...}}` blocks
    inside `role="tool"` messages.

    - **Anthropic, AGY, and native Gemini** (`gemini/*` via LiteLLM >= 1.112.0)
      handle multimodal images natively inside `role="tool"` (Anthropic `tool_result`
      image blocks; Gemini `functionResponse.parts` `inline_data`), so messages pass
      through untouched.
    - **OpenAI, Z.ai, and explicit `openai/`-routed models** reject both
      `type: "image"` and `type: "image_url"` inside `role="tool"` with HTTP 400.
      For those providers, strip image blocks from `role="tool"` (preserving text)
      and emit them as OpenAI `image_url` blocks in a `role="user"` message
      immediately after that turn's contiguous `role="tool"` block, and convert
      any Anthropic-style image blocks in `role="user"` messages to `image_url`.
    """
    from core.model_registry import resolve as _resolve_model

    provider = _resolve_model(model_name).provider
    if provider in ("anthropic", "agy") or _is_native_gemini(model_name):
        return messages

    out: List[Dict[str, Any]] = []
    pending_tool_images: List[Dict[str, Any]] = []

    def _flush_pending_into(next_msg: Optional[Dict[str, Any]] = None) -> bool:
        """Flush buffered tool images. If `next_msg` is already a user message,
        prepend them into it to avoid consecutive `role="user"` turns."""
        nonlocal pending_tool_images
        if not pending_tool_images:
            return False
        imgs = pending_tool_images
        pending_tool_images = []
        if next_msg is not None and next_msg.get("role") == "user":
            content = next_msg.get("content")
            if isinstance(content, list):
                merged = imgs + [(_to_openai_image_block(b) or b) for b in content]
            elif isinstance(content, str) and content:
                merged = imgs + [{"type": "text", "text": content}]
            else:
                merged = imgs
            out.append({**next_msg, "content": merged})
            return True
        out.append({"role": "user", "content": imgs})
        return False

    for m in messages:
        role = m.get("role")
        if role != "tool" and pending_tool_images:
            consumed = _flush_pending_into(m)
            if consumed:
                continue

        content = m.get("content")
        if role == "tool" and isinstance(content, list):
            text_blocks: List[Dict[str, Any]] = []
            img_blocks: List[Dict[str, Any]] = []
            for block in content:
                converted = _to_openai_image_block(block)
                if converted is not None:
                    img_blocks.append(converted)
                else:
                    text_blocks.append(block)
            if img_blocks:
                caption = " ".join(
                    b.get("text", "").strip()
                    for b in text_blocks
                    if isinstance(b, dict) and b.get("type") == "text" and b.get("text")
                ).strip()
                tool_note = (
                    f"{caption} (Image attached in the following user message.)"
                    if caption
                    else "Image attached in the following user message."
                )
                out.append({**m, "content": [{"type": "text", "text": tool_note}]})
                if caption:
                    pending_tool_images.append({"type": "text", "text": caption})
                pending_tool_images.extend(img_blocks)
            else:
                out.append(m)
        elif role == "user" and isinstance(content, list):
            converted_blocks = [(_to_openai_image_block(b) or b) for b in content]
            out.append({**m, "content": converted_blocks})
        else:
            out.append(m)

    if pending_tool_images:
        _flush_pending_into(None)

    return out


async def stream_llm_response(
    messages: List[Dict[str, Any]],
    tools: List[Dict[str, Any]],
    llm_config: LLMConfig,
    user_id: str,
    chat_id: Optional[str] = None,
    on_content_delta: Optional[Callable[[str], AsyncGenerator[SSEEvent, None]]] = None,
    chat_logger = None
) -> AsyncGenerator[SSEEvent, None]:
    """
    Stream LLM response and yield SSE events with robust ordering guarantees.
    
    **Event Ordering (Critical for UI):**
    1. `llm_start` - LLM call begins
    2. `assistant_message_delta` events - Assistant text content streams
    3. `tool_call_streaming` events - File content streams (AFTER assistant message completes)
    4. `llm_end` - LLM call completes with full tool calls
    
    This ordering prevents file content from interleaving with assistant messages,
    which was causing message reordering bugs in multi-turn conversations.
    
    Supports Claude prompt caching for cost optimization:
    - System prompt is always cached
    - Tool definitions are cached together
    - Older conversation history is cached (keeping recent messages fresh)
    
    Args:
        messages: Messages to send to LLM (must include system message as first message)
        tools: Available tools
        llm_config: LLM configuration
        user_id: User ID for logging
        chat_id: Chat ID for organizing chat logs
        on_content_delta: Optional callback for content deltas
        chat_logger: Optional ChatLogger to use for conversation logging
        
    Yields:
        SSEEvent objects (llm_start, assistant_message_delta, tool_call_streaming, llm_end)
    """
    # Ensure tool call sequences are valid for Anthropic before streaming
    messages = enforce_tool_call_sequence(messages)
    
    # Emit start event
    yield SSEEvent(
        event="llm_start",
        data=LLMStartEvent(message_count=len(messages)).model_dump()
    )
    
    # Create LLM handler with chat_id for proper log organization
    # If chat_logger is provided, use it for separate executor logging
    if chat_logger:
        llm_handler = LLMHandler(
            user_id=user_id,
            chat_id=chat_id,
            agent_type=chat_logger.agent_type,
            agent_id=chat_logger.agent_id,
            chat_logger=chat_logger
        )
    else:
        llm_handler = LLMHandler(user_id=user_id, chat_id=chat_id)
    
    # Build kwargs for LiteLLM
    llm_kwargs = llm_config.to_litellm_kwargs()
    
    # Extract system message (first message should be system)
    system_message = None
    conversation_messages = messages
    if messages and messages[0].get("role") == "system":
        system_message = messages[0]
        conversation_messages = messages[1:]
    
    # Apply prompt caching based on the model's caching style (see core.model_registry).
    model_name = llm_kwargs["model"]
    cache_mode = caching_style(model_name)

    # Normalize Gemini thought_signature metadata / `__thought__` tool IDs across
    # providers (promotes legacy `extra_content` for native Gemini, strips
    # Gemini-only fields & base64 ID suffixes for Anthropic/OpenAI/Z.ai).
    messages = normalize_tool_calls_for_provider(messages, model_name)

    # Providers using OpenAI Chat Completions (OpenAI, Z.ai, explicit `openai/`
    # routes) reject image blocks inside `role="tool"` with HTTP 400; hoist them
    # to `image_url` blocks in a follow-up `role="user"` message. Native Gemini,
    # Anthropic, and AGY keep tool-result images inline natively.
    messages = normalize_images_for_provider(messages, model_name)

    llm_kwargs["messages"] = messages
    if tools:
        llm_kwargs["tools"] = tools
        llm_kwargs["tool_choice"] = "auto"

    if cache_mode == "anthropic" and llm_config.caching:
        # Anthropic-style caching: a top-level cache_control breakpoint tells the
        # API to auto-place it on the last cacheable block and move it forward as
        # the conversation grows. No manual breakpoint management needed.
        llm_kwargs["cache_control"] = {"type": "ephemeral"}
        logger.debug(f"  📝 Anthropic prompt caching with {len(conversation_messages)} messages")
    elif cache_mode == "automatic":
        # Provider caches the prompt prefix automatically (e.g. Z.ai/GLM, OpenAI) —
        # nothing to send; hits are reported back in usage.
        logger.debug(f"  📝 Automatic prompt caching ({model_name}) with {len(conversation_messages)} messages")

    llm_kwargs["stream"] = True
    # Request usage stats while streaming so we can capture cache statistics.
    # Always set this to override any default from llm_config.
    llm_kwargs["stream_options"] = {"include_usage": wants_stream_usage(model_name)}
    
    # Stream response — scale timeout with context size so large conversations
    # don't get killed while the model is still processing.
    # The API may buffer large tool call arguments (e.g. write_chat_file with
    # a big file_content) and deliver them all at once, so we need generous
    # timeouts — especially mid-tool-call.
    estimated_tokens = sum(
        len(str(m.get("content", ""))) // 4 for m in llm_kwargs.get("messages", [])
    )
    if estimated_tokens > 200_000:
        chunk_timeout = 600
    elif estimated_tokens > 100_000:
        chunk_timeout = 300
    else:
        chunk_timeout = 180
    # Even longer when we're mid-tool-call (set dynamically in the loop)
    TOOL_CALL_CHUNK_TIMEOUT = 300

    content = ""
    tool_calls = []
    reasoning_content = ""
    chunk_count = 0
    stream_usage_info = None

    # Stream diagnostics — track state so timeout logs are actionable
    stream_start_time = time.monotonic()
    first_chunk_time: Optional[float] = None
    last_chunk_time: Optional[float] = None
    last_chunk_type = "none"
    content_chars = 0
    reasoning_chars = 0
    tool_call_names: List[str] = []
    tool_call_args_chars = 0
    STALL_WARNING_INTERVALS = [30, 60, 90, 150, 210, 270]

    # Track per-call index for cache diagnostics
    cache_diag_key = chat_id or "unknown"
    _call_counters.setdefault(cache_diag_key, 0)
    _call_counters[cache_diag_key] += 1
    call_idx = _call_counters[cache_diag_key]

    def _stream_state_summary() -> str:
        """Build a diagnostic summary of what the stream has produced so far."""
        if tool_call_names:
            state = f"mid-tool-call ({', '.join(tool_call_names)})"
        elif content_chars > 0:
            state = "mid-content"
        elif reasoning_chars > 0:
            state = "mid-reasoning"
        else:
            state = "no-output"

        elapsed = time.monotonic() - stream_start_time
        since_last = (time.monotonic() - last_chunk_time) if last_chunk_time else elapsed
        avg_gap = (elapsed / chunk_count) if chunk_count > 0 else 0

        lines = [
            f"State: {state}, {content_chars} content chars, {reasoning_chars} reasoning chars, {tool_call_args_chars} tool_arg chars",
            f"Last chunk: {last_chunk_type} ({since_last:.1f}s ago)",
            f"Timeline: {chunk_count} chunks over {elapsed:.1f}s, avg_gap={avg_gap:.2f}s",
        ]
        return "\n      ".join(lines)

    logger.info(f"🔄 Starting LLM stream request (call #{call_idx}, ~{estimated_tokens:,} est. tokens, chunk timeout: {chunk_timeout}s, tool-call timeout: {TOOL_CALL_CHUNK_TIMEOUT}s)...")
    stream_response = await llm_handler.acompletion(**llm_kwargs)
    logger.info("🔄 LLM acompletion returned, starting to iterate chunks...")

    try:
        chunk_iter = stream_response.__aiter__()
        while True:
            try:
                # Use asyncio.wait with a warning task so we can log periodic
                # "still waiting" messages without breaking the main timeout.
                next_chunk_task = asyncio.ensure_future(chunk_iter.__anext__())
                wait_start = time.monotonic()
                warned_intervals = set()

                while True:
                    effective_timeout = TOOL_CALL_CHUNK_TIMEOUT if tool_call_names else chunk_timeout
                    remaining = effective_timeout - (time.monotonic() - wait_start)
                    if remaining <= 0:
                        next_chunk_task.cancel()
                        try:
                            await next_chunk_task
                        except (asyncio.CancelledError, StopAsyncIteration):
                            pass
                        raise asyncio.TimeoutError()

                    next_warning = None
                    for interval in STALL_WARNING_INTERVALS:
                        elapsed_waiting = time.monotonic() - wait_start
                        if interval not in warned_intervals and elapsed_waiting < interval:
                            next_warning = interval - elapsed_waiting
                            break

                    wait_timeout = min(remaining, next_warning) if next_warning else remaining

                    done, _ = await asyncio.wait({next_chunk_task}, timeout=wait_timeout)
                    if done:
                        chunk = next_chunk_task.result()
                        break

                    elapsed_waiting = time.monotonic() - wait_start
                    for interval in STALL_WARNING_INTERVALS:
                        if interval not in warned_intervals and elapsed_waiting >= interval:
                            warned_intervals.add(interval)
                            logger.warning(
                                f"⏳ Waiting for LLM chunk... {elapsed_waiting:.0f}s since last chunk "
                                f"(call #{call_idx}, {_stream_state_summary()})"
                            )

            except StopAsyncIteration:
                break
            except asyncio.TimeoutError:
                effective_timeout = TOOL_CALL_CHUNK_TIMEOUT if tool_call_names else chunk_timeout
                logger.error(
                    f"⏰ LLM stream stalled after {chunk_count} chunks ({effective_timeout}s silence)\n"
                    f"      Call #{call_idx}, ~{estimated_tokens:,} est. tokens\n"
                    f"      {_stream_state_summary()}"
                )
                raise TimeoutError(
                    f"LLM stream stalled after {chunk_count} chunks (no data for {effective_timeout}s). "
                    f"Last chunk type: {last_chunk_type}"
                )

            now = time.monotonic()
            chunk_count += 1
            last_chunk_time = now
            if first_chunk_time is None:
                first_chunk_time = now
                logger.info("🔄 First chunk received from LLM stream")

            if hasattr(chunk, 'usage') and chunk.usage:
                stream_usage_info = chunk.usage

            if not hasattr(chunk, 'choices') or not chunk.choices:
                last_chunk_type = "usage_only" if (hasattr(chunk, 'usage') and chunk.usage) else "empty"
                continue

            delta = chunk.choices[0].delta

            if hasattr(delta, 'reasoning_content') and delta.reasoning_content:
                reasoning_content += delta.reasoning_content
                reasoning_chars += len(delta.reasoning_content)
                last_chunk_type = "reasoning"
                # Reasoning is NOT part of the visible answer. Emitting it as a
                # message delta made raw chain-of-thought flash in the chat and
                # then vanish at message_end. Stream it as its own event so the
                # UI can render it as ephemeral thought entries.
                yield SSEEvent(
                    event="thinking_delta",
                    data=ThinkingDeltaEvent(delta=delta.reasoning_content).model_dump()
                )

            if hasattr(delta, 'content') and delta.content:
                content += delta.content
                content_chars += len(delta.content)
                last_chunk_type = "content"
                yield SSEEvent(
                    event="assistant_message_delta",
                    data=AssistantMessageDeltaEvent(delta=delta.content).model_dump()
                )
                if on_content_delta:
                    async for event in on_content_delta(delta.content):
                        yield event

            if hasattr(delta, 'tool_calls') and delta.tool_calls:
                last_chunk_type = "tool_call"
                for tc in delta.tool_calls:
                    idx = tc.index
                    # litellm occasionally emits a missing or negative `index`
                    # on a streamed tool-call delta (observed on the first chunk,
                    # crashing the whole stream with IndexError). A non-negative
                    # `idx` is grown into below, but a None/negative value would
                    # slip past the guard and raise IndexError on tool_calls[idx].
                    # Normalize it: a delta that introduces a new call (carries an
                    # id or function name) starts a fresh slot; otherwise it
                    # continues the current one. Log the raw delta so a recurrence
                    # can be diagnosed (and reported upstream) instead of guessed.
                    if idx is None or idx < 0:
                        fn = getattr(tc, "function", None)
                        starts_new = bool(tc.id) or bool(fn and fn.name)
                        logger.warning(
                            f"⚠️ Malformed tool-call delta: index={idx!r} "
                            f"id={getattr(tc, 'id', None)!r} "
                            f"name={(fn.name if fn else None)!r} "
                            f"has_args={bool(fn and fn.arguments)} "
                            f"tool_calls_so_far={len(tool_calls)} "
                            f"-> treating as {'new call' if starts_new or not tool_calls else 'continuation'}"
                        )
                        if starts_new or not tool_calls:
                            idx = len(tool_calls)
                        else:
                            idx = len(tool_calls) - 1

                    # Phantom-delta guard. litellm/Anthropic intermittently emits a
                    # spurious tool-call delta on a pure-text completion chunk: a valid
                    # index but no id AND no name (and no args). A real Anthropic tool_use
                    # always opens its first delta with both an id and a name, so a delta
                    # that would START a brand-new slot yet carries neither is never a real
                    # call. Materializing it created an empty-name slot that (a) flipped the
                    # turn from "final text" to "tool turn", (b) executed as `Unknown tool: `,
                    # and (c) got stripped from history as an orphan — re-sending identical
                    # input and looping forever. Skip it instead of creating the slot.
                    # NOTE: continuation deltas (streamed args) legitimately have no id/name
                    # but point at an EXISTING slot (idx < len), so only guard new slots.
                    fn = getattr(tc, "function", None)
                    is_new_slot = idx >= len(tool_calls)
                    has_identity = bool(tc.id) or bool(fn and fn.name)
                    if is_new_slot and not has_identity:
                        logger.warning(
                            f"⚠️ Dropping phantom tool-call delta (no id/name on new slot): "
                            f"index={tc.index!r} id={getattr(tc, 'id', None)!r} "
                            f"name={(fn.name if fn else None)!r} "
                            f"has_args={bool(fn and fn.arguments)} "
                            f"tool_calls_so_far={len(tool_calls)}"
                        )
                        continue

                    while len(tool_calls) <= idx:
                        tool_calls.append({
                            "id": "",
                            "type": "function",
                            "function": {"name": "", "arguments": ""}
                        })
                    if tc.id:
                        tool_calls[idx]["id"] = tc.id
                    # Preserve Gemini 3/4 thought_signature metadata so multi-turn
                    # tool loops echo it back on the next turn (required by Gemini API).
                    extra_content = getattr(tc, "extra_content", None)
                    if extra_content:
                        tool_calls[idx]["extra_content"] = extra_content
                    psf = getattr(tc, "provider_specific_fields", None)
                    if psf:
                        tool_calls[idx]["provider_specific_fields"] = psf
                    if hasattr(tc, 'function') and tc.function:
                        if tc.function.name:
                            if not tool_calls[idx]["function"]["name"]:
                                tool_call_names.append(tc.function.name)
                                yield SSEEvent(
                                    event="tool_call_detected",
                                    data=ToolCallDetectedEvent(
                                        tool_call_id=tool_calls[idx]["id"],
                                        tool_name=tc.function.name,
                                        index=idx,
                                    ).model_dump()
                                )
                            tool_calls[idx]["function"]["name"] = tc.function.name

                        if tc.function.arguments:
                            tool_calls[idx]["function"]["arguments"] += tc.function.arguments
                            tool_call_args_chars += len(tc.function.arguments)

        elapsed = time.monotonic() - stream_start_time
        logger.info(
            f"🔄 LLM stream completed after {chunk_count} chunks in {elapsed:.1f}s "
            f"(content: {content_chars} chars, reasoning: {reasoning_chars} chars, "
            f"tool_calls: {len(tool_calls)} [{', '.join(tool_call_names) or 'none'}])"
        )

    except Exception as e:
        logger.error(f"❌ Error during LLM streaming: {e}")
        logger.error(f"Traceback: {traceback_module.format_exc()}")
        raise
    
    # Final safety net: drop any accumulated slot whose name never filled in.
    # The phantom-delta guard above stops the common case (empty new-slot delta),
    # but a slot could still end up nameless if a delta carried an id without a
    # name. A nameless tool_call can only ever resolve to `Unknown tool: ` and
    # would re-trigger the infinite-loop pathology, so discard it here rather than
    # let it reach the agent loop.
    named_tool_calls = []
    for tc in tool_calls:
        if (tc.get("function", {}).get("name") or "").strip():
            named_tool_calls.append(tc)
        else:
            logger.warning(
                f"⚠️ Discarding nameless tool-call slot before emit: "
                f"id={tc.get('id')!r} args_len={len(tc.get('function', {}).get('arguments', ''))}"
            )
    tool_calls = named_tool_calls

    # Validate tool calls before emitting - fix any malformed JSON arguments
    # This prevents litellm from failing when sending these back to Anthropic
    validated_tool_calls = validate_and_fix_tool_calls(tool_calls)
    
    # Extract and stream file content NOW (after LLM completes, before llm_end)
    # This ensures clean separation: assistant message → file content → tool execution
    for idx, tc in enumerate(validated_tool_calls):
        tool_name = tc.get("function", {}).get("name")
        if tool_name in FILE_STREAMING_TOOLS:
            tool_call_id = tc.get("id")
            args_str = tc.get("function", {}).get("arguments", "{}")
            
            try:
                args = json.loads(args_str)
                filename = args.get("filename", "unknown")
                
                # Extract file content based on tool
                if tool_name == "write_chat_file":
                    file_content = args.get("file_content", "")
                elif tool_name == "replace_in_chat_file":
                    file_content = args.get("new_str", "")
                else:
                    file_content = ""
                
                # Stream the file content in reasonable chunks (not too small, not too large)
                if file_content:
                    chunk_size = 500  # Characters per chunk for smooth streaming
                    for i in range(0, len(file_content), chunk_size):
                        chunk = file_content[i:i+chunk_size]
                        is_final = (i + chunk_size) >= len(file_content)
                        
                        yield SSEEvent(
                            event="tool_call_streaming",
                            data=ToolCallStreamingEvent(
                                tool_call_id=tool_call_id,
                                tool_name=tool_name,
                                arguments_delta="",  # Empty since we're streaming extracted content
                                filename=filename,
                                file_content_delta=chunk
                            ).model_dump()
                        )
                        # Small delay for smooth streaming
                        if not is_final:
                            await asyncio.sleep(0.01)
            except Exception as e:
                logger.warning(f"Could not extract file content for streaming: {e}")
    
    # Log per-call cache diagnostics for offline analysis
    _log_cache_diagnostics(
        chat_id=chat_id,
        call_idx=call_idx,
        messages=llm_kwargs.get("messages", []),
        tools=llm_kwargs.get("tools", []),
        usage_info=stream_usage_info,
    )

    # Emit end event
    logger.info(f"🔄 Emitting llm_end event (content_length={len(content)}, tool_calls_count={len(validated_tool_calls)})")
    yield SSEEvent(
        event="llm_end",
        data=LLMEndEvent(
            content=content,
            tool_calls=validated_tool_calls,
            reasoning=reasoning_content or None,
        ).model_dump()
    )
    logger.info("🔄 llm_end event yielded successfully")

