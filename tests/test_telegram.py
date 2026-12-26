import asyncio
import base64
import os
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from gateway.adapters.registry import AdapterRegistry
from gateway.adapters.telegram import TelegramAdapter, classify, parse_proxy, register
from gateway.errors import ErrorCode, GatewayError
from gateway.models import Hooks, ListenerStatus, Media, MessageType, OutboundMessage
from tests import fake_telethon as ft
from tests.fake_telethon import FakeBackend, event, message
from tests.helpers import make, req, settle
from tests.test_contract import AdapterContractMixin

SESSION = "tg1:+989121111111:ok"
REVOKED = "tg1:+989121111111:revoked"
PHONE = "+989352222222"
PROXY = {"proxy_type": "socks5", "addr": "h", "port": 1080, "rdns": True}


class Rec:
    def __init__(self):
        self.msgs, self.statuses, self.rotated = [], [], []

    def hooks(self):
        async def m(ev): self.msgs.append(ev)
        async def s(st, d): self.statuses.append((st, d))
        async def r(x): self.rotated.append(x)
        return Hooks(m, s, r)


async def opened(delete_imported=False, clock=None, **backend_kw):
    backend = FakeBackend()
    for k, v in backend_kw.items():
        setattr(backend, k, v)
    adapter = TelegramAdapter(12345, "hash", backend, PROXY,
                              delete_imported_contacts=delete_imported, clock=clock or (lambda: 0.0))
    rec = Rec()
    conn = await adapter.open(SESSION, rec.hooks())
    return adapter, backend, backend.clients[-1], conn, rec


def text(to=PHONE, body="hi", **kw):
    return OutboundMessage(to_phone=to, text=body, **kw)


class TelegramContractTests(AdapterContractMixin, unittest.IsolatedAsyncioTestCase):
    valid_session = SESSION
    invalid_sessions = ["", "garbage", REVOKED]
    recipient = PHONE

    def make_adapter(self):
        return TelegramAdapter(1, "h", FakeBackend())


class ClassifyTests(unittest.TestCase):
    def code(self, exc, sent):
        return classify(exc, sent_phase=sent).code

    def test_rate_limits_carry_retry_after(self):
        e = classify(ft.FloodWaitError(42), sent_phase=True)
        self.assertEqual((e.code, e.retry_after), (ErrorCode.RATE_LIMITED, 42.0))
        self.assertEqual(classify(ft.SlowModeWaitError(5), sent_phase=True).retry_after, 5.0)
        self.assertIsNone(classify(ft.FloodError(), sent_phase=True).retry_after)

    def test_session_errors_in_both_phases(self):
        for exc in (ft.AuthKeyUnregisteredError(), ft.SessionRevokedError(), ft.UserDeactivatedBanError(),
                    ft.AuthKeyDuplicatedError(), ft.UnauthorizedError(), ft.AuthKeyError()):
            for sent in (False, True):
                self.assertEqual(self.code(exc, sent), ErrorCode.SESSION_INVALID, type(exc).__name__)

    def test_recipient_errors(self):
        for exc in (ft.PhoneNumberInvalidError(), ft.UsernameNotOccupiedError()):
            self.assertEqual(self.code(exc, True), ErrorCode.RECIPIENT_NOT_FOUND)

    def test_server_answers_are_failed_not_unknown(self):
        self.assertEqual(self.code(ft.PeerFloodError(), True), ErrorCode.UPSTREAM_REJECTED)
        self.assertIn("PEER_FLOOD", classify(ft.PeerFloodError(), sent_phase=True).message)
        self.assertEqual(self.code(ft.UserPrivacyRestrictedError(), True), ErrorCode.UPSTREAM_REJECTED)
        e = classify(ft.MessageTooLongError(), sent_phase=True)
        self.assertEqual(e.code, ErrorCode.UPSTREAM_REJECTED)
        self.assertIn("MessageTooLongError", e.message)

    def test_ambiguity_depends_on_phase(self):
        for exc in (ft.ServerError(), ft.RpcCallFailError(), ConnectionError(), asyncio.TimeoutError(), OSError()):
            self.assertEqual(self.code(exc, True), ErrorCode.OUTCOME_UNKNOWN, type(exc).__name__)
            self.assertEqual(self.code(exc, False), ErrorCode.TRANSIENT, type(exc).__name__)
        self.assertEqual(self.code(ValueError("x"), True), ErrorCode.OUTCOME_UNKNOWN)
        self.assertEqual(self.code(RuntimeError("x"), True), ErrorCode.OUTCOME_UNKNOWN)
        self.assertEqual(self.code(ValueError("x"), False), ErrorCode.INTERNAL)

    def test_library_error_text_never_leaks(self):
        for exc in (ft.RPCError("TOPSECRET"), ConnectionError("TOPSECRET"), ValueError("TOPSECRET"),
                    ft.FloodWaitError(1), ft.BadRequestError("TOPSECRET")):
            for sent in (False, True):
                self.assertNotIn("TOPSECRET", classify(exc, sent_phase=sent).message)

    def test_gateway_errors_pass_through(self):
        e = GatewayError(ErrorCode.INVALID_REQUEST, "x")
        self.assertIs(classify(e, sent_phase=True), e)


