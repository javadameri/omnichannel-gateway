from __future__ import annotations

import os
from dataclasses import dataclass


def _bool(name: str) -> bool:
    return os.environ.get(name, "0").strip().lower() in ("1", "true", "yes")


@dataclass
class Settings:
    api_keys: list[str]
    db_path: str
    webhook_url: str | None
    webhook_secret: str | None
    adapter_modules: list[str]
    send_timeout: float
    idle_ttl: float
    log_level: str
    inbox_retention_days: int = 30

    @classmethod
    def from_env(cls) -> "Settings":
        keys = [k.strip() for k in os.environ.get("GATEWAY_API_KEYS", "").split(",") if k.strip()]
        if not keys:
            raise RuntimeError("GATEWAY_API_KEYS is required (generate one: python -m gateway.cli gen-key)")
        url = os.environ.get("GATEWAY_WEBHOOK_URL") or None
        secret = os.environ.get("GATEWAY_WEBHOOK_SECRET") or None
        if url:
            if not url.lower().startswith(("https://", "http://")):
                raise RuntimeError("GATEWAY_WEBHOOK_URL must be http(s)")
            if not secret or len(secret) < 16:
                raise RuntimeError("GATEWAY_WEBHOOK_SECRET (>=16 chars) is required with GATEWAY_WEBHOOK_URL")
        modules = [m.strip() for m in os.environ.get("GATEWAY_ADAPTER_MODULES", "").split(",") if m.strip()]
        if _bool("GATEWAY_ENABLE_MOCK") and "gateway.adapters.mock" not in modules:
            modules.append("gateway.adapters.mock")
        return cls(api_keys=keys, db_path=os.environ.get("GATEWAY_DB_PATH", "/data/gateway.db"),
                   webhook_url=url, webhook_secret=secret, adapter_modules=modules,
                   send_timeout=float(os.environ.get("GATEWAY_SEND_TIMEOUT", "30")),
                   idle_ttl=float(os.environ.get("GATEWAY_IDLE_TTL", "300")),
                   log_level=os.environ.get("GATEWAY_LOG_LEVEL", "INFO"),
                   inbox_retention_days=max(0, int(os.environ.get("GATEWAY_INBOX_RETENTION_DAYS") or 30)))
