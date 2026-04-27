"""Read or write the macOS clipboard via ``pbpaste``/``pbcopy``."""

from __future__ import annotations

import asyncio
from typing import Any

from .base import Tool, ToolContext, ToolError


class ClipboardTool(Tool):
    name = "clipboard"
    description = "Read or write the macOS clipboard."
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["read", "write"]},
            "text": {
                "type": "string",
                "description": "Required when action=write. Up to 8 KB.",
                "maxLength": 8192,
            },
        },
        "required": ["action"],
    }

    async def run(self, params: dict[str, Any], ctx: ToolContext) -> str:
        action = params.get("action")
        if action == "read":
            proc = await asyncio.create_subprocess_exec(
                "/usr/bin/pbpaste",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, err = await proc.communicate()
            if proc.returncode != 0:
                raise ToolError(err.decode().strip())
            text = out.decode(errors="replace")
            return text or "(clipboard empty)"
        if action == "write":
            text = params.get("text")
            if not isinstance(text, str) or not text:
                raise ToolError("`text` is required for write.")
            proc = await asyncio.create_subprocess_exec(
                "/usr/bin/pbcopy",
                stdin=asyncio.subprocess.PIPE,
            )
            await proc.communicate(text.encode())
            if proc.returncode != 0:
                raise ToolError("pbcopy failed.")
            return f"Copied {len(text)} chars to clipboard."
        raise ToolError("`action` must be 'read' or 'write'.")
