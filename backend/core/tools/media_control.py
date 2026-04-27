"""Control media playback via macOS media keys."""

from __future__ import annotations

import asyncio
from typing import Any

from .base import Tool, ToolContext, ToolError


class MediaControlTool(Tool):
    name = "media_control"
    description = "Control playback: play, pause, toggle, next, previous."
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["play", "pause", "toggle", "next", "previous"],
                "description": "Media action to execute.",
            }
        },
        "required": ["action"],
    }

    async def run(self, params: dict[str, Any], ctx: ToolContext) -> str:
        action = str(params.get("action") or "").strip().lower()
        keycode_map = {
            "toggle": "16",   # play/pause media key
            "play": "16",     # mapped to toggle for broad app compatibility
            "pause": "16",    # mapped to toggle for broad app compatibility
            "next": "17",     # next track
            "previous": "18", # previous track
        }
        code = keycode_map.get(action)
        if code is None:
            raise ToolError("Invalid action. Use: play, pause, toggle, next, previous.")

        proc = await asyncio.create_subprocess_exec(
            "/usr/bin/osascript",
            "-e",
            f'tell application "System Events" to key code {code}',
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        if proc.returncode != 0:
            msg = err.decode().strip() or "Failed to send media key."
            raise ToolError(
                f"{msg} (grant Accessibility automation to Terminal/Electron in "
                "System Settings > Privacy & Security > Accessibility)"
            )
        return f"Media action executed: {action}."

