"""Skill registry exposed to the LLM via OpenAI-style tool calls."""

from __future__ import annotations

from .base import Tool, ToolError, ToolRegistry, get_registry
from .app_launch import AppLaunchTool
from .clipboard import ClipboardTool
from .code_runner import CodeRunnerTool
from .file_search import FileSearchTool
from .media_control import MediaControlTool
from .reminder import ReminderTool
from .system_stats import SystemStatsTool
from .timer import TimerTool
from .web_search import WebSearchTool

__all__ = [
    "Tool",
    "ToolError",
    "ToolRegistry",
    "get_registry",
    "AppLaunchTool",
    "ClipboardTool",
    "CodeRunnerTool",
    "FileSearchTool",
    "MediaControlTool",
    "ReminderTool",
    "SystemStatsTool",
    "TimerTool",
    "WebSearchTool",
]