class OpenTests(unittest.IsolatedAsyncioTestCase):
    async def test_open_authenticates_registers_handlers_and_reports_identity(self):
        adapter, backend, client, conn, rec = await opened()
        self.assertEqual(client.calls[:3], ["connect", "authorized", "get_me"])
        self.assertEqual(conn.identity, {"user_id": "777", "phone": "+989121111111"})
        self.assertEqual(backend.make_args, (12345, "hash", PROXY))
        builders = {b[0]: b[1] for _, b in client.handlers}
        self.assertEqual(set(builders), {"new", "edited", "deleted"})
        self.assertTrue(builders["new"]["incoming"] and builders["edited"]["incoming"], "own messages ignored")
        self.assertEqual(rec.statuses[-1][0], ListenerStatus.CONNECTED)
        await conn.close()

    async def test_failures_close_the_half_open_client(self):
        cases = [({"fail": ("connect", OSError("boom"))}, ErrorCode.TRANSIENT),
                 ({"fail": ("authorized", ft.AuthKeyUnregisteredError())}, ErrorCode.SESSION_INVALID),
                 ({"fail": ("get_me", ConnectionError())}, ErrorCode.TRANSIENT)]
        for case, code in cases:
            backend = FakeBackend()
            adapter = TelegramAdapter(1, "h", backend)
            orig = backend.make_client

            def patched(*a, _case=case, **k):
                c = orig(*a, **k); c.fail[_case["fail"][0]] = _case["fail"][1]; return c

            backend.make_client = patched
            with self.assertRaises(GatewayError) as cm:
                await adapter.open(SESSION, Rec().hooks())
            self.assertEqual(cm.exception.code, code)
            self.assertEqual(backend.clients[0].disconnect_calls, 1, case)

    async def test_unauthorized_and_missing_me_mean_invalid_session(self):
        backend = FakeBackend()
        with self.assertRaises(GatewayError) as cm:
            await TelegramAdapter(1, "h", backend).open(REVOKED, Rec().hooks())
        self.assertEqual(cm.exception.code, ErrorCode.SESSION_INVALID)
        self.assertEqual(backend.clients[0].disconnect_calls, 1)
        backend = FakeBackend(); backend.me_is_none = True
        with self.assertRaises(GatewayError) as cm:
            await TelegramAdapter(1, "h", backend).open(SESSION, Rec().hooks())
        self.assertEqual(cm.exception.code, ErrorCode.SESSION_INVALID)

    async def test_cancelled_open_still_disconnects(self):
        backend = FakeBackend()
        orig = backend.make_client

        def patched(*a, **k):
            c = orig(*a, **k); c.hang.add("connect"); return c

        backend.make_client = patched
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(TelegramAdapter(1, "h", backend).open(SESSION, Rec().hooks()), 0.05)
        self.assertEqual(backend.clients[0].disconnect_calls, 1)


