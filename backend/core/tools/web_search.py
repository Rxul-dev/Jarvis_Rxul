"""Optional web search via DuckDuckGo's HTML endpoint.

Disabled by default. When enabled it is the *only* tool that hits the
public internet, and the bridge ``cfg.enable_web_search`` makes the gating
explicit.
"""

from __future__ import annotations

import re
from html import unescape
from typing import Any
from urllib.parse import quote_plus

import httpx

from .base import Tool, ToolContext, ToolError


_RESULT_RE = re.compile(
    r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>'
    r'.*?<a[^>]+class="result__snippet"[^>]*>(.*?)</a>',
    re.S,
)
_TAG_RE = re.compile(r"<[^>]+>")


class WebSearchTool(Tool):
    name = "web_search"
    description = (
        "Public-internet search via DuckDuckGo's HTML endpoint. "
        "Disabled unless explicitly enabled in settings."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
        },
        "required": ["query"],
    }
    enabled_flag = "enable_web_search"

    async def run(self, params: dict[str, Any], ctx: ToolContext) -> str:
        query = str(params.get("query") or "").strip()
        if not query:
            raise ToolError("`query` is required.")
        limit = int(params.get("limit") or 5)
        url = f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
        try:
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
                r = await client.get(
                    url,
                    headers={
                        "User-Agent": "Mozilla/5.0 (Macintosh) JarvisLocal/0.1"
                    },
                )
                r.raise_for_status()
        except httpx.HTTPError as exc:
            raise ToolError(f"DuckDuckGo request failed: {exc}") from exc

        out: list[str] = []
        for match in _RESULT_RE.finditer(r.text):
            href, title, snippet = match.groups()
            out.append(
                f"- {_clean(title)}\n  {_clean(snippet)}\n  {href}"
            )
            if len(out) >= limit:
                break
        return "\n".join(out) if out else "No results."


def _clean(html: str) -> str:
    return unescape(_TAG_RE.sub("", html)).strip()
