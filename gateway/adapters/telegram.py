"""Telegram adapter: Telethon 1.x (MTProto, user accounts).

`session` is a Telethon StringSession. api_id/api_hash come from the environment and must be the
ones the session was created with (https://my.telegram.org).

Only TelethonBackend imports the library, lazily. Everything else is plain Python driven through a
small backend interface, so it is unit-tested with a fake. Live status: the account owner reported
(2026-12-08, no logs seen by the author) that all of it works against real Telegram, so those
capabilities are SUPPORTED. RECEIVE_DELETED stays UNVERIFIED: Telethon documents delete events as
unreliable and without a chat id outside channels, and a delete test was not explicitly reported.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
import time
from urllib.parse import unquote, urlparse

from ..errors import ErrorCode, GatewayError
from ..models import (Capability as C, Hooks, InboundEvent, ListenerStatus as L, LoginHandle, LoginResult,
                      MessageType, OutboundMessage, SendResult, Support as U)
from .base import Connection, MessengerAdapter

log = logging.getLogger("gateway.telegram")

# --------------------------------------------------------------------------- errors
# Matched by class NAME along the MRO, so the mapping needs no telethon import and survives renames
# of leaf classes (base classes UnauthorizedError/AuthKeyError/FloodError/... are documented).
_SESSION = {"UnauthorizedError", "AuthKeyError", "AuthKeyUnregisteredError", "SessionRevokedError",
            "SessionExpiredError", "UserDeactivatedError", "UserDeactivatedBanError", "AuthKeyDuplicatedError",
            "AuthKeyInvalidError", "SessionPasswordNeededError", "PhoneNumberBannedError"}
_RATE = {"FloodWaitError", "SlowModeWaitError", "FloodError"}
_RECIPIENT = {"PhoneNumberInvalidError", "UserIdInvalidError", "PeerIdInvalidError", "InputUserDeactivatedError",
              "UsernameNotOccupiedError", "UsernameInvalidError", "ChatIdInvalidError", "ChannelInvalidError",
              "ChannelPrivateError"}


def classify(exc: BaseException, *, sent_phase: bool) -> GatewayError:
    """Map a Telethon/network exception to a standard error.

    sent_phase=False: nothing could have reached the wire yet (resolving the recipient).
    sent_phase=True : the send request may have been transmitted. Anything that is not an explicit
                      server answer is therefore OUTCOME_UNKNOWN, never TRANSIENT.
    Messages carry only the class name: library exception text can contain request details."""
    if isinstance(exc, GatewayError):
        return exc
    names = [c.__name__ for c in type(exc).__mro__]
    nameset = set(names)
    seconds = getattr(exc, "seconds", None)
    if nameset & _RATE:
        retry = float(seconds) if isinstance(seconds, (int, float)) else None
        return GatewayError(ErrorCode.RATE_LIMITED, "Telegram is rate limiting this account", retry_after=retry)
    if nameset & _SESSION:
        return GatewayError(ErrorCode.SESSION_INVALID, "Telegram rejected the session")
    if nameset & _RECIPIENT:
        return GatewayError(ErrorCode.RECIPIENT_NOT_FOUND, "recipient could not be resolved on Telegram")
    if "PeerFloodError" in nameset:
        return GatewayError(ErrorCode.UPSTREAM_REJECTED,
                            "Telegram restricted this account from messaging non-contacts (PEER_FLOOD)")
    if "ServerError" in nameset:    # includes RpcCallFailError: the server may have processed it
        return GatewayError(ErrorCode.OUTCOME_UNKNOWN if sent_phase else ErrorCode.TRANSIENT,
                            "Telegram server error")
    if "RPCError" in nameset:       # an explicit server answer: the message was NOT sent
        return GatewayError(ErrorCode.UPSTREAM_REJECTED, f"Telegram rejected the request ({type(exc).__name__})")
    if isinstance(exc, (ConnectionError, TimeoutError, asyncio.TimeoutError, OSError)):
        return GatewayError(ErrorCode.OUTCOME_UNKNOWN if sent_phase else ErrorCode.TRANSIENT,
                            "lost contact with Telegram" if sent_phase else "could not reach Telegram")
    if sent_phase:                  # e.g. a ValueError while parsing the reply, after the message went out
        return GatewayError(ErrorCode.OUTCOME_UNKNOWN, "unexpected failure while sending")
    return GatewayError(ErrorCode.INTERNAL, "unexpected failure before sending")


def _login_error(exc: BaseException) -> GatewayError:
    """Telethon sign-in errors -> standard errors. Specific names first: SessionPasswordNeededError
    and friends derive from classes classify() would read as 'session invalid'."""
    if isinstance(exc, GatewayError):
        return exc
    n = {c.__name__ for c in type(exc).__mro__}
    if n & {"PhoneCodeInvalidError", "PhoneCodeEmptyError"}:
        return GatewayError(ErrorCode.LOGIN_CODE_INVALID, "the code is wrong")
    if "PhoneCodeExpiredError" in n:
        return GatewayError(ErrorCode.LOGIN_EXPIRED, "the code has expired; start the login again")
    if "PasswordHashInvalidError" in n:
        return GatewayError(ErrorCode.PASSWORD_INVALID, "the two-step password is wrong")
    if "PhoneNumberInvalidError" in n:
        return GatewayError(ErrorCode.INVALID_REQUEST, "this phone number is not valid for Telegram")
    if "PhoneNumberBannedError" in n:
        return GatewayError(ErrorCode.UPSTREAM_REJECTED, "Telegram refuses this phone number")
    if "PhoneNumberFloodError" in n:
        return GatewayError(ErrorCode.RATE_LIMITED, "too many code requests for this number")
    if "ApiIdInvalidError" in n:
        return GatewayError(ErrorCode.UPSTREAM_REJECTED, "Telegram rejected the configured api_id/api_hash")
    return classify(exc, sent_phase=False)


def _code_hint(sent) -> dict:
    t = getattr(sent, "type", None)
    delivery = re.sub(r"^SentCodeType", "", type(t).__name__).lower() if t is not None else ""
    hint = {"delivery": delivery or None}
    if isinstance(getattr(t, "length", None), int):
        hint["length"] = t.length
    if isinstance(getattr(sent, "timeout", None), int):
        hint["timeout"] = sent.timeout
    return hint


class TelegramLogin(LoginHandle):
    def __init__(self, phone: str, hint: dict, client, code_hash: str):
        super().__init__(phone, hint)
        self.client, self.code_hash, self._closed = client, code_hash, False

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await self.client.disconnect()
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------ pure conversions
_NUM = re.compile(r"^-?\d+$")


def _plus(phone) -> str | None:
    if not phone:
        return None
    phone = str(phone)
    return phone if phone.startswith("+") else "+" + phone


def _name(entity) -> str | None:
    if entity is None:
        return None
    full = " ".join(p for p in (getattr(entity, "first_name", None), getattr(entity, "last_name", None)) if p)
    return full or getattr(entity, "title", None) or getattr(entity, "username", None) or None


def _ts(dt) -> float:
    return dt.timestamp() if dt else 0.0


def message_kind(m) -> tuple[str, dict | None]:
    """(type, media_info) for a Telethon Message-like object."""
    f = getattr(m, "file", None)
    info = {k: v for k, v in (("mime", getattr(f, "mime_type", None)), ("size", getattr(f, "size", None)),
                              ("filename", getattr(f, "name", None)), ("duration", getattr(f, "duration", None)))
            if v is not None}
    if getattr(m, "photo", None):
        return "image", info or None
    if getattr(m, "voice", None):
        return "voice", info or None
    if getattr(m, "video", None) or getattr(m, "video_note", None):
        return "video", info or None
    geo = getattr(m, "geo", None)
    if geo is not None:
        return "location", {"latitude": getattr(geo, "lat", None), "longitude": getattr(geo, "long", None)}
    if getattr(m, "document", None):
        return "file", info or None
    return "text", None


def chat_type(event) -> str:
    if getattr(event, "is_private", False):
        return "private"
    if getattr(event, "is_group", False):
        return "group"
    if getattr(event, "is_channel", False):
        return "channel"
    return "private"


async def to_inbound(kind: str, event) -> InboundEvent:
    m = event.message
    sender = await event.get_sender()
    mtype, info = message_kind(m)
    edit = getattr(m, "edit_date", None)
    sender_id = getattr(event, "sender_id", None)
    reply = getattr(m, "reply_to_msg_id", None)
    return InboundEvent(
        kind=kind, chat_id=str(event.chat_id), message_id=str(m.id), chat_type=chat_type(event),
        sender_user_id=str(sender_id) if sender_id is not None else None,
        sender_phone=_plus(getattr(sender, "phone", None)), sender_name=_name(sender), type=mtype,
        text=(getattr(m, "raw_text", None) or None), timestamp=_ts(getattr(m, "date", None)), media_info=info,
        reply_to=str(reply) if reply else None,
        edit_marker=str(int(edit.timestamp())) if (kind == "updated" and edit) else None)


def parse_proxy(url: str | None):
    """socks5://[user:pass@]host:port | socks4://... | http://... -> the dict form Telethon documents.
    Needs the `python-socks[asyncio]` package (Python >= 3.6, per Telethon's docs)."""
    if not url:
        return None
    u = urlparse(url)
    if u.scheme not in ("socks5", "socks4", "http") or not u.hostname or not u.port:
        raise RuntimeError("GATEWAY_TELEGRAM_PROXY must look like socks5://host:port (also socks4/http)")
    proxy = {"proxy_type": u.scheme, "addr": u.hostname, "port": u.port, "rdns": True}
    if u.username:
        proxy["username"] = unquote(u.username)
    if u.password:
        proxy["password"] = unquote(u.password)
    return proxy


# ------------------------------------------------------------------------- backend
class TelethonBackend:
    """The ONLY place that touches the telethon package (imported lazily)."""

    def ensure_available(self) -> None:
        try:
            import telethon  # noqa: F401
        except ImportError as exc:
            raise RuntimeError("the 'telethon' package is not installed (see requirements.txt)") from exc

    def make_client(self, session: str, api_id: int, api_hash: str, proxy):
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        try:
            sess = StringSession(session)
        except Exception:  # noqa: BLE001 - bad version byte, base64 or length all surface differently
            raise ValueError("malformed session string") from None
        client = TelegramClient(
            sess, api_id, api_hash, proxy=proxy,
            flood_sleep_threshold=0,        # never sleep inside a request: report RATE_LIMITED instead
            connection_retries=3, request_retries=2, auto_reconnect=True,
            sequential_updates=True)        # events in order
        client.parse_mode = None            # default is Markdown: it would mangle customer text
        return client

    def make_login_client(self, api_id: int, api_hash: str, proxy):
        return self.make_client("", api_id, api_hash, proxy)       # empty StringSession = a brand-new login

    def new_message(self):
        from telethon import events
        return events.NewMessage(incoming=True)

    def message_edited(self):
        from telethon import events
        return events.MessageEdited(incoming=True)

    def message_deleted(self):
        from telethon import events
        return events.MessageDeleted()

    def import_contact(self, phone: str):
        from telethon import functions, types
        return functions.contacts.ImportContactsRequest(
            contacts=[types.InputPhoneContact(client_id=0, phone=phone, first_name=phone, last_name="")])

    def delete_contact(self, peer):
        from telethon import functions
        return functions.contacts.DeleteContactsRequest(id=[peer])

    def geo_media(self, lat: float, lon: float):
        from telethon import types
        return types.InputMediaGeoPoint(types.InputGeoPoint(lat, lon))


# ----------------------------------------------------------------------- connection
_DEFAULT_NAMES = {MessageType.IMAGE: "image.jpg", MessageType.VIDEO: "video.mp4",
                  MessageType.VOICE: "voice.ogg", MessageType.FILE: "file.bin"}
DIALOG_REFRESH_SECONDS = 60


class TelegramConnection(Connection):
    def __init__(self, adapter: "TelegramAdapter", hooks: Hooks, client, baseline: str, identity: dict):
        super().__init__(adapter, hooks)
        self.client, self.identity, self._baseline = client, identity, baseline
        self._closed = False
        self._phones: dict[str, object] = {}
        self._dialogs_at: float | None = None
        self._watch: asyncio.Task | None = None

    # ---- lifecycle
    def start(self) -> None:
        b = self.adapter.backend
        self.client.add_event_handler(self._on_new, b.new_message())
        self.client.add_event_handler(self._on_edited, b.message_edited())
        self.client.add_event_handler(self._on_deleted, b.message_deleted())
        self._watch = asyncio.create_task(self._watch_disconnect())

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._watch:
            self._watch.cancel()          # our own disconnect must not look like a connection loss
            self._watch = None
        await self._quiet_disconnect()

    async def _quiet_disconnect(self) -> None:
        try:
            await self.client.disconnect()
        except Exception:  # noqa: BLE001
            pass

    async def _watch_disconnect(self) -> None:
        try:
            await self.client.disconnected
            err = None
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            err = classify(exc, sent_phase=False)
        if self._closed:
            return
        self._closed = True
        await self._quiet_disconnect()
        if err is not None and err.code == ErrorCode.SESSION_INVALID:
            await self.hooks.on_status(L.SESSION_INVALID, "Telegram revoked the session")
        else:
            await self.hooks.on_status(L.DISCONNECTED, "connection to Telegram was lost")

    # ---- inbound
    async def _on_new(self, event) -> None:
        await self._emit("received", event)

    async def _on_edited(self, event) -> None:
        await self._emit("updated", event)

    async def _on_deleted(self, event) -> None:
        try:
            chat = getattr(event, "chat_id", None)           # only set for channels/supergroups
            for mid in list(getattr(event, "deleted_ids", None) or []):
                await self.hooks.on_message(InboundEvent(kind="deleted", chat_id=str(chat) if chat is not None else None,
                                                         message_id=str(mid), type="text"))
        except Exception as exc:  # noqa: BLE001 - never let a handler error reach Telethon's loop
            log.warning("could not process a delete event (%s)", type(exc).__name__)

    async def _emit(self, kind: str, event) -> None:
        try:
            await self.hooks.on_message(await to_inbound(kind, event))
        except Exception as exc:  # noqa: BLE001
            log.warning("could not process an inbound %s event (%s)", kind, type(exc).__name__)

    # ---- sending
    async def _send(self, msg: OutboundMessage) -> SendResult:
        if self._closed or not self.client.is_connected():
            raise GatewayError(ErrorCode.TRANSIENT, "not connected to Telegram")
        reply = self._reply_id(msg)
        try:
            peer, imported = await self._resolve(msg)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise classify(exc, sent_phase=False) from None
        try:
            sent = await self._dispatch(peer, msg, reply)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise classify(exc, sent_phase=True) from None
        await self._after_success(peer, imported)
        chat = getattr(sent, "chat_id", None)
        return SendResult(message_id=str(sent.id), chat_id=str(chat) if chat is not None else msg.chat_id)

    @staticmethod
    def _reply_id(msg: OutboundMessage) -> int | None:
        if not msg.reply_to:
            return None
        if not msg.reply_to.isdigit():
            raise GatewayError(ErrorCode.INVALID_REQUEST, "reply_to must be a numeric Telegram message id")
        return int(msg.reply_to)

    async def _resolve(self, msg: OutboundMessage):
        return await (self._by_phone(msg.to_phone) if msg.to_phone else self._by_chat_id(msg.chat_id))

    async def _by_phone(self, phone: str):
        if phone in self._phones:
            return self._phones[phone], False
        try:
            peer, imported = await self.client.get_input_entity(phone), False     # already a contact
        except ValueError:
            res = await self.client(self.adapter.backend.import_contact(phone))   # side effect: adds a contact
            users = list(getattr(res, "users", None) or [])
            if not users:
                raise GatewayError(ErrorCode.RECIPIENT_NOT_FOUND,
                                   "no Telegram account for this number, or it is hidden by privacy settings")
            peer, imported = await self.client.get_input_entity(users[0]), True
        self._phones[phone] = peer
        return peer, imported

    async def _by_chat_id(self, chat_id: str):
        key = int(chat_id) if _NUM.match(chat_id) else chat_id       # numeric id, or @username
        try:
            return await self.client.get_input_entity(key), False
        except ValueError:
            pass
        # Entity cache is empty after a reconnect: rebuild it from recent dialogs (at most once a minute)
        now = self.adapter.clock()
        if self._dialogs_at is None or now - self._dialogs_at >= DIALOG_REFRESH_SECONDS:
            self._dialogs_at = now
            await self.client.get_dialogs(limit=200)
            try:
                return await self.client.get_input_entity(key), False
            except ValueError:
                pass
        raise GatewayError(ErrorCode.RECIPIENT_NOT_FOUND, "Telegram does not know this chat id for this account")

    async def _dispatch(self, peer, msg: OutboundMessage, reply: int | None):
        c, t = self.client, msg.type
        if t == MessageType.TEXT:
            return await c.send_message(peer, msg.text, reply_to=reply, parse_mode=None)
        if t == MessageType.LOCATION:
            return await c.send_file(peer, self.adapter.backend.geo_media(msg.latitude, msg.longitude),
                                     reply_to=reply)
        m = msg.media
        if m.url:
            file, extra = m.url, {}
        else:
            file = base64.b64decode(m.base64)
            extra = {"file_name": m.filename or _DEFAULT_NAMES[t]}
            if m.mime:
                extra["mime_type"] = m.mime
        kw = dict(caption=msg.text or None, reply_to=reply, parse_mode=None, **extra)
        if t == MessageType.IMAGE:
            return await c.send_file(peer, file, force_document=False, **kw)
        if t == MessageType.FILE:
            return await c.send_file(peer, file, force_document=True, **kw)
        if t == MessageType.VIDEO:
            return await c.send_file(peer, file, force_document=False, supports_streaming=True, **kw)
        return await c.send_file(peer, file, voice_note=True, **kw)          # VOICE (needs OGG/Opus)

    async def _after_success(self, peer, imported: bool) -> None:
        if imported and self.adapter.delete_imported:
            try:
                await self.client(self.adapter.backend.delete_contact(peer))
            except Exception as exc:  # noqa: BLE001 - cosmetic cleanup must never fail a delivered message
                log.warning("could not remove the imported contact (%s)", type(exc).__name__)
        try:
            current = self.client.session.save()
        except Exception:  # noqa: BLE001
            return
        if current and current != self._baseline:
            self._baseline = current
            await self.hooks.on_session_updated(current)


# ------------------------------------------------------------------------- adapter
class TelegramAdapter(MessengerAdapter):
    platform = "telegram"
    adapter_version = "0.1.0"
    capabilities = {
        C.LOGIN_CODE: U.UNVERIFIED, C.LOGIN_PASSWORD: U.UNVERIFIED,   # new: created via the API, not yet live-tested
        C.SEND_TEXT: U.SUPPORTED, C.SEND_IMAGE: U.SUPPORTED, C.SEND_FILE: U.SUPPORTED,
        C.SEND_VIDEO: U.SUPPORTED, C.SEND_VOICE: U.SUPPORTED, C.SEND_LOCATION: U.SUPPORTED,
        C.SEND_REPLY: U.SUPPORTED, C.SEND_TO_PHONE: U.SUPPORTED, C.SEND_TO_CHAT_ID: U.SUPPORTED,
        C.RECEIVE: U.SUPPORTED, C.RECEIVE_EDITED: U.SUPPORTED,
        C.RECEIVE_DELETED: U.UNVERIFIED,    # Telegram: unreliable, and no chat id outside channels
        C.MEDIA_INFO: U.SUPPORTED,
    }

    def __init__(self, api_id: int, api_hash: str, backend=None, proxy=None, *,
                 delete_imported_contacts: bool = False, clock=time.monotonic):
        self.api_id, self.api_hash = api_id, api_hash
        self.backend = backend or TelethonBackend()
        self.proxy, self.delete_imported, self.clock = proxy, delete_imported_contacts, clock

    async def login_start(self, phone: str) -> TelegramLogin:
        client = self.backend.make_login_client(self.api_id, self.api_hash, self.proxy)
        sent = None
        try:
            await client.connect()
            sent = await client.send_code_request(phone)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _login_error(exc) from None
        finally:
            if sent is None:
                try:
                    await client.disconnect()
                except Exception:  # noqa: BLE001
                    pass
        return TelegramLogin(phone, _code_hint(sent), client, sent.phone_code_hash)

    async def login_verify(self, handle: TelegramLogin, code, password) -> LoginResult:
        if handle._closed:
            raise GatewayError(ErrorCode.LOGIN_EXPIRED, "this login has ended; start again")
        client = handle.client
        try:
            if handle.stage == "code":
                if not code:
                    raise GatewayError(ErrorCode.LOGIN_CODE_INVALID, "the code is required")
                try:
                    user = await client.sign_in(handle.phone, code, phone_code_hash=handle.code_hash)
                except Exception as exc:  # noqa: BLE001
                    if "SessionPasswordNeededError" not in {c.__name__ for c in type(exc).__mro__}:
                        raise
                    handle.stage = "password"                 # the code is consumed; only the password remains
            if handle.stage == "password":
                if not password:
                    raise GatewayError(ErrorCode.PASSWORD_REQUIRED, "this account has a two-step password")
                user = await client.sign_in(password=password)
            if not hasattr(user, "id"):
                user = await client.get_me()
            session = client.session.save()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _login_error(exc) from None
        return LoginResult(session, {"user_id": str(user.id), "phone": _plus(getattr(user, "phone", None))})

    async def open(self, session: str, hooks: Hooks) -> TelegramConnection:
        try:
            client = self.backend.make_client(session, self.api_id, self.api_hash, self.proxy)
        except ValueError:
            raise GatewayError(ErrorCode.SESSION_INVALID, "session is not a valid Telegram StringSession") from None
        try:
            baseline = client.session.save()
        except Exception:  # noqa: BLE001
            baseline = session
        ok = False
        try:
            await client.connect()
            if not await client.is_user_authorized():
                raise GatewayError(ErrorCode.SESSION_INVALID, "session is not authorized (revoked or expired)")
            me = await client.get_me()
            if me is None:
                raise GatewayError(ErrorCode.SESSION_INVALID, "session is not authorized (revoked or expired)")
            ok = True
        except GatewayError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise classify(exc, sent_phase=False) from None
        finally:
            if not ok:
                try:
                    await client.disconnect()
                except Exception:  # noqa: BLE001
                    pass
        conn = TelegramConnection(self, hooks, client, baseline,
                                  {"user_id": str(me.id), "phone": _plus(getattr(me, "phone", None))})
        conn.start()
        await hooks.on_status(L.CONNECTED, None)
        return conn


def register(registry, backend=None) -> None:
    """Called by the registry at startup; configuration errors stop the service immediately."""
    raw_id, api_hash = os.environ.get("GATEWAY_TELEGRAM_API_ID", ""), os.environ.get("GATEWAY_TELEGRAM_API_HASH", "")
    if not raw_id or not api_hash:
        raise RuntimeError("GATEWAY_TELEGRAM_API_ID and GATEWAY_TELEGRAM_API_HASH are required "
                           "(from https://my.telegram.org)")
    try:
        api_id = int(raw_id)
    except ValueError:
        raise RuntimeError("GATEWAY_TELEGRAM_API_ID must be a number") from None
    backend = backend or TelethonBackend()
    backend.ensure_available()
    registry.register(TelegramAdapter(
        api_id, api_hash, backend, parse_proxy(os.environ.get("GATEWAY_TELEGRAM_PROXY")),
        delete_imported_contacts=os.environ.get("GATEWAY_TELEGRAM_DELETE_IMPORTED_CONTACTS", "0").lower()
        in ("1", "true", "yes")))
