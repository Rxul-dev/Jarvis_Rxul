"""Security primitives: bearer auth, audit log, and confirmation gate.

* The bearer token is generated on first run and stored in the macOS Keychain
  via :mod:`keyring`. The renderer reads it once through Electron's
  ``contextBridge`` and uses it for every websocket / REST call.
* Audit entries are written to ``logs/audit.jsonl``. When ``audit_encrypt`` is
  on, each line is encrypted with a Fernet key that also lives in the
  Keychain, so logs at rest are unreadable without the user's login session.
* ``ConfirmationGate`` is the choke point for destructive tools: the LLM
  proposes the action, the gate fires a websocket ``confirm`` event, and the
  tool only runs after the user accepts in the holographic HUD.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import uuid
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any

import keyring
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, Header, HTTPException, status

from ..config import Settings, settings

logger = logging.getLogger(__name__)


# ----------------------------------------------------------------------
# Token management
# ----------------------------------------------------------------------


def _keychain_get(service: str, key: str) -> str | None:
    try:
        return keyring.get_password(service, key)
    except Exception as exc:  # pragma: no cover - depends on host
        logger.warning("Keychain read failed for %s/%s: %s", service, key, exc)
        return None


def _keychain_set(service: str, key: str, value: str) -> None:
    try:
        keyring.set_password(service, key, value)
    except Exception as exc:  # pragma: no cover
        logger.warning("Keychain write failed for %s/%s: %s", service, key, exc)


def get_or_create_auth_token(cfg: Settings | None = None) -> str:
    """Return the bearer token, creating it on first launch."""

    cfg = cfg or settings
    existing = _keychain_get(cfg.auth_token_keychain_service, "token")
    if existing:
        return existing
    token = secrets.token_urlsafe(32)
    _keychain_set(cfg.auth_token_keychain_service, "token", token)
    logger.info("Generated new Jarvis auth token in Keychain.")
    return token


def _get_or_create_fernet(cfg: Settings) -> Fernet:
    raw = _keychain_get(cfg.auth_token_keychain_service, "audit_key")
    if not raw:
        raw = Fernet.generate_key().decode()
        _keychain_set(cfg.auth_token_keychain_service, "audit_key", raw)
    return Fernet(raw.encode())


# ----------------------------------------------------------------------
# FastAPI dependency
# ----------------------------------------------------------------------


async def require_auth(
    authorization: str | None = Header(default=None),
) -> None:
    """Validate the ``Authorization: Bearer <token>`` header."""

    if not settings.require_auth_token:
        return
    expected = get_or_create_auth_token(settings)
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token.",
        )
    provided = authorization.split(" ", 1)[1].strip()
    if not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token.",
        )


AuthDep = Depends(require_auth)


# ----------------------------------------------------------------------
# Audit log
# ----------------------------------------------------------------------


class AuditLogger:
    """Append-only JSONL audit log, optionally Fernet-encrypted per line."""

    def __init__(self, cfg: Settings | None = None) -> None:
        self.cfg = cfg or settings
        self.path: Path = self.cfg.audit_path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()
        self._fernet: Fernet | None = (
            _get_or_create_fernet(self.cfg) if self.cfg.audit_encrypt else None
        )

    async def write(self, kind: str, **fields: Any) -> None:
        record = {
            "id": str(uuid.uuid4()),
            "kind": kind,
            "ts": datetime.utcnow().isoformat() + "Z",
            **fields,
        }
        line = json.dumps(record, default=str, ensure_ascii=False)
        if self._fernet is not None:
            line = self._fernet.encrypt(line.encode()).decode()
        async with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def decrypt_iter(self):
        """Yield decrypted records (dev/debugging utility)."""

        if not self.path.exists():
            return
        for raw in self.path.read_text("utf-8").splitlines():
            if self._fernet is None:
                with suppress(json.JSONDecodeError):
                    yield json.loads(raw)
                continue
            try:
                yield json.loads(self._fernet.decrypt(raw.encode()).decode())
            except (InvalidToken, json.JSONDecodeError):
                continue


_audit: AuditLogger | None = None


def get_audit() -> AuditLogger:
    global _audit
    if _audit is None:
        _audit = AuditLogger()
    return _audit


# ----------------------------------------------------------------------
# Confirmation gate (for destructive tools)
# ----------------------------------------------------------------------


class ConfirmationGate:
    """Resolves once the user accepts/denies a destructive tool action.

    The websocket route forwards the user's response by calling
    :meth:`resolve` with the corresponding request id.
    """

    def __init__(self) -> None:
        self._pending: dict[str, asyncio.Future[bool]] = {}

    def open(self) -> tuple[str, asyncio.Future[bool]]:
        request_id = str(uuid.uuid4())
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending[request_id] = fut
        return request_id, fut

    def resolve(self, request_id: str, accepted: bool) -> bool:
        fut = self._pending.pop(request_id, None)
        if fut is None or fut.done():
            return False
        fut.set_result(accepted)
        return True

    def cancel_all(self) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_result(False)
        self._pending.clear()


_gate: ConfirmationGate | None = None


def get_confirmation_gate() -> ConfirmationGate:
    global _gate
    if _gate is None:
        _gate = ConfirmationGate()
    return _gate
