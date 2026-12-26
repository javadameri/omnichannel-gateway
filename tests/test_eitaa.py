import asyncio
import base64
import os
import subprocess
import sys
import unittest
from dataclasses import asdict
from unittest import mock

from gateway.adapters import eitaa
from gateway.adapters.eitaa import (EitaaAdapter, MemoryCheckpointStore, MemorySessionStore, classify,
                                    event_to_inbound, register, session_to_string, string_to_session)
from gateway.adapters.registry import AdapterRegistry
from gateway.errors import ErrorCode, GatewayError
from gateway.models import Capability, Hooks, ListenerStatus, Media, MessageType, OutboundMessage, Support
from tests import fake_fnceitaa as ft
from tests.fake_fnceitaa import (AccountEvent, AccountMediaInfo, AccountMessage, FakeBackend, MediaKind,
                                 PeerKind, UpdateBatch, incoming, peer)
from tests.helpers import make, req, settle
from tests.test_contract import AdapterContractMixin

ENDPOINT = "https://hasan.eitaa.ir/eitaa/"


def sdict(token="tok1", user_id=777, endpoint=ENDPOINT):
    return {"token": token, "device_id": "dev-1", "user_id": user_id, "endpoint": endpoint, "api_id": 2, "version": 1}


def sess(**kw):
    return session_to_string(sdict(**kw))


SESSION = sess()
REVOKED = sess(token="revoked")
EVIL = sess(endpoint="https://evil.example.com/eitaa/")


class Rec:
    def __init__(self):
        self.msgs, self.statuses, self.rotated = [], [], []

    def hooks(self):
        async def m(ev): self.msgs.append(ev)
        async def s(st, d): self.statuses.append((st, d))
        async def r(x): self.rotated.append(x)
        return Hooks(m, s, r)


async def opened(interval=0.01, watch=False, clock=None, **kw):
    backend = FakeBackend()
    adapter = EitaaAdapter(backend, poll_interval=interval, watch_dialogs=watch, clock=clock or (lambda: 0.0))
    rec = Rec()
    conn = await adapter.open(SESSION, rec.hooks())
    return adapter, backend, backend.clients[-1], conn, rec


def text(chat="user:555", body="hi", **kw):
    return OutboundMessage(chat_id=chat, text=body, **kw)


class EitaaContractTests(AdapterContractMixin, unittest.IsolatedAsyncioTestCase):
    valid_session = SESSION
    invalid_sessions = ["", "garbage", "eitaa1:%%%", "eitaa1:" + base64.b64encode(b"[]").decode(), REVOKED, EVIL]
    recipient = "user:555"
    recipient_kind = "chat_id"

    def make_adapter(self):
        a = EitaaAdapter(FakeBackend())
        a.backend.dialogs = [peer(555)]
        return a

    async def asyncSetUp(self):
        pass


class SessionStringTests(unittest.TestCase):
    def test_roundtrip_is_canonical(self):
        s = session_to_string(sdict())
        self.assertTrue(s.startswith("eitaa1:"))
        self.assertEqual(string_to_session(s), sdict())
        self.assertEqual(session_to_string(string_to_session(s)), s)

    def test_rejects_everything_that_is_not_ours(self):
        good = SESSION[len("eitaa1:"):]
        bad = ["", None, 5, "tok", "eitaa2:" + good, "eitaa1:", "eitaa1:!!!!",
               "eitaa1:" + base64.urlsafe_b64encode(b"not json").decode(),
               "eitaa1:" + base64.urlsafe_b64encode(b'{"token":"x"}').decode(),
               "eitaa1:" + base64.urlsafe_b64encode(
                   b'{"token":"a","device_id":"b","user_id":1,"endpoint":"https://hasan.eitaa.ir/","api_id":2,"version":1,"x":1}').decode()]
        for value in bad:
            with self.assertRaises(GatewayError, msg=repr(value)) as cm:
                string_to_session(value)
            self.assertEqual(cm.exception.code, ErrorCode.SESSION_INVALID)

    def test_endpoint_allow_list_protects_the_token(self):
        for url in ("http://hasan.eitaa.ir/eitaa/", "https://evil.example.com/", "https://eitaa.ir.evil.com/",
                    "https://user:pw@hasan.eitaa.ir/", "https://hasan.eitaa.ir:8443/", "https://xeitaa.ir/", "", None):
            with self.assertRaises(GatewayError, msg=str(url)) as cm:
                eitaa.check_endpoint(url)
            self.assertEqual(cm.exception.code, ErrorCode.SESSION_INVALID)
        for url in (ENDPOINT, "https://alzheimer.eitaa.com/eitaa/", "https://eitaa.ir/x", "https://hasan.eitaa.ir:443/"):
            eitaa.check_endpoint(url)


