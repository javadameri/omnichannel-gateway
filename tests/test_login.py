import json
import os
import tempfile
import unittest

from gateway.adapters.mock import MockAdapter, LOGIN_CODE, PASSWORD, PASSWORD_PHONE
from gateway.asgi import Api, make_asgi
from gateway.errors import ErrorCode, GatewayError
from gateway.models import Capability, Support
from gateway.security import ApiKeys
from gateway.store import Store
from tests.helpers import make, req
from tests.test_http import KEY, call


class LoginFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gw, self.adapter, self.poster, self.clock = make()

    async def asyncTearDown(self):
        await self.gw.stop()

    async def start(self, phone="09121111111", **kw):
        return await self.gw.login_start({"platform": "mock", "phone": phone, **kw})

    async def test_start_returns_a_login_id_and_normalises_the_phone(self):
        resp, status = await self.start()
        self.assertEqual((status, resp["success"], resp["platform"], resp["phone"], resp["state"]),
                         (200, True, "mock", "+989121111111", "awaiting_code"))
        self.assertEqual((resp["expires_in"], resp["hint"]["length"]), (300, 5))
        self.assertGreaterEqual(len(resp["login_id"]), 24)
        self.assertEqual(self.gw.health()["pending_logins"], 1)

    async def test_correct_code_returns_a_session_that_really_works(self):
        resp, _ = await self.start()
        ok, status = await self.gw.login_verify(resp["login_id"], {"code": LOGIN_CODE})
        self.assertEqual((status, ok["success"], ok["status"], ok["platform"]), (200, True, "ok", "mock"))
        self.assertEqual(ok["account"], {"user_id": "u-+989121111111", "phone": "+989121111111"})
        sent, st = await self.gw.send_message(req(session=ok["session"]))
        self.assertEqual((st, sent["status"]), (200, "sent"), "the session the service gave us must be usable")
        self.assertEqual(self.gw.health()["pending_logins"], 0)
        self.assertTrue(self.adapter.logins[0].closed, "the half-open login client is released")

    async def test_a_finished_login_cannot_be_reused(self):
        resp, _ = await self.start()
        await self.gw.login_verify(resp["login_id"], {"code": LOGIN_CODE})
        again, status = await self.gw.login_verify(resp["login_id"], {"code": LOGIN_CODE})
        self.assertEqual((status, again["error"]["code"]), (410, "LOGIN_EXPIRED"))
        self.assertNotIn("session", again)

    async def test_wrong_code_keeps_the_login_open_and_counts_attempts(self):
        resp, _ = await self.start()
        bad, status = await self.gw.login_verify(resp["login_id"], {"code": "00000"})
        self.assertEqual((status, bad["error"]["code"], bad["state"], bad["attempts_left"]), (422, "LOGIN_CODE_INVALID", "awaiting_code", 4))
        self.assertNotIn("session", bad)
        ok, _ = await self.gw.login_verify(resp["login_id"], {"code": LOGIN_CODE})
        self.assertTrue(ok["success"])

    async def test_attempts_run_out_and_the_login_is_destroyed(self):
        resp, _ = await self.start()
        for left in (4, 3, 2, 1):
            bad, _ = await self.gw.login_verify(resp["login_id"], {"code": "x1"})
            self.assertEqual(bad["attempts_left"], left)
        last, _ = await self.gw.login_verify(resp["login_id"], {"code": "x1"})
        self.assertEqual((last["error"]["code"], last["state"]), ("LOGIN_CODE_INVALID", "ended"))
        after, status = await self.gw.login_verify(resp["login_id"], {"code": LOGIN_CODE})
        self.assertEqual((status, after["error"]["code"]), (410, "LOGIN_EXPIRED"), "even the right code is refused now")
        self.assertTrue(self.adapter.logins[0].closed)

    async def test_two_step_password_flow(self):
        resp, _ = await self.start(phone=PASSWORD_PHONE)
        need, status = await self.gw.login_verify(resp["login_id"], {"code": LOGIN_CODE})
        self.assertEqual((status, need["error"]["code"], need["state"]), (422, "PASSWORD_REQUIRED", "awaiting_password"))
        wrong, _ = await self.gw.login_verify(resp["login_id"], {"password": "nope"})
        self.assertEqual((wrong["error"]["code"], wrong["attempts_left"]), ("PASSWORD_INVALID", 4))
        ok, _ = await self.gw.login_verify(resp["login_id"], {"password": PASSWORD})
        self.assertTrue(ok["success"], "once in the password stage the code is no longer needed")

    async def test_code_and_password_in_one_call(self):
        resp, _ = await self.start(phone=PASSWORD_PHONE)
        ok, _ = await self.gw.login_verify(resp["login_id"], {"code": LOGIN_CODE, "password": PASSWORD})
        self.assertTrue(ok["success"])

    async def test_only_one_pending_login_per_platform_and_phone(self):
        first, _ = await self.start()
        dup, status = await self.start(phone="+98 912 111 1111")
        self.assertEqual((status, dup["error"]["code"], dup["login_id"], dup["state"]), (409, "LOGIN_IN_PROGRESS", first["login_id"], "awaiting_code"))
        self.assertEqual(len(self.adapter.logins), 1, "no second one-time code may be requested")
        await self.gw.login_cancel(first["login_id"])
        again, status = await self.start()
        self.assertEqual((status, again["success"]), (200, True))

    async def test_logins_expire(self):
        resp, _ = await self.start()
        self.clock.advance(299)
        bad, _ = await self.gw.login_verify(resp["login_id"], {"code": "1"})
        self.assertEqual(bad["error"]["code"], "LOGIN_CODE_INVALID", "still alive just before the deadline")
        self.clock.advance(2)
        gone, status = await self.gw.login_verify(resp["login_id"], {"code": LOGIN_CODE})
        self.assertEqual((status, gone["error"]["code"]), (410, "LOGIN_EXPIRED"))
        self.assertTrue(self.adapter.logins[0].closed)
        self.assertEqual(self.gw.health()["pending_logins"], 0)

    async def test_the_number_of_pending_logins_is_capped(self):
        self.gw.max_logins = 2
        await self.start("09121111111")
        await self.start("09122222222")
        with self.assertRaises(GatewayError) as cm:
            await self.start("09123333333")
        self.assertEqual((cm.exception.code, cm.exception.retry_after), (ErrorCode.RATE_LIMITED, 30.0))
        self.assertEqual(len(self.adapter.logins), 2, "nothing was requested from the messenger")

    async def test_start_failures_leave_nothing_pending(self):
        self.adapter.login_failures.append(GatewayError(ErrorCode.RATE_LIMITED, "flood", retry_after=77))
        with self.assertRaises(GatewayError) as cm:
            await self.start()
        self.assertEqual((cm.exception.code, cm.exception.retry_after), (ErrorCode.RATE_LIMITED, 77.0))
        self.assertEqual(self.gw.health()["pending_logins"], 0)

    async def test_request_validation(self):
        for body in ({"platform": "mock"}, {"platform": "mock", "phone": "abc"}, {"platform": "nope", "phone": "09121111111"},
                     {"phone": "09121111111"}):
            with self.assertRaises(GatewayError, msg=str(body)) as cm:
                await self.gw.login_start(body)
            self.assertEqual(cm.exception.code, ErrorCode.INVALID_REQUEST)
        resp, _ = await self.start()
        for body in ({}, {"code": ""}, {"code": 123}, {"password": "p" * 300}, {"code": "x" * 40}):
            with self.assertRaises(GatewayError, msg=str(body)) as cm:
                await self.gw.login_verify(resp["login_id"], body)
            self.assertEqual(cm.exception.code, ErrorCode.INVALID_REQUEST)

    async def test_platforms_that_cannot_create_sessions_say_so(self):
        class NoLogin(MockAdapter):
            platform = "nologin"
            capabilities = {**MockAdapter.capabilities, Capability.LOGIN_CODE: Support.UNSUPPORTED}
        self.gw.registry.register(NoLogin())
        with self.assertRaises(GatewayError) as cm:
            await self.gw.login_start({"platform": "nologin", "phone": "09121111111"})
        self.assertEqual(cm.exception.code, ErrorCode.UNSUPPORTED)

    async def test_fatal_errors_end_the_login_and_transient_ones_do_not(self):
        resp, _ = await self.start()
        self.adapter.verify_failures.append(GatewayError(ErrorCode.TRANSIENT, "network"))
        bad, status = await self.gw.login_verify(resp["login_id"], {"code": LOGIN_CODE})
        self.assertEqual((status, bad["error"]["code"], bad["state"]), (503, "TRANSIENT", "awaiting_code"))
        self.adapter.verify_failures.append(GatewayError(ErrorCode.UPSTREAM_REJECTED, "number banned"))
        bad, _ = await self.gw.login_verify(resp["login_id"], {"code": LOGIN_CODE})
        self.assertEqual((bad["error"]["code"], bad["state"]), ("UPSTREAM_REJECTED", "ended"))
        self.assertTrue(self.adapter.logins[0].closed)

    async def test_an_unexpected_crash_never_leaves_a_login_open(self):
        resp, _ = await self.start()
        self.adapter.verify_failures.append(RuntimeError("boom TOPSECRET"))
        with self.assertLogs("gateway.core", level="ERROR"):
            bad, status = await self.gw.login_verify(resp["login_id"], {"code": LOGIN_CODE})
        self.assertEqual((status, bad["error"]["code"], bad["state"]), (500, "INTERNAL", "ended"))
        self.assertNotIn("TOPSECRET", json.dumps(bad))
        self.assertTrue(self.adapter.logins[0].closed)

    async def test_cancel_and_shutdown_release_the_pending_clients(self):
        a, _ = await self.start("09121111111")
        b, _ = await self.start("09122222222")
        self.assertEqual((await self.gw.login_cancel(a["login_id"]))["cancelled"], True)
        self.assertTrue(self.adapter.logins[0].closed)
        with self.assertRaises(GatewayError) as cm:
            await self.gw.login_cancel(a["login_id"])
        self.assertEqual(cm.exception.code, ErrorCode.NOT_FOUND)
        await self.gw.stop()
        self.assertTrue(self.adapter.logins[1].closed, "stop() closes whatever is still pending")

    async def test_concurrent_verifications_of_one_login_are_serialised(self):
        import asyncio
        resp, _ = await self.start()
        results = await asyncio.gather(*[self.gw.login_verify(resp["login_id"], {"code": LOGIN_CODE}) for _ in range(4)])
        self.assertEqual(sum(1 for r, _ in results if r.get("success")), 1, "exactly one verification may succeed")

    async def test_the_manifest_advertises_login(self):
        caps = self.gw.platforms()[0]["capabilities"]
        self.assertEqual((caps["login_code"], caps["login_password"]), ("supported", "supported"))


class SessionNeverReachesTheDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_login_leaves_no_trace_on_disk(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "g.db")
            gw, adapter, poster, _ = make(store=Store(path))
            await gw.start(poll=0.01)
            resp, _ = await gw.login_start({"platform": "mock", "phone": "09121111111"})
            ok, _ = await gw.login_verify(resp["login_id"], {"code": LOGIN_CODE})
            await gw.send_message(req(session=ok["session"], idempotency_key="k"))
            await gw.stop()
            blob = b"".join(open(os.path.join(d, f), "rb").read() for f in os.listdir(d))
            self.assertNotIn(b"tok-login", blob)
            self.assertNotIn(resp["login_id"].encode(), blob)
            self.assertGreater(len(blob), 0)


class LoginHttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gw, self.adapter, self.poster, self.clock = make()
        self.app = make_asgi(lambda: Api(self.gw, ApiKeys([KEY])))

    async def asyncTearDown(self):
        await self.gw.stop()

    async def test_the_whole_flow_over_http(self):
        s, b, h = await call(self.app, "POST", "/v1/sessions/login", {"platform": "mock", "phone": "09121111111"})
        self.assertEqual((s, b["state"]), (200, "awaiting_code"))
        self.assertEqual(h[b"cache-control"], b"no-store")
        lid = b["login_id"]
        s, b, _ = await call(self.app, "POST", "/v1/sessions/login/%s/verify" % lid, {"code": "0"})
        self.assertEqual((s, b["error"]["code"]), (422, "LOGIN_CODE_INVALID"))
        s, b, _ = await call(self.app, "POST", "/v1/sessions/login/%s/verify" % lid, {"code": LOGIN_CODE})
        self.assertEqual((s, b["status"]), (200, "ok"))
        session = b["session"]
        s, b, _ = await call(self.app, "POST", "/v1/messages", req(session=session))
        self.assertEqual((s, b["status"]), (200, "sent"))

    async def test_statuses_and_auth(self):
        s, b, _ = await call(self.app, "POST", "/v1/sessions/login", {"platform": "mock", "phone": "09121111111"}, headers={})
        self.assertEqual(s, 401)
        s, b, _ = await call(self.app, "POST", "/v1/sessions/login", {"platform": "mock", "phone": "abc"})
        self.assertEqual((s, b["error"]["code"]), (422, "INVALID_REQUEST"))
        s, b, _ = await call(self.app, "POST", "/v1/sessions/login", {"platform": "mock", "phone": "09121111111"})
        lid = b["login_id"]
        s, b, _ = await call(self.app, "POST", "/v1/sessions/login", {"platform": "mock", "phone": "09121111111"})
        self.assertEqual((s, b["error"]["code"], b["login_id"]), (409, "LOGIN_IN_PROGRESS", lid))
        self.assertEqual((await call(self.app, "GET", "/v1/sessions/login"))[0], 405)
        self.assertEqual((await call(self.app, "GET", "/v1/sessions/login/%s/verify" % lid))[0], 405)
        s, b, _ = await call(self.app, "DELETE", "/v1/sessions/login/%s" % lid)
        self.assertEqual((s, b["cancelled"]), (200, True))
        s, b, _ = await call(self.app, "DELETE", "/v1/sessions/login/%s" % lid)
        self.assertEqual(s, 404)
        s, b, _ = await call(self.app, "POST", "/v1/sessions/login/nope/verify", {"code": "1"})
        self.assertEqual((s, b["error"]["code"]), (410, "LOGIN_EXPIRED"))

    async def test_password_stage_over_http(self):
        s, b, _ = await call(self.app, "POST", "/v1/sessions/login", {"platform": "mock", "phone": PASSWORD_PHONE})
        lid = b["login_id"]
        s, b, _ = await call(self.app, "POST", "/v1/sessions/login/%s/verify" % lid, {"code": LOGIN_CODE})
        self.assertEqual((s, b["error"]["code"], b["state"]), (422, "PASSWORD_REQUIRED", "awaiting_password"))
        s, b, _ = await call(self.app, "POST", "/v1/sessions/login/%s/verify" % lid, {"password": PASSWORD})
        self.assertEqual((s, b["status"]), (200, "ok"))


if __name__ == "__main__":
    unittest.main()