class SendTests(unittest.IsolatedAsyncioTestCase):
    async def test_text_is_sent_verbatim_with_markdown_disabled(self):
        _, _, client, conn, _ = await opened()
        body = "سلام *عزیز* _مشتری_ `کد` #123_ok"
        res = await conn.send(text(body=body))
        (_, peer, sent_text, kw), = client.sent_calls()
        self.assertEqual((sent_text, kw["parse_mode"], kw["reply_to"]), (body, None, None))
        self.assertEqual(res.message_id, "5001")
        self.assertEqual(res.chat_id, "4242")

    async def test_reply_to_is_numeric_and_validated_before_any_network_call(self):
        _, _, client, conn, _ = await opened()
        await conn.send(text(reply_to="55"))
        self.assertEqual(client.sent_calls()[0][3]["reply_to"], 55)
        n = len(client.calls)
        with self.assertRaises(GatewayError) as cm:
            await conn.send(text(reply_to="abc"))
        self.assertEqual((cm.exception.code, len(client.calls)), (ErrorCode.INVALID_REQUEST, n))

    async def test_existing_contact_needs_no_import_and_imports_are_cached(self):
        _, backend, client, conn, _ = await opened()
        client.contacts.add(PHONE)
        await conn.send(text())
        self.assertEqual(client.requests("import"), [])
        client.contacts.discard(PHONE)
        other = "+989353333333"; backend.registered[other] = 4343
        await conn.send(text(to=other)); await conn.send(text(to=other))
        self.assertEqual(len(client.requests("import")), 1, "second send must reuse the resolved peer")

    async def test_unknown_number_is_imported_then_sent_and_contact_kept_by_default(self):
        _, _, client, conn, _ = await opened()
        await conn.send(text())
        self.assertEqual(len(client.requests("import")), 1)
        self.assertEqual(client.requests("delete"), [])

    async def test_number_not_on_telegram_is_recipient_not_found_and_nothing_sent(self):
        _, _, client, conn, _ = await opened()
        with self.assertRaises(GatewayError) as cm:
            await conn.send(text(to="+989111111111"))
        self.assertEqual(cm.exception.code, ErrorCode.RECIPIENT_NOT_FOUND)
        self.assertEqual(client.sent_calls(), [])

    async def test_resolved_peer_is_cached_even_after_the_contact_is_deleted(self):
        # with contact cleanup on, Telegram no longer lists the number: only our cache avoids a re-import
        _, _, client, conn, _ = await opened(delete_imported=True)
        await conn.send(text()); await conn.send(text())
        self.assertEqual(len(client.requests("import")), 1)

    async def test_imported_contact_removed_only_when_enabled_and_only_if_we_imported_it(self):
        _, backend, client, conn, _ = await opened(delete_imported=True)
        await conn.send(text())
        self.assertEqual(len(client.requests("delete")), 1)
        existing = "+989354444444"; client.contacts.add(existing); backend.registered[existing] = 4444
        await conn.send(text(to=existing))
        self.assertEqual(len(client.requests("delete")), 1, "pre-existing contacts are never deleted")

    async def test_cleanup_failure_never_fails_a_delivered_message(self):
        _, _, client, conn, _ = await opened(delete_imported=True)
        client.fail["delete"] = ft.RPCError("nope")
        self.assertEqual((await conn.send(text())).message_id, "5001")

    async def test_chat_id_cache_miss_rebuilds_from_dialogs_at_most_once_a_minute(self):
        now = [0.0]
        _, backend, client, conn, _ = await opened(clock=lambda: now[0], dialog_ids={31337})
        res = await conn.send(OutboundMessage(chat_id="31337", text="x"))
        self.assertEqual((res.chat_id, len([c for c in client.calls if c[0] == "dialogs"])), ("31337", 1))
        await conn.send(OutboundMessage(chat_id="31337", text="x"))     # cached now
        for _ in range(2):
            with self.assertRaises(GatewayError) as cm:
                await conn.send(OutboundMessage(chat_id="999", text="x"))
            self.assertEqual(cm.exception.code, ErrorCode.RECIPIENT_NOT_FOUND)
        self.assertEqual(len([c for c in client.calls if c[0] == "dialogs"]), 1, "misses within 60s don't refetch")
        now[0] = 61
        with self.assertRaises(GatewayError):
            await conn.send(OutboundMessage(chat_id="999", text="x"))
        self.assertEqual(len([c for c in client.calls if c[0] == "dialogs"]), 2, "refetched after the window")

    async def test_numeric_ids_become_ints_and_usernames_pass_through(self):
        _, _, client, conn, _ = await opened(known_ids={55})
        await conn.send(OutboundMessage(chat_id="55", text="x"))
        await conn.send(OutboundMessage(chat_id="@shop_customer", text="x"))
        self.assertEqual([c[1] for c in client.calls if c[0] == "entity"], [55, "@shop_customer"])

    async def test_media_variants(self):
        _, _, client, conn, _ = await opened()
        b64 = base64.b64encode(b"hello").decode()
        media = lambda **k: Media(base64=b64, **k)
        await conn.send(OutboundMessage(type=MessageType.IMAGE, to_phone=PHONE, text="cap", media=media()))
        await conn.send(OutboundMessage(type=MessageType.FILE, to_phone=PHONE, media=media(filename="a.pdf", mime="application/pdf")))
        await conn.send(OutboundMessage(type=MessageType.VIDEO, to_phone=PHONE, media=media()))
        await conn.send(OutboundMessage(type=MessageType.VOICE, to_phone=PHONE, media=media()))
        await conn.send(OutboundMessage(type=MessageType.IMAGE, to_phone=PHONE, media=Media(url="https://x.example.com/a.png")))
        img, fil, vid, voi, url = [c for c in client.sent_calls()]
        self.assertEqual((img[2], img[3]["force_document"], img[3]["caption"], img[3]["file_name"], img[3]["parse_mode"]),
                         (b"hello", False, "cap", "image.jpg", None))
        self.assertEqual((fil[3]["force_document"], fil[3]["file_name"], fil[3]["mime_type"], fil[3]["caption"]),
                         (True, "a.pdf", "application/pdf", None))
        self.assertTrue(vid[3]["supports_streaming"] and vid[3]["file_name"] == "video.mp4")
        self.assertTrue(voi[3]["voice_note"] and "force_document" not in voi[3])
        self.assertEqual((url[2], "file_name" in url[3]), ("https://x.example.com/a.png", False))

    async def test_location_uses_geo_media_without_caption(self):
        _, _, client, conn, _ = await opened()
        await conn.send(OutboundMessage(type=MessageType.LOCATION, to_phone=PHONE, latitude=35.7, longitude=51.4))
        c = client.sent_calls()[0]
        self.assertEqual((c[0], c[2], "caption" in c[3]), ("send_file", ("geo", 35.7, 51.4), False))

    async def test_errors_map_to_the_delivery_guarantee(self):
        cases = [("send", ft.FloodWaitError(30), ErrorCode.RATE_LIMITED),
                 ("send", ft.AuthKeyUnregisteredError(), ErrorCode.SESSION_INVALID),
                 ("send", ft.PeerFloodError(), ErrorCode.UPSTREAM_REJECTED),
                 ("send", asyncio.TimeoutError(), ErrorCode.OUTCOME_UNKNOWN),      # may have been sent
                 ("send", ft.ServerError(), ErrorCode.OUTCOME_UNKNOWN),
                 ("send", RuntimeError("x"), ErrorCode.OUTCOME_UNKNOWN),
                 ("import", asyncio.TimeoutError(), ErrorCode.TRANSIENT),          # nothing sent yet
                 ("entity", ConnectionError(), ErrorCode.TRANSIENT),
                 ("entity", ft.FloodWaitError(9), ErrorCode.RATE_LIMITED)]
        for key, exc, code in cases:
            _, _, client, conn, _ = await opened()
            client.fail[key] = exc
            with self.assertRaises(GatewayError, msg=f"{key} {exc!r}") as cm:
                await conn.send(text())
            self.assertEqual(cm.exception.code, code, f"{key} {exc!r}")
            if key != "send":
                self.assertEqual(client.sent_calls(), [], "resolve-phase failures never reach the send call")
        e = classify(ft.FloodWaitError(30), sent_phase=True)
        self.assertEqual(e.retry_after, 30.0)

    async def test_not_connected_is_transient_without_any_call(self):
        _, _, client, conn, _ = await opened()
        client.connected = False
        n = len(client.calls)
        with self.assertRaises(GatewayError) as cm:
            await conn.send(text())
        self.assertEqual((cm.exception.code, len(client.calls)), (ErrorCode.TRANSIENT, n))

    async def test_rotated_session_reported_once(self):
        _, _, client, conn, rec = await opened()
        await conn.send(text())
        self.assertEqual(rec.rotated, [])
        client.session.value = "tg1:+989121111111:rotated"
        await conn.send(text()); await conn.send(text())
        self.assertEqual(rec.rotated, ["tg1:+989121111111:rotated"])


class InboundTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_text_message(self):
        _, _, client, conn, rec = await opened()
        sender = SimpleNamespace(first_name="Ali", last_name="Reza", phone="989352222222", username="ali")
        await client.handler("new")(event(message(98765, "سلام، وضعیت سفارش من چیست؟", reply=5), sender=sender))
        e = rec.msgs[0]
        self.assertEqual((e.kind, e.chat_id, e.message_id, e.chat_type, e.type), ("received", "12345", "98765", "private", "text"))
        self.assertEqual((e.sender_user_id, e.sender_phone, e.sender_name), ("12345", "+989352222222", "Ali Reza"))
        self.assertEqual((e.text, e.timestamp, e.reply_to, e.edit_marker), ("سلام، وضعیت سفارش من چیست؟", 1_700_000_000.0, "5", None))

    async def test_chat_types_and_missing_sender(self):
        _, _, client, conn, rec = await opened()
        h = client.handler("new")
        await h(event(message(1, "a"), private=False, group=True, channel=True, sender=None, sender_id=None))
        await h(event(message(2, "b"), private=False, channel=True, sender=SimpleNamespace(title="News")))
        self.assertEqual([m.chat_type for m in rec.msgs], ["group", "channel"])
        self.assertEqual((rec.msgs[0].sender_user_id, rec.msgs[0].sender_phone, rec.msgs[0].sender_name), (None,) * 3)
        self.assertEqual(rec.msgs[1].sender_name, "News")

    async def test_media_kinds_and_info(self):
        _, _, client, conn, rec = await opened()
        h = client.handler("new")
        f = SimpleNamespace(mime_type="audio/ogg", size=1234, name=None, duration=7)
        await h(event(message(1, "", photo=object())))
        await h(event(message(2, "", voice=object(), file=f)))
        await h(event(message(3, "", video=object())))
        await h(event(message(4, "", geo=SimpleNamespace(lat=35.7, long=51.4))))
        await h(event(message(5, "cap", document=object(), file=SimpleNamespace(mime_type="application/pdf", size=9, name="a.pdf", duration=None))))
        types = [(m.type, m.text, m.media_info) for m in rec.msgs]
        self.assertEqual(types[0], ("image", None, None))
        self.assertEqual(types[1], ("voice", None, {"mime": "audio/ogg", "size": 1234, "duration": 7}))
        self.assertEqual(types[2][0], "video")
        self.assertEqual(types[3], ("location", None, {"latitude": 35.7, "longitude": 51.4}))
        self.assertEqual(types[4], ("file", "cap", {"mime": "application/pdf", "size": 9, "filename": "a.pdf"}))

    async def test_edits_get_distinct_markers(self):
        _, _, client, conn, rec = await opened()
        h = client.handler("edited")
        await h(event(message(1, "v2", edit=1_700_000_100)))
        await h(event(message(1, "v3", edit=1_700_000_200)))
        self.assertEqual([(m.kind, m.edit_marker) for m in rec.msgs],
                         [("updated", "1700000100"), ("updated", "1700000200")])

    async def test_deleted_events_with_and_without_chat(self):
        _, _, client, conn, rec = await opened()
        h = client.handler("deleted")
        await h(SimpleNamespace(deleted_ids=[1, 2], chat_id=None))
        await h(SimpleNamespace(deleted_ids=[3], chat_id=-100123))
        self.assertEqual([(m.kind, m.message_id, m.chat_id) for m in rec.msgs],
                         [("deleted", "1", None), ("deleted", "2", None), ("deleted", "3", "-100123")])

    async def test_handler_errors_never_propagate_to_telethon(self):
        _, _, client, conn, rec = await opened()

        async def boom(ev): raise RuntimeError("downstream failed")

        conn.hooks = Hooks(boom, conn.hooks.on_status, conn.hooks.on_session_updated)
        with self.assertLogs("gateway.telegram", level="WARNING") as lg:
            await client.handler("new")(event(message(1, "x")))
            await client.handler("deleted")(SimpleNamespace(deleted_ids=[1], chat_id=None))
        self.assertTrue(all("downstream failed" not in line for line in lg.output))


