"""A stand-in for fnceitaa. Class names, hierarchy and signatures come from the library SOURCE
(commit fe5555b): e.g. SessionRevokedError IS-A AuthenticationError, send_message accepts an AccountPeer,
connect() calls store.load(), the token refresh calls store.save()."""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, replace
from enum import Enum
from types import SimpleNamespace


class FncEitaaError(Exception): pass
class SessionError(FncEitaaError): pass
class SessionNotFoundError(FncEitaaError): pass
class PeerResolveError(FncEitaaError): pass
class APIRequestError(FncEitaaError): pass
class UnsupportedOperationError(FncEitaaError): pass
class UpdateGapError(FncEitaaError): pass
class TLCodecError(FncEitaaError): pass
class AccountTransportError(APIRequestError): pass
class AccountStateError(APIRequestError): pass
class SendMessageUncertainError(APIRequestError): pass
class MessageOperationUncertainError(APIRequestError): pass
class UploadInterruptedError(APIRequestError): pass
class AuthenticationError(FncEitaaError): pass
class PasswordRequiredError(AuthenticationError): pass
class SessionRevokedError(AuthenticationError): pass


class AccountRPCError(APIRequestError):
    def __init__(self, code, rpc_type, retry_after=None):
        super().__init__("%s %s" % (code, rpc_type))
        self.code, self.rpc_type, self._retry = code, rpc_type, retry_after

    @property
    def retry_after(self):
        return self._retry


class PeerKind(str, Enum):
    USER = "user"
    CHAT = "chat"
    CHANNEL = "channel"


class MediaKind(str, Enum):
    PHOTO = "photo"
    VIDEO = "video"
    AUDIO = "audio"
    VOICE = "voice"
    DOCUMENT = "document"


@dataclass(frozen=True)
class AccountSession:
    token: str
    device_id: str
    user_id: int
    endpoint: str
    api_id: int
    version: int = 1

    def __post_init__(self):
        if (not isinstance(self.token, str) or not self.token or type(self.user_id) is not int
                or not 0 < self.user_id < 2**63 or type(self.api_id) is not int):
            raise SessionError("Invalid account session fields")


@dataclass
class AccountPeer:
    id: int
    kind: PeerKind = PeerKind.USER
    access_hash: int | None = 1
    title: str = ""
    username: str | None = None
    is_self: bool = False
    is_min: bool = False
    is_megagroup: bool = False


@dataclass
class AccountMediaInfo:
    kind: MediaKind = MediaKind.DOCUMENT
    mime_type: str = ""
    filename: str = ""
    size: int = 0
    duration: int | None = None
    width: int | None = None
    height: int | None = None


@dataclass
class AccountMessage:
    id: int
    peer: AccountPeer | None = None
    date: int | None = 1_700_000_000
    text: str = ""
    outgoing: bool = False
    reply_to_msg_id: int | None = None
    sender: AccountPeer | None = None
    is_service: bool = False
    has_media: bool = False
    media: AccountMediaInfo | None = None


@dataclass(frozen=True)
class AccountEvent:
    kind: str
    event_id: str
    peer: AccountPeer | None = None
    message: AccountMessage | None = None
    message_ids: tuple = ()
    raw_type: str = ""
    raw: dict | None = None


@dataclass(frozen=True)
class UpdateBatch:
    events: tuple
    has_more: bool = False


ENDPOINT = "https://hasan.eitaa.ir/eitaa/"


