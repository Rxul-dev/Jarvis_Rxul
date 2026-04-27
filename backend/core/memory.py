"""Conversation memory: SQLite for chronology, ChromaDB for semantic recall.

Two stores intentionally:

* ``MessageStore`` (SQLite) keeps the *literal* turn-by-turn transcript per
  session so we can rebuild a sliding short-term window for the LLM.
* ``VectorStore`` (ChromaDB) holds compressed long-term *facts* — anything
  the assistant explicitly chose to remember or that the user pinned.

The ``MemoryManager`` glues them together and exposes the two operations the
chat route actually cares about: ``recall_context`` and ``persist_turn``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

# Defensive: even though backend.main sets these, this module may be imported
# directly by tests, scripts, or `python -m backend.core.memory`. Setting
# them here too — *before* the lazy `import chromadb` inside VectorStore —
# guarantees telemetry stays off no matter the entry point.
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
os.environ.setdefault("CHROMA_TELEMETRY", "False")
os.environ.setdefault("CHROMA_TELEMETRY_IMPL", "none")
os.environ.setdefault("POSTHOG_DISABLED", "1")
os.environ.setdefault("DO_NOT_TRACK", "1")

from ..config import Settings, settings
from .schemas import ChatMessage, MemoryItem

logger = logging.getLogger(__name__)


# ----------------------------------------------------------------------
# SQLite chronology
# ----------------------------------------------------------------------


_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_messages_session
    ON messages(session_id, id);

CREATE TABLE IF NOT EXISTS facts (
    id TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


class MessageStore:
    """Synchronous SQLite-backed message log (run in a thread)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as cx:
            cx.executescript(_SCHEMA)

    @contextmanager
    def _conn(self) -> Iterable[sqlite3.Connection]:
        cx = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
        cx.row_factory = sqlite3.Row
        try:
            yield cx
        finally:
            cx.close()

    def append(self, session_id: str, role: str, content: str) -> None:
        with self._conn() as cx:
            cx.execute(
                "INSERT INTO messages(session_id, role, content) VALUES (?, ?, ?)",
                (session_id, role, content),
            )

    def tail(self, session_id: str, limit: int) -> list[ChatMessage]:
        with self._conn() as cx:
            rows = cx.execute(
                "SELECT role, content FROM messages "
                "WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        return [ChatMessage(role=r["role"], content=r["content"]) for r in reversed(rows)]

    def clear(self, session_id: str) -> None:
        with self._conn() as cx:
            cx.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))


# ----------------------------------------------------------------------
# Chroma vector store
# ----------------------------------------------------------------------


class VectorStore:
    """Persistent ChromaDB collection for long-term semantic facts.

    Imports of ``chromadb`` are deferred so unit tests that stub the memory
    manager don't need the heavy dependency installed.
    """

    def __init__(self, path: Path, collection: str = "jarvis_memories") -> None:
        try:
            import chromadb
            from chromadb.config import Settings as ChromaSettings
        except ImportError as exc:  # pragma: no cover - import guard
            raise RuntimeError(
                "chromadb is required for the vector store. "
                "Install backend/requirements.txt."
            ) from exc

        path.mkdir(parents=True, exist_ok=True)
        # ChromaDB ships with PostHog telemetry enabled by default. Jarvis is
        # explicitly an offline-only assistant, so we shut it off at every
        # layer it exposes. Even the failed-telemetry log lines we saw in
        # production were *attempted* outbound calls — unacceptable here.
        self._client = chromadb.PersistentClient(
            path=str(path),
            settings=ChromaSettings(
                anonymized_telemetry=False,
                allow_reset=True,
            ),
        )
        self._collection = self._client.get_or_create_collection(
            name=collection,
            metadata={"hnsw:space": "cosine"},
        )

    def add(
        self,
        items: list[MemoryItem],
        embeddings: list[list[float]],
    ) -> list[str]:
        ids = [item.id or str(uuid.uuid4()) for item in items]
        self._collection.add(
            ids=ids,
            documents=[item.text for item in items],
            metadatas=[item.metadata or {"_": ""} for item in items],
            embeddings=embeddings,
        )
        return ids

    def query(
        self,
        embedding: list[float],
        k: int,
    ) -> list[MemoryItem]:
        if k <= 0:
            return []
        result = self._collection.query(
            query_embeddings=[embedding],
            n_results=k,
        )
        out: list[MemoryItem] = []
        ids = result.get("ids", [[]])[0]
        docs = result.get("documents", [[]])[0]
        metas = result.get("metadatas", [[]])[0]
        for i, doc, meta in zip(ids, docs, metas):
            out.append(MemoryItem(id=i, text=doc, metadata=meta or {}))
        return out

    def count(self) -> int:
        return int(self._collection.count())