class WatcherTests(unittest.IsolatedAsyncioTestCase):
    async def test_connection_loss_is_reported_and_connection_marked_closed(self):
        _, _, client, conn, rec = await opened()
        client.disconnected.set_result(None)
        await settle()
        self.assertEqual(rec.statuses[-1][0], ListenerStatus.DISCONNECTED)
        with self.assertRaises(GatewayError) as cm:
            await conn.send(text())
        self.assertEqual(cm.exception.code, ErrorCode.TRANSIENT)

    async def test_revocation_while_running_is_reported_as_session_invalid(self):
        _, _, client, conn, rec = await opened()
        client.disconnected.set_exception(ft.AuthKeyUnregisteredError())
        await settle()
        self.assertEqual(rec.statuses[-1][0], ListenerStatus.SESSION_INVALID)

    async def test_our_own_close_is_not_reported_as_a_loss(self):
        _, _, client, conn, rec = await opened()
        n = len(rec.statuses)
        await conn.close(); await conn.close()
        await settle()
        self.assertEqual((len(rec.statuses), client.disconnect_calls), (n, 1))


async def settle(t=0.05):
    await asyncio.sleep(t)


class ConfigTests(unittest.TestCase):
    def test_parse_proxy(self):
        self.assertIsNone(parse_proxy(None))
        self.assertEqual(parse_proxy("socks5://u%40x:p%3Aw@10.0.0.1:1080"),
                         {"proxy_type": "socks5", "addr": "10.0.0.1", "port": 1080, "rdns": True,
                          "username": "u@x", "password": "p:w"})
        self.assertEqual(parse_proxy("http://h:3128"),
                         {"proxy_type": "http", "addr": "h", "port": 3128, "rdns": True})
        for bad in ("ftp://h:1", "socks5://h", "socks5://:1080", "garbage"):
            with self.assertRaises(RuntimeError):
                parse_proxy(bad)

    def test_register_requires_credentials_and_reads_options(self):
        reg = AdapterRegistry()
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError):
                register(reg, FakeBackend())
        with mock.patch.dict(os.environ, {"GATEWAY_TELEGRAM_API_ID": "abc", "GATEWAY_TELEGRAM_API_HASH": "h"}, clear=True):
            with self.assertRaises(RuntimeError):
                register(reg, FakeBackend())
        env = {"GATEWAY_TELEGRAM_API_ID": "12345", "GATEWAY_TELEGRAM_API_HASH": "abcd",
               "GATEWAY_TELEGRAM_PROXY": "socks5://h:1080", "GATEWAY_TELEGRAM_DELETE_IMPORTED_CONTACTS": "1"}
        with mock.patch.dict(os.environ, env, clear=True):
            register(reg, FakeBackend())
        a = reg.get("telegram")
        self.assertEqual((a.api_id, a.api_hash, (a.proxy["proxy_type"], a.proxy["addr"], a.proxy["port"]), a.delete_imported), (12345, "abcd", ("socks5", "h", 1080), True))

    def test_missing_telethon_package_stops_startup_with_a_clear_message(self):
        class NoLib(FakeBackend):
            def ensure_available(self): raise RuntimeError("the 'telethon' package is not installed")
        env = {"GATEWAY_TELEGRAM_API_ID": "1", "GATEWAY_TELEGRAM_API_HASH": "h"}
        with mock.patch.dict(os.environ, env, clear=True), self.assertRaises(RuntimeError):
            register(AdapterRegistry(), NoLib())

    def test_importing_the_adapter_does_not_import_telethon(self):
        code = "import sys, gateway.adapters.telegram; sys.exit(1 if 'telethon' in sys.modules else 0)"
        self.assertEqual(subprocess.run([sys.executable, "-c", code], cwd=os.getcwd()).returncode, 0)

    def test_manifest_matches_the_recorded_live_result(self):
        # Live result is OWNER-REPORTED (2026-12-08). Only delete events remain unverified on purpose.
        from gateway.models import Capability, Support
        caps = TelegramAdapter.capabilities
        self.assertEqual({c for c, s in caps.items() if s == Support.UNVERIFIED},
                         {Capability.RECEIVE_DELETED, Capability.LOGIN_CODE, Capability.LOGIN_PASSWORD},
                         "sending/receiving were live-tested; deletes and the new API login were not")
        self.assertNotIn(Support.UNSUPPORTED, caps.values())