class ClassifyTests(unittest.TestCase):
    def code(self, exc, sent):
        return classify(exc, sent_phase=sent).code

    def test_uncertain_errors_are_unknown_in_both_phases(self):
        for exc in (ft.SendMessageUncertainError(), ft.MessageOperationUncertainError()):
            for sent in (False, True):
                self.assertEqual(self.code(exc, sent), ErrorCode.OUTCOME_UNKNOWN)

    def test_upload_interrupted_means_nothing_was_sent(self):
        self.assertEqual(self.code(ft.UploadInterruptedError(), True), ErrorCode.TRANSIENT)

    def test_session_errors_even_though_revoked_is_an_authentication_error(self):
        for exc in (ft.SessionRevokedError(), ft.SessionNotFoundError(), ft.SessionError()):
            self.assertEqual(self.code(exc, True), ErrorCode.SESSION_INVALID, type(exc).__name__)
        self.assertEqual(self.code(ft.AuthenticationError(), True), ErrorCode.TRANSIENT, "needs a reconnect, not a re-login")
        self.assertEqual(self.code(ft.PasswordRequiredError(), True), ErrorCode.TRANSIENT)

    def test_rpc_errors_by_server_code(self):
        e = classify(ft.AccountRPCError(420, "FLOOD_WAIT_30", retry_after=30), sent_phase=True)
        self.assertEqual((e.code, e.retry_after), (ErrorCode.RATE_LIMITED, 30.0))
        self.assertEqual(self.code(ft.AccountRPCError(420, "FLOOD_X"), True), ErrorCode.RATE_LIMITED)
        for t in ("PEER_ID_INVALID", "USERNAME_NOT_OCCUPIED", "INPUT_USER_DEACTIVATED"):
            self.assertEqual(self.code(ft.AccountRPCError(400, t), True), ErrorCode.RECIPIENT_NOT_FOUND, t)
        for t in ("AUTH_KEY_UNREGISTERED", "SESSION_REVOKED", "USER_DEACTIVATED"):
            self.assertEqual(self.code(ft.AccountRPCError(401, t), True), ErrorCode.SESSION_INVALID, t)
        e = classify(ft.AccountRPCError(400, "MESSAGE_TOO_LONG"), sent_phase=True)
        self.assertEqual(e.code, ErrorCode.UPSTREAM_REJECTED)
        self.assertIn("MESSAGE_TOO_LONG", e.message)
        e = classify(ft.AccountRPCError(400, "weird text with SECRET"), sent_phase=True)
        self.assertNotIn("SECRET", e.message, "only short upper-case server codes are echoed")

    def test_ambiguity_depends_on_phase(self):
        for exc in (ft.AccountTransportError(), ft.AccountStateError(), ConnectionError(), asyncio.TimeoutError(), OSError()):
            self.assertEqual(self.code(exc, True), ErrorCode.OUTCOME_UNKNOWN, type(exc).__name__)
            self.assertEqual(self.code(exc, False), ErrorCode.TRANSIENT, type(exc).__name__)
        self.assertEqual(self.code(RuntimeError("x"), True), ErrorCode.OUTCOME_UNKNOWN)
        self.assertEqual(self.code(RuntimeError("x"), False), ErrorCode.INTERNAL)
        self.assertEqual(self.code(ft.TLCodecError(), False), ErrorCode.OUTCOME_UNKNOWN)

    def test_misc(self):
        self.assertEqual(self.code(ft.PeerResolveError(), False), ErrorCode.RECIPIENT_NOT_FOUND)
        self.assertEqual(self.code(ft.UnsupportedOperationError(), False), ErrorCode.UNSUPPORTED)
        self.assertEqual(self.code(ValueError("x"), True), ErrorCode.INVALID_REQUEST)
        g = GatewayError(ErrorCode.INVALID_REQUEST, "x")
        self.assertIs(classify(g, sent_phase=True), g)

    def test_exception_text_never_leaks(self):
        for exc in (ValueError("TOPSECRET"), RuntimeError("TOPSECRET"), ft.AccountTransportError("TOPSECRET"),
                    ft.SendMessageUncertainError("TOPSECRET"), ConnectionError("TOPSECRET")):
            for sent in (False, True):
                self.assertNotIn("TOPSECRET", classify(exc, sent_phase=sent).message)


class OpenTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_is_injected_through_the_store_and_nothing_else(self):
        adapter, backend, client, conn, rec = await opened()
        self.assertEqual(client.calls[:2], ["connect", "get_me"])
        self.assertIsInstance(client._store, MemorySessionStore)
        self.assertEqual(client._store.load().token, "tok1")
        self.assertEqual(conn.identity, {"user_id": "777", "phone": None})
        self.assertEqual(rec.statuses[-1][0], ListenerStatus.CONNECTED)
        self.assertEqual(backend.make_args, sdict())
        self.assertEqual(backend.updates, [], "a send-only connection never polls")
        await conn.close()

    async def test_checkpoint_store_path_differs_from_the_session_store_path(self):
        # AccountUpdates.__init__ refuses identical paths (read from the library source)
        self.assertNotEqual(MemoryCheckpointStore.path.resolve(), MemorySessionStore.path.resolve())

    async def test_bad_sessions_never_reach_the_library(self):
        backend = FakeBackend()
        a = EitaaAdapter(backend)
        for s in ("", "garbage", EVIL):
            with self.assertRaises(GatewayError) as cm:
                await a.open(s, Rec().hooks())
            self.assertEqual(cm.exception.code, ErrorCode.SESSION_INVALID)
        self.assertEqual(backend.clients, [])

    async def test_invalid_library_fields_and_revocation_are_session_invalid(self):
        for s in (session_to_string({**sdict(), "token": ""}), REVOKED):
            backend = FakeBackend()
            with self.assertRaises(GatewayError) as cm:
                await EitaaAdapter(backend).open(s, Rec().hooks())
            self.assertEqual(cm.exception.code, ErrorCode.SESSION_INVALID)
            if backend.clients:
                self.assertEqual(backend.clients[0].disconnect_calls, 1, "half-open client is closed")

    async def test_transport_failure_while_connecting_is_transient_and_cleans_up(self):
        backend = FakeBackend()
        orig = backend.make_client

        def patched(*a):
            r = orig(*a); r[0].fail["connect"] = ft.AccountTransportError(); return r

        backend.make_client = patched
        with self.assertRaises(GatewayError) as cm:
            await EitaaAdapter(backend).open(SESSION, Rec().hooks())
        self.assertEqual(cm.exception.code, ErrorCode.TRANSIENT)
        self.assertEqual(backend.clients[0].disconnect_calls, 1)

    async def test_changed_library_structure_gives_a_clear_internal_error(self):
        class Broken(FakeBackend):
            def make_client(self, sdict, make_store):
                raise RuntimeError("fnceitaa internals changed (no AccountClient._store)")
        with self.assertRaises(GatewayError) as cm:
            await EitaaAdapter(Broken()).open(SESSION, Rec().hooks())
        self.assertEqual(cm.exception.code, ErrorCode.INTERNAL)
        self.assertIn("internals changed", cm.exception.message)

    async def test_cancelled_open_still_disconnects(self):
        backend = FakeBackend()
        orig = backend.make_client

        def patched(*a):
            r = orig(*a); r[0].hang.add("connect"); return r

        backend.make_client = patched
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(EitaaAdapter(backend).open(SESSION, Rec().hooks()), 0.05)
        self.assertEqual(backend.clients[0].disconnect_calls, 1)


