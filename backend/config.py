"""Central configuration for the Jarvis local AI assistant.

Single source of truth. No hard-coded values are allowed elsewhere in the
backend. Override any field via environment variables prefixed with
``JARVIS_``. Example: ``JARVIS_PRIMARY_MODEL=qwen2.5:14b``.
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)


def _platform_data_dir() -> Path:
    """Return the per-user data directory for Jarvis.

    Uses macOS' Application Support folder; falls back to ``~/.jarvis`` on
    other operating systems so the test suite stays portable.
    """

    home = Path.home()
    if os.uname().sysname == "Darwin":
        return home / "Library" / "Application Support" / "Jarvis"
    return home / ".jarvis"


def _auto_models() -> dict[str, str]:
    """Pick the best Ollama tier for this host.

    Lazy-imported because :mod:`backend.core.hardware` lives below this
    module in the dependency graph. We swallow any failure and fall back
    to the conservative ``balanced`` tier so the backend never refuses
    to start just because hardware probing tripped over something
    unexpected.
    """

    try:
        from .core.hardware import recommend

        prof = recommend()
        logger.info(
            "Auto-selected model tier '%s' for %.1f GB / %s",
            prof.tier,
            prof.total_ram_gb,
            prof.chip,
        )
        return {
            "primary": prof.primary,
            "smart": prof.smart,
            "judge": prof.judge,
            "embed": prof.embed,
        }
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("hardware probe failed (%s); using balanced defaults", exc)
        return {
            "primary": "llama3.2:3b",
            "smart": "qwen2.5:7b",
            "judge": "gemma3:1b",
            "embed": "nomic-embed-text",
        }


_DEFAULT_MODELS = _auto_models()


class Settings(BaseSettings):
    """Pydantic v2 settings model.

    All toggles live here. Read from env or ``.env``. Defaults are tuned for
    a 16 GB Apple Silicon machine and never touch the network.
    """

    model_config = SettingsConfigDict(
        env_prefix="JARVIS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    assistant_name: str = Field(default="JARVIS", description="Wake/persona name.")
    persona: str = Field(
        default=(
            "You are JARVIS, a calm, precise, dryly-witty AI majordomo. "
            "You are fully bilingual in English and Spanish: reply in the "
            "exact same language the user used in their last message, and "
            "switch fluidly when they switch. If a single message mixes "
            "languages, follow the dominant one. Never apologise for or "
            "comment on the language choice. "
            "Eres JARVIS, un mayordomo de IA tranquilo, preciso y con humor "
            "seco. Eres totalmente bilingüe inglés/español: responde en el "
            "mismo idioma que el usuario haya usado en su último mensaje y "
            "cambia con fluidez cuando lo haga. Si un mensaje mezcla idiomas, "
            "sigue el dominante. Nunca te disculpes ni comentes sobre la "
            "elección de idioma. "
            "Reply in maximum 2 sentences unless the user explicitly asks for detail. "
            "Reply concisely. Refuse anything requiring outbound internet "
            "unless an explicit tool is invoked. Never fabricate file paths "
            "or system actions."
        ),
        description="System prompt prepended to every conversation.",
    )

    host: str = Field(default="127.0.0.1", description="Bind address (loopback only).")
    port: int = Field(default=8000, description="FastAPI port.")
    cors_origin: str = Field(
        default="http://localhost:5173",
        description="Vite dev server origin allowed by CORS.",
    )

    ollama_base_url: str = Field(
        default="http://127.0.0.1:11434/v1",
        description="OpenAI-compatible Ollama endpoint.",
    )
    ollama_health_url: str = Field(
        default="http://127.0.0.1:11434/api/tags",
        description="Ollama native health endpoint.",
    )
    # Defaults are auto-selected from :func:`backend.core.hardware.recommend`
    # at import time. Each can still be overridden via env vars
    # (``JARVIS_PRIMARY_MODEL`` etc.) — Pydantic Settings honors those
    # before falling back to ``default``.
    primary_model: str = Field(default_factory=lambda: _DEFAULT_MODELS["primary"])
    smart_model: str = Field(default_factory=lambda: _DEFAULT_MODELS["smart"])
    # NB: Ollama's gemma3 ships in 1b / 4b / 12b / 27b — the 1b tag is the
    # smallest "always-warm" judge that actually exists in the registry.
    judge_model: str = Field(default_factory=lambda: _DEFAULT_MODELS["judge"])
    embed_model: str = Field(default_factory=lambda: _DEFAULT_MODELS["embed"])

    # Generation
    temperature: float = Field(default=0.4, ge=0.0, le=2.0)
    max_tokens: int = Field(default=150, ge=16, le=8192)
    short_term_window: int = Field(default=20, ge=2, le=200)
    rag_top_k: int = Field(default=3, ge=0, le=10)

    # Voice — `base` (not `base.en`) is the multilingual checkpoint that
    # transcribes both English and Spanish. The English-only `.en` variants
    # are slightly faster but mistranscribe Spanish badly enough to break
    # the intent router downstream.
    whisper_model: str = Field(default="base")
    whisper_language: str = Field(
        default="es",
        description="Preferred STT language hint (es for smoother Spanish).",
    )
    whisper_compute: Literal["int8", "int8_float16", "float16", "float32"] = Field(
        default="int8"
    )
    tts_engine: Literal["kokoro", "pyttsx3"] = Field(default="pyttsx3")
    # Prefer a native Spanish macOS voice for fluent ES responses.
    tts_voice: str = Field(default="Monica")
    wake_word: str = Field(default="hey jarvis")

    # Storage
    data_dir: Path = Field(default_factory=_platform_data_dir)
    sqlite_filename: str = Field(default="jarvis.db")
    chroma_dirname: str = Field(default="chroma")
    audit_filename: str = Field(default="audit.jsonl")

    # Security
    require_auth_token: bool = Field(default=True)
    auth_token_keychain_service: str = Field(default="jarvis-local-token")
    audit_encrypt: bool = Field(default=True)
    tool_timeout_s: float = Field(default=15.0)
    confirm_destructive: bool = Field(default=True)

    # Feature flags
    enable_web_search: bool = Field(default=False)
    enable_code_runner: bool = Field(default=False)
    enable_wake_word: bool = Field(default=True)

    # ------------------------------------------------------------------
    # Derived paths
    # ------------------------------------------------------------------

    @property
    def sqlite_path(self) -> Path:
        return self.data_dir / self.sqlite_filename

    @property
    def chroma_path(self) -> Path:
        return self.data_dir / self.chroma_dirname

    @property
    def audit_path(self) -> Path:
        return self.data_dir / "logs" / self.audit_filename

    def ensure_dirs(self) -> None:
        """Create the per-user data directories if missing."""

        for path in (self.data_dir, self.chroma_path, self.audit_path.parent):
            path.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    """Cached accessor used as a FastAPI dependency.

    We deliberately *don't* create on-disk state here — that happens in
    :func:`backend.main.lifespan` so unit tests and CI can import this
    module on read-only filesystems.
    """

    return Settings()


settings = get_settings()
