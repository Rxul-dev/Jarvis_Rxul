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
import re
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
os.environ.setdefault("CHROMA_TELEMETRY", "False")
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
    ChatMessage,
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
# Chroma can still attempt PostHog calls in some dependency combinations.
# We disable that behavior via env/config, and also silence this logger to
# avoid noisy startup/runtime error spam if a transitive package drifts.
_chroma_posthog_logger = logging.getLogger("chromadb.telemetry.product.posthog")
_chroma_posthog_logger.setLevel(logging.CRITICAL)
_chroma_posthog_logger.propagate = False


# ---------------------------------------------------------------------- 
# Lifespan
# ---------------------------------------------------------------------- 


_started_at = time.monotonic()
_last_status: dict[str, Any] = {}


async def _get_status_dict() -> dict[str, Any]:
    llm = get_llm_client()
    ready, models = await llm.health()
    vm = psutil.virtual_memory()
    return {
        "name": settings.assistant_name,
        "version": __version__,
        "uptime_s": time.monotonic() - _started_at,
        "cpu_percent": psutil.cpu_percent(interval=0.0),
        "ram_percent": vm.percent,
        "ram_used_mb": round(vm.used / 1024 / 1024, 1),
        "models_loaded": models,
        "primary_model": settings.primary_model,
        "smart_model": settings.smart_model,
        "judge_model": settings.judge_model,
        "ollama_ready": ready,
    }


async def _push_status_if_changed() -> None:
    global _last_status
    current = await _get_status_dict()
    if current != _last_status:
        _last_status = current
        await hub.broadcast({"type": "status_update", "payload": current})


async def _status_push_loop() -> None:
    while True:
        try:
            await _push_status_if_changed()
        except Exception:  # pragma: no cover - defensive background loop
            logger.exception("status push loop failed")
        await asyncio.sleep(5.0)


