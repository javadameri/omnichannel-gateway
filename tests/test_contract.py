"""Contract tests run against EVERY adapter; a new adapter adds one subclass at the bottom."""
import unittest

from gateway.adapters.mock import MockAdapter, UNKNOWN_RECIPIENT
from gateway.errors import ErrorCode, GatewayError
from gateway.models import (Capability, Hooks, ListenerStatus, LoginHandle, Media, MessageType, OutboundMessage,
                            Support, TYPE_TO_CAP)


class AdapterContractMixin:
    def make_adapter(self): raise NotImplementedError
    valid_session = invalid_sessions = recipient = None
    recipient_kind = "phone"        # "chat_id" for adapters that cannot send to a phone number
    login_phone, login_code, login_bad_code = "+989121111111", "12345", "11111"

    def hooks(self):
        self.msgs, self.statuses, self.rotated = [], [], []

        async def m(ev): self.msgs.append(ev)
        async def s(st, d): self.statuses.append((st, d))
        async def r(x): self.rotated.append(x)
        return Hooks(m, s, r)

    def msg(self, mtype):
        kw = dict(type=mtype)
        kw["chat_id" if self.recipient_kind == "chat_id" else "to_phone"] = self.recipient
        if mtype == MessageType.TEXT:
            kw["text"] = "hello"
        elif mtype == MessageType.LOCATION:
            kw.update(latitude=35.7, longitude=51.4)
        else:
            kw["media"] = Media(base64="aGVsbG8=")
        return OutboundMessage(**kw)

    # ------------------------------------------------------------------ login (session creation)
    def _login_adapter(self):
        a = self.make_adapter()
        if a.support_of(Capability.LOGIN_CODE) == Support.UNSUPPORTED:
            self.skipTest("this adapter cannot create sessions")
        return a

    async def test_login_wrong_code_keeps_the_handle_usable_and_the_session_it_yields_is_accepted_by_open(self):
        a = self._login_adapter()
        h = await a.login_start(self.login_phone)
        self.assertIsInstance(h, LoginHandle)
        self.assertEqual((h.stage, type(h.hint)), ("code", dict))
        with self.assertRaises(GatewayError) as cm:
            await a.login_verify(h, self.login_bad_code, None)
        self.assertEqual(cm.exception.code, ErrorCode.LOGIN_CODE_INVALID)
        res = await a.login_verify(h, self.login_code, None)
        self.assertTrue(isinstance(res.session, str) and res.session)
        self.assertTrue(res.identity["user_id"])
        conn = await a.open(res.session, self.hooks())          # the contract: what we hand out, we accept
        self.assertEqual(conn.identity["user_id"], res.identity["user_id"])
        await h.close()

    async def test_login_handles_close_idempotently_and_a_closed_login_cannot_continue(self):
        a = self._login_adapter()
        h = await a.login_start(self.login_phone)
        await h.close()
        await h.close()
        with self.assertRaises(GatewayError) as cm:
            await a.login_verify(h, self.login_code, None)
        self.assertEqual(cm.exception.code, ErrorCode.LOGIN_EXPIRED)

    def test_manifest_complete_and_typed(self):
        a = self.make_adapter()
        self.assertTrue(a.platform and a.adapter_version)
        for cap in Capability:
            self.assertIn(cap, a.capabilities, f"{cap.value} must be declared explicitly")
        self.assertTrue(all(isinstance(v, Support) for v in a.capabilities.values()))

    async def test_invalid_sessions_raise_session_invalid(self):
        a = self.make_adapter()
        for s in self.invalid_sessions:
            with self.assertRaises(GatewayError, msg=s) as cm:
                await a.open(s, self.hooks())
            self.assertEqual(cm.exception.code, ErrorCode.SESSION_INVALID)

    async def test_open_reports_identity_and_connected(self):
        c = await self.make_adapter().open(self.valid_session, self.hooks())
        self.assertIsInstance(c.identity, dict)
        self.assertEqual(self.statuses[-1][0], ListenerStatus.CONNECTED)

    async def test_unsupported_features_raise_unsupported_never_faked(self):
        a = self.make_adapter()
        c = await a.open(self.valid_session, self.hooks())
        seen = 0
        for mtype, cap in TYPE_TO_CAP.items():
            if a.support_of(cap) == Support.UNSUPPORTED:
                seen += 1
                with self.assertRaises(GatewayError) as cm:
                    await c.send(self.msg(mtype))
                self.assertEqual(cm.exception.code, ErrorCode.UNSUPPORTED, mtype)
        self.assertGreaterEqual(seen, 0)

    async def test_text_send_returns_message_id(self):
        c = await self.make_adapter().open(self.valid_session, self.hooks())
        self.assertTrue((await c.send(self.msg(MessageType.TEXT))).message_id)

    async def test_send_on_closed_connection_is_transient_not_sent(self):
        c = await self.make_adapter().open(self.valid_session, self.hooks())
        await c.close()
        with self.assertRaises(GatewayError) as cm:
            await c.send(self.msg(MessageType.TEXT))
        self.assertEqual(cm.exception.code, ErrorCode.TRANSIENT)

    async def test_close_is_idempotent(self):
        c = await self.make_adapter().open(self.valid_session, self.hooks())
        await c.close()
        await c.close()

    async def test_status_details_never_contain_the_session(self):
        await self.make_adapter().open(self.valid_session, self.hooks())
        for _, d in self.statuses:
            self.assertNotIn(self.valid_session, d or "")


class TestMockContract(AdapterContractMixin, unittest.IsolatedAsyncioTestCase):
    valid_session = "mock:+989121111111:tok"
    invalid_sessions = ["", "garbage", "mock:+989121111111:revoked", "other:+98912:x"]
    recipient = "+989352222222"

    def make_adapter(self):
        return MockAdapter()

    async def test_mock_unknown_recipient_maps_to_standard_error(self):
        c = await self.make_adapter().open(self.valid_session, self.hooks())
        m = self.msg(MessageType.TEXT)
        m.to_phone = UNKNOWN_RECIPIENT
        with self.assertRaises(GatewayError) as cm:
            await c.send(m)
        self.assertEqual(cm.exception.code, ErrorCode.RECIPIENT_NOT_FOUND)


if __name__ == "__main__":
    unittest.main()
