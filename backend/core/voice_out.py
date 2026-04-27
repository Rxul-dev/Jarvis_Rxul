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
import hashlib
import logging
import subprocess
import uuid
from pathlib import Path
from typing import Any

from ..config import Settings, settings

logger = logging.getLogger(__name__)
_COMMON_PHRASES = (
    "Entendido",
    "En un momento",
    "Buscando",
    "Listo",
    "No entendí repite por favor",
    "Procesando tu solicitud",
)


class TTSError(RuntimeError):
    pass


class _Pyttsx3Engine:
    """Thread-safe wrapper for macOS speech synthesis.

    pyttsx3's NSSpeechSynthesizer bridge is unstable under rapid successive
    calls on modern macOS/Python combos ("run loop already started"). For
    robustness we use the native `say` CLI instead, which is still fully
    offline and does not require app-level run-loop management.
    """

    def __init__(self, voice_hint: str) -> None:
        self._voice_hint = voice_hint
        self._lock = asyncio.Lock()

    @staticmethod
    def _looks_spanish(text: str) -> bool:
        s = text.lower()
        hints = (
            " el ",
            " la ",
            " los ",
            " las ",
            " que ",
            " para ",
            " por ",
            " hola",
            "gracias",
            "cómo",
            " como ",
            "estás",
            "estoy",
            "necesito",
            "puedes",
            "canción",
            " canción",
            "ñ",
            "á",
            "é",
            "í",
            "ó",
            "ú",
        )
        return any(h in f" {s} " for h in hints)

    def _synthesize(self, text: str, out_path: Path) -> None:
        aiff_path = out_path.with_suffix(".aiff")
        cmd = ["/usr/bin/say", "-o", str(aiff_path), "-r", "172"]
        # If text is Spanish, force a Spanish voice for natural cadence.
        preferred_voice = self._voice_hint or ("Monica" if self._looks_spanish(text) else "")
        cmd_with_voice = list(cmd)
        if preferred_voice:
            cmd_with_voice.extend(["-v", preferred_voice])
        cmd_with_voice.append(text)
        cmd_default = [*cmd, text]
        try:
            subprocess.run(cmd_with_voice, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except subprocess.CalledProcessError as exc:
            # Voice may not exist on this macOS install; retry with system
            # default voice before failing the request.
            try:
                subprocess.run(cmd_default, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except subprocess.CalledProcessError as exc2:
                detail = (exc2.stderr or b"").decode(errors="replace").strip()
                raise TTSError(detail or "macOS say failed") from exc2

        # Convert to WAV so the API contract remains audio/wav.
        try:
            subprocess.run(
                ["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@22050", str(aiff_path), str(out_path)],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or b"").decode(errors="replace").strip()
            raise TTSError(detail or "afconvert failed") from exc
        finally:
            aiff_path.unlink(missing_ok=True)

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
        self._phrase_cache: dict[str, Path] = {}

    async def warm_common_phrases(self) -> None:
        """Pre-synthesize frequent phrases to remove TTS cold latency."""
        # pyttsx3 on macOS can throw "run loop already started" when we
        # force multiple startup synth calls before the app is fully settled.
        # Keep runtime synthesis unchanged; just skip proactive pre-cache for
        # this engine to avoid noisy boot warnings.
        if self.cfg.tts_engine != "kokoro":
            return
        for phrase in _COMMON_PHRASES:
            path = self._cache_path_for_phrase(phrase)
            if not path.exists() or path.stat().st_size == 0:
                await self._impl.synthesize(phrase, path)
            self._phrase_cache[phrase] = path

    def _cache_path_for_phrase(self, text: str) -> Path:
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
        return self._dir / f"jarvis-common-{digest}.wav"

    async def synthesize(self, text: str) -> Path:
        if not text or not text.strip():
            raise TTSError("Empty text.")
        cached = self._phrase_cache.get(text)
        if cached and cached.exists() and cached.stat().st_size > 0:
            return cached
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
