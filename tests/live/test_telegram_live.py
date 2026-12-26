"""LIVE tests against real Telegram. Skipped unless the ACCOUNT OWNER explicitly provides a session.

  GATEWAY_LIVE_TELEGRAM_SESSION=<StringSession>  GATEWAY_TELEGRAM_API_ID=...  GATEWAY_TELEGRAM_API_HASH=...
  optional:
    GATEWAY_LIVE_TELEGRAM_PHONE=+98...      send one test message to this number (owner approved!)
    GATEWAY_LIVE_TELEGRAM_INBOUND=1         then, within 90 s, message this account FROM ANOTHER ACCOUNT
  python -m unittest tests.live.test_telegram_live -v

By default messages go only to the account's own "Saved Messages". Run with the TELETHON package installed.
"""
import asyncio
import os
import unittest

from gateway.adapters.telegram import TelegramAdapter, parse_proxy
from gateway.errors import ErrorCode, GatewayError
from gateway.models import Hooks, MessageType, OutboundMessage

SESSION = os.environ.get("GATEWAY_LIVE_TELEGRAM_SESSION")
READY = SESSION and os.environ.get("GATEWAY_TELEGRAM_API_ID") and os.environ.get("GATEWAY_TELEGRAM_API_HASH")


@unittest.skipUnless(READY, "live test: needs an owner-approved session (see module docstring)")
class LiveTelegram(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.msgs, self.statuses, self.rotated = [], [], []

        async def m(ev): self.msgs.append(ev)
        async def s(st, d): self.statuses.append((st, d))
        async def r(x): self.rotated.append(x)

        self.adapter = TelegramAdapter(int(os.environ["GATEWAY_TELEGRAM_API_ID"]),
                                       os.environ["GATEWAY_TELEGRAM_API_HASH"],
                                       proxy=parse_proxy(os.environ.get("GATEWAY_TELEGRAM_PROXY")))
        self.conn = await self.adapter.open(SESSION, Hooks(m, s, r))
        self.addAsyncCleanup(self.conn.close)

    async def test_identity(self):
        self.assertTrue(self.conn.identity["user_id"])

    async def test_send_text_to_saved_messages(self):
        res = await self.conn.send(OutboundMessage(chat_id=self.conn.identity["user_id"],
                                                   text="gateway live test: *not bold* _not italic_"))
        self.assertTrue(res.message_id)

    async def test_send_to_phone_if_owner_approved(self):
        phone = os.environ.get("GATEWAY_LIVE_TELEGRAM_PHONE")
        if not phone:
            self.skipTest("GATEWAY_LIVE_TELEGRAM_PHONE not set")
        res = await self.conn.send(OutboundMessage(to_phone=phone, text="gateway live test"))
        self.assertTrue(res.message_id)

    async def test_unknown_number_is_reported(self):
        with self.assertRaises(GatewayError) as cm:
            await self.conn.send(OutboundMessage(to_phone="+10000000000", text="x"))
        self.assertIn(cm.exception.code, (ErrorCode.RECIPIENT_NOT_FOUND, ErrorCode.UPSTREAM_REJECTED))

    async def test_invalid_session_is_reported(self):
        with self.assertRaises(GatewayError) as cm:
            await self.adapter.open("1" + "A" * 10, Hooks(self.conn.hooks.on_message, self.conn.hooks.on_status,
                                                          self.conn.hooks.on_session_updated))
        self.assertEqual(cm.exception.code, ErrorCode.SESSION_INVALID)

    async def test_inbound_message_from_another_account(self):
        if os.environ.get("GATEWAY_LIVE_TELEGRAM_INBOUND") != "1":
            self.skipTest("GATEWAY_LIVE_TELEGRAM_INBOUND not set")
        print("\n>>> now send a message to this account from ANOTHER Telegram account (90 s) ...")
        for _ in range(90):
            if self.msgs:
                break
            await asyncio.sleep(1)
        self.assertTrue(self.msgs, "no inbound event arrived")
        print(">>> received:", {k: v for k, v in vars(self.msgs[0]).items() if k != "text"})


if __name__ == "__main__":
    unittest.main()
