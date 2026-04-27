"""Shared fixtures for the Jarvis backend test suite."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolated_data_dir(monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect Jarvis state into a per-test temp dir.

    We set the env var *before* importing :mod:`backend.config` so its
    cached settings instance binds to the temp path.
    """

    tmp = Path(tempfile.mkdtemp(prefix="jarvis-test-"))
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp))
    monkeypatch.setenv("JARVIS_REQUIRE_AUTH_TOKEN", "false")
    monkeypatch.setenv("JARVIS_AUDIT_ENCRYPT", "false")
    # Kill any cached singletons leaking across tests.
    from backend import config as cfg_mod

    cfg_mod.get_settings.cache_clear()
    cfg_mod.settings = cfg_mod.get_settings()

    # Memory & audit globals are also cached; reset them.
    from backend.core import memory as mem_mod
    from backend.core import security as sec_mod
    from backend.core import tools as tools_mod

    mem_mod._manager = None  # noqa: SLF001
    sec_mod._audit = None  # noqa: SLF001
    sec_mod._gate = None  # noqa: SLF001
    tools_mod.base._registry = None  # noqa: SLF001 — testability outweighs purity

    yield tmp


@pytest.fixture
def settings():
    from backend.config import get_settings

    return get_settings()
