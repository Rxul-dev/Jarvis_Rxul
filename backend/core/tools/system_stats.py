"""Report CPU, RAM, battery, and disk metrics via :mod:`psutil`."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from .base import Tool, ToolContext


class SystemStatsTool(Tool):
    name = "system_stats"
    description = "Return current CPU, RAM, battery, and disk usage as JSON."
    parameters = {"type": "object", "properties": {}, "required": []}

    async def run(self, params: dict[str, Any], ctx: ToolContext) -> str:
        return await asyncio.to_thread(_collect)


def _collect() -> str:
    import psutil

    vm = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    battery = psutil.sensors_battery()
    payload = {
        "cpu_percent": psutil.cpu_percent(interval=0.2),
        "cpu_count": psutil.cpu_count(),
        "ram_percent": vm.percent,
        "ram_used_mb": round(vm.used / 1024 / 1024, 1),
        "ram_total_mb": round(vm.total / 1024 / 1024, 1),
        "disk_percent": disk.percent,
        "disk_free_gb": round(disk.free / 1024**3, 1),
        "battery": (
            {"percent": battery.percent, "plugged": battery.power_plugged}
            if battery is not None
            else None
        ),
    }
    return json.dumps(payload)