async def _keep_model_warm() -> None:
    llm = get_llm_client()
    warm_model = settings.primary_model
    while True:
        await asyncio.sleep(240)
        try:
            await llm.complete(
                [ChatMessage(role="user", content=" ")],
                model=warm_model,
                temperature=0.0,
                max_tokens=1,
            )
        except Exception:
            # Best-effort only; never crash the app on warmup.
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = get_settings()
    cfg.ensure_dirs()
    logger.info("Jarvis starting on %s:%s (data=%s)", cfg.host, cfg.port, cfg.data_dir)
    get_or_create_auth_token(cfg)  # ensure keychain entries exist
    llm = get_llm_client()
    memory = get_memory_manager(embed_fn=llm.embed)
    try:
        memory.ensure_vector_store()
        logger.info("ChromaDB initialized successfully")
    except Exception as exc:
        logger.error("ChromaDB init failed: %s", exc)
        raise SystemExit(1) from exc
    try:
        await get_tts().warm_common_phrases()
    except Exception as exc:
        logger.warning("TTS cache warmup skipped: %s", exc)
    get_registry()  # eager build to surface import errors at boot
    warm_task = asyncio.create_task(_keep_model_warm(), name="jarvis-keep-model-warm")
    status_task = asyncio.create_task(_status_push_loop(), name="jarvis-status-push-loop")
    try:
        yield
    finally:
        warm_task.cancel()
        status_task.cancel()
        await asyncio.gather(warm_task, status_task, return_exceptions=True)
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
    return StatusResponse(**await _get_status_dict())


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

    def _tool_params_from_text(tool_name: str, text: str) -> dict[str, Any]:
        s = text.strip()
        if tool_name == "app_launch":
            m = re.search(
                r"\b(?:open|abre|abrir|launch|lanza|inicia)\s+([A-Za-z0-9 .&_-]{1,64})\b",
                s,
                re.I,
            )
            return {"app": (m.group(1).strip() if m else "Safari")}
        if tool_name == "media_control":
            lower = s.lower()
            if any(k in lower for k in ("next", "siguiente", "skip", "cambia de canción", "cambia de cancion")):
                return {"action": "next"}
            if any(k in lower for k in ("previous", "anterior")):
                return {"action": "previous"}
            if any(k in lower for k in ("pause", "pausa", "stop")):
                return {"action": "pause"}
            if any(k in lower for k in ("resume", "reanuda", "continuar", "play", "reproducir")):
                return {"action": "play"}
            return {"action": "toggle"}
        if tool_name == "timer":
            m = re.search(r"\b(\d+)\b", s)
            secs = int(m.group(1)) if m else 60
            if re.search(r"\bmin|minute|minuto", s, re.I):
                secs *= 60
            return {"seconds": max(1, min(secs, 86400))}
        return {}

    # Execute obvious tool commands directly for immediate desktop actions.
    if req.use_tools and decision.intent == "tool" and decision.tool_hint:
        ctx = registry.make_context(emit_event=hub.broadcast)
        params = _tool_params_from_text(decision.tool_hint, last_user.content)
        try:
            result = await registry.get(decision.tool_hint).execute(params, ctx)
            await memory.persist_turn(req.session_id, last_user.content, result)
            await audit.write(
                "chat_end",
                session=req.session_id,
                length=len(result),
                model="tool",
                tool=decision.tool_hint,
            )
            await hub.broadcast({"type": "speaking", "payload": {"length": len(result)}})

            async def tool_event_source():
                yield {
                    "event": "delta",
                    "data": ChatChunk(delta=result, model="tool").model_dump_json(),
                }
                yield {
                    "event": "done",
                    "data": ChatChunk(done=True, model="tool").model_dump_json(),
                }

            return EventSourceResponse(tool_event_source())
        except ToolError as exc:
            err = str(exc)
            await hub.broadcast({"type": "error", "payload": {"message": err}})

            async def tool_error_source():
                yield {
                    "event": "error",
                    "data": ChatChunk(error=err, done=True).model_dump_json(),
                }

            return EventSourceResponse(tool_error_source())

    if req.use_rag:
        ctx_messages = await memory.build_context(req.session_id, last_user.content)
    else:
        ctx_messages = list(req.messages)

    # Only advertise tools when the classifier explicitly wants a tool.
    # Sending tool specs for casual chat ("hola", "how are you") can make
    # smaller models emit tool_calls-only deltas with no natural-language
    # content, which the current frontend renders as "0 tokens".
    tools_block = (
        registry.specs(cfg)
        if req.use_tools and decision.intent == "tool"
        else None
    )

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

        async def _drain(model_name: str):
            """Stream from *model_name* and yield SSE deltas to the client."""

            extra: dict[str, Any] = {}
            if tools_block:
                extra["tools"] = tools_block
            async for delta in llm.stream_chat(
                ctx_messages,
                model=model_name,
                temperature=req.temperature,
                extra=extra,
            ):
                chunks.append(delta)
                yield {
                    "event": "delta",
                    "data": ChatChunk(delta=delta, model=model_name).model_dump_json(),
                }

        try:
            async for evt in _drain(chosen_model):
                yield evt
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

        # Defensive: some Ollama model + prompt combinations (notably the
        # gemma3 family with a non-trivial system prompt) return HTTP 200
        # with zero content tokens. Retry the turn once on `primary_model`
        # before surrendering an empty bubble to the UI.
        if not "".join(chunks).strip() and chosen_model != cfg.primary_model:
            logger.warning(
                "Empty response from %s; retrying on %s",
                chosen_model, cfg.primary_model,
            )
            chunks.clear()
            try:
                async for evt in _drain(cfg.primary_model):
                    yield evt
            except OllamaError as exc:
                await hub.broadcast({"type": "error", "payload": {"message": str(exc)}})
                yield {
                    "event": "error",
                    "data": ChatChunk(error=str(exc), done=True).model_dump_json(),
                }
                return

        full = "".join(chunks)
        if not full.strip():
            # Last-resort: never leave the user staring at an empty bubble.
            apology = (
                "Sorry — the local model returned no text. "
                "Try rephrasing or check `ollama list` to confirm the "
                "model is loaded."
            )
            full = apology
            yield {
                "event": "delta",
                "data": ChatChunk(delta=apology, model=chosen_model).model_dump_json(),
            }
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
