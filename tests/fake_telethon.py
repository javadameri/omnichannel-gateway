"""A stand-in for Telethon with the SAME class names and attribute shapes the documentation describes.
It lets us test everything except Telethon itself (see docs/ADAPTERS.md: Not Verified)."""
from __future__ import annotations

import asyncio
import datetime as dt
from types import SimpleNamespace


# ---- exception hierarchy, named exactly like telethon.errors (matching is by class name)
class RPCError(Exception): pass
class BadRequestError(RPCError): pass
class ForbiddenError(RPCError): pass
class UnauthorizedError(RPCError): pass
class AuthKeyError(RPCError): pass
class FloodError(RPCError): pass
class ServerError(RPCError): pass
class RpcCallFailError(ServerError): pass
class FloodWaitError(FloodError):
    def __init__(self, seconds): super().__init__(f"A wait of {seconds} seconds is required"); self.seconds = seconds
class SlowModeWaitError(FloodError):
    def __init__(self, seconds): super().__init__("slow mode"); self.seconds = seconds
class AuthKeyUnregisteredError(UnauthorizedError): pass
class SessionRevokedError(UnauthorizedError): pass
class UserDeactivatedBanError(UnauthorizedError): pass
class AuthKeyDuplicatedError(AuthKeyError): pass
class PhoneNumberInvalidError(BadRequestError): pass
class UsernameNotOccupiedError(BadRequestError): pass
class PeerFloodError(BadRequestError): pass
class MessageTooLongError(BadRequestError): pass
class UserPrivacyRestrictedError(ForbiddenError): pass
class PhoneCodeInvalidError(BadRequestError): pass
class PhoneCodeExpiredError(BadRequestError): pass
class PhoneCodeEmptyError(BadRequestError): pass
class SessionPasswordNeededError(UnauthorizedError): pass       # 401, exactly like the real hierarchy
class PasswordHashInvalidError(BadRequestError): pass
class PhoneNumberFloodError(FloodError): pass
class PhoneNumberBannedError(BadRequestError): pass
class ApiIdInvalidError(BadRequestError): pass


class SentCodeTypeApp:
    def __init__(self, length=5): self.length = length
class SentCodeTypeSms(SentCodeTypeApp): pass


class FakeSession:
    def __init__(self, value): self.value = value
    def save(self): return self.value


