from __future__ import annotations

import base64
import binascii
import hashlib
import json
from dataclasses import dataclass
from enum import Enum
from typing import Any, Awaitable, Callable

from .errors import ErrorCode, GatewayError

MAX_MEDIA_BYTES = 10 * 1024 * 1024
MAX_SESSION_CHARS = 1_000_000


class MessageType(str, Enum):
    TEXT = "text"
    IMAGE = "image"
    FILE = "file"
    VIDEO = "video"
    VOICE = "voice"
    LOCATION = "location"


class ListenerStatus(str, Enum):
    CONNECTING = "connecting"
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    SESSION_INVALID = "session_invalid"


class Capability(str, Enum):
    LOGIN_CODE = "login_code"            # can create a session from phone + one-time code
    LOGIN_PASSWORD = "login_password"    # ... including the two-step password
    SEND_TEXT = "send_text"
    SEND_IMAGE = "send_image"
    SEND_FILE = "send_file"
    SEND_VIDEO = "send_video"
    SEND_VOICE = "send_voice"
    SEND_LOCATION = "send_location"
    SEND_REPLY = "send_reply"
    SEND_TO_PHONE = "send_to_phone"
    SEND_TO_CHAT_ID = "send_to_chat_id"
    RECEIVE = "receive"
    RECEIVE_EDITED = "receive_edited"
    RECEIVE_DELETED = "receive_deleted"
    MEDIA_INFO = "media_info"


class Support(str, Enum):
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"   # messenger lacks it: raise UNSUPPORTED, never fake it
    UNVERIFIED = "unverified"     # attempted, but never confirmed on a live account


TYPE_TO_CAP = {MessageType.TEXT: Capability.SEND_TEXT, MessageType.IMAGE: Capability.SEND_IMAGE,
               MessageType.FILE: Capability.SEND_FILE, MessageType.VIDEO: Capability.SEND_VIDEO,
               MessageType.VOICE: Capability.SEND_VOICE, MessageType.LOCATION: Capability.SEND_LOCATION}


def validate_session(session) -> str:
    if not isinstance(session, str) or not session.strip():
        raise GatewayError(ErrorCode.SESSION_INVALID, "session is required")
    if len(session) > MAX_SESSION_CHARS:
        raise GatewayError(ErrorCode.SESSION_INVALID, "session is too large")
    return session


def fingerprint(platform: str, session: str) -> str:
    """In-memory pool key only; never stored or logged."""
    return hashlib.sha256(f"{platform}\0{session}".encode()).hexdigest()


@dataclass
class Media:
    url: str | None = None
    base64: str | None = None
    filename: str | None = None
    mime: str | None = None

    def validate(self) -> None:
        if bool(self.url) == bool(self.base64):
            raise GatewayError(ErrorCode.INVALID_REQUEST, "media needs exactly one of url or base64")
        if self.url and not self.url.lower().startswith("https://"):
            raise GatewayError(ErrorCode.INVALID_REQUEST, "media url must use https")
        if self.base64:
            if len(self.base64) > MAX_MEDIA_BYTES * 4 // 3 + 8:
                raise GatewayError(ErrorCode.INVALID_REQUEST, "media too large")
            try:
                base64.b64decode(self.base64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise GatewayError(ErrorCode.INVALID_REQUEST, "media base64 is invalid") from exc


@dataclass
class OutboundMessage:
    type: MessageType = MessageType.TEXT
    to_phone: str | None = None
    chat_id: str | None = None
    text: str | None = None
    media: Media | None = None
    latitude: float | None = None
    longitude: float | None = None
    reply_to: str | None = None

    def validate(self) -> None:
        if bool(self.to_phone) == bool(self.chat_id):
            raise GatewayError(ErrorCode.INVALID_REQUEST, "provide exactly one of 'to' or 'chat_id'")
        if self.type == MessageType.TEXT:
            if not (self.text and self.text.strip()):
                raise GatewayError(ErrorCode.INVALID_REQUEST, "text is required")
            if len(self.text) > 20000:
                raise GatewayError(ErrorCode.INVALID_REQUEST, "text too long")
        elif self.type == MessageType.LOCATION:
            if self.latitude is None or self.longitude is None:
                raise GatewayError(ErrorCode.INVALID_REQUEST, "latitude and longitude are required")
            if not (-90 <= self.latitude <= 90 and -180 <= self.longitude <= 180):
                raise GatewayError(ErrorCode.INVALID_REQUEST, "coordinates out of range")
        else:
            if self.media is None:
                raise GatewayError(ErrorCode.INVALID_REQUEST, f"media is required for type {self.type.value}")
            self.media.validate()

    def required_capabilities(self) -> list[Capability]:
        caps = [TYPE_TO_CAP[self.type],
                Capability.SEND_TO_PHONE if self.to_phone else Capability.SEND_TO_CHAT_ID]
        if self.reply_to:
            caps.append(Capability.SEND_REPLY)
        return caps

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type.value, "to_phone": self.to_phone, "chat_id": self.chat_id, "text": self.text,
                "latitude": self.latitude, "longitude": self.longitude, "reply_to": self.reply_to,
                "media": vars(self.media).copy() if self.media else None}

    def request_hash(self, platform: str) -> str:
        blob = json.dumps([platform, self.to_dict()], sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode()).hexdigest()


@dataclass
class SendResult:
    message_id: str
    chat_id: str | None = None


@dataclass
class InboundEvent:
    kind: str                      # received | updated | deleted
    chat_id: str | None            # None when the platform does not say (e.g. Telegram private-chat deletes)
    message_id: str
    chat_type: str = "private"
    sender_user_id: str | None = None
    sender_phone: str | None = None
    sender_name: str | None = None
    type: str = "text"
    text: str | None = None
    timestamp: float = 0.0
    media_info: dict | None = None
    reply_to: str | None = None
    edit_marker: str | None = None  # platform edit date/version; dedup key for 'updated'


class LoginHandle:
    """State of ONE pending login, defined by the adapter. Lives in memory only, for a few minutes."""
    stage = "code"                       # "code" -> (maybe) "password"

    def __init__(self, phone: str, hint: dict | None = None):
        self.phone, self.hint = phone, hint or {}

    async def close(self) -> None:       # release the half-authenticated client; must be idempotent
        return None


@dataclass
class LoginResult:
    session: str                         # the credential the caller must store
    identity: dict                       # {"user_id": ..., "phone": ...}


@dataclass
class Hooks:
    """Callbacks the Core gives an adapter when it opens a connection."""
    on_message: Callable[[InboundEvent], Awaitable[None]]
    on_status: Callable[[ListenerStatus, str | None], Awaitable[None]]
    on_session_updated: Callable[[str], Awaitable[None]]   # credentials changed; caller must store them
