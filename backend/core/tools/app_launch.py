"""Open a macOS application via the ``open -a`` command."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from .base import Tool, ToolContext, ToolError


_VALID = re.compile(r"^[A-Za-z0-9 .&_-]{1,64}$")


class AppLaunchTool(Tool):
    name = "app_launch"
    description = "Open a macOS application by display name."
    parameters = {
        "type": "object",
        "properties": {
            "app": {
                "type": "string",
                "description": "App name as it appears in /Applications (e.g. 'Safari').",
            }
        },
        "required": ["app"],
    }

    async def run(self, params: dict[str, Any], ctx: ToolContext) -> str:
        app = str(params.get("app") or "").strip()
        if not _VALID.match(app):
            raise ToolError(f"Refusing to launch unsafe app name: {app!r}")
        proc = await asyncio.create_subprocess_exec(
            "/usr/bin/open",
            "-a",
            app,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        if proc.returncode != 0:
            raise ToolError(err.decode().strip() or f"Failed to open {app!r}.")
        return f"Launched {app}."
