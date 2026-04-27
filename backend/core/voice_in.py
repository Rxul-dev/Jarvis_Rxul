"""Offline speech-to-text using ``faster-whisper``.

The model is loaded lazily on the first transcription so that a) startup
stays fast and b) the test suite can stub the class without pulling
``ctranslate2`` into the import graph.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
from pathlib import Path
from typing import Any

from ..config import Settings, settings
from .schemas import TranscribeResponse

logger = logging.getLogger(__name__)


class WhisperTranscriber:
    """Thin wrapper around :class:`faster_whisper.WhisperModel`."""

    def __init__(self, cfg: Settings | None = None) -> None:
        self.cfg = cfg or settings
        self._model: Any | None = None
        self._lock = asyncio.Lock()

    async def _ensure_model(self) -> Any:
        if self._model is not None:
            return self._model
        async with self._lock:
            if self._model is None:
                self._model = await asyncio.to_thread(self._load)
        return self._model

    def _load(self) -> Any:
        from faster_whisper import WhisperModel  # type: ignore

        logger.info(
            "Loading faster-whisper model=%s compute=%s",
            self.cfg.whisper_model,
            self.cfg.whisper_compute,
        )
        return WhisperModel(
            self.cfg.whisper_model,
            device="auto",
            compute_type=self.cfg.whisper_compute,
            download_root=str(self.cfg.data_dir / "whisper"),
        )

    # ------------------------------------------------------------------

    async def transcribe_bytes(self, audio: bytes, suffix: str = ".wav") -> TranscribeResponse:
        """Persist *audio* to a temp file and run whisper synchronously."""

        if not audio:
            raise ValueError("Empty audio payload.")
        with tempfile.NamedTemporaryFile(
            suffix=suffix, delete=False, dir=str(self.cfg.data_dir)
        ) as fh:
            fh.write(audio)
            path = Path(fh.name)
        try:
            return await self.transcribe_file(path)
        finally:
            path.unlink(missing_ok=True)

    async def transcribe_file(self, path: Path) -> TranscribeResponse:
        model = await self._ensure_model()
        return await asyncio.to_thread(self._transcribe_sync, model, path)

    def _transcribe_sync(self, model: Any, path: Path) -> TranscribeResponse:
        segments, info = model.transcribe(
            str(path),
            beam_size=1,
            language=(self.cfg.whisper_language or "es"),
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 300},
        )
        pieces: list[str] = []
        avg_logprob: list[float] = []
        for seg in segments:
            pieces.append(seg.text)
            if seg.avg_logprob is not None:
                avg_logprob.append(float(seg.avg_logprob))
        text = "".join(pieces).strip()
        confidence: float | None = None
        if avg_logprob:
            from math import exp

            confidence = float(exp(sum(avg_logprob) / len(avg_logprob)))
        return TranscribeResponse(
            text=text,
            language=getattr(info, "language", "en"),
            duration_s=float(getattr(info, "duration", 0.0)),
            confidence=confidence,
        )


_transcriber: WhisperTranscriber | None = None


def get_transcriber() -> WhisperTranscriber:
    global _transcriber
    if _transcriber is None:
        _transcriber = WhisperTranscriber()
    return _transcriber
