"""Chat orchestrator service powered by pydantic-ai and read-only ops tools."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic_ai import Agent, ModelSettings, RunContext, UsageLimits
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.toolsets import FunctionToolset, ToolsetTool, WrapperToolset

from app.core.config import settings
from app.core.state import AppServices
from app.services.chat_store import ChatMessageRecord, ChatStorageError, ChatStore
from app.services.tools import COPILOT_TOOLS, ToolResult

logger = logging.getLogger(__name__)

BASE_SYSTEM_PROMPT = (
    "You are an API Gateway ops copilot. Always use tools to check real metrics/logs "
    "before answering. Cite exact values and time windows. If data is missing, say "
    "'insufficient evidence'. Recommend fixes from runbooks."
)

_SYNTHESIS_PROMPT = (
    "Tool call limit reached. Answer the user's question now using only the evidence "
    "already gathered above. Cite exact values and time windows, and state "
    "'insufficient evidence' for any missing data."
)

_COPILOT_TOOLSET = FunctionToolset(COPILOT_TOOLS)


class ChatConfigurationError(RuntimeError):
    """Raised when required chat LLM configuration is missing."""


@dataclass
class BudgetedToolset(WrapperToolset[AppServices]):
    """Enforces a hard per-turn tool execution cap without throwing mid-batch."""

    max_calls: int
    calls_used: int = 0

    @property
    def exhausted(self) -> bool:
        return self.calls_used >= self.max_calls

    async def call_tool(
        self,
        name: str,
        tool_args: dict[str, Any],
        ctx: RunContext[AppServices],
        tool: ToolsetTool[AppServices],
    ) -> Any:
        if self.calls_used >= self.max_calls:
            return ToolResult(
                has_data=False,
                error="Tool call limit reached. Synthesize answer using evidence already gathered.",
            )
        self.calls_used += 1
        return await self.wrapped.call_tool(name, tool_args, ctx, tool)


@lru_cache(maxsize=4)
def _resolve_timezone(tz_name: str) -> ZoneInfo | None:
    if not tz_name:
        return None
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning(
            "Invalid APP_TIMEZONE '%s'; falling back to server local timezone.", tz_name
        )
        return None


def _current_timestamps() -> tuple[str, str]:
    """Return current UTC ISO-8601 timestamp and local timestamp string."""
    now_utc = datetime.now(UTC)
    tz = _resolve_timezone(settings.app_timezone.strip())
    now_local = now_utc.astimezone(tz) if tz is not None else now_utc.astimezone()
    local_label = now_local.tzname() or "local"
    return (
        now_utc.isoformat(timespec="seconds"),
        f"{now_local.isoformat(timespec='seconds')} ({local_label})",
    )


def build_chat_instructions() -> str:
    """Build per-turn instructions with the base system prompt and current timestamps."""
    utc_iso, local_str = _current_timestamps()
    return (
        f"{BASE_SYSTEM_PROMPT}\n\n"
        f"Current UTC time: {utc_iso}\n"
        f"Current local time: {local_str}\n"
        "All time-based tools require explicit UTC ISO-8601 `start` and `end` timestamps "
        "(e.g. '2026-01-01T12:00:00Z'); compute them from the current UTC time for relative "
        "requests like 'last 15m'."
    )


def _to_model_messages(records: list[ChatMessageRecord]) -> list[ModelMessage]:
    """Convert stored chat rows into pydantic-ai message history starting with a user turn."""
    start_idx = 0
    while start_idx < len(records) and records[start_idx].role != "user":
        start_idx += 1

    messages: list[ModelMessage] = []
    for rec in records[start_idx:]:
        if rec.role == "user":
            messages.append(ModelRequest(parts=[UserPromptPart(content=rec.content)]))
        else:
            messages.append(ModelResponse(parts=[TextPart(content=rec.content)]))
    return messages


def _format_tool_call(part: ToolCallPart) -> dict[str, object]:
    """Build the SSE payload for a tool_call event."""
    return {
        "tool": part.tool_name,
        "args": part.args_as_dict(),
    }


def _summarize_tool_result(part: ToolReturnPart) -> dict[str, object]:
    """Build a compact SSE payload for a tool_result event."""
    if part.outcome != "success":
        return {
            "tool": part.tool_name,
            "has_data": False,
            "error": str(part.content),
        }

    content = part.content
    if isinstance(content, ToolResult):
        has_data = content.has_data
        error = content.error
    else:
        has_data = content is not None
        error = None

    return {
        "tool": part.tool_name,
        "has_data": has_data,
        "error": error,
    }


class ChatService:
    """Orchestrates tool-augmented, SSE-streamed ops chat turns."""

    def __init__(
        self,
        store: ChatStore | None = None,
        agent: Agent[AppServices, str] | None = None,
    ) -> None:
        self._store = store or ChatStore()
        self._agent = agent

    def ensure_configured(self) -> None:
        """Raise ChatConfigurationError if no LLM API key or injected agent is available."""
        if self._agent is None and not settings.resolved_llm_api_key:
            raise ChatConfigurationError("Missing LLM API key. Set LLM_API_KEY.")

    def _get_agent(self) -> Agent[AppServices, str]:
        if self._agent is None:
            self.ensure_configured()
            provider = GoogleProvider(api_key=settings.resolved_llm_api_key)
            model = GoogleModel(settings.resolved_llm_model, provider=provider)
            self._agent = Agent[AppServices, str](model, deps_type=AppServices)
        return self._agent

    async def get_history(self, session_id: str, limit: int = 50) -> list[ChatMessageRecord]:
        """Return persisted messages for ``session_id`` in chronological order."""
        return await self._store.get_recent_messages(session_id, limit=limit)

    async def prepare_turn(self, session_id: str) -> list[ChatMessageRecord]:
        """Validate configuration and load recent session history before starting SSE."""
        self.ensure_configured()
        return await self._store.get_recent_messages(
            session_id, limit=settings.chat_history_limit
        )

    async def stream_chat(
        self,
        *,
        session_id: str,
        message: str,
        recent_records: list[ChatMessageRecord],
        services: AppServices,
        is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    ) -> AsyncIterator[tuple[str, dict[str, object]]]:
        """Run one chat turn and yield ``(event_name, data)`` SSE pairs."""
        agent = self._get_agent()
        history = _to_model_messages(recent_records)
        base_instructions = build_chat_instructions()
        max_calls = settings.chat_max_tool_calls

        budget: BudgetedToolset | None = None
        toolsets = None
        model_settings = None
        instructions: str | Callable[[RunContext[AppServices]], str] = base_instructions

        if max_calls > 0:
            active_budget = BudgetedToolset(_COPILOT_TOOLSET, max_calls=max_calls)
            budget = active_budget
            toolsets = [active_budget]
            model_settings = (
                lambda _ctx: ModelSettings(tool_choice="none")
                if active_budget.exhausted
                else ModelSettings()
            )
            instructions = (
                lambda _ctx: f"{base_instructions}\n\n{_SYNTHESIS_PROMPT}"
                if active_budget.exhausted
                else base_instructions
            )

        async def _disconnected() -> bool:
            return is_disconnected is not None and await is_disconnected()

        chunks: list[str] = []
        saw_tool_since_text = False

        try:
            async with (
                asyncio.timeout(settings.chat_timeout_seconds),
                agent.run_stream_events(
                    message,
                    deps=services,
                    message_history=history,
                    instructions=instructions,
                    toolsets=toolsets,
                    model_settings=model_settings,
                    usage_limits=UsageLimits(request_limit=max_calls + 4),
                ) as events,
            ):
                async for event in events:
                    if await _disconnected():
                        return

                    delta = ""
                    if (
                        isinstance(event, PartStartEvent)
                        and isinstance(event.part, TextPart)
                    ):
                        delta = event.part.content
                    elif (
                        isinstance(event, PartDeltaEvent)
                        and isinstance(event.delta, TextPartDelta)
                    ):
                        delta = event.delta.content_delta

                    if delta:
                        if saw_tool_since_text and chunks:
                            chunks.append("\n\n")
                            yield ("token", {"text": "\n\n"})
                        saw_tool_since_text = False
                        chunks.append(delta)
                        yield ("token", {"text": delta})
                    elif isinstance(event, FunctionToolCallEvent):
                        saw_tool_since_text = True
                        yield ("tool_call", _format_tool_call(event.part))
                    elif isinstance(event, FunctionToolResultEvent):
                        saw_tool_since_text = True
                        yield ("tool_result", _summarize_tool_result(event.part))
        except TimeoutError:
            yield (
                "error",
                {"message": f"Chat request timed out after {int(settings.chat_timeout_seconds)}s."},
            )
            return
        except Exception:
            logger.exception("Chat turn failed for session %s", session_id)
            yield ("error", {"message": "Chat request failed."})
            return

        if await _disconnected():
            return

        full_response = "".join(chunks).strip()
        if not full_response:
            yield ("error", {"message": "Model returned an empty response."})
            return

        try:
            await self._store.save_turn(session_id, message, full_response)
        except ChatStorageError as exc:
            yield ("error", {"message": str(exc)})
            return

        yield (
            "done",
            {
                "session_id": session_id,
                "tool_calls_used": budget.calls_used if budget is not None else 0,
            },
        )
