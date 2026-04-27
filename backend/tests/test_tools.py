"""Tests for the tool registry and a representative subset of skills."""

from __future__ import annotations

import json

import pytest

from backend.core.tools import get_registry
from backend.core.tools.base import ToolError
from backend.core.tools.app_launch import AppLaunchTool
from backend.core.tools.system_stats import SystemStatsTool
from backend.core.tools.timer import TimerTool


def test_registry_has_expected_tools(settings) -> None:
    reg = get_registry()
    names = {t.name for t in reg.all()}
    assert {
        "file_search",
        "app_launch",
        "clipboard",
        "timer",
        "system_stats",
        "web_search",
        "reminder",
        "code_runner",
    } <= names


def test_registry_specs_respect_feature_flag(settings, monkeypatch) -> None:
    monkeypatch.setattr(settings, "enable_web_search", False)
    monkeypatch.setattr(settings, "enable_code_runner", False)
    reg = get_registry()
    specs = reg.specs(settings)
    names = {s["function"]["name"] for s in specs}
    assert "web_search" not in names
    assert "code_runner" not in names


@pytest.mark.asyncio
async def test_app_launch_validates_name(settings) -> None:
    tool = AppLaunchTool()
    ctx = get_registry().make_context()
    with pytest.raises(ToolError):
        await tool.run({"app": "Safari; rm -rf /"}, ctx)


@pytest.mark.asyncio
async def test_system_stats_returns_json(settings) -> None:
    tool = SystemStatsTool()
    ctx = get_registry().make_context()
    raw = await tool.run({}, ctx)
    payload = json.loads(raw)
    assert "cpu_percent" in payload
    assert "ram_percent" in payload


@pytest.mark.asyncio
async def test_timer_rejects_non_positive(settings) -> None:
    tool = TimerTool()
    ctx = get_registry().make_context()
    with pytest.raises(ToolError):
        await tool.run({"seconds": 0}, ctx)