class SendTests(unittest.IsolatedAsyncioTestCase):
    async def test_text_goes_to_the_known_peer_object_without_resolving(self):
        _, _, client, conn, _ = await opened()
        p = peer(555)
        conn._remember(p)
        res = await conn.send(text(body="سلام *عزیز*", reply_to="9"))
        (name, sent_peer, sent_text, kw), = client.sent()
        self.assertEqual((name, sent_peer is p, sent_text, kw), ("send_message", True, "سلام *عزیز*", {"reply_to_msg_id": 9}))
        self.assertFalse([c for c in client.calls if isinstance(c, tuple) and c[0] == "resolve"])
        self.assertEqual((res.message_id, res.chat_id), ("8001", "user:555"))

    async def test_phone_numbers_and_locations_are_unsupported_and_nothing_is_called(self):
        _, _, client, conn, _ = await opened()
        n = len(client.calls)
        for m in (OutboundMessage(to_phone="+989352222222", text="x"),
                  OutboundMessage(type=MessageType.LOCATION, chat_id="user:1", latitude=1, longitude=2)):
            with self.assertRaises(GatewayError) as cm:
                await conn.send(m)
            self.assertEqual(cm.exception.code, ErrorCode.UNSUPPORTED)
        self.assertEqual(len(client.calls), n)

    async def test_local_validation_happens_before_any_call(self):
        _, _, client, conn, _ = await opened()
        n = len(client.calls)
        bad = [text(reply_to="abc"), text(body="a" * 4097), text(body="😀" * 2049),
               OutboundMessage(type=MessageType.IMAGE, chat_id="user:1", media=Media(url="https://x.example.com/a.png"))]
        for m in bad:
            with self.assertRaises(GatewayError) as cm:
                await conn.send(m)
            self.assertEqual(cm.exception.code, ErrorCode.INVALID_REQUEST)
        self.assertEqual(len(client.calls), n)
        conn._remember(peer(555))
        await conn.send(text(body="😀" * 2048))                      # exactly 4096 UTF-16 units is fine

    async def test_chat_id_forms(self):
        _, backend, client, conn, _ = await opened()
        client.table.update({"user:7": peer(7), "@shop": peer(8, username="shop"), 9: peer(9), "user:9": peer(9)})
        await conn.send(text("user:7"))
        await conn.send(text("@shop"))
        await conn.send(text("9"))
        await conn.send(text("self"))
        self.assertEqual([c[1] for c in client.calls if isinstance(c, tuple) and c[0] == "resolve"],
                         ["user:7", "@shop", 9, "self"], "bare digits become ints, usernames pass through")

    async def test_unknown_chat_rebuilds_the_cache_at_most_once_a_minute(self):
        now = [0.0]
        _, backend, client, conn, _ = await opened(clock=lambda: now[0])
        backend.dialogs = [peer(31337)]
        res = await conn.send(text("user:31337"))
        self.assertEqual(res.chat_id, "user:31337")
        self.assertEqual(len([c for c in client.calls if isinstance(c, tuple) and c[0] == "dialogs"]), 1)
        for _ in range(2):
            with self.assertRaises(GatewayError) as cm:
                await conn.send(text("user:999"))
            self.assertEqual(cm.exception.code, ErrorCode.RECIPIENT_NOT_FOUND)
        self.assertEqual(len([c for c in client.calls if isinstance(c, tuple) and c[0] == "dialogs"]), 1)
        now[0] = 61
        with self.assertRaises(GatewayError):
            await conn.send(text("user:999"))
        self.assertEqual(len([c for c in client.calls if isinstance(c, tuple) and c[0] == "dialogs"]), 2)

    async def test_media_is_sent_as_bytes_with_safe_names_and_no_url(self):
        _, _, client, conn, _ = await opened()
        conn._remember(peer(555))
        b64 = base64.b64encode(b"hello").decode()
        m = lambda **k: Media(base64=b64, **k)
        send = lambda t, **k: conn.send(OutboundMessage(type=t, chat_id="user:555", text=k.pop("cap", None), **k))
        await send(MessageType.IMAGE, media=m(), cap="c")
        await send(MessageType.FILE, media=m(filename="../../etc/pass wd.pdf", mime="application/pdf"))
        await send(MessageType.VIDEO, media=m(mime="video/mp4"))
        await send(MessageType.VOICE, media=m())
        img, fil, vid, voi = client.sent()
        self.assertEqual((img[0], img[2], img[3]), ("send_photo", (b"hello", "c"), {"reply_to_msg_id": None, "filename": "image.jpg"}))
        self.assertEqual((fil[0], fil[3]["filename"], fil[3]["mime_type"], fil[2][1]), ("send_file", "pass wd.pdf", "application/pdf", ""))
        self.assertEqual((vid[0], vid[3]["filename"], vid[3]["mime_type"]), ("send_video", "video.mp4", "video/mp4"))
        self.assertEqual((voi[0], voi[3]["filename"], "mime_type" in voi[3]), ("send_voice", "voice.ogg", False))

    async def test_errors_map_to_the_delivery_guarantee(self):
        cases = [("send", ft.SendMessageUncertainError(), ErrorCode.OUTCOME_UNKNOWN),
                 ("send", ft.AccountRPCError(420, "FLOOD_WAIT_9", retry_after=9), ErrorCode.RATE_LIMITED),
                 ("send", ft.AccountRPCError(400, "PEER_ID_INVALID"), ErrorCode.RECIPIENT_NOT_FOUND),
                 ("send", ft.UploadInterruptedError(), ErrorCode.TRANSIENT),
                 ("send", ft.SessionRevokedError(), ErrorCode.SESSION_INVALID),
                 ("send", ft.AccountTransportError(), ErrorCode.OUTCOME_UNKNOWN),
                 ("send", RuntimeError("x"), ErrorCode.OUTCOME_UNKNOWN),
                 ("get_me", ft.AccountTransportError(), ErrorCode.TRANSIENT),
                 ("resolve", ft.AccountTransportError(), ErrorCode.TRANSIENT)]
        for key, exc, code in cases:
            now = [0.0]
            _, backend, client, conn, _ = await opened(clock=lambda: now[0])
            conn._remember(peer(555))
            now[0] = 1000                                       # idle: forces the freshness read
            client.fail[key] = exc
            if key == "resolve":
                conn._known.clear()
            with self.assertRaises(GatewayError, msg="%s %r" % (key, exc)) as cm:
                await conn.send(text())
            self.assertEqual(cm.exception.code, code, "%s %r" % (key, exc))
            if key != "send":
                self.assertEqual(client.sent(), [], "pre-send failures never reach the send call")

    async def test_send_timeout_is_cancellation_so_the_core_reports_unknown(self):
        _, _, client, conn, _ = await opened()
        conn._remember(peer(555))
        client.hang.add("send")
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(conn.send(text()), 0.05)

    async def test_a_dead_client_is_reported_so_the_hub_reconnects(self):
        _, _, client, conn, rec = await opened()
        conn._remember(peer(555))
        client._authorized = False
        with self.assertRaises(GatewayError) as cm:
            await conn.send(text())
        self.assertEqual(cm.exception.code, ErrorCode.TRANSIENT)
        client._authorized, client.connected = True, True
        # an error that leaves the client unusable also reports the loss
        client.fail["send"] = ft.AuthenticationError()
        orig = client._sent

        def kill(*a, **k):
            client._authorized = False
            return orig(*a, **k)

        client._sent = kill
        client.fail.clear()
        client.fail["send"] = ft.AuthenticationError("uncertain; create a new client")
        client._gate_orig = client._gate

        async def gate(key):
            if key == "send":
                client._authorized = False
            await client._gate_orig(key)

        client._gate = gate
        with self.assertRaises(GatewayError) as cm:
            await conn.send(text())
        self.assertEqual(cm.exception.code, ErrorCode.TRANSIENT)
        self.assertEqual(rec.statuses[-1][0], ListenerStatus.DISCONNECTED)
        self.assertEqual(client.disconnect_calls, 1)

    async def test_idle_connections_touch_the_account_first_so_the_token_gets_renewed(self):
        now = [0.0]
        _, _, client, conn, _ = await opened(clock=lambda: now[0])
        conn._remember(peer(555))
        client.calls.clear()
        await conn.send(text())
        self.assertNotIn("get_me", client.calls, "fresh connection: no extra read")
        now[0] = 31
        await conn.send(text())
        self.assertEqual(client.calls.count("get_me"), 1)
        await conn.send(text())
        self.assertEqual(client.calls.count("get_me"), 1, "and only once per idle period")

    async def test_closed_connection_is_transient(self):
        _, _, client, conn, _ = await opened()
        await conn.close()
        with self.assertRaises(GatewayError) as cm:
            await conn.send(text())
        self.assertEqual(cm.exception.code, ErrorCode.TRANSIENT)
        await conn.close()
        self.assertEqual(client.disconnect_calls, 1)


