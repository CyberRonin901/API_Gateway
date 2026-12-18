"""Shared pydantic-ai model construction and per-turn tool-budget helpers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic_ai import ModelSettings, RunContext, UsageLimits
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.toolsets import FunctionToolset, ToolsetTool, WrapperToolset

from app.core.config import settings
from app.core.state import AppServices
from app.services.tools import COPILOT_TOOLS, ToolResult

COPILOT_TOOLSET = FunctionToolset(COPILOT_TOOLS)


class LLMConfigurationError(RuntimeError):
    """Raised when required LLM configuration is missing."""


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


@dataclass(frozen=True)
class BudgetedRunConfig:
    """Prepared toolset, dynamic settings/instructions, and limits for one agent run."""

    budget: BudgetedToolset | None
    toolsets: list[BudgetedToolset] | None
    model_settings: Callable[[RunContext[AppServices]], ModelSettings] | None
    instructions: str | Callable[[RunContext[AppServices]], str]
    usage_limits: UsageLimits

    @property
    def calls_used(self) -> int:
        return self.budget.calls_used if self.budget is not None else 0


def build_google_model() -> GoogleModel:
    """Build the configured GoogleModel or raise LLMConfigurationError if unconfigured."""
    api_key = settings.resolved_llm_api_key
    if not api_key:
        raise LLMConfigurationError("Missing LLM API key. Set LLM_API_KEY.")
    provider = GoogleProvider(api_key=api_key)
    return GoogleModel(settings.resolved_llm_model, provider=provider)


def prepare_budgeted_run(
    *,
    base_instructions: str,
    synthesis_prompt: str,
    max_calls: int,
) -> BudgetedRunConfig:
    """Build per-run tool budget, tool_choice='none' switch, and synthesis instructions."""
    usage_limits = UsageLimits(request_limit=max_calls + 4)
    if max_calls <= 0:
        return BudgetedRunConfig(
            budget=None,
            toolsets=None,
            model_settings=None,
            instructions=base_instructions,
            usage_limits=usage_limits,
        )

    budget = BudgetedToolset(COPILOT_TOOLSET, max_calls=max_calls)
    return BudgetedRunConfig(
        budget=budget,
        toolsets=[budget],
        model_settings=lambda _ctx: (
            ModelSettings(tool_choice="none") if budget.exhausted else ModelSettings()
        ),
        instructions=lambda _ctx: (
            f"{base_instructions}\n\n{synthesis_prompt}"
            if budget.exhausted
            else base_instructions
        ),
        usage_limits=usage_limits,
    )
