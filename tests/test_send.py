import asyncio
import json
import os
import tempfile
import unittest

from gateway.adapters.mock import UNKNOWN_RECIPIENT
from gateway.errors import ErrorCode, GatewayError
from gateway.store import Store
from tests.helpers import SESSION, SESSION_B, make, req, settle


class SendOutcomeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gw, self.adapter, self.poster, self.clock = make(send_timeout=0.5)

    async def asyncTearDown(self):
        await self.gw.stop()

    async def test_documented_request_is_sent_from_the_given_session(self):
        resp, status = await self.gw.send_message(req())
        self.assertEqual(status, 200)
        self.assertEqual((resp["success"], resp["status"], resp["platform"]), (True, "sent", "mock"))
        self.assertEqual(resp["recipient"], "+989352222222")
        self.assertTrue(resp["message_id"])
        self.assertEqual(self.adapter.connections[0].identity["phone"], "+989121111111")
        self.assertEqual(self.adapter.connections[0].sent[0].text, "سلام")

    async def test_invalid_session_is_reported_as_such(self):
        for s in ("garbage", "mock:+989121111111:revoked"):
            resp, status = await self.gw.send_message(req(session=s))
            self.assertEqual((resp["success"], resp["status"], resp["error"]["code"], status),
                             (False, "failed", "SESSION_INVALID", 422), s)
        self.assertEqual(self.gw.hub._entries, {}, "invalid sessions must not linger in memory")

    async def test_missing_session_rejected(self):
        for s in (None, "", "   "):
            with self.assertRaises(GatewayError) as cm:
                await self.gw.send_message(req(session=s))
            self.assertEqual(cm.exception.code, ErrorCode.SESSION_INVALID)

    async def test_session_revoked_while_in_use_is_reported_and_dropped(self):
        await self.gw.send_message(req())
        self.adapter.fail_next(GatewayError(ErrorCode.SESSION_INVALID, "revoked"))
        resp, status = await self.gw.send_message(req())
        self.assertEqual(resp["error"]["code"], "SESSION_INVALID")
        self.assertEqual(self.gw.hub._entries, {})

    async def test_recipient_not_found_is_failed_404(self):
        resp, status = await self.gw.send_message(req(to=UNKNOWN_RECIPIENT))
        self.assertEqual((resp["status"], resp["error"]["code"], status), ("failed", "RECIPIENT_NOT_FOUND", 404))

    async def test_transient_failure_is_retried_and_message_delivered_once(self):
        await self.gw.send_message(req(text="warmup"))
        self.adapter.fail_next(GatewayError(ErrorCode.TRANSIENT, "net"), times=2)
        resp, status = await self.gw.send_message(req(text="real"))
        self.assertEqual((status, resp["status"], resp["attempts"]), (200, "sent", 3))
        self.assertEqual([m.text for m in self.adapter.connections[0].sent], ["warmup", "real"])

    async def test_transient_exhausted_reports_failed_nothing_sent(self):
        self.adapter.open_failures.extend([GatewayError(ErrorCode.TRANSIENT, "down")] * 3)
        resp, status = await self.gw.send_message(req())
        self.assertEqual((resp["status"], resp["error"]["code"], resp["attempts"], status),
                         ("failed", "TRANSIENT", 3, 503))
        self.assertEqual(self.adapter.connections, [])

    async def test_ack_timeout_is_unknown_and_never_retried(self):
        await self.gw.send_message(req(text="warmup"))
        self.adapter.hang_next()
        resp, status = await self.gw.send_message(req(text="maybe"))
        self.assertEqual((resp["success"], resp["status"], resp["error"]["code"], status),
                         (False, "unknown", "OUTCOME_UNKNOWN", 504))
        self.assertEqual(resp["attempts"], 1)

    async def test_ambiguous_adapter_errors_are_unknown_and_not_retried(self):
        await self.gw.send_message(req(text="warmup"))
        for exc in (GatewayError(ErrorCode.OUTCOME_UNKNOWN, "lost after write"), RuntimeError("boom")):
            self.adapter.fail_next(exc)
            resp, _ = await self.gw.send_message(req(text="x"))
            self.assertEqual((resp["status"], resp["attempts"]), ("unknown", 1), repr(exc))

    async def test_rate_limited_surfaces_retry_after_without_waiting(self):
        await self.gw.send_message(req(text="warmup"))
        self.adapter.fail_next(GatewayError(ErrorCode.RATE_LIMITED, "flood", retry_after=42))
        resp, status = await self.gw.send_message(req())
        self.assertEqual((resp["status"], status, resp["error"]["retry_after"], resp["attempts"]),
                         ("failed", 429, 42.0, 1))

    async def test_unsupported_rejected_before_any_connection(self):
        for body in (req(type="location", text=None, location={"latitude": 1, "longitude": 2}),
                     req(type="video", media={"base64": "aGk="}), req(type="voice", media={"base64": "aGk="})):
            with self.assertRaises(GatewayError) as cm:
                await self.gw.send_message(body)
            self.assertEqual(cm.exception.code, ErrorCode.UNSUPPORTED)
        self.assertEqual(self.adapter.connections, [])

    async def test_request_validation(self):
        bad = [req(to=None), req(to="09352222222", chat_id="1"), req(text=None), req(type="gif"),
               req(to="abc"), req(type="image"), req(type="image", media={"url": "http://x.example.com/a.png"}),
               req(type="image", media={"base64": "!!!"}), req(type="image", media={"bogus": 1}),
               req(platform="nope"), req(platform=""), req(idempotency_key="")]
        for body in bad:
            with self.assertRaises(GatewayError, msg=str(body)) as cm:
                await self.gw.send_message(body)
            self.assertIn(cm.exception.code, (ErrorCode.INVALID_REQUEST,), body)
        self.assertEqual(self.adapter.connections, [])

    async def test_chat_id_media_and_reply(self):
        resp, _ = await self.gw.send_message(req(to=None, chat_id="chat-9", type="image", text="cap",
                                                 reply_to="55", media={"base64": "aGVsbG8="}))
        m = self.adapter.connections[0].sent[0]
        self.assertEqual((resp["recipient"], m.chat_id, m.reply_to, m.text), ("chat-9", "chat-9", "55", "cap"))


class ConnectionPoolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gw, self.adapter, self.poster, self.clock = make(idle_ttl=100)

    async def asyncTearDown(self):
        await self.gw.stop()

    async def test_same_session_reuses_one_connection_different_sessions_do_not(self):
        await self.gw.send_message(req())
        await self.gw.send_message(req())
        await self.gw.send_message(req(session=SESSION_B))
        self.assertEqual(len(self.adapter.connections), 2)

    async def test_concurrent_sends_open_a_single_connection(self):
        rs = await asyncio.gather(*[self.gw.send_message(req(text=f"m{i}")) for i in range(8)])
        self.assertTrue(all(r[0]["status"] == "sent" for r in rs))
        self.assertEqual(len(self.adapter.connections), 1)

    async def test_idle_connections_are_closed_and_reopened_on_demand(self):
        await self.gw.send_message(req())
        self.clock.advance(50)
        self.assertEqual(await self.gw.hub.sweep_idle(), 0)
        self.clock.advance(60)
        self.assertEqual(await self.gw.hub.sweep_idle(), 1)
        self.assertTrue(self.adapter.connections[0].closed)
        self.assertEqual(self.gw.hub._entries, {})
        resp, _ = await self.gw.send_message(req())
        self.assertEqual((resp["status"], len(self.adapter.connections)), ("sent", 2))

    async def test_rotated_session_is_returned_once_and_reuses_the_connection(self):
        await self.gw.send_message(req())
        await self.adapter.connections[0].rotate_session("mock:+989121111111:tok-new")
        r1, _ = await self.gw.send_message(req(session="mock:+989121111111:tok-new"))
        r2, _ = await self.gw.send_message(req(session="mock:+989121111111:tok-new"))
        self.assertEqual(r1["session_updated"], "mock:+989121111111:tok-new")
        self.assertNotIn("session_updated", r2)
        self.assertEqual(len(self.adapter.connections), 1, "old and new session map to one connection")
        old, _ = await self.gw.send_message(req())         # the old string still works until caller updates
        self.assertEqual((old["status"], len(self.adapter.connections)), ("sent", 1))


class IdempotencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gw, self.adapter, self.poster, self.clock = make(send_timeout=0.3)

    async def asyncTearDown(self):
        await self.gw.stop()

    def sent(self):
        return sum(len(c.sent) for c in self.adapter.connections)

    async def test_retry_with_same_key_never_sends_twice(self):
        a, _ = await self.gw.send_message(req(idempotency_key="order-1"))
        b, _ = await self.gw.send_message(req(idempotency_key="order-1"))
        self.assertEqual((a["message_id"], b["message_id"], self.sent()), (a["message_id"],) * 2 + (1,))

    async def test_same_key_different_request_is_rejected(self):
        await self.gw.send_message(req(idempotency_key="k"))
        with self.assertRaises(GatewayError) as cm:
            await self.gw.send_message(req(idempotency_key="k", text="other"))
        self.assertEqual(cm.exception.code, ErrorCode.DUPLICATE)

    async def test_concurrent_same_key_requests_share_one_send(self):
        rs = await asyncio.gather(*[self.gw.send_message(req(idempotency_key="c")) for _ in range(5)])
        self.assertEqual({r[0]["message_id"] for r in rs}.__len__(), 1)
        self.assertEqual(self.sent(), 1)

    async def test_unknown_outcome_is_remembered_and_not_resent(self):
        await self.gw.send_message(req(text="warmup"))
        self.adapter.hang_next()
        a, _ = await self.gw.send_message(req(idempotency_key="u", text="maybe"))
        self.assertEqual(a["status"], "unknown")
        b, code = await self.gw.send_message(req(idempotency_key="u", text="maybe"))
        self.assertEqual((b["status"], code, self.sent()), ("unknown", 504, 1))   # only the warmup went out

    async def test_failures_are_remembered_too(self):
        a, _ = await self.gw.send_message(req(idempotency_key="f", to=UNKNOWN_RECIPIENT))
        b, code = await self.gw.send_message(req(idempotency_key="f", to=UNKNOWN_RECIPIENT))
        self.assertEqual((a["error"], b["error"], code), (a["error"], a["error"], 404))

    async def test_lookup_endpoint_data(self):
        await self.gw.send_message(req(idempotency_key="look"))
        resp, status = self.gw.get_send("look")
        self.assertEqual((status, resp["status"]), (200, "sent"))
        with self.assertRaises(GatewayError) as cm:
            self.gw.get_send("nope")
        self.assertEqual(cm.exception.code, ErrorCode.NOT_FOUND)

    async def test_send_in_flight_during_crash_becomes_unknown_after_restart(self):
        store = self.gw.store
        store.send_begin("crashed", req_hash := self_hash(), self.clock())
        gw2, adapter2, _, _ = make(store=store)
        await gw2.start(poll=0.01)
        try:
            resp, code = await gw2.send_message(req(idempotency_key="crashed"))
            self.assertEqual((resp["status"], resp["error"]["code"], code), ("unknown", "OUTCOME_UNKNOWN", 504))
            self.assertEqual(adapter2.connections, [], "must not resend")
            looked_up, _ = gw2.get_send("crashed")
            self.assertEqual(looked_up["status"], "unknown", "lookup must not report in_progress forever")
        finally:
            await gw2.stop()


def self_hash():
    from gateway.core import Gateway
    return Gateway._build(req()).request_hash("mock")


class NoSessionAtRestTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_never_reaches_disk_or_database(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "g.db")
            gw, adapter, poster, _ = make(store=Store(path))
            await gw.start(poll=0.01)
            secret_a, secret_b = "mock:+989121111111:TOPSECRET-A", "mock:+989121111111:TOPSECRET-B"
            await gw.send_message(req(session=secret_a, idempotency_key="k1"))
            await gw.put_listener("acct", "mock", secret_a)
            await adapter.connections[0].rotate_session(secret_b)
            await adapter.connections[0].incoming(text="hi")
            await settle(0.1)
            await gw.send_message(req(session=secret_b, idempotency_key="k2"))
            await gw.stop()
            blob = b"".join(open(os.path.join(d, f), "rb").read() for f in os.listdir(d))
            self.assertNotIn(b"TOPSECRET", blob)
            self.assertGreater(len(blob), 0)
            self.assertTrue(any(e["event"] == "session.updated" for e in poster.events()),
                            "rotation was still reported to the webhook")


if __name__ == "__main__":
    unittest.main()
