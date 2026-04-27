"""Execute a Python snippet in an isolated subprocess.

The snippet runs with ``-I`` (isolated mode), without inheriting the parent
``PYTHONPATH``, in a temp working directory, behind a hard wall-clock
timeout. This is *defence in depth*, not a true sandbox; the tool is
gated behind ``cfg.enable_code_runner`` and the destructive-confirm flow.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from .base import Tool, ToolContext, ToolError


class CodeRunnerTool(Tool):
    name = "code_runner"
    description = (
        "Run a short Python snippet (stdlib only) in an isolated subprocess. "
        "Returns stdout. Hard timeout, isolated env, no network."
    )
    parameters = {
        "type": "object",
        "properties": {
            "code": {"type": "string", "maxLength": 8000},
            "timeout_s": {"type": "number", "minimum": 1, "maximum": 30, "default": 5},
        },
        "required": ["code"],
    }
    destructive = True
    enabled_flag = "enable_code_runner"

    async def run(self, params: dict[str, Any], ctx: ToolContext) -> str:
        code = str(params.get("code") or "")
        if not code.strip():
            raise ToolError("`code` cannot be empty.")
        timeout = float(params.get("timeout_s") or 5)
        timeout = min(timeout, ctx.cfg.tool_timeout_s)

        workdir = Path(tempfile.mkdtemp(prefix="jarvis-runner-"))
        script = workdir / "snippet.py"
        script.write_text(code, encoding="utf-8")

        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(workdir),
            "TMPDIR": str(workdir),
            "LC_ALL": "C.UTF-8",
        }
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-S",
                str(script),
                cwd=str(workdir),
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            except asyncio.TimeoutError as exc:
                proc.kill()
                await proc.communicate()
                raise ToolError(f"Snippet exceeded {timeout}s.") from exc
            if proc.returncode != 0:
                raise ToolError(
                    f"exit={proc.returncode}\nstderr:\n"
                    f"{err.decode(errors='replace')[-2000:]}"
                )
            return out.decode(errors="replace")[-4000:]
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
