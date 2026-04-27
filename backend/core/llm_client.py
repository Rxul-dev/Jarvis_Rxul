"""Async client for the local Ollama OpenAI-compatible API.

The client is intentionally tiny: it speaks the chat-completions subset we
need, streams responses chunk-by-chunk so the FastAPI route can re-emit them
as Server-Sent Events, and never reaches outside ``127.0.0.1``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..config import Settings, settings
from .schemas import ChatMessage

logger = logging.getLogger(__name__)


class OllamaError(RuntimeError):
    """Raised when the local LLM runtime returns an error or is unreachable."""


class LLMClient:
    """Thin async wrapper around the Ollama ``/v1/chat/completions`` endpoint."""

    def __init__(self, cfg: Settings | None = None) -> None:
        self.cfg = cfg or settings
        self._client = httpx.AsyncClient(
            base_url=self.cfg.ollama_base_url,
            timeout=httpx.Timeout(connect=5.0, read=120.0, write=30.0, pool=5.0),
            headers={"Content-Type": "application/json"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------

    async def health(self) -> tuple[bool, list[str]]:
        """Return (ollama_ready, [model_names])."""

        try:
            async with httpx.AsyncClient(timeout=2.0) as probe:
                r = await probe.get(self.cfg.ollama_health_url)
                r.raise_for_status()
                data = r.json()
                names = [m["name"] for m in data.get("models", [])]
                return True, names
        except Exception as exc:  # pragma: no cover - integration only
            logger.warning("Ollama health probe failed: %s", exc)
            return False, []

    # ------------------------------------------------------------------
    # Streaming chat
    # ------------------------------------------------------------------

    async def stream_chat(
        self,
        messages: list[ChatMessage],
        *,
        model: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
        extra: dict[str, Any] | None = None,
    ) -> AsyncIterator[str]:
        """Yield text deltas from a streaming chat completion.

        Network errors and malformed lines are translated to
        :class:`OllamaError` so callers never have to handle httpx types.
        """

        payload: dict[str, Any] = {
            "model": model,
            "stream": True,
            "messages": [m.model_dump(exclude_none=True) for m in messages],
            "temperature": temperature if temperature is not None else self.cfg.temperature,
            "max_tokens": max_tokens or self.cfg.max_tokens,
        }
        if extra:
            payload.update(extra)

        try:
            async with self._client.stream(
                "POST", "/chat/completions", json=payload
            ) as response:
                if response.status_code >= 400:
                    body = await response.aread()
                    raise OllamaError(
                        f"Ollama HTTP {response.status_code}: {body.decode(errors='replace')}"
                    )
                async for line in response.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[len("data:") :].strip()
                    if data in ("", "[DONE]"):
                        if data == "[DONE]":
                            return
                        continue
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        logger.debug("Skipping malformed SSE chunk: %r", data)
                        continue
                    delta = (
                        chunk.get("choices", [{}])[0]
                        .get("delta", {})
                        .get("content", "")
                    )
                    if delta:
                        yield delta
        except httpx.HTTPError as exc:  # pragma: no cover - integration only
            raise OllamaError(f"Cannot reach local Ollama: {exc}") from exc

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        model: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        """Non-streaming convenience wrapper used by the intent judge."""

        chunks: list[str] = []
        async for piece in self.stream_chat(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
        ):
            chunks.append(piece)
        return "".join(chunks).strip()

    # ------------------------------------------------------------------
    # Embeddings
    # ------------------------------------------------------------------

    async def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        """Return embedding vectors using Ollama's native ``/api/embeddings``.

        We bypass the OpenAI-compatible path because some Ollama versions do
        not expose batched embeddings there.
        """

        m = model or self.cfg.embed_model
        out: list[list[float]] = []
        async with httpx.AsyncClient(
            base_url=self.cfg.ollama_base_url.replace("/v1", ""),
            timeout=30.0,
        ) as client:
            for text in texts:
                r = await client.post(
                    "/api/embeddings",
                    json={"model": m, "prompt": text},
                )
                r.raise_for_status()
                out.append(r.json()["embedding"])
        return out


_singleton: LLMClient | None = None


def get_llm_client() -> LLMClient:
    """FastAPI dependency that returns the shared client instance."""

    global _singleton
    if _singleton is None:
        _singleton = LLMClient()
    return _singleton
