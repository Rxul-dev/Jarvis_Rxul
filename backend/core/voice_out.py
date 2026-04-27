"""Offline text-to-speech.

Two engines are wired in:

* **Kokoro** — neural TTS, more natural; requires the optional ``kokoro``
  package. Loaded lazily and only if ``settings.tts_engine == "kokoro"``.
* **pyttsx3** — uses macOS ``NSSpeechSynthesizer`` under the hood. Always
  available and zero-config.

Both engines synthesise to a WAV file inside the user data directory and
return its path; the FastAPI route streams it back as ``audio/wav``.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import Any

from ..config import Settings, settings

logger = logging.getLogger(__name__)


class TTSError(RuntimeError):
    pass


class _Pyttsx3Engine:
    """Thread-safe wrapper — pyttsx3 is famously single-threaded."""

    def __init__(self, voice_hint: str) -> None:
        self._voice_hint = voice_hint
        self._lock = asyncio.Lock()

    def _synthesize(self, text: str, out_path: Path) -> None:
        import pyttsx3  # type: ignore

        engine = pyttsx3.init()
        if self._voice_hint:
            for voice in engine.getProperty("voices"):
                if self._voice_hint.lower() in (voice.name or "").lower():
                    engine.setProperty("voice", voice.id)
                    break
        engine.setProperty("rate", 185)
        engine.save_to_file(text, str(out_path))
        engine.runAndWait()
        engine.stop()

    async def synthesize(self, text: str, out_path: Path) -> None:
        async with self._lock:
            await asyncio.to_thread(self._synthesize, text, out_path)


class _KokoroEngine:
    def __init__(self, voice: str) -> None:
        self._voice = voice
        self._pipeline: Any | None = None
        self._lock = asyncio.Lock()

    async def _ensure(self) -> Any:
        if self._pipeline is not None:
            return self._pipeline
        async with self._lock:
            if self._pipeline is None:
                self._pipeline = await asyncio.to_thread(self._load)
        return self._pipeline

    def _load(self) -> Any:
        try:
            from kokoro import KPipeline  # type: ignore
        except ImportError as exc:  # pragma: no cover
            raise TTSError(
                "kokoro is not installed. `pip install kokoro` or set "
                "JARVIS_TTS_ENGINE=pyttsx3."
            ) from exc
        return KPipeline(lang_code="a")

    async def synthesize(self, text: str, out_path: Path) -> None:
        pipeline = await self._ensure()
        await asyncio.to_thread(self._run, pipeline, text, out_path)

    def _run(self, pipeline: Any, text: str, out_path: Path) -> None:
        import numpy as np
        import soundfile as sf  # type: ignore

        chunks: list[np.ndarray] = []
        for _, _, audio in pipeline(text, voice=self._voice):
            chunks.append(audio)
        if not chunks:
            raise TTSError("Kokoro returned no audio chunks.")
        joined = np.concatenate(chunks)
        sf.write(str(out_path), joined, 24000, subtype="PCM_16")


class TTSEngine:
    """Public facade selected by :pydata:`settings.tts_engine`."""

    def __init__(self, cfg: Settings | None = None) -> None:
        self.cfg = cfg or settings
        self._impl = (
            _KokoroEngine(self.cfg.tts_voice)
            if self.cfg.tts_engine == "kokoro"
            else _Pyttsx3Engine(self.cfg.tts_voice)
        )
        self._dir = self.cfg.data_dir / "tts_cache"
        self._dir.mkdir(parents=True, exist_ok=True)

    async def synthesize(self, text: str) -> Path:
        if not text or not text.strip():
            raise TTSError("Empty text.")
        out_path = self._dir / f"jarvis-{uuid.uuid4().hex}.wav"
        await self._impl.synthesize(text, out_path)
        if not out_path.exists() or out_path.stat().st_size == 0:
            raise TTSError("TTS engine produced no audio.")
        return out_path


_tts: TTSEngine | None = None


def get_tts() -> TTSEngine:
    global _tts
    if _tts is None:
        _tts = TTSEngine()
    return _tts
