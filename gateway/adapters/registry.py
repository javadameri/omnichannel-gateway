from __future__ import annotations

import importlib

from ..errors import ErrorCode, GatewayError
from .base import MessengerAdapter


class AdapterRegistry:
    """Adding a messenger = a new module exposing register(registry); list it in
    GATEWAY_ADAPTER_MODULES. Core is untouched."""

    def __init__(self):
        self._adapters: dict[str, MessengerAdapter] = {}

    def register(self, adapter: MessengerAdapter) -> None:
        self._adapters[adapter.platform] = adapter

    def load_modules(self, modules: list[str]) -> None:
        for name in modules:
            importlib.import_module(name).register(self)

    def platforms(self) -> list[str]:
        return sorted(self._adapters)

    def get(self, platform: str) -> MessengerAdapter:
        try:
            return self._adapters[platform]
        except KeyError as exc:
            raise GatewayError(ErrorCode.INVALID_REQUEST, f"unknown platform '{platform}'") from exc