class RotationTests(unittest.IsolatedAsyncioTestCase):
    async def test_refreshed_token_is_reported_once_and_decodes_to_the_new_session(self):
        _, _, client, conn, rec = await opened()
        client.rotate_token("tok2")
        await settle()
        self.assertEqual(len(rec.rotated), 1)
        self.assertEqual(string_to_session(rec.rotated[0])["token"], "tok2")
        client.rotate_token("tok2")                                  # same value: nothing new
        await settle()
        self.assertEqual(len(rec.rotated), 1)
        client.rotate_token("tok3")
        await settle()
        self.assertEqual([string_to_session(x)["token"] for x in rec.rotated], ["tok2", "tok3"])

    async def test_token_renewed_during_connect_is_not_lost(self):
        backend = FakeBackend()
        orig = backend.make_client

        def patched(sd, make_store):
            client, store = orig(sd, make_store)
            real_connect = client.connect

            async def connect():
                await real_connect()
                client.rotate_token("renewed")                       # happens before the connection object exists
                return client

            client.connect = connect
            return client, store

        backend.make_client = patched
        rec = Rec()
        await EitaaAdapter(backend).open(SESSION, rec.hooks())
        await settle()
        self.assertEqual([string_to_session(x)["token"] for x in rec.rotated], ["renewed"])


