import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic_ai import Agent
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
    ToolReturnPart,
    UserPromptPart,
)

from app.core.config import settings
from app.core.state import AppServices
from app.services.chat_store import ChatMessageRecord, ChatStorageError, ChatStore
from app.services.llm import build_google_model, prepare_budgeted_run
from app.services.tools import ToolResult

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


def _current_timestamps() -> tuple[str, str]:
    now_utc = datetime.now(UTC)
    tz = None
    tz_name = settings.app_timezone.strip()
    if tz_name:
        try:
            tz = ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning(
                "Invalid APP_TIMEZONE '%s'; falling back to server local timezone.",
                tz_name,
            )
    now_local = now_utc.astimezone(tz) if tz is not None else now_utc.astimezone()
    local_label = now_local.tzname() or "local"
    return (
        now_utc.isoformat(timespec="seconds"),
        f"{now_local.isoformat(timespec='seconds')} ({local_label})",
    )


def build_chat_instructions() -> str:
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


def _summarize_tool_result(part: ToolReturnPart) -> dict[str, object]:
    if part.outcome != "success":
        return {"tool": part.tool_name, "has_data": False, "error": str(part.content)}
    content = part.content
    if isinstance(content, ToolResult):
        return {
            "tool": part.tool_name,
            "has_data": content.has_data,
            "error": content.error,
        }
    return {"tool": part.tool_name, "has_data": content is not None, "error": None}


class ChatService:
    def __init__(
        self,
        store: ChatStore | None = None,
        agent: Agent[AppServices, str] | None = None,
    ) -> None:
        self._store = store or ChatStore()
        self._agent = agent

    def _get_agent(self) -> Agent[AppServices, str]:
        if self._agent is None:
            self._agent = Agent[AppServices, str](build_google_model(), deps_type=AppServices)
        return self._agent

    async def get_history(self, session_id: str, limit: int = 50) -> list[ChatMessageRecord]:
        return await self._store.get_recent_messages(session_id, limit=limit)

    async def prepare_turn(self, session_id: str) -> list[ChatMessageRecord]:
        self._get_agent()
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
        agent = self._get_agent()
        history = _to_model_messages(recent_records)
        run_cfg = prepare_budgeted_run(
            base_instructions=build_chat_instructions(),
            synthesis_prompt=_SYNTHESIS_PROMPT,
            max_calls=settings.chat_max_tool_calls,
        )

        chunks: list[str] = []
        saw_tool_since_text = False

        try:
            async with (
                asyncio.timeout(settings.chat_timeout_seconds),
                agent.run_stream_events(
                    message,
                    deps=services,
                    message_history=history,
                    instructions=run_cfg.instructions,
                    toolsets=run_cfg.toolsets,
                    model_settings=run_cfg.model_settings,
                    usage_limits=run_cfg.usage_limits,
                ) as events,
            ):
                async for event in events:
                    if is_disconnected and await is_disconnected():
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
                        yield (
                            "tool_call",
                            {
                                "tool": event.part.tool_name,
                                "args": event.part.args_as_dict(),
                            },
                        )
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

        if is_disconnected and await is_disconnected():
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
                "tool_calls_used": run_cfg.calls_used,
            },
        )