class TelegramLoginTests(unittest.IsolatedAsyncioTestCase):
    PHONE = "+989121111111"

    def setUp(self):
        self.backend = FakeBackend()
        self.adapter = TelegramAdapter(12345, "hash", self.backend, PROXY)

    async def start(self, phone=None):
        h = await self.adapter.login_start(phone or self.PHONE)
        return h, self.backend.login_clients[-1]

    async def test_start_connects_asks_for_a_code_and_describes_the_delivery(self):
        h, c = await self.start()
        self.assertEqual(c.calls[:2], ["connect", ("send_code", self.PHONE)])
        self.assertEqual((h.hint, h.code_hash, h.stage), ({"delivery": "app", "length": 5, "timeout": 60}, "h-" + self.PHONE, "code"))
        self.assertEqual(self.backend.make_args, (12345, "hash", PROXY), "same api_id/hash/proxy as normal connections")
        self.backend.sms_phones.add("+989122222222")
        h2, _ = await self.start("+989122222222")
        self.assertEqual(h2.hint["delivery"], "sms")

    async def test_start_failures_map_to_standard_errors_and_always_release_the_client(self):
        cases = [(lambda c: c.fail.__setitem__("send_code", ft.FloodWaitError(40)), ErrorCode.RATE_LIMITED, 40.0),
                 (lambda c: c.fail.__setitem__("send_code", ft.PhoneNumberFloodError()), ErrorCode.RATE_LIMITED, None),
                 (lambda c: c.fail.__setitem__("send_code", ft.PhoneNumberBannedError()), ErrorCode.UPSTREAM_REJECTED, None),
                 (lambda c: c.fail.__setitem__("send_code", ft.ApiIdInvalidError()), ErrorCode.UPSTREAM_REJECTED, None),
                 (lambda c: c.fail.__setitem__("connect", OSError("x")), ErrorCode.TRANSIENT, None)]
        for arm, code, retry in cases:
            backend = FakeBackend()
            orig = backend.make_login_client

            def patched(*a, _arm=arm, _orig=orig):
                c = _orig(*a); _arm(c); return c

            backend.make_login_client = patched
            with self.assertRaises(GatewayError) as cm:
                await TelegramAdapter(1, "h", backend).login_start(self.PHONE)
            self.assertEqual((cm.exception.code, cm.exception.retry_after), (code, retry), code)
            self.assertEqual(backend.login_clients[0].disconnect_calls, 1, "a failed start must not leave a connection open")
        self.backend.bad_numbers.add("+989000000000")
        with self.assertRaises(GatewayError) as cm:
            await self.adapter.login_start("+989000000000")
        self.assertEqual(cm.exception.code, ErrorCode.INVALID_REQUEST)

    async def test_verify_errors(self):
        h, c = await self.start()
        for code, expect in (("11111", ErrorCode.LOGIN_CODE_INVALID), ("00000", ErrorCode.LOGIN_EXPIRED), ("", ErrorCode.LOGIN_CODE_INVALID)):
            with self.assertRaises(GatewayError) as cm:
                await self.adapter.login_verify(h, code, None)
            self.assertEqual(cm.exception.code, expect, code)
        c.fail["sign_in"] = ft.FloodWaitError(9)
        with self.assertRaises(GatewayError) as cm:
            await self.adapter.login_verify(h, "12345", None)
        self.assertEqual((cm.exception.code, cm.exception.retry_after), (ErrorCode.RATE_LIMITED, 9.0))

    async def test_success_returns_the_session_string_and_identity(self):
        h, c = await self.start()
        res = await self.adapter.login_verify(h, "12345", None)
        self.assertEqual(res.session, "tg1:%s:login" % self.PHONE)
        self.assertEqual(res.identity, {"user_id": "777", "phone": self.PHONE})
        self.assertEqual(c.calls[-1], ("sign_in", self.PHONE, "12345", None, "h-" + self.PHONE))
        await h.close()
        self.assertEqual(c.disconnect_calls, 1)

    async def test_two_step_password(self):
        self.backend.twofa_phones.add(self.PHONE)
        h, c = await self.start()
        with self.assertRaises(GatewayError) as cm:                      # SessionPasswordNeededError is a 401 class:
            await self.adapter.login_verify(h, "12345", None)            # it must NOT be read as 'session invalid'
        self.assertEqual((cm.exception.code, h.stage), (ErrorCode.PASSWORD_REQUIRED, "password"))
        with self.assertRaises(GatewayError) as cm:
            await self.adapter.login_verify(h, None, "wrong")
        self.assertEqual((cm.exception.code, h.stage), (ErrorCode.PASSWORD_INVALID, "password"))
        res = await self.adapter.login_verify(h, None, "pw2fa")
        self.assertTrue(res.session.endswith(":login"))
        self.assertEqual([x[1:] for x in c.calls if isinstance(x, tuple) and x[0] == "sign_in"][-1], (None, None, "pw2fa", None))

    async def test_code_and_password_together(self):
        self.backend.twofa_phones.add(self.PHONE)
        h, _ = await self.start()
        res = await self.adapter.login_verify(h, "12345", "pw2fa")
        self.assertEqual(res.identity["user_id"], "777")

    async def test_unexpected_errors_never_leak_text(self):
        h, c = await self.start()
        c.fail["sign_in"] = RuntimeError("TOPSECRET")
        with self.assertRaises(GatewayError) as cm:
            await self.adapter.login_verify(h, "12345", None)
        self.assertNotIn("TOPSECRET", cm.exception.message)


class TelegramLoginThroughTheGatewayTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_from_the_api_can_send_and_listen(self):
        backend = FakeBackend()
        gw, _, poster, _ = make(adapter=TelegramAdapter(1, "h", backend), send_timeout=0.5)
        await gw.start(poll=0.01)
        try:
            resp, _ = await gw.login_start({"platform": "telegram", "phone": "09121111111"})
            self.assertEqual((resp["phone"], resp["hint"]["delivery"]), ("+989121111111", "app"))
            ok, _ = await gw.login_verify(resp["login_id"], {"code": "12345"})
            self.assertEqual(ok["account"]["user_id"], "777")
            sent, status = await gw.send_message({**req(platform="telegram", to="09352222222"), "session": ok["session"]})
            self.assertEqual((status, sent["status"]), (200, "sent"))
            self.assertEqual(backend.login_clients[0].disconnect_calls, 1, "the login client is closed once it is done")
            info = await gw.put_listener("tg", "telegram", ok["session"])
            self.assertEqual(info["status"], "connected")
        finally:
            await gw.stop()


class GatewayIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.backend = FakeBackend()
        self.adapter = TelegramAdapter(1, "h", self.backend)
        self.gw, _, self.poster, _ = make(adapter=self.adapter, send_timeout=0.5)
        await self.gw.start(poll=0.01)

    async def asyncTearDown(self):
        await self.gw.stop()

    def body(self, **kw):
        return {**req(platform="telegram"), "session": SESSION, **kw}

    async def test_send_through_the_gateway(self):
        resp, status = await self.gw.send_message(self.body())
        self.assertEqual((status, resp["status"], resp["platform"], resp["recipient"]), (200, "sent", "telegram", PHONE))

    async def test_flood_wait_surfaces_as_429_with_retry_after_and_is_not_waited_out(self):
        await self.gw.send_message(self.body(text="warmup"))
        self.backend.clients[0].fail["send"] = ft.FloodWaitError(37)
        resp, status = await self.gw.send_message(self.body())
        self.assertEqual((status, resp["status"], resp["error"]["code"], resp["error"]["retry_after"], resp["attempts"]),
                         (429, "failed", "RATE_LIMITED", 37.0, 1))

    async def test_revoked_and_malformed_sessions(self):
        for s in (REVOKED, "garbage"):
            resp, status = await self.gw.send_message(self.body(session=s))
            self.assertEqual((status, resp["error"]["code"]), (422, "SESSION_INVALID"), s)

    async def test_ack_timeout_is_unknown(self):
        await self.gw.send_message(self.body(text="warmup"))
        self.backend.clients[0].hang.add("send")
        resp, status = await self.gw.send_message(self.body())
        self.assertEqual((status, resp["status"]), (504, "unknown"))

    async def test_listener_delivers_inbound_to_webhook_and_survives_a_connection_drop(self):
        self.gw.hub.reconnect_backoff = lambda n: 0.01
        await self.gw.put_listener("tg-main", "telegram", SESSION)
        c1 = self.backend.clients[0]
        await c1.handler("new")(event(message(10, "hello"), sender=SimpleNamespace(first_name="Ali", last_name=None, phone="989352222222")))
        c1.disconnected.set_result(None)
        await settle(0.15)
        self.assertEqual(len(self.backend.clients), 2, "hub opened a fresh connection")
        await self.backend.clients[1].handler("new")(event(message(11, "again")))
        await settle(0.1)
        got = self.poster.events("message.received")
        self.assertEqual([e["message"]["text"] for e in got], ["hello", "again"])
        self.assertEqual((got[0]["platform"], got[0]["ref"], got[0]["account"]["phone"]), ("telegram", "tg-main", "+989121111111"))
        self.assertNotIn(SESSION, str(self.poster.calls))
        self.assertIn("disconnected", [e["status"] for e in self.poster.events("listener.status")])

    async def test_revoked_during_reconnect_stops_retrying(self):
        self.gw.hub.reconnect_backoff = lambda n: 0.01
        await self.gw.put_listener("tg-main", "telegram", SESSION)
        orig = self.backend.make_client

        def revoking(session, *a):
            c = orig(session, *a); c.authorized = False; return c

        self.backend.make_client = revoking
        self.backend.clients[0].disconnected.set_result(None)
        await settle(0.2)
        self.assertEqual(self.gw.list_listeners()[0]["status"], "session_invalid")
        self.assertEqual(len(self.backend.clients), 2)


if __name__ == "__main__":
    unittest.main()
