"""Search files inside the user's Documents folder (read-only)."""

from __future__ import annotations

import asyncio
import fnmatch
from pathlib import Path
from typing import Any

from .base import Tool, ToolContext, ToolError


class FileSearchTool(Tool):
    name = "file_search"
    description = (
        "Search files by glob pattern under the user's ~/Documents directory. "
        "Returns up to 25 matching paths. Read-only; never modifies the FS."
    )
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {
                "type": "string",
                "description": "Glob pattern (e.g. '*.pdf', 'project*.md').",
            },
            "max_results": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
                "default": 25,
            },
        },
        "required": ["pattern"],
    }

    async def run(self, params: dict[str, Any], ctx: ToolContext) -> str:
        pattern = str(params.get("pattern") or "").strip()
        if not pattern:
            raise ToolError("`pattern` is required.")
        max_results = int(params.get("max_results") or 25)
        root = Path.home() / "Documents"
        if not root.exists():
            raise ToolError(f"Documents folder not found at {root}.")
        matches = await asyncio.to_thread(_walk, root, pattern, max_results)
        if not matches:
            return f"No files matched {pattern!r} under {root}."
        return "\n".join(str(p) for p in matches)


def _walk(root: Path, pattern: str, limit: int) -> list[Path]:
    out: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if fnmatch.fnmatch(path.name, pattern):
            out.append(path)
            if len(out) >= limit:
                break
    return out
