"""Pydantic v2 request/response models shared across endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


Role = Literal["system", "user", "assistant", "tool"]


class ChatMessage(BaseModel):
    role: Role
    content: str
    name: str | None = None
    tool_call_id: str | None = None


class ChatRequest(BaseModel):
    messages: list[ChatMessage]
    model: str | None = Field(
        default=None,
        description="Override the auto-selected model. Optional.",
    )
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    use_rag: bool = Field(default=True)
    use_tools: bool = Field(default=True)
    session_id: str = Field(default="default")


class ChatChunk(BaseModel):
    delta: str = ""
    role: Role | None = None
    done: bool = False
    model: str | None = None
    tool: str | None = None
    error: str | None = None


class TranscribeResponse(BaseModel):
    text: str
    language: str
    duration_s: float
    confidence: float | None = None


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    voice: str | None = None


class StatusResponse(BaseModel):
    name: str
    version: str
    uptime_s: float
    cpu_percent: float
    ram_percent: float
    ram_used_mb: float
    models_loaded: list[str]
    primary_model: str
    smart_model: str
    judge_model: str
    ollama_ready: bool


class MemoryItem(BaseModel):
    id: str | None = None
    text: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None


class MemorySearchResponse(BaseModel):
    items: list[MemoryItem]


class EventEnvelope(BaseModel):
    """Push-event sent over the websocket to the holographic UI."""

    type: Literal[
        "idle",
        "listening",
        "thinking",
        "speaking",
        "status_update",
        "tool",
        "error",
        "confirm",
        "audio",
    ]
    payload: dict[str, Any] = Field(default_factory=dict)
    ts: datetime = Field(default_factory=datetime.utcnow)
