"""Unit tests for :mod:`backend.core.memory`.

We stub the embedder so the suite does not require a running Ollama. The
ChromaDB-backed vector store *is* exercised against a real on-disk database
in the temporary data directory.
"""

from __future__ import annotations

import math

import pytest

from backend.core.memory import MemoryManager
from backend.core.schemas import MemoryItem


async def _fake_embed(texts: list[str]) -> list[list[float]]:
    # Deterministic 8-dim embedding based on the hash of each text.
    out: list[list[float]] = []
    for t in texts:
        h = abs(hash(t))
        vec = [((h >> (i * 4)) & 0xFF) / 255.0 for i in range(8)]
        norm = math.sqrt(sum(x * x for x in vec)) or 1.0
        out.append([x / norm for x in vec])
    return out


@pytest.mark.asyncio
async def test_persist_and_short_term(settings) -> None:
    mgr = MemoryManager(cfg=settings, embed_fn=_fake_embed)
    await mgr.persist_turn("s1", "hi", "hello")
    await mgr.persist_turn("s1", "how are you", "ten out of ten")
    history = await mgr.short_term("s1")
    assert [m.content for m in history] == ["hi", "hello", "how are you", "ten out of ten"]


@pytest.mark.asyncio
async def test_build_context_includes_persona_and_user(settings) -> None:
    mgr = MemoryManager(cfg=settings, embed_fn=_fake_embed)
    msgs = await mgr.build_context("s1", "do something")
    assert msgs[0].role == "system"
    assert msgs[-1].role == "user"
    assert msgs[-1].content == "do something"


@pytest.mark.asyncio
async def test_remember_and_recall_roundtrip(settings) -> None:
    pytest.importorskip("chromadb")
    mgr = MemoryManager(cfg=settings, embed_fn=_fake_embed)
    fact_id = await mgr.remember(
        MemoryItem(text="The user prefers their coffee black with one sugar.")
    )
    assert fact_id
    hits = await mgr.recall("how does the user take their coffee?", k=3)
    assert any("coffee" in h.text.lower() for h in hits)
