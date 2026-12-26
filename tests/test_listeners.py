import asyncio
import unittest

from gateway.errors import ErrorCode, GatewayError
from gateway.security import verify_webhook
from tests.helpers import SECRET, SESSION, SESSION_B, make, req, settle


class ListenerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gw, self.adapter, self.poster, self.clock = make()
        await self.gw.start(poll=0.01)

    async def asyncTearDown(self):
        await self.gw.stop()

    async def flush(self, etype=None):
        await settle(0.08)
        return self.poster.events(etype)

    async def test_inbound_message_reaches_webhook_in_documented_shape_and_signed(self):
        await self.gw.put_listener("shop-bale", "mock", SESSION)
        await self.adapter.connections[0].incoming(
            text="سلام، وضعیت سفارش من چیست؟", sender_user_id="12345", sender_phone="+989352222222",
            sender_name="Customer", chat_id="12345", message_id="98765", timestamp=1_700_000_000)
        ev = (await self.flush("message.received"))[0]
        self.assertEqual(ev["ref"], "shop-bale")
        self.assertEqual(ev["platform"], "mock")
        self.assertEqual(ev["account"], {"user_id": "u-+989121111111", "phone": "+989121111111"})
        self.assertEqual(ev["sender"], {"phone": "+989352222222", "user_id": "12345", "name": "Customer"})
        self.assertEqual(ev["chat"], {"id": "12345", "type": "private"})
        self.assertEqual(ev["message"], {"id": "98765", "type": "text", "text": "سلام، وضعیت سفارش من چیست؟",
                                         "timestamp": "2023-11-14T22:13:20Z"})
        call = [c for c in self.poster.calls if b"message.received" in c["body"]][0]
        h = call["headers"]
        self.assertTrue(verify_webhook(SECRET, int(h["X-Gateway-Timestamp"]), call["body"],
                                       h["X-Gateway-Signature"], now=self.clock()))
        self.assertNotIn(SESSION.encode(), call["body"])

    async def test_requires_webhook(self):
        gw, *_ = make(webhook=False)
        gw.inbox_retention = 0                   # neither webhook nor inbox: nowhere to put messages
        with self.assertRaises(GatewayError) as cm:
            await gw.put_listener("x", "mock", SESSION)
        self.assertEqual(cm.exception.code, ErrorCode.WEBHOOK_NOT_CONFIGURED)

    async def test_invalid_session_is_rejected_immediately_and_not_registered(self):
        for s in ("garbage", "mock:+98912:revoked"):
            with self.assertRaises(GatewayError) as cm:
                await self.gw.put_listener("x", "mock", s)
            self.assertEqual(cm.exception.code, ErrorCode.SESSION_INVALID)
        self.assertEqual(self.gw.list_listeners(), [])
        self.assertEqual(self.gw.hub._entries, {})

    async def test_bad_ref_and_unknown_platform(self):
        for ref, plat in (("bad ref", "mock"), ("", "mock"), ("ok", "nope")):
            with self.assertRaises(GatewayError):
                await self.gw.put_listener(ref, plat, SESSION)

    async def test_platform_redelivery_is_deduplicated_across_reconnects(self):
        await self.gw.put_listener("a", "mock", SESSION)
        await self.adapter.connections[0].incoming(text="hi", message_id="m1")
        await self.adapter.connections[0].drop()
        await settle(0.1)
        await self.adapter.connections[-1].incoming(text="hi", message_id="m1")   # server resends after reconnect
        self.assertEqual(len(await self.flush("message.received")), 1)

    async def test_edit_events_dedup_by_edit_marker(self):
        await self.gw.put_listener("a", "mock", SESSION)
        c = self.adapter.connections[0]
        await c.incoming(text="v1", message_id="m1")
        await c.incoming(kind="updated", text="v2", message_id="m1", edit_marker="t2")
        await c.incoming(kind="updated", text="v2", message_id="m1", edit_marker="t2")
        await c.incoming(kind="updated", text="v3", message_id="m1", edit_marker="t3")
        kinds = [e["event"] for e in await self.flush() if e["event"].startswith("message.")]
        self.assertEqual(kinds, ["message.received", "message.updated", "message.updated"])

    async def test_two_refs_on_one_session_share_one_connection_and_both_get_events(self):
        await self.gw.put_listener("a", "mock", SESSION)
        await self.gw.put_listener("b", "mock", SESSION)
        self.assertEqual(len(self.adapter.connections), 1)
        await self.adapter.connections[0].incoming(text="x")
        self.assertEqual(sorted(e["ref"] for e in await self.flush("message.received")), ["a", "b"])

    async def test_send_and_listen_share_the_same_connection(self):
        await self.gw.put_listener("a", "mock", SESSION)
        await self.gw.send_message(req())
        self.assertEqual(len(self.adapter.connections), 1)

    async def test_dropped_connection_is_restored_and_status_is_reported(self):
        await self.gw.put_listener("a", "mock", SESSION)
        await self.adapter.connections[0].drop("network down")
        await settle(0.15)
        self.assertEqual(self.gw.list_listeners()[0]["status"], "connected")
        self.assertEqual(len(self.adapter.connections), 2)
        statuses = [e["status"] for e in await self.flush("listener.status")]
        self.assertEqual(statuses, ["connected", "disconnected", "connected"][-len(statuses):])
        self.assertIn("disconnected", statuses)
        await self.adapter.connections[-1].incoming(text="after reconnect")
        self.assertEqual(len(await self.flush("message.received")), 1)

    async def test_revoked_session_is_reported_and_not_retried_forever(self):
        await self.gw.put_listener("a", "mock", SESSION)
        await self.adapter.connections[0].revoke()
        await settle(0.15)
        self.assertEqual(self.gw.list_listeners()[0]["status"], "session_invalid")
        self.assertEqual(len(self.adapter.connections), 1, "must not reconnect with a revoked session")
        self.assertIn("session_invalid", [e["status"] for e in await self.flush("listener.status")])

    async def test_reconnect_that_finds_session_revoked_reports_invalid(self):
        await self.gw.put_listener("a", "mock", SESSION)
        self.adapter.open_failures.append(GatewayError(ErrorCode.SESSION_INVALID, "revoked meanwhile"))
        await self.adapter.connections[0].drop()
        await settle(0.15)
        self.assertEqual(self.gw.list_listeners()[0]["status"], "session_invalid")

    async def test_initial_transient_failure_keeps_trying_in_background(self):
        self.adapter.open_failures.append(GatewayError(ErrorCode.TRANSIENT, "down"))
        info = await self.gw.put_listener("a", "mock", SESSION)
        self.assertEqual(info["status"], "connecting")
        await settle(0.15)
        self.assertEqual(self.gw.list_listeners()[0]["status"], "connected")

    async def test_remove_listener_stops_events_and_unknown_ref_is_404(self):
        await self.gw.put_listener("a", "mock", SESSION)
        await self.gw.delete_listener("a")
        await self.adapter.connections[0].incoming(text="ignored")
        self.assertEqual(await self.flush("message.received"), [])
        with self.assertRaises(GatewayError) as cm:
            await self.gw.delete_listener("a")
        self.assertEqual(cm.exception.code, ErrorCode.NOT_FOUND)

    async def test_put_same_ref_replaces_session(self):
        await self.gw.put_listener("a", "mock", SESSION)
        await self.gw.put_listener("a", "mock", SESSION_B)
        self.assertEqual(len(self.gw.list_listeners()), 1)
        await self.adapter.live[SESSION].incoming(text="old")
        await self.adapter.live[SESSION_B].incoming(text="new")
        self.assertEqual([e["message"]["text"] for e in await self.flush("message.received")], ["new"])

    async def test_idle_sweep_never_closes_a_registered_listener(self):
        await self.gw.put_listener("a", "mock", SESSION)
        self.clock.advance(100000)
        self.assertEqual(await self.gw.hub.sweep_idle(), 0)
        self.assertFalse(self.adapter.connections[0].closed)

    async def test_listening_is_started_and_stopped_with_the_listeners(self):
        await self.gw.put_listener("a", "mock", SESSION)
        c = self.adapter.connections[0]
        self.assertEqual(c.listening_calls, [True])
        await self.gw.put_listener("b", "mock", SESSION)
        await self.gw.delete_listener("a")
        self.assertEqual(c.listening_calls[-1], True, "one listener remains: keep listening")
        await self.gw.delete_listener("b")
        self.assertEqual(c.listening_calls[-1], False)

    async def test_send_only_connections_never_start_listening(self):
        await self.gw.send_message(req())
        self.assertEqual(self.adapter.connections[0].listening_calls, [])

    async def test_a_listener_added_to_a_connection_opened_for_sending_starts_listening_on_it(self):
        await self.gw.send_message(req())                     # opens the connection, nobody listens yet
        c = self.adapter.connections[0]
        self.assertEqual(c.listening_calls, [])
        await self.gw.put_listener("a", "mock", SESSION)
        self.assertEqual((len(self.adapter.connections), c.listening_calls), (1, [True]), "same connection, now listening")

    async def test_reconnect_restarts_listening_on_the_new_connection(self):
        await self.gw.put_listener("a", "mock", SESSION)
        await self.adapter.connections[0].drop()
        await settle(0.15)
        self.assertEqual(self.adapter.connections[1].listening_calls, [True])

    async def test_failure_to_start_listening_is_retried_from_scratch(self):
        self.adapter.listening_failures.append(GatewayError(ErrorCode.TRANSIENT, "poll baseline failed"))
        info = await self.gw.put_listener("a", "mock", SESSION)
        self.assertEqual(info["status"], "connecting")
        self.assertTrue(self.adapter.connections[0].closed, "the half-started connection is dropped")
        await settle(0.2)
        self.assertEqual(self.gw.list_listeners()[0]["status"], "connected")
        self.assertEqual(self.adapter.connections[-1].listening_calls, [True])

    async def test_listener_listing_never_exposes_session(self):
        await self.gw.put_listener("a", "mock", SESSION)
        self.assertNotIn("session", str(self.gw.list_listeners()))

    async def test_session_rotation_is_reported_to_webhook_and_connection_survives_reconnect(self):
        await self.gw.put_listener("a", "mock", SESSION)
        await self.adapter.connections[0].rotate_session("mock:+989121111111:tok-new")
        ev = (await self.flush("session.updated"))[0]
        self.assertEqual((ev["ref"], ev["session"]), ("a", "mock:+989121111111:tok-new"))
        await self.adapter.connections[0].drop()
        await settle(0.15)
        self.assertEqual(self.adapter.connections[-1].session, "mock:+989121111111:tok-new",
                         "reconnect must use the rotated credentials")

    async def test_service_started_event_lets_the_caller_re_register_listeners(self):
        evs = await self.flush("service.started")
        self.assertEqual(evs[0]["boot_id"], self.gw.boot_id)
        self.assertEqual(self.gw.health()["boot_id"], self.gw.boot_id)

    async def test_listeners_are_gone_after_restart_by_design(self):
        await self.gw.put_listener("a", "mock", SESSION)
        gw2, *_ = make(store=self.gw.store)
        self.assertEqual(gw2.list_listeners(), [])


if __name__ == "__main__":
    unittest.main()
