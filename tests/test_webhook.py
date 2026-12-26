import json
import unittest

from gateway.store import Store
from gateway.webhook import Webhook
from tests.helpers import Clock, FakePoster, SECRET

EV = {"event": "message.received", "event_id": "e1", "x": "سلام"}


class WebhookTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store, self.clock, self.poster = Store(), Clock(), FakePoster()
        self.wh = Webhook(self.store, "https://crm.example.com/in", SECRET, self.poster, clock=self.clock,
                          backoff=lambda n: 10.0, max_attempts=3, volatile_attempts=2)

    def row(self):
        return self.store.outbox_list()[0]

    async def test_delivery_headers_and_utf8_body(self):
        self.wh.publish(dict(EV))
        await self.wh.process_due()
        c = self.poster.calls[0]
        self.assertEqual(json.loads(c["body"])["x"], "سلام")
        self.assertEqual(c["headers"]["X-Gateway-Event-Id"], "e1")
        self.assertEqual(c["headers"]["X-Gateway-Event"], "message.received")
        self.assertEqual(self.row()["status"], "delivered")

    async def test_not_configured_drops_silently(self):
        wh = Webhook(self.store, None, None, self.poster)
        self.assertFalse(wh.publish(dict(EV)))
        self.assertEqual(await wh.process_due(), 0)

    async def test_dedup_key_suppresses_duplicates(self):
        self.assertTrue(self.wh.publish(dict(EV), dedup_key="k"))
        self.assertFalse(self.wh.publish({**EV, "event_id": "e2"}, dedup_key="k"))
        self.assertEqual(len(self.store.outbox_list()), 1)

    async def test_retry_with_backoff_stable_body_refreshing_signature(self):
        self.poster.plan = [500, 503, 200]
        self.wh.publish(dict(EV))
        for _ in range(3):
            await self.wh.process_due()
            self.assertEqual(await self.wh.process_due(), 0, "not due before backoff")
            self.clock.advance(11)
        self.assertEqual((self.row()["status"], self.row()["attempts"]), ("delivered", 3))
        self.assertEqual(len({c["body"] for c in self.poster.calls}), 1)
        self.assertEqual(len({c["headers"]["X-Gateway-Signature"] for c in self.poster.calls}), 3)

    async def test_permanent_4xx_fails_immediately_and_429_retries(self):
        self.poster.plan = [400]
        self.wh.publish(dict(EV))
        await self.wh.process_due()
        self.assertEqual((self.row()["status"], self.row()["last_status_code"]), ("failed", 400))
        self.poster.plan = [429]
        self.wh.publish({**EV, "event_id": "e2"})
        await self.wh.process_due()
        self.assertEqual(self.store.outbox_list()[0]["status"], "pending")

    async def test_exhausted_events_stay_visible_and_can_be_replayed(self):
        self.poster.plan = [500, 500, 500]
        self.wh.publish(dict(EV))
        for _ in range(4):
            await self.wh.process_due()
            self.clock.advance(11)
        self.assertEqual(self.row()["status"], "failed")
        self.assertEqual(self.store.outbox_replay_failed(self.clock()), 1)
        await self.wh.process_due()
        self.assertEqual(self.row()["status"], "delivered")

    async def test_network_error_text_does_not_leak(self):
        self.poster.plan = [ConnectionError("cannot reach https://crm.example.com/in?token=SECRET")]
        self.wh.publish(dict(EV))
        await self.wh.process_due()
        self.assertEqual(self.row()["last_error"], "ConnectionError")

    async def test_crash_recovery_redelivers(self):
        self.wh.publish(dict(EV))
        self.store.outbox_claim_due(self.clock())
        self.assertEqual(self.store.outbox_recover(), 1)
        await self.wh.process_due()
        self.assertEqual(self.row()["status"], "delivered")

    async def test_volatile_events_are_retried_briefly_and_never_stored(self):
        self.poster.plan = [500, 500]
        self.wh.publish({"event": "session.updated", "event_id": "v1", "session": "S"}, durable=False)
        self.assertEqual(self.store.outbox_list(), [])
        for _ in range(3):
            await self.wh.process_due()
            self.clock.advance(11)
        self.assertEqual(len(self.poster.calls), 2)
        self.assertEqual(self.wh._volatile, [])

    async def test_purge_removes_old_delivered_only(self):
        self.wh.publish(dict(EV))
        await self.wh.process_due()
        self.poster.plan = [400]
        self.wh.publish({**EV, "event_id": "e2"})
        await self.wh.process_due()
        self.store.purge(self.clock() + 1, self.clock() + 1)
        self.assertEqual([r["status"] for r in self.store.outbox_list()], ["failed"])


if __name__ == "__main__":
    unittest.main()
