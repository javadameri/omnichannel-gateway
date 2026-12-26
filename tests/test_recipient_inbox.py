import unittest

from gateway.asgi import Api
from gateway.errors import ErrorCode, GatewayError
from gateway.recipient import candidates
from gateway.security import ApiKeys
from tests.helpers import SESSION, make, req

NOT_FOUND = GatewayError(ErrorCode.RECIPIENT_NOT_FOUND, "no")
CONTACT = {"name": "Ali", "phone": "09352222222", "mock": {"user_id": 7, "username": "ali"}}


def contact_req(recipient=CONTACT, **kw):
    body = req(recipient=recipient, **kw)
    del body["to"]
    return body


class CandidateTests(unittest.TestCase):
    def test_order_and_platform_scope(self):
        got = candidates({"mobile": "09352222222", "eitaa": {"username": "@a", "user_id": 5},
                          "telegram": {"user_id": 9}}, "eitaa", lambda u: "user:" + u)
        self.assertEqual(got, [("user_id", None, "user:5"), ("username", None, "@a"),
                               ("phone", "+989352222222", None)])

    def test_unscoped_ids_are_refused(self):
        with self.assertRaises(GatewayError):
            candidates({"user_id": 1}, "telegram", str)

    def test_bad_phone_does_not_block_other_identifiers(self):
        got = candidates({"phone": "abc", "mock": {"username": "a"}}, "mock", str)
        self.assertEqual([k for k, *_ in got], ["username"])
        with self.assertRaises(GatewayError):
            candidates({"phone": "abc"}, "mock", str)


class RecipientSendTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gw, self.adapter, *_ = make()

    async def asyncTearDown(self):
        await self.gw.stop()

    async def test_falls_back_only_when_not_found(self):
        self.adapter.fail_next(NOT_FOUND)
        resp, status = await self.gw.send_message(contact_req())
        self.assertEqual((status, resp["recipient_type"], resp["recipient"], resp["tried"]),
                         (200, "username", "@ali", ["user_id", "username"]))

    async def test_all_not_found(self):
        self.adapter.fail_next(NOT_FOUND, 3)
        resp, status = await self.gw.send_message(contact_req())
        self.assertEqual((status, resp["tried"]), (404, ["user_id", "username", "phone"]))

    async def test_ambiguous_outcome_never_tries_another_identifier(self):
        self.adapter.fail_next(GatewayError(ErrorCode.OUTCOME_UNKNOWN, "?"))
        resp, _ = await self.gw.send_message(contact_req())
        self.assertEqual((resp["status"], resp["tried"]), ("unknown", ["user_id"]))

    async def test_idempotency_does_not_send_twice(self):
        body = contact_req(idempotency_key="k1")
        first, _ = await self.gw.send_message(body)
        second, _ = await self.gw.send_message(body)
        self.assertEqual(first, second)
        self.assertEqual(len(self.adapter.connections[0].sent), 1)

    async def test_recipient_and_to_are_exclusive(self):
        with self.assertRaises(GatewayError):
            await self.gw.send_message(req(recipient=CONTACT))


class InboxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gw, self.adapter, _, self.clock = make(webhook=False)
        self.api = Api(self.gw, ApiKeys(["k" * 24]))
        await self.gw.put_listener("crm1", "mock", SESSION)
        self.conn = self.adapter.live[SESSION]

    async def asyncTearDown(self):
        await self.gw.stop()

    async def get(self, **query):
        return await self.api.handle("GET", "/v1/listeners/crm1/messages",
                                     {k: [str(v)] for k, v in query.items()}, b"", "k" * 24)

    async def test_stored_paged_and_deduplicated_without_webhook(self):
        for mid in ("a", "b", "b", "c"):
            await self.conn.incoming(message_id=mid, text=mid)
        status, page = await self.get(limit=2)
        self.assertEqual((status, [m["message"]["id"] for m in page["messages"]], page["has_more"]),
                         (200, ["a", "b"], True))
        _, rest = await self.get(after=page["next_after"])
        self.assertEqual(([m["message"]["text"] for m in rest["messages"]], rest["has_more"]), (["c"], False))

    async def test_rotated_session_reaches_a_polling_caller(self):
        await self.conn.rotate_session("mock:+989121111111:tok9")
        _, page = await self.get()
        self.assertEqual(page["session_updated"], "mock:+989121111111:tok9")
        self.assertEqual(page["messages"], [])          # credentials are never stored

    async def test_retention(self):
        await self.conn.incoming(text="old")
        self.clock.advance(31 * 86400)
        await self.gw._upkeep()
        _, page = await self.get()
        self.assertEqual(page["messages"], [])

    async def test_bad_query(self):
        for q in ({"after": -1}, {"limit": 0}, {"after": "x"}):
            status, _ = await self.get(**q)
            self.assertEqual(status, 422, q)


if __name__ == "__main__":
    unittest.main()