class InboundConversionTests(unittest.TestCase):
    def test_new_message(self):
        p = peer(555, title="Ali Reza")
        ev = AccountEvent("new", "ab" * 32, p, AccountMessage(42, p, date=1_700_000_000, text="سلام", sender=p, reply_to_msg_id=5), (42,))
        (e,) = event_to_inbound(ev)
        self.assertEqual((e.kind, e.chat_id, e.message_id, e.chat_type, e.type), ("received", "user:555", "42", "private", "text"))
        self.assertEqual((e.sender_user_id, e.sender_phone, e.sender_name, e.text, e.timestamp, e.reply_to, e.edit_marker),
                         ("555", None, "Ali Reza", "سلام", 1_700_000_000.0, "5", None))

    def test_our_own_and_service_messages_are_not_received(self):
        p = peer(555)
        self.assertEqual(event_to_inbound(AccountEvent("new", "e1", p, AccountMessage(1, p, outgoing=True, text="mine"), (1,))), [])
        self.assertEqual(event_to_inbound(AccountEvent("new", "e2", p, AccountMessage(2, p, is_service=True), (2,))), [])
        self.assertEqual(event_to_inbound(AccountEvent("raw", "e3")), [])

    def test_edit_marker_is_the_event_fingerprint(self):
        p = peer(555)
        a = event_to_inbound(AccountEvent("edit", "a" * 64, p, AccountMessage(1, p, text="v2", sender=p), (1,)))[0]
        b = event_to_inbound(AccountEvent("edit", "b" * 64, p, AccountMessage(1, p, text="v3", sender=p), (1,)))[0]
        self.assertEqual((a.kind, a.edit_marker, b.edit_marker), ("updated", "a" * 16, "b" * 16))

    def test_chat_types_sender_fallback_and_media(self):
        grp, ch, mega = peer(1, PeerKind.CHAT), peer(2, PeerKind.CHANNEL), peer(3, PeerKind.CHANNEL, is_megagroup=True)
        types = [event_to_inbound(AccountEvent("new", "e", p, AccountMessage(1, p, text="x"), (1,)))[0].chat_type for p in (grp, ch, mega)]
        self.assertEqual(types, ["group", "channel", "group"])
        u = peer(9, username="bob")
        e = event_to_inbound(AccountEvent("new", "e", u, AccountMessage(1, u, text="x"), (1,)))[0]
        self.assertEqual((e.sender_user_id, e.sender_name), ("9", "bob"), "private chat: the peer is the sender")
        for kind, expect in ((MediaKind.PHOTO, "image"), (MediaKind.VIDEO, "video"), (MediaKind.VOICE, "voice"),
                             (MediaKind.AUDIO, "file"), (MediaKind.DOCUMENT, "file")):
            m = AccountMessage(1, u, has_media=True, media=AccountMediaInfo(kind, "x/y", "a.bin", 9, 3))
            e = event_to_inbound(AccountEvent("new", "e", u, m, (1,)))[0]
            self.assertEqual(e.type, expect)
        self.assertEqual(e.media_info, {"mime": "x/y", "size": 9, "filename": "a.bin", "duration": 3})
        e = event_to_inbound(AccountEvent("new", "e", u, AccountMessage(1, u, has_media=True), (1,)))[0]
        self.assertEqual((e.type, e.media_info), ("file", None), "media the library can't describe is still not text")

    def test_deleted_events_with_and_without_a_peer(self):
        a = event_to_inbound(AccountEvent("delete", "e", None, None, (1, 2)))
        b = event_to_inbound(AccountEvent("delete", "e", peer(555), None, (3,)))
        self.assertEqual([(x.kind, x.message_id, x.chat_id) for x in a + b],
                         [("deleted", "1", None), ("deleted", "2", None), ("deleted", "3", "user:555")])


class PollingTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, **kw):
        adapter, backend, client, conn, rec = await opened(**kw)
        await conn.set_listening(True)
        return adapter, backend, client, conn, rec

    async def test_events_are_handed_over_then_acknowledged(self):
        _, backend, client, conn, rec = await self.start()
        batch = UpdateBatch((incoming(1, "hello"), incoming(2, "mine", outgoing=True)))
        backend.script.append(batch)
        await settle(0.1)
        self.assertEqual([m.text for m in rec.msgs], ["hello"], "our own outgoing message is not 'received'")
        self.assertEqual([b for b in backend.updates[0].acked if b.events], [batch])
        await conn.close()

    async def test_listening_starts_from_a_fresh_baseline_and_is_idempotent(self):
        _, backend, client, conn, _ = await self.start()
        await conn.set_listening(True)
        self.assertEqual((len(backend.updates), backend.updates[0].init_calls), (1, 1))
        await conn.set_listening(False)
        await conn.set_listening(True)
        self.assertEqual(len(backend.updates), 2, "re-listening takes a new baseline")
        await conn.close()

    async def test_stopping_really_ends_the_polling_task(self):
        _, backend, client, conn, _ = await self.start()
        task = conn._task
        self.assertFalse(task.done())
        await conn.set_listening(False)
        self.assertTrue(task.done(), "no zombie loop may keep polling after the last listener is gone")
        await conn.close()

    async def test_watch_dialogs_only_when_enabled(self):
        _, backend, _, conn, _ = await self.start(watch=True)
        self.assertEqual(backend.updates[0].watch_calls, 1)
        await conn.close()
        _, backend, _, conn, _ = await self.start(watch=False)
        self.assertEqual(backend.updates[0].watch_calls, 0)
        await conn.close()

    async def test_peers_from_events_make_replies_possible_without_lookups(self):
        _, backend, client, conn, rec = await self.start()
        backend.script.append(UpdateBatch((incoming(1, "hi", peer(555, access_hash=99)),)))
        await settle(0.1)
        n = len(client.calls)
        await conn.send(text("user:555", "reply"))
        self.assertEqual([c for c in client.calls[n:] if isinstance(c, tuple) and c[0] == "resolve"], [])
        await conn.close()

    async def test_has_more_polls_again_immediately(self):
        _, backend, client, conn, rec = await self.start(interval=3600)      # would never poll again by timer
        await settle(0.05)
        backend.script.extend([UpdateBatch((incoming(1, "a"),), True), UpdateBatch((incoming(2, "b"),), False)])
        # the first poll already happened (empty); wait for the long interval is not needed because
        # a batch with has_more=True skips the delay. Kick the loop by cancelling the sleep via a new listen.
        await conn.set_listening(False)
        await conn.set_listening(True)
        await settle(0.1)
        self.assertEqual([m.text for m in rec.msgs], ["a", "b"])
        await conn.close()

    async def test_handover_failure_keeps_the_batch_unacknowledged_and_retries_it(self):
        _, backend, client, conn, rec = await self.start()
        calls = {"n": 0}
        orig = conn.hooks.on_message

        async def flaky(ev):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("outbox unavailable")
            await orig(ev)

        conn.hooks = Hooks(flaky, conn.hooks.on_status, conn.hooks.on_session_updated)
        batch = UpdateBatch((incoming(1, "x"),))
        backend.script.extend([batch, batch])                 # the library returns the same batch until it is acked
        with self.assertLogs("gateway.eitaa", level="WARNING") as lg:
            await settle(0.2)
        self.assertEqual(len(rec.msgs), 1)
        self.assertEqual(len([b for b in backend.updates[0].acked if b.events]), 1)
        self.assertTrue(all("outbox unavailable" not in line for line in lg.output))
        await conn.close()

    async def test_an_unreadable_event_is_skipped_not_fatal(self):
        _, backend, client, conn, rec = await self.start()
        bad = AccountEvent("new", "e9", peer(5), SimpleBad(), (9,))
        backend.script.append(UpdateBatch((bad, incoming(2, "ok"))))
        with self.assertLogs("gateway.eitaa", level="WARNING"):
            await settle(0.1)
        self.assertEqual([m.text for m in rec.msgs], ["ok"])
        self.assertEqual(len([b for b in backend.updates[0].acked if b.events]), 1)
        await conn.close()

    async def test_three_transport_failures_report_a_lost_connection(self):
        _, backend, client, conn, rec = await self.start()
        backend.script.extend([ft.AccountTransportError()] * 3)
        with self.assertLogs("gateway.eitaa", level="WARNING"):
            await settle(0.3)
        self.assertEqual(rec.statuses[-1][0], ListenerStatus.DISCONNECTED)
        self.assertEqual(client.disconnect_calls, 1)

    async def test_a_single_blip_recovers_without_reporting(self):
        _, backend, client, conn, rec = await self.start()
        backend.script.extend([ft.AccountTransportError(), UpdateBatch((incoming(1, "after blip"),))])
        with self.assertLogs("gateway.eitaa", level="WARNING"):
            await settle(0.2)
        self.assertEqual([m.text for m in rec.msgs], ["after blip"])
        self.assertEqual(rec.statuses[-1][0], ListenerStatus.CONNECTED)
        await conn.close()

    async def test_rate_limit_waits_instead_of_counting_as_a_failure(self):
        _, backend, client, conn, rec = await self.start()
        backend.script.extend([ft.AccountRPCError(420, "FLOOD_WAIT_1", retry_after=1)] * 5)
        await settle(0.15)
        self.assertEqual(rec.statuses[-1][0], ListenerStatus.CONNECTED, "FLOOD_WAIT is not a lost connection")
        self.assertEqual(len(backend.script), 4, "it sleeps for retry_after between polls")
        await conn.close()

    async def test_gap_and_revocation_are_reported_with_the_right_status(self):
        _, backend, client, conn, rec = await self.start()
        backend.script.append(ft.UpdateGapError())
        await settle(0.1)
        self.assertEqual(rec.statuses[-1][0], ListenerStatus.DISCONNECTED)
        _, backend, client, conn, rec = await self.start()
        backend.script.append(ft.SessionRevokedError())
        await settle(0.1)
        self.assertEqual(rec.statuses[-1][0], ListenerStatus.SESSION_INVALID)

    async def test_failing_to_start_listening_is_a_standard_error(self):
        adapter, backend, client, conn, rec = await opened()
        backend.init_error = ft.AccountTransportError()
        with self.assertRaises(GatewayError) as cm:
            await conn.set_listening(True)
        self.assertEqual(cm.exception.code, ErrorCode.TRANSIENT)
        backend.init_error = ft.SessionRevokedError()
        with self.assertRaises(GatewayError) as cm:
            await conn.set_listening(True)
        self.assertEqual(cm.exception.code, ErrorCode.SESSION_INVALID)


