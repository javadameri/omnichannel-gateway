"""LIVE tests against real Eitaa. Skipped unless the ACCOUNT OWNER explicitly provides a session.

  GATEWAY_LIVE_EITAA_SESSION='eitaa1:...'   (from tools/make_eitaa_session.py; use a TEST account)
  optional:  GATEWAY_LIVE_EITAA_CHAT=user:123   send one test message to this chat (owner approved)
             GATEWAY_LIVE_EITAA_INBOUND=1       then, within 120 s, message this account FROM ANOTHER ACCOUNT
  python -m unittest tests.live.test_eitaa_live -v        (needs fnceitaa installed, Python >= 3.10)

By default messages go only to the account's own "self" chat.
"""
import asyncio
import os
import unittest

from gateway.errors import ErrorCode, GatewayError
from gateway.models import Hooks, OutboundMessage

SESSION = os.environ.get("GATEWAY_LIVE_EITAA_SESSION")


@unittest.skipUnless(SESSION, "live test: needs an owner-approved Eitaa session (see module docstring)")
class LiveEitaa(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from gateway.adapters.eitaa import EitaaAdapter
        self.msgs, self.statuses, self.rotated = [], [], []

        async def m(ev): self.msgs.append(ev)
        async def s(st, d): self.statuses.append((st, d))
        async def r(x): self.rotated.append(x)

        self.adapter = EitaaAdapter(poll_interval=2.0)
        self.conn = await self.adapter.open(SESSION, Hooks(m, s, r))
        self.addAsyncCleanup(self.conn.close)

    async def test_identity(self):
        self.assertTrue(self.conn.identity["user_id"])

    async def test_send_text_to_self(self):
        res = await self.conn.send(OutboundMessage(chat_id="self", text="gateway live test: *plain* text"))
        self.assertTrue(res.message_id)

    async def test_send_to_an_approved_chat(self):
        chat = os.environ.get("GATEWAY_LIVE_EITAA_CHAT")
        if not chat:
            self.skipTest("GATEWAY_LIVE_EITAA_CHAT not set")
        self.assertTrue((await self.conn.send(OutboundMessage(chat_id=chat, text="gateway live test"))).message_id)

    async def test_unknown_chat_is_reported(self):
        with self.assertRaises(GatewayError) as cm:
            await self.conn.send(OutboundMessage(chat_id="user:999999999999", text="x"))
        self.assertIn(cm.exception.code, (ErrorCode.RECIPIENT_NOT_FOUND, ErrorCode.UPSTREAM_REJECTED))

    async def test_a_damaged_token_is_reported_as_an_invalid_session(self):
        from gateway.adapters.eitaa import session_to_string, string_to_session
        data = string_to_session(SESSION)
        data["token"] = data["token"][:-3] + "xyz"
        with self.assertRaises(GatewayError) as cm:
            await self.adapter.open(session_to_string(data), Hooks(self.conn.hooks.on_message, self.conn.hooks.on_status,
                                                                    self.conn.hooks.on_session_updated))
        self.assertEqual(cm.exception.code, ErrorCode.SESSION_INVALID)

    async def test_inbound_message_from_another_account(self):
        if os.environ.get("GATEWAY_LIVE_EITAA_INBOUND") != "1":
            self.skipTest("GATEWAY_LIVE_EITAA_INBOUND not set")
        await self.conn.set_listening(True)
        print("\n>>> now send a message to this account from ANOTHER Eitaa account (120 s) ...")
        for _ in range(120):
            if self.msgs:
                break
            await asyncio.sleep(1)
        self.assertTrue(self.msgs, "no inbound event arrived")
        print(">>> received:", {k: v for k, v in vars(self.msgs[0]).items() if k != "text"})


if __name__ == "__main__":
    unittest.main()