class FakeClient:
    def __init__(self, backend, store):
        self.backend, self._store = backend, store
        self._challenge = self._password_code = None
        self.connected = self._authorized = False
        self.calls, self.fail, self.hang = [], {}, set()
        self.disconnect_calls = 0
        self.table = {}

    @property
    def is_authorized(self):
        return self.connected and self._authorized

    async def _gate(self, key):
        if key in self.hang:
            await asyncio.sleep(3600)
        if key in self.fail:
            raise self.fail[key]

    async def connect(self):
        self.calls.append("connect")
        await self._gate("connect")
        session = self._store.load()                      # what the real connect() does
        if session is None:
            self.connected = True
            return self
        if session.token == "revoked":
            raise SessionRevokedError("rejected")
        self.connected = True
        await self.get_me()
        self._authorized = True
        return self

    async def disconnect(self):
        self.disconnect_calls += 1
        self.connected = self._authorized = False

    async def get_me(self):
        self.calls.append("get_me")
        await self._gate("get_me")
        return SimpleNamespace(id=self._store.load().user_id)

    async def resolve_peer(self, chat_id):
        self.calls.append(("resolve", chat_id))
        await self._gate("resolve")
        if isinstance(chat_id, AccountPeer):
            return chat_id
        if chat_id in ("self", "me"):
            return AccountPeer(self._store.load().user_id, PeerKind.USER, is_self=True)
        if chat_id not in self.table:
            raise PeerResolveError("Unknown peer ID; resolve its username or load dialogs first")
        return self.table[chat_id]

    async def get_dialogs(self, limit=100):
        self.calls.append(("dialogs", limit))
        for p in self.backend.dialogs:
            self.table["%s:%s" % (p.kind.value, p.id)] = p
            self.table[p.id] = p

    def _sent(self, name, peer, payload, kw):
        self.calls.append((name, peer, payload, kw))
        self.backend.counter += 1
        return AccountMessage(self.backend.counter, peer if isinstance(peer, AccountPeer) else None)

    async def send_message(self, peer, text, **kw):
        await self._gate("send")
        return self._sent("send_message", peer, text, kw)

    async def send_photo(self, peer, photo, caption, **kw):
        await self._gate("send")
        return self._sent("send_photo", peer, (photo, caption), kw)

    async def send_video(self, peer, video, caption, **kw):
        await self._gate("send")
        return self._sent("send_video", peer, (video, caption), kw)

    async def send_voice(self, peer, voice, caption, **kw):
        await self._gate("send")
        return self._sent("send_voice", peer, (voice, caption), kw)

    async def send_file(self, peer, file, caption, **kw):
        await self._gate("send")
        return self._sent("send_file", peer, (file, caption), kw)

    async def request_code(self, phone):
        self.calls.append(("request_code", phone))
        await self._gate("request_code")
        if phone in self.backend.bad_numbers:
            raise AccountRPCError(400, "PHONE_NUMBER_INVALID")
        self._challenge = phone
        return SimpleNamespace(delivery="app", length=5, timeout=120, synthetic_ack=False, phone_number=phone,
                               phone_code_hash="h")

    async def sign_in(self, code):
        self.calls.append(("sign_in", code))
        await self._gate("sign_in")
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]{1,32}", code):
            raise ValueError("OTP must be a string of digits")
        if self._challenge is None:
            raise AuthenticationError("Request a code before sign_in")
        if code == "00000":
            self._challenge = None
            raise AccountRPCError(400, "PHONE_CODE_EXPIRED")
        if code != "12345":
            raise AccountRPCError(400, "PHONE_CODE_INVALID")
        if self._challenge in self.backend.twofa_phones:
            self._password_code = code
            raise PasswordRequiredError("Call sign_in_password to finish login")
        return self._finish()

    async def sign_in_password(self, password):
        self.calls.append(("sign_in_password", password))
        await self._gate("sign_in_password")
        if self._password_code is None:
            raise AuthenticationError("OTP first")
        if password != "pw2fa":
            raise AccountRPCError(400, "PASSWORD_HASH_INVALID")
        return self._finish()

    def _finish(self):                                  # what the real _finish_login does
        self._store.save(AccountSession(token="login-tok", device_id="dev-login", user_id=99,
                                        endpoint=ENDPOINT, api_id=2))
        self._challenge = self._password_code = None

    def rotate_token(self, new):                          # what _refresh_token does
        self._store.save(replace(self._store.load(), token=new))

    def sent(self):
        return [c for c in self.calls if isinstance(c, tuple) and c[0].startswith("send_")]


class FakeUpdates:
    def __init__(self, backend, client):
        self.backend, self.client = backend, client
        self.acked, self.init_calls, self.watch_calls = [], 0, 0

    async def initialize(self):
        self.init_calls += 1
        if self.backend.init_error:
            raise self.backend.init_error

    async def watch_dialogs(self):
        self.watch_calls += 1

    async def poll(self):
        await asyncio.sleep(0)
        if self.backend.script:
            step = self.backend.script.pop(0)
            if isinstance(step, Exception):
                raise step
            return step
        return UpdateBatch(())

    async def ack(self, batch):
        if self.backend.ack_error:
            raise self.backend.ack_error
        self.acked.append(batch)


class FakeBackend:
    def __init__(self):
        self.clients, self.updates, self.dialogs, self.script = [], [], [], []
        self.counter, self.init_error, self.ack_error = 8000, None, None
        self.twofa_phones, self.bad_numbers, self.login_clients = set(), set(), []
        self.make_args = None

    def ensure_available(self, py=None):
        pass

    def make_client(self, sdict, make_store):
        sess = AccountSession(**sdict)                    # raises SessionError for bad fields, like the library
        store = make_store(sess)
        client = FakeClient(self, store)
        self.clients.append(client)
        self.make_args = sdict
        return client, store

    def make_login_client(self, make_store):
        store = make_store(None)
        client = FakeClient(self, store)
        self.login_clients.append(client)
        return client, store

    def make_updates(self, client):
        u = FakeUpdates(self, client)
        self.updates.append(u)
        return u


def peer(id=555, kind=PeerKind.USER, **kw):
    return AccountPeer(id, kind, **kw)


def incoming(mid=1, text="hi", p=None, **kw):
    p = p or peer()
    msg = AccountMessage(mid, p, text=text, sender=p, **kw)
    return AccountEvent("new", "e%d" % mid + "0" * 20, p, msg, (mid,))
