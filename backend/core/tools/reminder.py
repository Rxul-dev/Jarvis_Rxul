"""Create a macOS Reminder via AppleScript."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from .base import Tool, ToolContext, ToolError


_SAFE = re.compile(r'^[\w\s\.,:;\?!\-\'"@()/]{1,512}$')


class ReminderTool(Tool):
    name = "reminder"
    description = "Add an item to the macOS Reminders app."
    parameters = {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "list": {"type": "string", "default": "Reminders"},
            "notes": {"type": "string", "default": ""},
        },
        "required": ["title"],
    }
    destructive = True

    async def run(self, params: dict[str, Any], ctx: ToolContext) -> str:
        title = str(params.get("title") or "").strip()
        list_name = str(params.get("list") or "Reminders").strip()
        notes = str(params.get("notes") or "").strip()
        for label, value in (("title", title), ("list", list_name), ("notes", notes)):
            if value and not _SAFE.match(value):
                raise ToolError(f"Refusing unsafe characters in {label}.")
        script = (
            f'tell application "Reminders"\n'
            f'  tell list "{list_name}"\n'
            f'    make new reminder with properties {{name:"{title}", body:"{notes}"}}\n'
            f'  end tell\n'
            f'end tell'
        )
        proc = await asyncio.create_subprocess_exec(
            "/usr/bin/osascript",
            "-e",
            script,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        if proc.returncode != 0:
            raise ToolError(err.decode().strip() or "AppleScript failed.")
        return f"Created reminder: {title}"