# ----------------------------------------------------------------------
# Glue
# ----------------------------------------------------------------------


class MemoryManager:
    """High-level facade used by the FastAPI routes."""

    def __init__(
        self,
        cfg: Settings | None = None,
        embed_fn=None,
    ) -> None:
        self.cfg = cfg or settings
        self.messages = MessageStore(self.cfg.sqlite_path)
        self._vector: VectorStore | None = None
        self._embed_fn = embed_fn  # async callable: list[str] -> list[list[float]]

    # ------------------------------------------------------------------
    # Lazy vector store
    # ------------------------------------------------------------------

    def _vec(self) -> VectorStore:
        if self._vector is None:
            self._vector = VectorStore(self.cfg.chroma_path)
        return self._vector

    def ensure_vector_store(self) -> None:
        """Eagerly initialize ChromaDB for startup health checks."""
        self._vec()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def persist_turn(
        self,
        session_id: str,
        user: str,
        assistant: str,
    ) -> None:
        """Save a complete user/assistant exchange to SQLite."""

        await asyncio.to_thread(self.messages.append, session_id, "user", user)
        await asyncio.to_thread(
            self.messages.append, session_id, "assistant", assistant
        )

    async def short_term(self, session_id: str) -> list[ChatMessage]:
        return await asyncio.to_thread(
            self.messages.tail, session_id, self.cfg.short_term_window
        )

    async def remember(self, item: MemoryItem) -> str:
        """Embed and store a long-term fact."""

        if self._embed_fn is None:
            raise RuntimeError("MemoryManager has no embedder configured.")
        vectors = await self._embed_fn([item.text])
        ids = await asyncio.to_thread(self._vec().add, [item], vectors)
        return ids[0]

    async def recall(self, query: str, k: int | None = None) -> list[MemoryItem]:
        if self._embed_fn is None or not query.strip():
            return []
        k = k if k is not None else self.cfg.rag_top_k
        if k <= 0:
            return []
        vectors = await self._embed_fn([query])
        return await asyncio.to_thread(self._vec().query, vectors[0], k)

    async def build_context(
        self,
        session_id: str,
        user_query: str,
    ) -> list[ChatMessage]:
        """Compose the full message list for the LLM: persona + RAG + history."""

        messages: list[ChatMessage] = [
            ChatMessage(role="system", content=self.cfg.persona)
        ]
        memories = await self.recall(user_query)
        if memories:
            block = "\n".join(f"- {m.text}" for m in memories)
            messages.append(
                ChatMessage(
                    role="system",
                    content=(
                        "Relevant long-term memories (use only if "
                        f"helpful):\n{block}"
                    ),
                )
            )
        messages.extend(await self.short_term(session_id))
        messages.append(ChatMessage(role="user", content=user_query))
        return messages

    async def stats(self) -> dict[str, Any]:
        try:
            facts = await asyncio.to_thread(self._vec().count)
        except Exception:  # pragma: no cover
            facts = 0
        return {
            "sqlite_path": str(self.cfg.sqlite_path),
            "facts": facts,
            "short_term_window": self.cfg.short_term_window,
            "updated_at": datetime.utcnow().isoformat() + "Z",
        }


_manager: MemoryManager | None = None


def get_memory_manager(embed_fn=None) -> MemoryManager:
    """FastAPI dependency. ``embed_fn`` is wired in main.py at startup."""

    global _manager
    if _manager is None:
        _manager = MemoryManager(embed_fn=embed_fn)
    elif embed_fn is not None and _manager._embed_fn is None:
        _manager._embed_fn = embed_fn
    return _manager
