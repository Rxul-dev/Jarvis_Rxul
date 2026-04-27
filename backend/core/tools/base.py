"""Base classes and registry for Jarvis tools.

Every tool advertises an OpenAI-compatible function-calling spec so the LLM
can pick it. Each call is wrapped in:

* a configurable timeout,
* an audit-log entry,
* an optional confirmation gate (for destructive actions).
"""

from __future__ import annotations

import abc
import asyncio
import logging
from dataclasses import dataclass
from typing import Any, ClassVar

from ...config import Settings, settings
from ..security import AuditLogger, ConfirmationGate, get_audit, get_confirmation_gate

logger = logging.getLogger(__name__)


class ToolError(RuntimeError):
    """Raised when a tool fails. The message is shown to the LLM."""


@dataclass(slots=True)
class ToolContext:
    """Runtime context passed to every tool execution."""

    cfg: Settings
    audit: AuditLogger
    gate: ConfirmationGate
    emit_event: Any | None = None  # optional async callable(EventEnvelope)


class Tool(abc.ABC):
    """Base class for all Jarvis skills."""

    name: ClassVar[str]
    description: ClassVar[str]
    parameters: ClassVar[dict[str, Any]]
    destructive: ClassVar[bool] = False
    enabled_flag: ClassVar[str | None] = None

    # ------------------------------------------------------------------

    def is_enabled(self, cfg: Settings) -> bool:
        """Honour feature flags declared in :class:`Settings`."""

        if self.enabled_flag is None:
            return True
        return bool(getattr(cfg, self.enabled_flag, True))

    def spec(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    @abc.abstractmethod
    async def run(self, params: dict[str, Any], ctx: ToolContext) -> str:
        """Implement the actual side effect."""

    # ------------------------------------------------------------------
    # Public entry point used by the chat route.
    # ------------------------------------------------------------------

    async def execute(self, params: dict[str, Any], ctx: ToolContext) -> str:
        if not self.is_enabled(ctx.cfg):
            raise ToolError(f"Tool '{self.name}' is disabled in settings.")

        if self.destructive and ctx.cfg.confirm_destructive:
            allowed = await self._await_confirmation(params, ctx)
            if not allowed:
                await ctx.audit.write(
                    "tool_denied", tool=self.name, params=_redact(params)
                )
                raise ToolError("User denied confirmation.")

        await ctx.audit.write("tool_start", tool=self.name, params=_redact(params))
        try:
            result = await asyncio.wait_for(
                self.run(params, ctx), timeout=ctx.cfg.tool_timeout_s
            )
        except asyncio.TimeoutError as exc:
            await ctx.audit.write("tool_timeout", tool=self.name)
            raise ToolError(f"Tool '{self.name}' timed out.") from exc
        except ToolError:
            await ctx.audit.write("tool_error", tool=self.name)
            raise
        except Exception as exc:
            await ctx.audit.write("tool_error", tool=self.name, error=str(exc))
            raise ToolError(f"{self.name}: {exc}") from exc

        await ctx.audit.write("tool_end", tool=self.name, ok=True)
        return result

    async def _await_confirmation(
        self, params: dict[str, Any], ctx: ToolContext
    ) -> bool:
        if ctx.emit_event is None:
            # No live HUD attached — fail closed for safety.
            return False
        request_id, fut = ctx.gate.open()
        await ctx.emit_event(
            {
                "type": "confirm",
                "payload": {
                    "request_id": request_id,
                    "tool": self.name,
                    "summary": self.description,
                    "params": _redact(params),
                },
            }
        )
        try:
            return await asyncio.wait_for(fut, timeout=30.0)
        except asyncio.TimeoutError:
            return False


def _redact(params: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in params.items():
        if isinstance(value, str) and len(value) > 280:
            out[key] = value[:280] + "…"
        else:
            out[key] = value
    return out


# ----------------------------------------------------------------------
# Registry
# ----------------------------------------------------------------------


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Tool {tool.name!r} already registered.")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise ToolError(f"Unknown tool: {name!r}") from exc

    def all(self) -> list[Tool]:
        return list(self._tools.values())

    def specs(self, cfg: Settings) -> list[dict[str, Any]]:
        return [t.spec() for t in self._tools.values() if t.is_enabled(cfg)]

    def make_context(self, emit_event=None) -> ToolContext:
        return ToolContext(
            cfg=settings,
            audit=get_audit(),
            gate=get_confirmation_gate(),
            emit_event=emit_event,
        )


_registry: ToolRegistry | None = None


def get_registry() -> ToolRegistry:
    """Return the lazily-built singleton with all built-in tools registered."""

    global _registry
    if _registry is not None:
        return _registry

    from .app_launch import AppLaunchTool
    from .clipboard import ClipboardTool
    from .code_runner import CodeRunnerTool
    from .file_search import FileSearchTool
    from .media_control import MediaControlTool
    from .reminder import ReminderTool
    from .system_stats import SystemStatsTool
    from .timer import TimerTool
    from .web_search import WebSearchTool

    reg = ToolRegistry()
    for tool_cls in (
        FileSearchTool,
        AppLaunchTool,
        MediaControlTool,
        ClipboardTool,
        TimerTool,
        SystemStatsTool,
        WebSearchTool,
        ReminderTool,
        CodeRunnerTool,
    ):
        reg.register(tool_cls())
    _registry = reg
    return reg
