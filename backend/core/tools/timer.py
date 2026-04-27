"""Set a countdown timer that fires a HUD event when it expires."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from .base import Tool, ToolContext, ToolError


class TimerTool(Tool):
    name = "timer"
    description = "Start a countdown timer with an optional label."
    parameters = {
        "type": "object",
        "properties": {
            "seconds": {"type": "integer", "minimum": 1, "maximum": 86400},
            "label": {"type": "string", "default": "Timer"},
        },
        "required": ["seconds"],
    }

    async def run(self, params: dict[str, Any], ctx: ToolContext) -> str:
        seconds = int(params.get("seconds") or 0)
        if seconds <= 0:
            raise ToolError("`seconds` must be > 0.")
        label = str(params.get("label") or "Timer")
        timer_id = uuid.uuid4().hex[:8]
        asyncio.create_task(_fire(seconds, label, timer_id, ctx))
        return f"Timer '{label}' set for {seconds}s (id={timer_id})."


async def _fire(seconds: int, label: str, timer_id: str, ctx: ToolContext) -> None:
    await asyncio.sleep(seconds)
    if ctx.emit_event is not None:
        await ctx.emit_event(
            {
                "type": "tool",
                "payload": {
                    "tool": "timer",
                    "event": "expired",
                    "label": label,
                    "id": timer_id,
                },
            }
        )
    await ctx.audit.write("timer_expired", id=timer_id, label=label)