class FakeClient:
    def __init__(self, backend, session):
        self.backend, self.session = backend, FakeSession(session)
        self.connected, self.disconnect_calls = False, 0
        self.authorized = not session.endswith(":revoked")
        self.handlers, self.calls = [], []
        self.contacts, self.known_ids = set(backend.contacts), set(backend.known_ids)
        self.fail = {}                      # "connect"|"authorized"|"get_me"|"entity"|"import"|"send"|"delete"
        self.hang = set()
        self._disconnected = asyncio.get_running_loop().create_future()

    @property
    def disconnected(self): return self._disconnected

    def _maybe(self, key):
        exc = self.fail.get(key)
        if exc:
            raise exc

    async def _hang(self, key):
        if key in self.hang:
            await asyncio.sleep(3600)

    async def connect(self):
        await self._hang("connect"); self._maybe("connect"); self.connected = True; self.calls.append("connect")

    async def disconnect(self):
        self.disconnect_calls += 1; self.connected = False
        if not self._disconnected.done():
            self._disconnected.set_result(None)

    def is_connected(self): return self.connected

    async def is_user_authorized(self):
        self.calls.append("authorized"); self._maybe("authorized"); return self.authorized

    async def get_me(self):
        self.calls.append("get_me"); self._maybe("get_me")
        return None if self.backend.me_is_none else SimpleNamespace(id=777, phone="989121111111")

    async def get_input_entity(self, x):
        self.calls.append(("entity", x)); self._maybe("entity")
        if isinstance(x, str) and x.startswith("+"):
            if x in self.contacts:
                return SimpleNamespace(id=self.backend.registered.get(x, 1), phone=x)
            raise ValueError(f'Cannot find any entity corresponding to "{x}"')
        if isinstance(x, int):
            if x in self.known_ids:
                return SimpleNamespace(id=x)
            raise ValueError(f"Could not find the input entity for PeerUser(user_id={x})")
        if isinstance(x, str):
            if x in self.backend.usernames:
                return SimpleNamespace(id=self.backend.usernames[x])
            raise ValueError("Cannot find any entity")
        return SimpleNamespace(id=x.id, phone=getattr(x, 'phone', None))   # a User from ImportContacts

    async def get_dialogs(self, limit=None):
        self.calls.append(("dialogs", limit)); self.known_ids |= self.backend.dialog_ids

    async def __call__(self, request):
        kind, arg = request
        self.calls.append(("request", kind, arg))
        if kind == "import":
            await self._hang("import"); self._maybe("import")
            uid = self.backend.registered.get(arg)
            if uid is None:
                return SimpleNamespace(users=[])
            self.contacts.add(arg)
            return SimpleNamespace(users=[SimpleNamespace(id=uid, phone=arg)])
        self._maybe("delete")
        self.contacts.discard(getattr(arg, "phone", None))
        return SimpleNamespace()

    async def _sent(self, peer):
        await self._hang("send"); self._maybe("send")
        self.backend.counter += 1
        return SimpleNamespace(id=self.backend.counter, chat_id=getattr(peer, "id", None))

    async def send_message(self, peer, text, **kw):
        self.calls.append(("send_message", peer, text, kw)); return await self._sent(peer)

    async def send_file(self, peer, file, **kw):
        self.calls.append(("send_file", peer, file, kw)); return await self._sent(peer)

    def add_event_handler(self, cb, builder):
        self.handlers.append((cb, builder))

    def handler(self, name):
        return [cb for cb, b in self.handlers if b[0] == name][0]

    async def send_code_request(self, phone):
        self.calls.append(("send_code", phone))
        await self._hang("send_code"); self._maybe("send_code")
        if phone in self.backend.bad_numbers:
            raise PhoneNumberInvalidError("bad number")
        kind = SentCodeTypeSms() if phone in self.backend.sms_phones else SentCodeTypeApp()
        return SimpleNamespace(phone_code_hash="h-" + phone, type=kind, timeout=60)

    async def sign_in(self, phone=None, code=None, *, password=None, phone_code_hash=None):
        self.calls.append(("sign_in", phone, code, password, phone_code_hash))
        await self._hang("sign_in"); self._maybe("sign_in")
        if password is not None:
            if password != "pw2fa":
                raise PasswordHashInvalidError("bad password")
            return self._logged_in(self._login_phone)
        self._login_phone = phone
        if phone_code_hash != "h-" + phone or code == "00000":
            raise PhoneCodeExpiredError("expired")
        if code != "12345":
            raise PhoneCodeInvalidError("invalid")
        if phone in self.backend.twofa_phones:
            raise SessionPasswordNeededError("2fa")
        return self._logged_in(phone)

    def _logged_in(self, phone):
        self.session.value = "tg1:%s:login" % phone
        return SimpleNamespace(id=777, phone=phone.lstrip("+"))

    def sent_calls(self):
        return [c for c in self.calls if isinstance(c, tuple) and c[0] in ("send_message", "send_file")]

    def requests(self, kind):
        return [c for c in self.calls if isinstance(c, tuple) and c[0] == "request" and c[1] == kind]


class FakeBackend:
    def __init__(self):
        self.clients, self.counter = [], 5000
        self.contacts, self.known_ids, self.dialog_ids = set(), set(), set()
        self.registered = {"+989352222222": 4242}      # phone -> user id for numbers "on Telegram"
        self.usernames = {"@shop_customer": 99}
        self.me_is_none, self.connect_error, self.make_args = False, None, None
        self.twofa_phones, self.bad_numbers, self.sms_phones, self.login_clients = set(), set(), set(), []

    def ensure_available(self): pass

    def make_client(self, session, api_id, api_hash, proxy):
        if not session.startswith("tg1:"):
            raise ValueError("malformed session string")
        self.make_args = (api_id, api_hash, proxy)
        c = FakeClient(self, session)
        if self.connect_error:
            c.fail["connect"] = self.connect_error
        self.clients.append(c)
        return c

    def make_login_client(self, api_id, api_hash, proxy):
        c = FakeClient(self, "")
        self.login_clients.append(c)
        self.make_args = (api_id, api_hash, proxy)
        return c

    def new_message(self): return ("new", {"incoming": True})
    def message_edited(self): return ("edited", {"incoming": True})
    def message_deleted(self): return ("deleted", {})
    def import_contact(self, phone): return ("import", phone)
    def delete_contact(self, peer): return ("delete", peer)
    def geo_media(self, lat, lon): return ("geo", lat, lon)


def message(id=1, text="", date=1_700_000_000, edit=None, reply=None, **media):
    d = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc) if t else None
    m = SimpleNamespace(id=id, raw_text=text, date=d(date), edit_date=d(edit), reply_to_msg_id=reply,
                        photo=None, voice=None, video=None, video_note=None, geo=None, document=None, file=None)
    for k, v in media.items():
        setattr(m, k, v)
    return m


def event(msg, chat_id=12345, sender=None, sender_id=12345, private=True, group=False, channel=False):
    async def get_sender():
        return sender
    return SimpleNamespace(message=msg, chat_id=chat_id, sender_id=sender_id, is_private=private,
                           is_group=group, is_channel=channel, get_sender=get_sender)