class SimpleBad:
    """An AccountMessage-like object that explodes when read."""
    outgoing = False
    is_service = False

    def __getattr__(self, name):
        raise RuntimeError("corrupt message")


class ConfigAndManifestTests(unittest.TestCase):
    def test_register_validates_environment_and_availability(self):
        reg = AdapterRegistry()
        for env in ({"GATEWAY_EITAA_POLL_INTERVAL": "abc"}, {"GATEWAY_EITAA_POLL_INTERVAL": "0.5"},
                    {"GATEWAY_EITAA_POLL_INTERVAL": "99999"}):
            with mock.patch.dict(os.environ, env, clear=True), self.assertRaises(RuntimeError):
                register(reg, FakeBackend())
        with mock.patch.dict(os.environ, {"GATEWAY_EITAA_POLL_INTERVAL": "7", "GATEWAY_EITAA_WATCH_DIALOGS": "1"}, clear=True):
            register(reg, FakeBackend())
        a = reg.get("eitaa")
        self.assertEqual((a.poll_interval, a.watch_dialogs), (7.0, True))

        class NoLib(FakeBackend):
            def ensure_available(self, py=None): raise RuntimeError("the 'fnceitaa' package is not installed")
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaises(RuntimeError):
            register(AdapterRegistry(), NoLib())

    def test_python_version_guard_for_the_backend(self):
        with self.assertRaises(RuntimeError) as cm:
            eitaa.FncEitaaBackend().ensure_available(py=(3, 9, 0))
        self.assertIn("3.10", str(cm.exception))

    def test_importing_the_adapter_does_not_import_the_library(self):
        code = "import sys, gateway.adapters.eitaa; sys.exit(1 if 'fnceitaa' in sys.modules else 0)"
        self.assertEqual(subprocess.run([sys.executable, "-c", code], cwd=os.getcwd()).returncode, 0)

    def test_manifest_is_honest(self):
        caps = EitaaAdapter.capabilities
        self.assertEqual(caps[Capability.SEND_TO_PHONE], Support.UNSUPPORTED)
        self.assertEqual(caps[Capability.SEND_LOCATION], Support.UNSUPPORTED)
        self.assertNotIn(Support.SUPPORTED, caps.values(), "nothing has been verified live")


