"""FastAPI entry point for the Jarvis local AI assistant.

All endpoints bind to loopback only and require a Keychain-stored bearer
token (see :mod:`backend.core.security`). Streaming chat is exposed as
Server-Sent Events; UI events flow over a single websocket.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Outbound-network kill-switch.
#
# These environment variables are read by ChromaDB, PostHog and the
# OpenTelemetry SDKs the moment they are imported. We set them *before* any
# of those modules can transitively load, otherwise their telemetry threads
# spawn on import and start trying to contact the public internet — which
# is exactly the failure mode that surfaced in production logs.
# ---------------------------------------------------------------------------
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
os.environ.setdefault("CHROMA_TELEMETRY_IMPL", "none")
os.environ.setdefault("POSTHOG_DISABLED", "1")
os.environ.setdefault("DO_NOT_TRACK", "1")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

import psutil
from fastapi import (
    Depends,
    FastAPI,
    File,
    HTTPException,
    Query,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sse_starlette.sse import EventSourceResponse

from . import __version__
from .config import get_settings, settings
from .core.intent_router import IntentRouter
from .core.llm_client import OllamaError, get_llm_client
from .core.memory import get_memory_manager
from .core.schemas import (
    ChatChunk,
    ChatRequest,
    EventEnvelope,
    MemoryItem,
    MemorySearchResponse,
    SpeakRequest,
    StatusResponse,
    TranscribeResponse,
)
from .core.security import (
    AuthDep,
    get_audit,
    get_confirmation_gate,
    get_or_create_auth_token,
)
from .core.tools import get_registry
from .core.tools.base import ToolError
from .core.voice_in import get_transcriber
from .core.voice_out import TTSError, get_tts

logger = logging.getLogger("jarvis")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s | %(message)s")


# ---------------------------------------------------------------------- 
# Lifespan
# ---------------------------------------------------------------------- 


_started_at = time.monotonic()


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = get_settings()
    cfg.ensure_dirs()
    logger.info("Jarvis starting on %s:%s (data=%s)", cfg.host, cfg.port, cfg.data_dir)
    get_or_create_auth_token(cfg)  # ensure keychain entries exist
    llm = get_llm_client()
    get_memory_manager(embed_fn=llm.embed)
    get_registry()  # eager build to surface import errors at boot
    try:
        yield
    finally:
        await llm.aclose()
        get_confirmation_gate().cancel_all()


app = FastAPI(
    title="Jarvis Local",
    version=__version__,
    description="Offline-first AI majordomo. Loopback-only. No telemetry.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.cors_origin, "app://-"],
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
    allow_credentials=False,
)


# ---------------------------------------------------------------------- 
# WebSocket hub
# ---------------------------------------------------------------------- 


class EventHub:
    """Fan-out channel for HUD events. One websocket per UI window."""

    def __init__(self) -> None:
        self._sockets: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def add(self, ws: WebSocket) -> None:
        async with self._lock:
            self._sockets.add(ws)

    async def remove(self, ws: WebSocket) -> None:
        async with self._lock:
            self._sockets.discard(ws)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        envelope = EventEnvelope(**payload).model_dump(mode="json")
        async with self._lock:
            stale: list[WebSocket] = []
            for ws in self._sockets:
                try:
                    await ws.send_json(envelope)
                except Exception:
                    stale.append(ws)
            for ws in stale:
                self._sockets.discard(ws)


hub = EventHub()


# ---------------------------------------------------------------------- 
# Health & status
# ---------------------------------------------------------------------- 


@app.get("/status", response_model=StatusResponse, dependencies=[AuthDep])
async def status_endpoint() -> StatusResponse:
    llm = get_llm_client()
    ready, models = await llm.health()
    vm = psutil.virtual_memory()
    return StatusResponse(
        name=settings.assistant_name,
        version=__version__,
        uptime_s=time.monotonic() - _started_at,
        cpu_percent=psutil.cpu_percent(interval=0.0),
        ram_percent=vm.percent,
        ram_used_mb=round(vm.used / 1024 / 1024, 1),
        models_loaded=models,
        primary_model=settings.primary_model,
        smart_model=settings.smart_model,
        judge_model=settings.judge_model,
        ollama_ready=ready,
    )


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


# ---------------------------------------------------------------------- 
# Chat (SSE streaming)
# ---------------------------------------------------------------------- 


@app.post("/chat", dependencies=[AuthDep])
async def chat(req: ChatRequest):
    cfg = get_settings()
    llm = get_llm_client()
    memory = get_memory_manager(embed_fn=llm.embed)
    router = IntentRouter(llm=llm, cfg=cfg)
    audit = get_audit()
    registry = get_registry()

    if not req.messages:
        raise HTTPException(status_code=400, detail="messages must not be empty.")
    last_user = next((m for m in reversed(req.messages) if m.role == "user"), None)
    if last_user is None:
        raise HTTPException(status_code=400, detail="No user turn supplied.")

    decision = await router.classify(last_user.content)
    chosen_model = req.model or decision.model

    if req.use_rag:
        ctx_messages = await memory.build_context(req.session_id, last_user.content)
    else:
        ctx_messages = list(req.messages)

    tools_block = registry.specs(cfg) if req.use_tools else None

    await audit.write(
        "chat_start",
        session=req.session_id,
        model=chosen_model,
        intent=decision.intent,
        tool_hint=decision.tool_hint,
        source=decision.source,
    )

    async def event_source():
        chunks: list[str] = []
        await hub.broadcast(
            {"type": "thinking", "payload": {"model": chosen_model, "intent": decision.intent}}
        )
        try:
            extra: dict[str, Any] = {}
            if tools_block:
                extra["tools"] = tools_block
            async for delta in llm.stream_chat(
                ctx_messages,
                model=chosen_model,
                temperature=req.temperature,
                extra=extra,
            ):
                chunks.append(delta)
                yield {
                    "event": "delta",
                    "data": ChatChunk(delta=delta, model=chosen_model).model_dump_json(),
                }
        except OllamaError as exc:
            await hub.broadcast({"type": "error", "payload": {"message": str(exc)}})
            yield {
                "event": "error",
                "data": ChatChunk(error=str(exc), done=True).model_dump_json(),
            }
            return
        except Exception as exc:  # pragma: no cover
            logger.exception("chat stream crashed")
            await hub.broadcast({"type": "error", "payload": {"message": str(exc)}})
            yield {
                "event": "error",
                "data": ChatChunk(error=str(exc), done=True).model_dump_json(),
            }
            return

        full = "".join(chunks)
        await memory.persist_turn(req.session_id, last_user.content, full)
        await audit.write(
            "chat_end", session=req.session_id, length=len(full), model=chosen_model
        )
        await hub.broadcast({"type": "speaking", "payload": {"length": len(full)}})
        yield {
            "event": "done",
            "data": ChatChunk(done=True, model=chosen_model).model_dump_json(),
        }

    return EventSourceResponse(event_source())


# ---------------------------------------------------------------------- 
# Tool execution (manual override)
# ---------------------------------------------------------------------- 


@app.post("/tools/{name}", dependencies=[AuthDep])
async def run_tool(name: str, params: dict[str, Any]):
    registry = get_registry()
    tool = registry.get(name)

    async def emit(payload: dict[str, Any]) -> None:
        await hub.broadcast(payload)

    ctx = registry.make_context(emit_event=emit)
    try:
        result = await tool.execute(params, ctx)
    except ToolError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"result": result}


@app.get("/tools", dependencies=[AuthDep])
async def list_tools():
    cfg = get_settings()
    return {"tools": get_registry().specs(cfg)}


# ---------------------------------------------------------------------- 
# Voice
# ---------------------------------------------------------------------- 


@app.post("/voice/transcribe", response_model=TranscribeResponse, dependencies=[AuthDep])
async def transcribe(file: UploadFile = File(...)):
    if file.content_type and not file.content_type.startswith(("audio/", "application/octet-stream")):
        raise HTTPException(status_code=415, detail=f"Unsupported type: {file.content_type}")
    blob = await file.read()
    if not blob:
        raise HTTPException(status_code=400, detail="Empty audio.")
    suffix = Path(file.filename or "in.wav").suffix or ".wav"
    transcriber = get_transcriber()
    result = await transcriber.transcribe_bytes(blob, suffix=suffix)
    await get_audit().write("transcribe", chars=len(result.text), lang=result.language)
    return result


@app.post("/voice/speak", dependencies=[AuthDep])
async def speak(req: SpeakRequest):
    tts = get_tts()
    try:
        out = await tts.synthesize(req.text)
    except TTSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    await get_audit().write("tts", chars=len(req.text))
    return FileResponse(
        out,
        media_type="audio/wav",
        filename=out.name,
        headers={"Cache-Control": "no-store"},
    )


# ---------------------------------------------------------------------- 
# Memory
# ---------------------------------------------------------------------- 


@app.post("/memory/save", dependencies=[AuthDep])
async def memory_save(item: MemoryItem):
    memory = get_memory_manager()
    new_id = await memory.remember(item)
    return {"id": new_id}


@app.get("/memory/search", response_model=MemorySearchResponse, dependencies=[AuthDep])
async def memory_search(q: str = Query(min_length=1), k: int = Query(default=5, ge=1, le=20)):
    memory = get_memory_manager()
    items = await memory.recall(q, k=k)
    return MemorySearchResponse(items=items)


@app.get("/memory/stats", dependencies=[AuthDep])
async def memory_stats():
    return await get_memory_manager().stats()


# ---------------------------------------------------------------------- 
# Websocket events (HUD <-> server)
# ---------------------------------------------------------------------- 


@app.websocket("/ws/events")
async def ws_events(ws: WebSocket, token: str | None = Query(default=None)):
    if settings.require_auth_token:
        expected = get_or_create_auth_token(settings)
        if token != expected:
            await ws.close(code=4401)
            return
    await ws.accept()
    await hub.add(ws)
    await ws.send_json(
        EventEnvelope(type="idle", payload={"name": settings.assistant_name}).model_dump(mode="json")
    )
    try:
        while True:
            msg = await ws.receive_text()
            try:
                data = json.loads(msg)
            except json.JSONDecodeError:
                continue
            kind = data.get("type")
            if kind == "confirm_response":
                get_confirmation_gate().resolve(
                    data.get("request_id", ""), bool(data.get("accepted"))
                )
            elif kind == "ping":
                await ws.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        await hub.remove(ws)


# ---------------------------------------------------------------------- 
# First-run bootstrap helper for the Electron preload
# ---------------------------------------------------------------------- 


@app.get("/bootstrap")
async def bootstrap():
    """Return *non-secret* metadata the Electron renderer can read at boot."""

    return JSONResponse(
        {
            "name": settings.assistant_name,
            "version": __version__,
            "host": settings.host,
            "port": settings.port,
            "auth_required": settings.require_auth_token,
        }
    )
