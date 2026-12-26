"""Adapter contract. An adapter turns a caller-supplied session string into a live connection.

Rules every adapter must follow (enforced by tests/test_contract.py):
  * open() raises SESSION_INVALID if the session is malformed/expired/revoked, TRANSIENT if the
    messenger could not be reached.
  * send() raises TRANSIENT ONLY when it is certain nothing reached the wire. Any ambiguity
    (connection lost after writing, timeout waiting for ack) must be OUTCOME_UNKNOWN.
  * Features the messenger lacks are declared UNSUPPORTED and raise UNSUPPORTED; never faked.
  * A messenger library is imported in exactly one module per adapter.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

from ..errors import ErrorCode, GatewayError
from ..models import Capability, Hooks, LoginHandle, LoginResult, OutboundMessage, SendResult, Support


class Connection(ABC):
    identity: dict   # {"user_id": ..., "phone": ...} of the logged-in account, when known

    def __init__(self, adapter: "MessengerAdapter", hooks: Hooks):
        self.adapter, self.hooks, self.identity = adapter, hooks, {}

    async def send(self, msg: OutboundMessage) -> SendResult:
        for cap in msg.required_capabilities():
            self.adapter.require(cap)
        return await self._send(msg)

    @abstractmethod
    async def _send(self, msg: OutboundMessage) -> SendResult: ...

    @abstractmethod
    async def close(self) -> None:
        """Idempotent."""

    async def set_listening(self, on: bool) -> None:
        """Called by the Core when the first listener is added (True) or the last one is removed (False).
        Push-style adapters (Telegram) ignore it. Polling adapters (Eitaa) start/stop polling here, so a
        send-only connection never polls. Must be idempotent. Raise GatewayError if receiving can't start."""


class MessengerAdapter(ABC):
    platform: ClassVar[str]
    adapter_version: ClassVar[str]
    capabilities: ClassVar[dict[Capability, Support]]

    def support_of(self, cap: Capability) -> Support:
        return self.capabilities.get(cap, Support.UNSUPPORTED)

    def require(self, cap: Capability) -> None:
        if self.support_of(cap) == Support.UNSUPPORTED:
            raise GatewayError(ErrorCode.UNSUPPORTED, f"{self.platform} does not support {cap.value}")

    def user_chat_id(self, user_id: str) -> str:
        """The chat_id this platform uses for a private chat with `user_id`."""
        return user_id

    async def login_start(self, phone: str) -> LoginHandle:
        """Ask the messenger to send a one-time code to `phone` (E.164). The returned handle keeps whatever
        half-open state the library needs. Errors: INVALID_REQUEST (bad number), RATE_LIMITED, TRANSIENT, ..."""
        self.require(Capability.LOGIN_CODE)
        raise GatewayError(ErrorCode.UNSUPPORTED, "login is not implemented")

    async def login_verify(self, handle: LoginHandle, code: str | None, password: str | None) -> LoginResult:
        """Finish the login. LOGIN_CODE_INVALID / PASSWORD_INVALID keep the handle usable; PASSWORD_REQUIRED
        moves it to stage "password" (then `code` is ignored). The returned session MUST be accepted by open()."""
        self.require(Capability.LOGIN_CODE)
        raise GatewayError(ErrorCode.UNSUPPORTED, "login is not implemented")

    @abstractmethod
    async def open(self, session: str, hooks: Hooks) -> Connection:
        """Connect with `session`. The adapter starts delivering inbound events to `hooks`."""