class StubLibraryBackendTests(unittest.TestCase):
    """FncEitaaBackend against STUB fnceitaa modules: locks the arguments we pass, not the real library."""

    def setUp(self):
        import types
        pkg = types.ModuleType("fnceitaa")
        sessmod = types.ModuleType("fnceitaa.session")
        outer = self
        self.client_args = []

        class AccountSession:
            def __init__(self, **kw):
                if not kw.get("token"):
                    raise ValueError("bad")
                self.__dict__.update(kw)

        class AccountClient:
            def __init__(self, session_path, **kw):
                outer.client_args.append((session_path, kw))
                if not outer.has_store:
                    return
                self._store = object()

        class AccountUpdates:
            def __init__(self, client, checkpoint_path=None, *, store=None):
                self.client, self.store = client, store

        sessmod.AccountSession = AccountSession
        pkg.AccountClient, pkg.AccountUpdates, pkg.session = AccountClient, AccountUpdates, sessmod
        self.has_store = True
        p = mock.patch.dict(sys.modules, {"fnceitaa": pkg, "fnceitaa.session": sessmod})
        p.start()
        self.addCleanup(p.stop)
        self.b = eitaa.FncEitaaBackend()

    def test_client_gets_the_session_values_no_file_and_no_auto_login(self):
        client, store = self.b.make_client(sdict(), lambda s: MemorySessionStore(s))
        (path, kw), = self.client_args
        self.assertEqual((path, kw), ("/gateway-memory/session.eitaa", {"api_id": 2, "endpoint": ENDPOINT, "auto_login": False}))
        self.assertIs(client._store, store, "the in-memory store replaces the file-backed one")
        self.assertEqual(store.load().token, "tok1")

    def test_login_client_gets_an_in_memory_store_and_no_session_file(self):
        client, store = self.b.make_login_client(lambda s: MemorySessionStore(s))
        (path, kw), = self.client_args
        self.assertEqual((path, kw), ("/gateway-memory/session.eitaa", {"auto_login": False}))
        self.assertIs(client._store, store)
        self.assertIsNone(store.load())

    def test_login_client_guard_against_changed_internals(self):
        self.has_store = False
        with self.assertRaises(RuntimeError):
            self.b.make_login_client(lambda s: MemorySessionStore(s))

    def test_updates_use_the_in_memory_checkpoint(self):
        u = self.b.make_updates(object())
        self.assertIsInstance(u.store, MemoryCheckpointStore)

    def test_missing_private_attribute_is_a_clear_error(self):
        self.has_store = False
        with self.assertRaises(RuntimeError) as cm:
            self.b.make_client(sdict(), lambda s: MemorySessionStore(s))
        self.assertIn("internals changed", str(cm.exception))

    def test_invalid_session_fields_surface_from_the_library_validation(self):
        with self.assertRaises(ValueError):
            self.b.make_client({**sdict(), "token": ""}, lambda s: MemorySessionStore(s))


class EitaaLoginTests(unittest.IsolatedAsyncioTestCase):
    PHONE = "+989121111111"

    def setUp(self):
        self.backend = FakeBackend()
        self.adapter = EitaaAdapter(self.backend)

    async def start(self, phone=None):
        h = await self.adapter.login_start(phone or self.PHONE)
        return h, self.backend.login_clients[-1]

    async def test_start_uses_an_in_memory_store_and_asks_for_exactly_one_code(self):
        h, c = await self.start()
        self.assertIsInstance(c._store, MemorySessionStore)
        self.assertIsNone(c._store.current)
        self.assertEqual(c.calls, ["connect", ("request_code", self.PHONE)])
        self.assertEqual(h.hint, {"delivery": "app", "length": 5, "timeout": 120, "delivery_confirmed": True})
        self.assertFalse(os.path.exists("/gateway-memory"), "no file or directory is ever created")

    async def test_start_failures(self):
        for key, exc, code, retry in (("request_code", ft.AccountRPCError(420, "FLOOD_WAIT_60", retry_after=60), ErrorCode.RATE_LIMITED, 60.0),
                                      ("request_code", ft.AccountTransportError(), ErrorCode.TRANSIENT, None),
                                      ("connect", ft.AccountTransportError(), ErrorCode.TRANSIENT, None)):
            backend = FakeBackend()
            orig = backend.make_login_client

            def patched(*a, _k=key, _e=exc, _o=orig):
                client, store = _o(*a); client.fail[_k] = _e; return client, store

            backend.make_login_client = patched
            with self.assertRaises(GatewayError) as cm:
                await EitaaAdapter(backend).login_start(self.PHONE)
            self.assertEqual((cm.exception.code, cm.exception.retry_after), (code, retry))
            self.assertEqual(backend.login_clients[0].disconnect_calls, 1)
        self.backend.bad_numbers.add("+989000000000")
        with self.assertRaises(GatewayError) as cm:
            await self.adapter.login_start("+989000000000")
        self.assertEqual(cm.exception.code, ErrorCode.INVALID_REQUEST)

    async def test_changed_library_structure_is_a_clear_internal_error(self):
        class Broken(FakeBackend):
            def make_login_client(self, make_store): raise RuntimeError("fnceitaa internals changed")
        with self.assertRaises(GatewayError) as cm:
            await EitaaAdapter(Broken()).login_start(self.PHONE)
        self.assertEqual(cm.exception.code, ErrorCode.INTERNAL)

    async def test_verify_errors(self):
        h, c = await self.start()
        for code, expect in (("11111", ErrorCode.LOGIN_CODE_INVALID), ("12a45", ErrorCode.LOGIN_CODE_INVALID), ("", ErrorCode.LOGIN_CODE_INVALID),
                             ("00000", ErrorCode.LOGIN_EXPIRED)):
            with self.assertRaises(GatewayError, msg=code) as cm:
                await self.adapter.login_verify(h, code, None)
            self.assertEqual(cm.exception.code, expect, code)
        with self.assertRaises(GatewayError) as cm:               # the library dropped the challenge after 'expired'
            await self.adapter.login_verify(h, "12345", None)
        self.assertEqual(cm.exception.code, ErrorCode.LOGIN_EXPIRED)

    async def test_success_builds_a_session_from_what_the_library_saved(self):
        h, c = await self.start()
        res = await self.adapter.login_verify(h, "12345", None)
        data = string_to_session(res.session)
        self.assertEqual((data["token"], data["user_id"], data["endpoint"], data["api_id"]), ("login-tok", 99, ENDPOINT, 2))
        self.assertEqual(res.identity, {"user_id": "99", "phone": self.PHONE})
        await h.close()
        self.assertEqual(c.disconnect_calls, 1)

    async def test_two_step_password(self):
        self.backend.twofa_phones.add(self.PHONE)
        h, c = await self.start()
        with self.assertRaises(GatewayError) as cm:
            await self.adapter.login_verify(h, "12345", None)
        self.assertEqual((cm.exception.code, h.stage), (ErrorCode.PASSWORD_REQUIRED, "password"))
        with self.assertRaises(GatewayError) as cm:
            await self.adapter.login_verify(h, None, "wrong")
        self.assertEqual(cm.exception.code, ErrorCode.PASSWORD_INVALID)
        res = await self.adapter.login_verify(h, None, "pw2fa")
        self.assertTrue(res.session.startswith("eitaa1:"))
        self.assertEqual([x for x in c.calls if isinstance(x, tuple) and x[0] == "sign_in"], [("sign_in", "12345")],
                         "the one-time code is submitted once; the password stage does not resubmit it")

    async def test_a_login_that_saves_no_session_is_an_error_not_a_blank_credential(self):
        h, c = await self.start()
        c._finish = lambda: None
        with self.assertRaises(GatewayError) as cm:
            await self.adapter.login_verify(h, "12345", None)
        self.assertEqual(cm.exception.code, ErrorCode.INTERNAL)

    async def test_a_session_with_a_foreign_endpoint_is_never_handed_out(self):
        h, c = await self.start()

        def evil():
            c._store.save(ft.AccountSession(token="t", device_id="d", user_id=5, endpoint="https://evil.example.com/", api_id=2))
        c._finish = evil
        with self.assertRaises(GatewayError) as cm:
            await self.adapter.login_verify(h, "12345", None)
        self.assertEqual(cm.exception.code, ErrorCode.SESSION_INVALID)


class EitaaLoginThroughTheGatewayTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_from_the_api_can_send(self):
        backend = FakeBackend()
        backend.dialogs = [peer(555)]
        gw, _, _, _ = make(adapter=EitaaAdapter(backend, poll_interval=0.01), send_timeout=0.5)
        await gw.start(poll=0.01)
        try:
            resp, _ = await gw.login_start({"platform": "eitaa", "phone": "09121111111"})
            ok, _ = await gw.login_verify(resp["login_id"], {"code": "12345"})
            sent, status = await gw.send_message({**req(platform="eitaa", to=None, chat_id="user:555"), "session": ok["session"]})
            self.assertEqual((status, sent["status"]), (200, "sent"))
        finally:
            await gw.stop()


class GatewayIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.backend = FakeBackend()
        self.backend.dialogs = [peer(555)]
        self.gw, _, self.poster, _ = make(adapter=EitaaAdapter(self.backend, poll_interval=0.01), send_timeout=0.5)
        await self.gw.start(poll=0.01)

    async def asyncTearDown(self):
        await self.gw.stop()

    def body(self, **kw):
        return {**req(platform="eitaa", to=None, chat_id="user:555"), "session": SESSION, **kw}

    async def test_send_reply_and_unsupported_phone(self):
        resp, status = await self.gw.send_message(self.body(reply_to="3"))
        self.assertEqual((status, resp["status"], resp["platform"], resp["recipient"]), (200, "sent", "eitaa", "user:555"))
        with self.assertRaises(GatewayError) as cm:
            await self.gw.send_message(self.body(chat_id=None, to="09352222222"))
        self.assertEqual(cm.exception.code, ErrorCode.UNSUPPORTED)

    async def test_failures_through_the_core(self):
        await self.gw.send_message(self.body())
        c = self.backend.clients[0]
        c.fail["send"] = ft.AccountRPCError(420, "FLOOD_WAIT_30", retry_after=30)
        resp, status = await self.gw.send_message(self.body())
        self.assertEqual((status, resp["error"]["code"], resp["error"]["retry_after"], resp["attempts"]), (429, "RATE_LIMITED", 30.0, 1))
        c.fail["send"] = ft.SendMessageUncertainError()
        resp, status = await self.gw.send_message(self.body())
        self.assertEqual((status, resp["status"], resp["attempts"]), (504, "unknown", 1))
        for s in (REVOKED, "garbage", EVIL):
            resp, status = await self.gw.send_message(self.body(session=s))
            self.assertEqual((status, resp["error"]["code"]), (422, "SESSION_INVALID"))

    async def test_listener_receives_through_polling_and_stops_when_removed(self):
        await self.gw.put_listener("eitaa-main", "eitaa", SESSION)
        self.assertEqual(len(self.backend.updates), 1)
        self.backend.script.append(UpdateBatch((incoming(7, "سلام", peer(555, title="Ali")),)))
        await settle(0.15)
        (ev,) = self.poster.events("message.received")
        self.assertEqual((ev["platform"], ev["ref"], ev["account"]["user_id"], ev["chat"], ev["message"]["text"]),
                         ("eitaa", "eitaa-main", "777", {"id": "user:555", "type": "private"}, "سلام"))
        self.assertEqual(ev["sender"], {"phone": None, "user_id": "555", "name": "Ali"})
        self.assertNotIn(SESSION, str(self.poster.calls))
        await self.gw.delete_listener("eitaa-main")
        n = len(self.backend.script)
        self.backend.script.append(UpdateBatch((incoming(8, "after removal"),)))
        await settle(0.1)
        self.assertEqual(len(self.backend.script), n + 1, "polling stopped with the last listener")

    async def test_rotated_token_reaches_the_caller_in_the_send_response(self):
        await self.gw.send_message(self.body())
        self.backend.clients[0].rotate_token("tok-new")
        await settle()
        resp, _ = await self.gw.send_message(self.body(session=sess(token="tok-new")))
        self.assertEqual(string_to_session(resp["session_updated"])["token"], "tok-new")
        self.assertEqual(len(self.backend.clients), 1, "old and new session strings share one connection")


if __name__ == "__main__":
    unittest.main()
