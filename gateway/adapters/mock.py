"""In-memory adapter for tests and local development. NOT a messenger.
Session format: 'mock:<phone>:<token>'. A token of 'revoked' is rejected as SESSION_INVALID."""
from __future__ import annotations

import asyncio
import itertools
import time

from ..errors import ErrorCode, GatewayError
from ..models import (Capability as C, Hooks, InboundEvent, ListenerStatus as L, LoginHandle, LoginResult,
                      OutboundMessage, SendResult, Support as U)
from .base import Connection, MessengerAdapter

UNKNOWN_RECIPIENT = "+989000000000"
LOGIN_CODE = "12345"
PASSWORD_PHONE = "+989120000000"      # this account also has a two-step password
PASSWORD = "pw"


class MockLoginHandle(LoginHandle):
    def __init__(self, phone):
        super().__init__(phone, {"delivery": "mock", "length": 5})
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class MockConnection(Connection):
    def __init__(self, adapter: "MockAdapter", hooks: Hooks, session: str):
        super().__init__(adapter, hooks)
        _, phone, _ = session.split(":", 2)
        self.identity = {"user_id": f"u-{phone}", "phone": phone}
        self.session, self.closed = session, False
        self.sent: list[OutboundMessage] = []
        self.listening_calls: list[bool] = []

    async def _send(self, msg: OutboundMessage) -> SendResult:
        if self.closed:
            raise GatewayError(ErrorCode.TRANSIENT, "connection is closed")
        step = self.adapter.script.pop(0) if self.adapter.script else None
        if step == "hang":                       # simulates: written to the wire, ack never arrives
            await asyncio.sleep(3600)
        if isinstance(step, Exception):
            raise step
        if msg.to_phone == UNKNOWN_RECIPIENT:
            raise GatewayError(ErrorCode.RECIPIENT_NOT_FOUND, "recipient is not on this platform")
        self.sent.append(msg)
        return SendResult(message_id=str(next(self.adapter.ids)), chat_id=msg.chat_id or f"chat-{msg.to_phone}")

    async def close(self) -> None:
        self.closed = True

    async def set_listening(self, on: bool) -> None:
        self.listening_calls.append(on)
        if on and self.adapter.listening_failures:
            raise self.adapter.listening_failures.pop(0)

    # ---- test helpers: things the "server" can do to us
    async def incoming(self, **kw) -> None:
        kw.setdefault("kind", "received")
        kw.setdefault("chat_id", "c1")
        kw.setdefault("message_id", f"in-{next(self.adapter.ids)}")
        kw.setdefault("timestamp", time.time())
        await self.hooks.on_message(InboundEvent(**kw))

    async def drop(self, detail: str = "connection lost") -> None:
        self.closed = True
        await self.hooks.on_status(L.DISCONNECTED, detail)

    async def revoke(self) -> None:
        self.closed = True
        await self.hooks.on_status(L.SESSION_INVALID, "session revoked by server")

    async def rotate_session(self, new_session: str) -> None:
        await self.hooks.on_session_updated(new_session)


class MockAdapter(MessengerAdapter):
    platform = "mock"
    adapter_version = "0.1.0"
    capabilities = {
        C.LOGIN_CODE: U.SUPPORTED, C.LOGIN_PASSWORD: U.SUPPORTED,
        C.SEND_TEXT: U.SUPPORTED, C.SEND_IMAGE: U.SUPPORTED, C.SEND_FILE: U.SUPPORTED,
        C.SEND_REPLY: U.SUPPORTED, C.SEND_TO_PHONE: U.SUPPORTED, C.SEND_TO_CHAT_ID: U.SUPPORTED,
        C.RECEIVE: U.SUPPORTED, C.RECEIVE_EDITED: U.SUPPORTED, C.MEDIA_INFO: U.SUPPORTED,
        # unsupported on purpose, so "never faked" is testable:
        C.SEND_VIDEO: U.UNSUPPORTED, C.SEND_VOICE: U.UNSUPPORTED, C.SEND_LOCATION: U.UNSUPPORTED,
        C.RECEIVE_DELETED: U.UNSUPPORTED,
    }

    def __init__(self):
        self.ids = itertools.count(1000)
        self.script: list = []                       # per-send scripted behaviour: Exception | "hang"
        self.open_failures: list[GatewayError] = []
        self.listening_failures: list[GatewayError] = []
        self.logins: list[MockLoginHandle] = []        # every login ever started
        self.login_failures: list[GatewayError] = []   # raised by login_start, in order
        self.verify_failures: list[GatewayError] = []  # raised by login_verify, in order
        self.connections: list[MockConnection] = []  # every connection ever opened
        self.live: dict[str, MockConnection] = {}    # session -> latest connection

    def fail_next(self, err, times: int = 1) -> None:
        self.script.extend([err] * times)

    def hang_next(self) -> None:
        self.script.append("hang")

    async def login_start(self, phone: str) -> MockLoginHandle:
        if self.login_failures:
            raise self.login_failures.pop(0)
        h = MockLoginHandle(phone)
        self.logins.append(h)
        return h

    async def login_verify(self, handle, code, password) -> LoginResult:
        if self.verify_failures:
            raise self.verify_failures.pop(0)
        if handle.closed:
            raise GatewayError(ErrorCode.LOGIN_EXPIRED, "login is closed")
        await asyncio.sleep(0)                       # like network I/O, AFTER the checks: lets verifications interleave
        if handle.stage == "code":
            if code != LOGIN_CODE:
                raise GatewayError(ErrorCode.LOGIN_CODE_INVALID, "wrong code")
            if handle.phone == PASSWORD_PHONE:
                handle.stage = "password"
        if handle.stage == "password":
            if not password:
                raise GatewayError(ErrorCode.PASSWORD_REQUIRED, "two-step password required")
            if password != PASSWORD:
                raise GatewayError(ErrorCode.PASSWORD_INVALID, "wrong password")
        return LoginResult(session="mock:%s:tok-login" % handle.phone,
                           identity={"user_id": "u-%s" % handle.phone, "phone": handle.phone})

    async def open(self, session: str, hooks: Hooks) -> MockConnection:
        await asyncio.sleep(0)                       # like real network I/O: lets other tasks interleave
        parts = session.split(":", 2)
        if len(parts) != 3 or parts[0] != "mock" or parts[2] == "revoked":
            raise GatewayError(ErrorCode.SESSION_INVALID, "session is not valid")
        if self.open_failures:
            raise self.open_failures.pop(0)
        conn = MockConnection(self, hooks, session)
        self.connections.append(conn)
        self.live[session] = conn
        await hooks.on_status(L.CONNECTED, None)
        return conn


def register(registry) -> None:
    registry.register(MockAdapter())
