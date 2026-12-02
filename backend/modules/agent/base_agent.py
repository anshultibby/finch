"""
Base Agent class - reusable agent logic for main and specialized agents
"""
from typing import List, Dict, Any, Optional, AsyncGenerator, Callable
import json
import asyncio

from modules.tools import (
    tool_registry, 
    ToolExecutor, 
    ToolCallRequest
)
from schemas.sse import SSEEvent, ToolsEndEvent, ThinkingEvent, DoneEvent, ErrorEvent, CancelledEvent
from schemas.chat_history import ChatHistory, ChatMessage as HistoryChatMessage
from .llm_config import LLMConfig
from .llm_stream import stream_llm_response
from .message_processor import enforce_tool_call_sequence
from .session_pruner import prune_messages
from .context import AgentContext
from .sandbox_file_tracker import SandboxFileTracker
from utils.logger import get_logger
from .tracing_utils import AgentTracer
from datetime import datetime
import traceback as traceback_module

logger = get_logger(__name__)


class BaseAgent:
    """
    Agent with common LLM interaction logic.
    
    Configuration-based approach (no subclassing needed).
    Pass system_prompt, tools, model, and streaming config to __init__.
    """
    
    def __init__(
        self,
        context: AgentContext,
        system_prompt: str,
        model: str,
        tool_names: Optional[List[str]] = None,
        enable_tool_streaming: bool = False,
        chat_logger = None,
        system_prompt_dynamic: Optional[str] = None,
    ):
        """
        Initialize the agent with configuration.

        Args:
            context: AgentContext with user_id, chat_id, resource_manager
            system_prompt: System prompt for this agent (static, cacheable)
            model: Model name (e.g., "gpt-4", "gpt-4o-mini")
            tool_names: List of tool names (None = all tools, [] = no tools)
            enable_tool_streaming: Whether tools emit real-time events
            chat_logger: Optional ChatLogger for separate conversation tracking (used by executors)
            system_prompt_dynamic: Per-session context (page, files) — sent as separate block after cached prefix
        """
        self.context = context
        self.system_prompt = system_prompt
        self.system_prompt_dynamic = system_prompt_dynamic
        self.model = model
        self.tool_names = tool_names
        self.enable_tool_streaming = enable_tool_streaming
        self._chat_logger = chat_logger  # For separate executor logging
        
        # Agent doesn't own history - it just tracks new messages for this turn
        self._new_messages: List[HistoryChatMessage] = []
        self._tool_calls_info: List[Dict[str, Any]] = []
        self._needs_early_compaction: bool = False
        self._agent_tracer = AgentTracer(
            agent_name=self.__class__.__name__,
            user_id=context.user_id,
            chat_id=context.chat_id,
            model=model
        )
        # Create tool executor (no truncation - agents save large outputs to files)
        self._tool_executor = ToolExecutor()
        self._file_tracker = SandboxFileTracker()
    
    def get_new_messages(self) -> List[HistoryChatMessage]:
        """
        Get the new messages from the last interaction (for saving to DB).
        
        Returns:
            List of ChatMessage objects added during this interaction
        """
        return self._new_messages
    
    def get_tool_calls_info(self) -> List[Dict[str, Any]]:
        """Get tool call execution information from the last interaction"""
        return self._tool_calls_info
    
    async def _execute_tools_step(
        self,
        tool_calls: List[Dict[str, Any]],
        context: AgentContext
    ):
        """
        Execute all tool calls and yield events - clean streaming design.
        
        Uses pure event pattern:
        - Yields SSEEvent objects throughout execution
        - ToolExecutor handles ALL streaming internally
        - Final 'tools_end' event includes both tool messages AND execution results
        - No double execution needed
        """
        # Parse OpenAI tool calls into ToolCallRequest objects
        tool_call_requests = []
        for tc in tool_calls:
            func_name = tc["function"]["name"]
            # Handle empty or invalid JSON arguments
            args_str = tc["function"]["arguments"]
            try:
                func_args = json.loads(args_str) if args_str else {}
            except json.JSONDecodeError as e:
                logger.error(f"Failed to parse tool arguments for {func_name}: {args_str}")
                func_args = {}

            # Diagnostic for the intermittent "missing required argument" bug: the
            # tool_call is saved to history with full, valid args yet reaches the
            # handler empty. Log the exact (id, raw args_str, parsed) at the
            # execution boundary so a rerun shows whether args are already empty
            # here (accumulation/stream issue) vs lost further downstream.
            if args_str and not func_args:
                logger.warning(
                    f"🩺 Tool '{func_name}' (id={tc.get('id')!r}) has non-empty args_str "
                    f"but parsed to empty dict. raw={args_str!r}"
                )

            tool_call_requests.append(
                ToolCallRequest(
                    id=tc["id"],
                    name=func_name,
                    arguments=func_args
                )
            )
        
        # Use ToolExecutor - yields SSE events directly (simple!)
        async for event in self._tool_executor.execute_batch_streaming(
            tool_calls=tool_call_requests,
            context=context,
            enable_tool_streaming=self.enable_tool_streaming
        ):
            # Extract execution results from tools_end event to populate tracking info
            if event.event == "tools_end":
                execution_results = event.data.get("execution_results", [])
                # Populate tool_calls_info directly from execution results (no double execution!)
                self._tool_calls_info.extend(execution_results)
            
            # Forward all events
            yield event
    
    async def run_tool_loop_streaming(
        self,
        initial_messages: List[Dict[str, Any]],
        chat_history: Optional[ChatHistory] = None,
        max_iterations: int = 50,
        llm_config: Optional[LLMConfig] = None
    ) -> AsyncGenerator[SSEEvent, None]:
        """
        Run the agent tool loop with streaming support.
        
        This is the core streaming loop that:
        1. Calls LLM with streaming
        2. Yields SSE events (content deltas, tool events, etc.)
        3. Executes tools when needed
        4. Loops until final response
        
        Args:
            initial_messages: Starting messages
            chat_history: Optional ChatHistory to update with new messages (for multiturn)
            max_iterations: Max tool loops
            llm_config: LLM configuration (uses preset if not provided)
            
        Yields:
            SSEEvent objects for streaming to frontend
        """
        # Reset state for this turn
        self._new_messages = []
        self._tool_calls_info = []
        
        # Use default config if not provided
        llm_config = llm_config or LLMConfig.from_config(
            model=self.model,
            stream=True
        )
        
        # Get messages for LLM (will update as we go)
        messages = initial_messages.copy()
        iteration = 0
        tool_call_counts: Dict[str, int] = {}

        # Route agy/* models through the Antigravity CLI harness (Google AI / G1
        # credits) with Finch's tools bridged via local MCP.
        from core.model_registry import is_agy_model
        if is_agy_model(llm_config.model):
            from .agy_harness import run_agy_harness_streaming

            if self.context.is_cancelled():
                logger.info("🛑 Agent cancelled before AGY turn - stopping")
                yield SSEEvent(
                    event="cancelled",
                    data=CancelledEvent(reason="User sent a new message").model_dump()
                )
                return

            tools = tool_registry.get_openai_tools(tool_names=self.tool_names)
            messages_for_llm, needs_compaction = prune_messages(messages)
            if needs_compaction:
                self._needs_early_compaction = True

            async with self._agent_tracer.interaction(max_iterations):
                async for event in run_agy_harness_streaming(
                    messages=messages_for_llm,
                    openai_tools=tools,
                    model=llm_config.model,
                    context=self.context,
                    tool_executor=self._tool_executor,
                    file_tracker=self._file_tracker,
                    enable_tool_streaming=self.enable_tool_streaming,
                    chat_logger=self._chat_logger,
                    chat_history=chat_history,
                    new_messages=self._new_messages,
                    tool_calls_info=self._tool_calls_info,
                ):
                    yield event
            return

        # Start overall agent interaction span (clean abstraction)
        async with self._agent_tracer.interaction(max_iterations):
            while iteration < max_iterations:
                iteration += 1
                
                # Check for cancellation before starting new iteration
                if self.context.is_cancelled():
                    logger.info("🛑 Agent cancelled before iteration - stopping")
                    yield SSEEvent(
                        event="cancelled",
                        data=CancelledEvent(reason="User sent a new message").model_dump()
                    )
                    return
                
                # Start span for this turn (clean abstraction)
                async with self._agent_tracer.turn(iteration, len(messages)):
                    # Get tools for this agent from global registry
                    tools = tool_registry.get_openai_tools(tool_names=self.tool_names)

                    # Prune old tool results from in-memory context before each LLM call.
                    # This is transient — the database and chat_history are not affected.
                    # needs_compaction signals the caller to trigger early compaction.
                    messages_for_llm, needs_compaction = prune_messages(messages)

                    if needs_compaction:
                        self._needs_early_compaction = True

                    # Step 1: Call LLM and stream response (yields SSE events directly)
                    content = ""
                    tool_calls = []
                    reasoning = None
                    async for event in stream_llm_response(
                        messages=messages_for_llm,
                        tools=tools,
                        llm_config=llm_config,
                        user_id=self.context.user_id,
                        chat_id=self.context.chat_id,
                        chat_logger=self._chat_logger  # Pass chat_logger for executor logging
                    ):
                        # Extract results from llm_end event
                        if event.event == "llm_end":
                            content = event.data.get("content", "")
                            tool_calls = event.data.get("tool_calls", [])
                            reasoning = event.data.get("reasoning")
                        
                        # Forward LLM events (content deltas, llm_end, etc.)
                        yield event
                    
                    # If no tool calls, we're done
                    if not tool_calls:
                        # Emit message_end for content-only response
                        if content:
                            from schemas.sse import MessageEndEvent
                            yield SSEEvent(
                                event="message_end",
                                data=MessageEndEvent(content=content, tool_calls=None, reasoning=reasoning).model_dump()
                            )
                        
                        self._agent_tracer.record_final_turn(iteration, len(content) if content else 0)
                        assistant_msg = {"role": "assistant", "content": content or ""}
                        messages.append(assistant_msg)
                        
                        # Track for DB save
                        hist_msg = HistoryChatMessage.from_dict(assistant_msg)
                        self._new_messages.append(hist_msg)
                        
                        # CRITICAL: Add to chat_history so next turn sees this message
                        if chat_history:
                            chat_history.add_message(hist_msg)
                        
                        return  # Exit generator
                    
                    # Record tool calls requested
                    self._agent_tracer.record_tool_calls_requested(tool_calls)
                    for tc in tool_calls:
                        fn = tc.get("function", {}).get("name", "unknown")
                        tool_call_counts[fn] = tool_call_counts.get(fn, 0) + 1

                    # Add assistant message with tool calls to history
                    assistant_msg = {
                        "role": "assistant",
                        "content": content or "",
                        "tool_calls": tool_calls
                    }
                    messages.append(assistant_msg)
                    
                    # Track for DB save
                    hist_msg = HistoryChatMessage.from_dict(assistant_msg)
                    self._new_messages.append(hist_msg)
                    
                    # CRITICAL: Add to chat_history so next turn sees this message
                    if chat_history:
                        chat_history.add_message(hist_msg)
                    
                    # Emit message_end with tool_calls to signal we're about to execute tools
                    # This eliminates the visual gap between LLM finishing and tools starting
                    from schemas.sse import MessageEndEvent
                    yield SSEEvent(
                        event="message_end",
                        data=MessageEndEvent(content=content, tool_calls=tool_calls, reasoning=reasoning).model_dump()
                    )
                    
                    # Step 2: Execute tools
                    # tool_call_start/complete events handle the display
                    # tools_end signals frontend to save the tool container
                    tool_messages = []
                    async for event in self._execute_tools_step(
                        tool_calls=tool_calls,
                        context=self.context
                    ):
                        if event.event == "tools_end":
                            tool_messages = event.data.get("tool_messages", [])
                        yield event
                    
                    # Track files written to sandbox and inject manifest into tool results
                    self._file_tracker.next_turn()
                    files_changed = False
                    file_tool_ids = set()
                    for tc in tool_calls:
                        fn_name = tc.get("function", {}).get("name")
                        try:
                            args = json.loads(tc["function"].get("arguments", "{}"))
                        except (json.JSONDecodeError, TypeError):
                            continue
                        if fn_name == "bash":
                            prev_count = self._file_tracker.file_count
                            self._file_tracker.process_bash_command(args.get("cmd", ""))
                            if self._file_tracker.file_count != prev_count:
                                files_changed = True
                                file_tool_ids.add(tc["id"])
                        elif fn_name == "write_chat_file":
                            filename = args.get("filename", "")
                            content = args.get("file_content", "")
                            if filename:
                                line_count = content.count("\n") + 1 if content else 0
                                self._file_tracker.track_file(filename, line_count, "write_chat_file")
                                files_changed = True
                                file_tool_ids.add(tc["id"])

                    # Append manifest diff to the last file-writing tool result
                    if files_changed and tool_messages:
                        manifest = self._file_tracker.get_manifest()
                        if manifest:
                            for msg in reversed(tool_messages):
                                if msg.get("tool_call_id") in file_tool_ids:
                                    content = msg.get("content", "")
                                    msg["content"] = f"{content}\n\n{manifest}"
                                    break

                    # Log tool results to ChatLogger for complete conversation history
                    if self._chat_logger and tool_messages:
                        self._chat_logger.add_tool_results(tool_messages)

                    # Add tool results to messages and track for DB
                    messages.extend(tool_messages)
                    for tool_msg in tool_messages:
                        # Track for DB save
                        hist_msg = HistoryChatMessage.from_dict(tool_msg)
                        self._new_messages.append(hist_msg)
                        
                        # CRITICAL: Add to chat_history so next turn sees these tool results
                        if chat_history:
                            chat_history.add_message(hist_msg)
                    
                    # Check if any tool requires user input (e.g., message_ask_user)
                    # If so, pause the agent loop and wait for user response
                    requires_user_input = False
                    for tool_msg in tool_messages:
                        content = tool_msg.get("content", "")
                        if "requires_user_input" in content or "Waiting for user response" in content:
                            requires_user_input = True
                            break
                    
                    if requires_user_input:
                        logger.info("⏸️  Tool requested user input - pausing agent loop")
                        # Don't show thinking indicator, don't continue loop
                        # Just end here and wait for next user message
                        break
                    
                    # Check for cancellation before next LLM call
                    if self.context.is_cancelled():
                        logger.info("🛑 Agent cancelled - not starting new LLM call")
                        yield SSEEvent(
                            event="cancelled",
                            data=CancelledEvent(reason="User sent a new message").model_dump()
                        )
                        return
                    
                    # Show thinking indicator before next LLM call (synthesizing results)
                    yield SSEEvent(
                        event="thinking",
                        data=ThinkingEvent(message="Processing results and formulating response...").model_dump()
                    )
                    
                    # Loop continues...
    
    async def process_message_stream(
        self,
        message: str,
        chat_history: ChatHistory,
        history_limit: int = 50
    ) -> AsyncGenerator[SSEEvent, None]:
        """
        Stream chat responses with SSE events.
        
        Args:
            message: User message
            chat_history: Previous messages (will be updated with new messages for multiturn)
            history_limit: Maximum number of historical messages to include (default: 50)
        
        Yields:
            SSEEvent objects for streaming to frontend
        """
        try:
            initial_messages = self.build_messages(
                chat_history=chat_history,
                history_limit=history_limit
            )
            
            # Create LLM configuration
            llm_config = LLMConfig.from_config(model=self.model, stream=True)
            
            # Stream all events directly from agent loop
            # CRITICAL: Pass chat_history so it gets updated with new messages (multiturn fix)
            async for event in self.run_tool_loop_streaming(
                initial_messages=initial_messages,
                chat_history=chat_history,
                max_iterations=50,
                llm_config=llm_config
            ):
                yield event
            
            # Done - frontend handles saving accumulated streaming content
            yield SSEEvent(
                event="done",
                data=DoneEvent().model_dump()
            )
            
        except Exception as e:
            from utils.sentry import capture_agent_exception
            from modules.agent.llm_handler import classify_llm_error, friendly_llm_error_message

            category = classify_llm_error(e)
            error_msg = f"{type(e).__name__}: {str(e)}" if str(e) else f"{type(e).__name__} (no message)"
            logger.error(f"Error in process_message_stream [{category}]: {error_msg}")
            logger.error(f"Traceback:\n{traceback_module.format_exc()}")

            # Interactive-chat LLM failures are caught here and yielded as an SSE
            # event, so the HTTP request returns 200 and Sentry's request-handler
            # instrumentation never sees them. Report explicitly so rate limits /
            # overloads / timeouts become grouped, alertable Sentry issues.
            capture_agent_exception(
                e,
                chat_id=self.context.chat_id,
                user_id=self.context.user_id,
                model=self.model,
                category=category,
                phase="process_message_stream",
            )

            # Show users friendly copy for known-transient errors; keep the raw
            # message for everything else. Full traceback always goes in details.
            user_message = friendly_llm_error_message(category) or str(e)
            yield SSEEvent(
                event="error",
                data=ErrorEvent(error=user_message, details=traceback_module.format_exc()).model_dump()
            )
            yield SSEEvent(
                event="done",
                data=DoneEvent().model_dump()
            )
    
    def build_messages(
        self,
        chat_history: ChatHistory,
        history_limit: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """
        Build messages for OpenAI API with system prompt prepended.
        
        Args:
            chat_history: ChatHistory object containing conversation
            history_limit: Optional limit on number of historical messages to include
                          (most recent N messages). System prompt is always included.
        
        Returns:
            List of messages in OpenAI format
        """
        if self.system_prompt_dynamic:
            # Two content blocks: static prefix (cacheable) + dynamic suffix.
            # The cache hits on the static block even when the dynamic part changes.
            system_message = {
                "role": "system",
                "content": [
                    {"type": "text", "text": self.system_prompt},
                    {"type": "text", "text": self.system_prompt_dynamic},
                ]
            }
        else:
            system_message = {"role": "system", "content": self.system_prompt}
        messages = [system_message]
        messages.extend(chat_history.to_openai_format(limit=history_limit))
        
        # Log system prompt to chat logger if this is the first call (executor logging)
        if self._chat_logger and not self._chat_logger._messages:
            self._chat_logger.add_message(system_message, update_snapshot=False)
        
        # Ensure tool call sequences are valid for Anthropic
        messages = enforce_tool_call_sequence(messages)
        
        return messages

