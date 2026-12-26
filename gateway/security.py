"""Webhook signing, API-key check, log redaction. No session storage lives here: the gateway
never persists sessions."""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import time


def sign_webhook(secret: str, timestamp: int, body: bytes) -> str:
    """HMAC-SHA256 over '<timestamp>.<raw body>' (documented contract for receivers)."""
    return "sha256=" + hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


def verify_webhook(secret: str, timestamp: int, body: bytes, signature: str,
                   tolerance: int = 300, now: float | None = None) -> bool:
    if abs((now if now is not None else time.time()) - timestamp) > tolerance:
        return False
    return hmac.compare_digest(sign_webhook(secret, timestamp, body), signature)


def generate_api_key() -> str:
    return "gw_" + secrets.token_urlsafe(32)


class ApiKeys:
    """Keys come from the environment; compared by SHA-256 digest in constant time."""

    def __init__(self, keys: list[str]):
        if not keys:
            raise ValueError("at least one API key is required")
        for k in keys:
            if len(k) < 24:
                raise ValueError("API keys must be at least 24 characters")
        self._digests = [hashlib.sha256(k.encode()).digest() for k in keys]

    def check(self, raw: str | None) -> bool:
        if not raw:
            return False
        d = hashlib.sha256(raw.encode()).digest()
        ok = False
        for known in self._digests:        # no early exit
            ok |= hmac.compare_digest(known, d)
        return ok


_EXACT = {"session", "code", "password", "token", "secret", "api_key", "authorization", "x-api-key",
          "cookie", "session_updated"}
_SUFFIX = ("_secret", "_token", "_password", "_session")
_TEXT = [re.compile(r"gw_[A-Za-z0-9_\-]{20,}"), re.compile(r"(?i)bearer\s+\S+")]


def redact(obj):
    if isinstance(obj, dict):
        return {k: ("***" if isinstance(k, str) and (k.lower() in _EXACT or k.lower().endswith(_SUFFIX))
                    else redact(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    if isinstance(obj, str):
        for p in _TEXT:
            obj = p.sub("***", obj)
    return obj


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.msg) if isinstance(record.msg, (str, dict)) else record.msg
        if isinstance(record.args, dict):
            record.args = redact(record.args)
        elif isinstance(record.args, tuple):
            record.args = tuple(redact(a) if isinstance(a, (str, dict, list)) else a for a in record.args)
        return True
