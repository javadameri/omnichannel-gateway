"""Eitaa adapter: `fnceitaa` (unofficial, reverse-engineered web client), pinned to a commit.

`session` is an opaque string  eitaa1:<base64url(JSON of AccountSession)>  made by
tools/make_eitaa_session.py. The library normally keeps its session in a file protected by the OS
keychain; here the library's private `client._store` is replaced by an in-memory store, so no file or
keychain is involved. Everything the library does with its session goes through that store:
load() at connect, save() when the token is refreshed (reported to the caller as session_updated).

Only FncEitaaBackend imports the library (lazily); the rest is plain Python tested with a fake whose class
names and signatures were read from the library source (commit PINNED_COMMIT). Nothing here has run
against real Eitaa yet: every capability is UNVERIFIED until a live test with the account owner.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import re
import sys
import time
from collections import OrderedDict
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlparse

from ..errors import ErrorCode, GatewayError
from ..models import (Capability as C, Hooks, InboundEvent, ListenerStatus as L, LoginHandle, LoginResult,
                      MessageType, OutboundMessage, SendResult, Support as U)
from .base import Connection, MessengerAdapter

log = logging.getLogger("gateway.eitaa")

PINNED_COMMIT = "fe5555b0a6ead5fe6d1154960b4d60956e7ae75f"
SESSION_PREFIX = "eitaa1:"
_SESSION_KEYS = {"token", "device_id", "user_id", "endpoint", "api_id", "version"}
_EITAA_HOST = re.compile(r"^([a-z0-9-]+\.)*eitaa\.(ir|com)$")
MAX_TEXT_UTF16 = 4096
FRESH_AFTER_SECONDS = 30.0          # read something first if the connection was idle this long (token renewal)
DIALOG_REFRESH_SECONDS = 60
LOST_AFTER_FAILURES = 3


# ------------------------------------------------------------------------- session string
def check_endpoint(url) -> None:
    """The session carries a token; never let a caller point it at an arbitrary host."""
    u = urlparse(url) if isinstance(url, str) else None
    if (u is None or u.scheme != "https" or not u.hostname or not _EITAA_HOST.match(u.hostname.lower())
            or u.username or u.password or u.port not in (None, 443)):
        raise GatewayError(ErrorCode.SESSION_INVALID, "session endpoint is not an https Eitaa host")


def session_to_string(data: dict) -> str:
    raw = json.dumps({k: data[k] for k in sorted(_SESSION_KEYS)}, separators=(",", ":"), sort_keys=True)
    return SESSION_PREFIX + base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def string_to_session(value) -> dict:
    if not isinstance(value, str) or not value.startswith(SESSION_PREFIX):
        raise GatewayError(ErrorCode.SESSION_INVALID, "not an Eitaa session (expected 'eitaa1:...')")
    body = value[len(SESSION_PREFIX):]
    try:
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise GatewayError(ErrorCode.SESSION_INVALID, "Eitaa session is malformed") from None
    if not isinstance(data, dict) or set(data) != _SESSION_KEYS:
        raise GatewayError(ErrorCode.SESSION_INVALID, "Eitaa session is malformed")
    check_endpoint(data["endpoint"])
    return data


# --------------------------------------------------------------------------- memory stores
class MemorySessionStore:
    """Stands in for fnceitaa.session.SessionStore (load/save/path). Nothing touches the disk."""
    path = Path("/gateway-memory/session.eitaa")     # the library only resolves/compares it

    def __init__(self, session=None, on_change=None):
        self.current, self.on_change = session, on_change

    def load(self):
        return self.current

    def save(self, session):
        self.current = session
        if self.on_change is not None:
            self.on_change(session)


class MemoryCheckpointStore:
    """Stands in for fnceitaa.account_updates.UpdateCheckpointStore. Lost on restart by design."""
    path = Path("/gateway-memory/updates.checkpoint")

    def __init__(self):
        self._value = None

    def load(self):
        return deepcopy(self._value)

    def save(self, value):
        self._value = deepcopy(value)


# ------------------------------------------------------------------------------ errors
_RPC_RECIPIENT = re.compile(r"(PEER_ID_INVALID|USER_ID_INVALID|USERNAME_NOT_OCCUPIED|USERNAME_INVALID|"
                            r"INPUT_USER_DEACTIVATED|CHANNEL_INVALID|CHAT_ID_INVALID|CHANNEL_PRIVATE)")
_RPC_SESSION = re.compile(r"(AUTH_KEY|SESSION_REVOKED|SESSION_EXPIRED|USER_DEACTIVATED|UNAUTHORIZED)")


def _names(exc) -> set:
    return {c.__name__ for c in type(exc).__mro__}


def classify(exc: BaseException, *, sent_phase: bool) -> GatewayError:
    """Map an fnceitaa/network exception (matched by class NAME) to a standard error.

    sent_phase=False: nothing can have reached Eitaa yet. sent_phase=True: the send RPC may have been
    transmitted, so anything that is not an explicit server answer is OUTCOME_UNKNOWN, never TRANSIENT.
    Messages carry class names / short server codes only, never exception text."""
    if isinstance(exc, GatewayError):
        return exc
    n = _names(exc)
    if n & {"SendMessageUncertainError", "MessageOperationUncertainError"}:
        return GatewayError(ErrorCode.OUTCOME_UNKNOWN, "the message may or may not have reached Eitaa")
    if "UploadInterruptedError" in n:     # the library guarantees no send RPC was started
        return GatewayError(ErrorCode.TRANSIENT, "file upload was not confirmed; nothing was sent")
    if n & {"SessionRevokedError", "SessionNotFoundError", "SessionError"}:
        return GatewayError(ErrorCode.SESSION_INVALID, "Eitaa rejected the session")
    if "PeerResolveError" in n:
        return GatewayError(ErrorCode.RECIPIENT_NOT_FOUND, "recipient could not be resolved on Eitaa")
    if "UnsupportedOperationError" in n:
        return GatewayError(ErrorCode.UNSUPPORTED, "Eitaa client does not support this operation")
    if "AccountRPCError" in n:            # an explicit server answer: the message was NOT sent
        return _classify_rpc(exc)
    if "AuthenticationError" in n:        # raised by readiness checks before any RPC
        return GatewayError(ErrorCode.TRANSIENT, "Eitaa client must reconnect")
    if "AccountStateError" in n:
        return GatewayError(ErrorCode.OUTCOME_UNKNOWN if sent_phase else ErrorCode.TRANSIENT,
                            "Eitaa asked for a token renewal")
    if n & {"AccountTransportError", "APIRequestError"} or isinstance(
            exc, (ConnectionError, TimeoutError, asyncio.TimeoutError, OSError)):
        return GatewayError(ErrorCode.OUTCOME_UNKNOWN if sent_phase else ErrorCode.TRANSIENT,
                            "lost contact with Eitaa" if sent_phase else "could not reach Eitaa")
    if isinstance(exc, ValueError):       # library validation, raised before any RPC
        return GatewayError(ErrorCode.INVALID_REQUEST, "request rejected by the Eitaa client's validation")
    if sent_phase or "TLCodecError" in n:
        return GatewayError(ErrorCode.OUTCOME_UNKNOWN, "unexpected failure while sending")
    return GatewayError(ErrorCode.INTERNAL, "unexpected failure before sending")


def _classify_rpc(exc) -> GatewayError:
    retry = getattr(exc, "retry_after", None)
    if isinstance(retry, (int, float)) and not isinstance(retry, bool):
        return GatewayError(ErrorCode.RATE_LIMITED, "Eitaa is rate limiting this account", retry_after=float(retry))
    code = getattr(exc, "rpc_type", "")
    code = code if isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{1,64}", code) else ""
    if _RPC_RECIPIENT.search(code):       # checked first: INPUT_USER_DEACTIVATED contains USER_DEACTIVATED
        return GatewayError(ErrorCode.RECIPIENT_NOT_FOUND, "recipient could not be resolved on Eitaa")
    if _RPC_SESSION.search(code):
        return GatewayError(ErrorCode.SESSION_INVALID, "Eitaa rejected the session")
    if code.startswith("FLOOD"):
        return GatewayError(ErrorCode.RATE_LIMITED, "Eitaa is rate limiting this account")
    return GatewayError(ErrorCode.UPSTREAM_REJECTED,
                        "Eitaa rejected the request (%s)" % code if code else "Eitaa rejected the request")


def _login_error(exc: BaseException, stage: str) -> GatewayError:
    """fnceitaa sign-in errors -> standard errors. stage: 'start' | 'code' | 'password'."""
    if isinstance(exc, GatewayError):
        return exc
    n = _names(exc)
    if "AccountRPCError" in n:
        retry = getattr(exc, "retry_after", None)
        if isinstance(retry, (int, float)) and not isinstance(retry, bool):
            return GatewayError(ErrorCode.RATE_LIMITED, "Eitaa is rate limiting this login", retry_after=float(retry))
        t = getattr(exc, "rpc_type", "")
        t = t if isinstance(t, str) else ""
        if t in ("PHONE_CODE_INVALID", "PHONE_CODE_EMPTY"):
            return GatewayError(ErrorCode.LOGIN_CODE_INVALID, "the code is wrong")
        if t in ("PHONE_CODE_EXPIRED", "PHONE_CODE_HASH_EMPTY", "PHONE_CODE_HASH_INVALID"):
            return GatewayError(ErrorCode.LOGIN_EXPIRED, "the code has expired; start the login again")
        if t == "PASSWORD_HASH_INVALID":
            return GatewayError(ErrorCode.PASSWORD_INVALID, "the two-step password is wrong")
        if t.startswith("PHONE_NUMBER_INVALID"):
            return GatewayError(ErrorCode.INVALID_REQUEST, "this phone number is not valid for Eitaa")
        if t.startswith("PHONE_NUMBER_BANNED"):
            return GatewayError(ErrorCode.UPSTREAM_REJECTED, "Eitaa refuses this phone number")
        return _classify_rpc(exc)
    if "AuthenticationError" in n:                # e.g. "request a code before sign_in", or an uncertain state
        return GatewayError(ErrorCode.LOGIN_EXPIRED, "this login can no longer continue; start again")
    if isinstance(exc, ValueError):
        if stage == "start":
            return GatewayError(ErrorCode.INVALID_REQUEST, "this phone number is not valid for Eitaa")
        return GatewayError(ErrorCode.LOGIN_CODE_INVALID if stage == "code" else ErrorCode.INVALID_REQUEST,
                            "the code must contain digits" if stage == "code" else "invalid password")
    return classify(exc, sent_phase=False)


class EitaaLogin(LoginHandle):
    def __init__(self, phone: str, hint: dict, client, store):
        super().__init__(phone, hint)
        self.client, self.store, self._closed = client, store, False

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await self.client.disconnect()
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------- pure conversions
def _kind(x) -> str:
    return getattr(x.kind, "value", x.kind)


def chat_id_of(peer) -> str:
    return "%s:%s" % (_kind(peer), peer.id)           # the library's own typed form: user:123


def chat_type_of(peer) -> str:
    if peer is None or _kind(peer) == "user":
        return "private"
    if _kind(peer) == "chat" or getattr(peer, "is_megagroup", False):
        return "group"
    return "channel"


_MEDIA_TYPE = {"photo": "image", "video": "video", "voice": "voice", "audio": "file", "document": "file"}


def event_to_inbound(ev) -> list:
    """AccountEvent -> [InboundEvent]. Our own outgoing and service messages are not 'received'."""
    kind = ev.kind
    if kind == "delete":
        peer = ev.peer
        return [InboundEvent(kind="deleted", chat_id=chat_id_of(peer) if peer is not None else None,
                             message_id=str(mid), chat_type=chat_type_of(peer), type="text")
                for mid in ev.message_ids]
    if kind not in ("new", "edit"):
        return []                                      # 'raw' = updates we don't model
    m = ev.message
    if m is None or m.outgoing or m.is_service:
        return []
    peer = ev.peer or m.peer
    sender = m.sender or (peer if _kind(peer) == "user" else None)
    info, mtype = None, "text"
    if m.media is not None:
        mk = getattr(m.media.kind, "value", m.media.kind)
        mtype = _MEDIA_TYPE.get(mk, "file")
        info = {k: v for k, v in (("mime", m.media.mime_type), ("size", m.media.size),
                                  ("filename", m.media.filename), ("duration", m.media.duration),
                                  ("width", m.media.width), ("height", m.media.height)) if v}
    elif m.has_media:
        mtype = "file"
    return [InboundEvent(
        kind="received" if kind == "new" else "updated", chat_id=chat_id_of(peer), message_id=str(m.id),
        chat_type=chat_type_of(peer),
        sender_user_id=str(sender.id) if sender is not None and _kind(sender) == "user" else None,
        sender_phone=None,                             # Eitaa does not expose it here
        sender_name=(sender.title or sender.username) if sender is not None else None,
        type=mtype, text=m.text or None, timestamp=float(m.date) if m.date else 0.0, media_info=info or None,
        reply_to=str(m.reply_to_msg_id) if m.reply_to_msg_id else None,
        edit_marker=ev.event_id[:16] if kind == "edit" else None)]


def _safe_name(name, default: str) -> str:
    base = os.path.basename(str(name or "")).strip()
    base = re.sub(r"[\x00-\x1f\\/]", "", base)[:120]
    return base or default


def _utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


# -------------------------------------------------------------------------- backend
class FncEitaaBackend:
    """The ONLY place that touches the fnceitaa package (imported lazily)."""

    def ensure_available(self, py=None) -> None:
        if tuple((py or sys.version_info)[:2]) < (3, 10):
            raise RuntimeError("the Eitaa adapter needs Python 3.10+ (fnceitaa requires it)")
        try:
            import fnceitaa  # noqa: F401
        except ImportError as exc:
            raise RuntimeError("the 'fnceitaa' package is not installed (requirements-eitaa.txt, "
                               "commit %s)" % PINNED_COMMIT[:7]) from exc

    def make_client(self, sdict: dict, make_store):
        from fnceitaa import AccountClient
        from fnceitaa.session import AccountSession
        sess = AccountSession(**sdict)                    # validates every field (SessionError)
        client = AccountClient(str(MemorySessionStore.path), api_id=sess.api_id, endpoint=sess.endpoint,
                               auto_login=False)
        if not hasattr(client, "_store"):
            raise RuntimeError("fnceitaa internals changed (no AccountClient._store); this adapter is "
                               "written for commit %s" % PINNED_COMMIT[:7])
        store = make_store(sess)
        client._store = store                             # <- the injection point
        return client, store

    def make_login_client(self, make_store):
        from fnceitaa import AccountClient
        client = AccountClient(str(MemorySessionStore.path), auto_login=False)
        if not hasattr(client, "_store"):
            raise RuntimeError("fnceitaa internals changed (no AccountClient._store); this adapter is "
                               "written for commit %s" % PINNED_COMMIT[:7])
        store = make_store(None)
        client._store = store                             # the library's save() lands here, not on disk
        return client, store

    def make_updates(self, client):
        from fnceitaa import AccountUpdates
        return AccountUpdates(client, store=MemoryCheckpointStore())


# ----------------------------------------------------------------------- connection
class EitaaConnection(Connection):
    def __init__(self, adapter: "EitaaAdapter", hooks: Hooks, client, store, baseline: str, identity: dict):
        super().__init__(adapter, hooks)
        self.client, self.store, self.identity, self._baseline = client, store, identity, baseline
        self._closed = self._disconnected = False
        self._known: OrderedDict = OrderedDict()           # (kind, id) -> AccountPeer seen in events
        self._last_ok = adapter.clock()
        self._dialogs_at = None
        self._updates = None
        self._task: asyncio.Task | None = None
        self._bg: set = set()
        store.on_change = self._on_saved

    # ---- session rotation (the library saved a refreshed token)
    def _on_saved(self, session) -> None:
        try:
            new = session_to_string(asdict(session))
        except Exception:  # noqa: BLE001
            return
        if new == self._baseline:
            return
        self._baseline = new
        try:
            task = asyncio.ensure_future(self._notify_rotation(new))
        except RuntimeError:
            return
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def _notify_rotation(self, new: str) -> None:
        try:
            await self.hooks.on_session_updated(new)
        except Exception as exc:  # noqa: BLE001
            log.warning("could not report a rotated session (%s)", type(exc).__name__)

    def check_rotation(self) -> None:
        if self.store.current is not None:
            self._on_saved(self.store.current)

    # ---- lifecycle
    async def close(self) -> None:
        self._closed = True
        await self._stop_polling()
        await self._quiet_disconnect()

    async def _quiet_disconnect(self) -> None:
        if self._disconnected:
            return
        self._disconnected = True
        try:
            await self.client.disconnect()
        except Exception:  # noqa: BLE001
            pass

    async def _stop_polling(self) -> None:
        task, self._task = self._task, None
        self._updates = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 - CancelledError or the loop's own failure
                pass

    async def _lost(self, detail: str, status=L.DISCONNECTED) -> None:
        if self._closed:
            return
        self._closed = True
        await self._stop_polling()
        await self._quiet_disconnect()
        await self.hooks.on_status(status, detail)

    # ---- receiving (polling)
    async def set_listening(self, on: bool) -> None:
        if not on:
            await self._stop_polling()
            return
        if self._task is not None and not self._task.done():
            return
        if self._closed:
            raise GatewayError(ErrorCode.TRANSIENT, "not connected to Eitaa")
        try:
            updates = self.adapter.backend.make_updates(self.client)
            await updates.initialize()                     # baseline = "now": nothing older is replayed
            if self.adapter.watch_dialogs:
                await updates.watch_dialogs()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise classify(exc, sent_phase=False) from None
        self._updates = updates
        self._task = asyncio.create_task(self._poll_loop())

    def _remember(self, peer) -> None:
        if peer is None or (getattr(peer, "access_hash", None) is None and _kind(peer) != "chat"):
            return
        key = (_kind(peer), peer.id)
        self._known[key] = peer
        self._known.move_to_end(key)
        if len(self._known) > 2000:
            self._known.popitem(last=False)

    async def _poll_loop(self) -> None:
        interval = self.adapter.poll_interval
        failures, backoff = 0, interval
        while not self._closed:
            delay, stage = interval, "poll"
            try:
                batch = await self._updates.poll()
                failures, backoff = 0, interval
                stage = "emit"
                for ev in batch.events:
                    self._remember(ev.peer)
                    try:
                        inbound = event_to_inbound(ev)
                    except Exception as exc:  # noqa: BLE001 - one odd event must not block the batch
                        log.warning("skipped an unreadable Eitaa event (%s)", type(exc).__name__)
                        continue
                    for item in inbound:
                        await self.hooks.on_message(item)
                await self._updates.ack(batch)             # only after every event was handed over
                self._last_ok = self.adapter.clock()
                if batch.has_more:
                    delay = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                n = _names(exc)
                if stage == "emit":                        # our own downstream failed: retry the same batch
                    log.warning("could not hand over Eitaa events (%s); retrying", type(exc).__name__)
                    delay, backoff = backoff, min(60.0, backoff * 2)
                elif "UpdateGapError" in n:
                    return await self._lost("Eitaa update cursor was lost; resyncing")
                elif "SessionRevokedError" in n:
                    return await self._lost("Eitaa rejected the session", L.SESSION_INVALID)
                elif "AccountRPCError" in n and classify(exc, sent_phase=False).retry_after is not None:
                    delay = max(interval, classify(exc, sent_phase=False).retry_after)
                else:
                    failures += 1
                    log.warning("Eitaa poll failed (%s), %d in a row", type(exc).__name__, failures)
                    if failures >= LOST_AFTER_FAILURES or "AuthenticationError" in n:
                        return await self._lost("connection to Eitaa was lost")
                    delay, backoff = backoff, min(60.0, backoff * 2)
            await asyncio.sleep(delay)

    # ---- sending
    async def _send(self, msg: OutboundMessage) -> SendResult:
        if self._closed or not self.client.is_authorized:
            raise GatewayError(ErrorCode.TRANSIENT, "not connected to Eitaa")
        reply = self._reply_id(msg)
        data = self._prepare(msg)
        try:
            await self._ensure_fresh()
            peer = await self._resolve(msg.chat_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise await self._fail(exc, sent_phase=False) from None
        try:
            sent = await self._dispatch(peer, msg, reply, data)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise await self._fail(exc, sent_phase=True) from None
        self._last_ok = self.adapter.clock()
        self.check_rotation()
        speer = getattr(sent, "peer", None)
        return SendResult(message_id=str(sent.id), chat_id=chat_id_of(speer) if speer is not None else msg.chat_id)

    async def _fail(self, exc: BaseException, *, sent_phase: bool) -> GatewayError:
        err = classify(exc, sent_phase=sent_phase)
        if not self.client.is_authorized and err.code != ErrorCode.SESSION_INVALID:
            await self._lost("the Eitaa client became unusable and must reconnect")
        return err

    @staticmethod
    def _reply_id(msg: OutboundMessage):
        if not msg.reply_to:
            return None
        if not msg.reply_to.isdigit():
            raise GatewayError(ErrorCode.INVALID_REQUEST, "reply_to must be a numeric Eitaa message id")
        return int(msg.reply_to)

    @staticmethod
    def _prepare(msg: OutboundMessage):
        """Local validation (nothing has been sent): returns the media bytes or None."""
        if msg.type == MessageType.TEXT:
            if _utf16_units(msg.text) > MAX_TEXT_UTF16:
                raise GatewayError(ErrorCode.INVALID_REQUEST, "text exceeds Eitaa's 4096 UTF-16 unit limit")
            return None
        if msg.media.url:
            raise GatewayError(ErrorCode.INVALID_REQUEST, "the Eitaa adapter accepts base64 media only (no url)")
        return base64.b64decode(msg.media.base64)

    async def _ensure_fresh(self) -> None:
        # send_message does NOT renew an expired token (it reports the outcome as uncertain), but a read
        # does: touch the account first if the connection has been idle for a while.
        if self.adapter.clock() - self._last_ok > FRESH_AFTER_SECONDS:
            await self.client.get_me()
            self._last_ok = self.adapter.clock()
            self.check_rotation()

    _TYPED = re.compile(r"^(user|chat|channel):([1-9][0-9]{0,18})$")

    async def _resolve(self, chat_id: str):
        cid = chat_id.strip()
        m = self._TYPED.match(cid)
        if m:
            hit = self._known.get((m.group(1), int(m.group(2))))
            if hit is not None:
                return hit
        elif cid.isdigit():
            hits = [p for (_, i), p in self._known.items() if i == int(cid)]
            if len(hits) == 1:
                return hits[0]
        target = int(cid) if cid.isdigit() else cid
        try:
            return await self.client.resolve_peer(target)
        except Exception as exc:  # noqa: BLE001
            if "PeerResolveError" not in _names(exc):
                raise
        now = self.adapter.clock()                         # cache miss: rebuild the library's cache once a minute
        if self._dialogs_at is None or now - self._dialogs_at >= DIALOG_REFRESH_SECONDS:
            self._dialogs_at = now
            await self.client.get_dialogs(limit=100)
            try:
                return await self.client.resolve_peer(target)
            except Exception as exc:  # noqa: BLE001
                if "PeerResolveError" not in _names(exc):
                    raise
        raise GatewayError(ErrorCode.RECIPIENT_NOT_FOUND,
                           "Eitaa does not know this chat for this account (use user:ID from a received message)")

    async def _dispatch(self, peer, msg: OutboundMessage, reply, data):
        c, t = self.client, msg.type
        if t == MessageType.TEXT:
            return await c.send_message(peer, msg.text, reply_to_msg_id=reply)
        defaults = {MessageType.IMAGE: "image.jpg", MessageType.VIDEO: "video.mp4",
                    MessageType.VOICE: "voice.ogg", MessageType.FILE: "file.bin"}
        kw = {"reply_to_msg_id": reply, "filename": _safe_name(msg.media.filename, defaults[t])}
        caption = msg.text or ""
        if t == MessageType.IMAGE:
            return await c.send_photo(peer, data, caption, **kw)
        if t == MessageType.VOICE:
            return await c.send_voice(peer, data, caption, **kw)
        if msg.media.mime:
            kw["mime_type"] = msg.media.mime
        if t == MessageType.VIDEO:
            return await c.send_video(peer, data, caption, **kw)
        return await c.send_file(peer, data, caption, **kw)


# ------------------------------------------------------------------------- adapter
class EitaaAdapter(MessengerAdapter):
    platform = "eitaa"
    adapter_version = "0.1.0"
    capabilities = {
        C.LOGIN_CODE: U.UNVERIFIED, C.LOGIN_PASSWORD: U.UNVERIFIED,
        C.SEND_TEXT: U.UNVERIFIED, C.SEND_IMAGE: U.UNVERIFIED, C.SEND_FILE: U.UNVERIFIED,
        C.SEND_VIDEO: U.UNVERIFIED, C.SEND_VOICE: U.UNVERIFIED, C.SEND_REPLY: U.UNVERIFIED,
        C.SEND_TO_CHAT_ID: U.UNVERIFIED,
        C.SEND_TO_PHONE: U.UNSUPPORTED,      # fnceitaa.resolve_peer knows no phone numbers (read from source)
        C.SEND_LOCATION: U.UNSUPPORTED,      # fnceitaa has no location method
        C.RECEIVE: U.UNVERIFIED, C.RECEIVE_EDITED: U.UNVERIFIED, C.RECEIVE_DELETED: U.UNVERIFIED,
        C.MEDIA_INFO: U.UNVERIFIED,
    }

    def __init__(self, backend=None, *, poll_interval: float = 5.0, watch_dialogs: bool = False,
                 clock=time.monotonic):
        self.backend = backend or FncEitaaBackend()
        self.poll_interval, self.watch_dialogs, self.clock = poll_interval, watch_dialogs, clock

    def user_chat_id(self, user_id: str) -> str:
        return f"user:{user_id}"

    async def login_start(self, phone: str) -> EitaaLogin:
        try:
            client, store = self.backend.make_login_client(lambda s: MemorySessionStore(s))
        except RuntimeError as exc:
            raise GatewayError(ErrorCode.INTERNAL, str(exc)) from None
        challenge = None
        try:
            await client.connect()                         # nothing stored: only marks the client ready
            challenge = await client.request_code(phone)   # ONE live OTP request; the library never retries it
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _login_error(exc, "start") from None
        finally:
            if challenge is None:
                try:
                    await client.disconnect()
                except Exception:  # noqa: BLE001
                    pass
        hint = {"delivery": str(getattr(challenge, "delivery", "") or "") or None,
                "length": getattr(challenge, "length", None), "timeout": getattr(challenge, "timeout", None),
                "delivery_confirmed": not bool(getattr(challenge, "synthetic_ack", False))}
        return EitaaLogin(phone, hint, client, store)

    async def login_verify(self, handle: EitaaLogin, code, password) -> LoginResult:
        if handle._closed:
            raise GatewayError(ErrorCode.LOGIN_EXPIRED, "this login has ended; start again")
        client, stage = handle.client, "code"
        try:
            if handle.stage == "code":
                if not code:
                    raise GatewayError(ErrorCode.LOGIN_CODE_INVALID, "the code is required")
                try:
                    await client.sign_in(code)
                except Exception as exc:  # noqa: BLE001
                    if "PasswordRequiredError" not in _names(exc):
                        raise
                    handle.stage = "password"
            if handle.stage == "password":
                stage = "password"
                if not password:
                    raise GatewayError(ErrorCode.PASSWORD_REQUIRED, "this account has a two-step password")
                await client.sign_in_password(password)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _login_error(exc, stage) from None
        saved = handle.store.current                      # what the library's _finish_login() saved
        if saved is None:
            raise GatewayError(ErrorCode.INTERNAL, "login finished but the library saved no session")
        data = asdict(saved)
        check_endpoint(data["endpoint"])
        return LoginResult(session_to_string(data), {"user_id": str(saved.user_id), "phone": handle.phone})

    async def open(self, session: str, hooks: Hooks) -> EitaaConnection:
        sdict = string_to_session(session)
        try:
            client, store = self.backend.make_client(sdict, lambda sess: MemorySessionStore(sess))
        except GatewayError:
            raise
        except RuntimeError as exc:                        # library structure changed / not installed
            raise GatewayError(ErrorCode.INTERNAL, str(exc)) from None
        except Exception:  # noqa: BLE001 - invalid session fields (validated by the library)
            raise GatewayError(ErrorCode.SESSION_INVALID, "Eitaa session fields are invalid") from None
        ok = False
        try:
            await client.connect()                         # store.load(), identity read, token renewal if needed
            if not client.is_authorized:
                raise GatewayError(ErrorCode.SESSION_INVALID, "session is not authorized")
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
        conn = EitaaConnection(self, hooks, client, store, session_to_string(sdict),
                               {"user_id": str(sdict["user_id"]), "phone": None})
        await hooks.on_status(L.CONNECTED, None)
        conn.check_rotation()                              # the token may have been renewed during connect()
        return conn


def register(registry, backend=None) -> None:
    """Called at startup; configuration errors stop the service immediately."""
    backend = backend or FncEitaaBackend()
    backend.ensure_available()
    try:
        interval = float(os.environ.get("GATEWAY_EITAA_POLL_INTERVAL", "5"))
    except ValueError:
        raise RuntimeError("GATEWAY_EITAA_POLL_INTERVAL must be a number") from None
    if not 1 <= interval <= 3600:
        raise RuntimeError("GATEWAY_EITAA_POLL_INTERVAL must be between 1 and 3600 seconds")
    watch = os.environ.get("GATEWAY_EITAA_WATCH_DIALOGS", "0").lower() in ("1", "true", "yes")
    registry.register(EitaaAdapter(backend, poll_interval=interval, watch_dialogs=watch))
