import asyncio
import hashlib
import hmac
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from gateway.asgi import Api, create_app, make_asgi
from gateway.errors import ErrorCode, GatewayError
from gateway.security import ApiKeys, generate_api_key
from gateway.webhook import UrllibPoster, Webhook
from gateway.core import Gateway
from gateway.adapters.mock import MockAdapter
from gateway.adapters.registry import AdapterRegistry
from gateway.store import Store
from tests.helpers import SESSION, make, req, settle

KEY = generate_api_key()


async def call(app, method, path, body=None, headers=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
    path, _, qs = path.partition("?")
    scope = {"type": "http", "method": method, "path": path, "query_string": qs.encode(),
             "headers": [(k.lower().encode(), v.encode()) for k, v in (headers if headers is not None else {"X-API-Key": KEY}).items()]}
    sent, done = [], False

    async def receive():
        return {"type": "http.request", "body": data, "more_body": False}

    async def send(m):
        sent.append(m)

    await app(scope, receive, send)
    status = sent[0]["status"]
    return status, json.loads(sent[1]["body"].decode()), dict(sent[0]["headers"])


class HttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gw, self.adapter, self.poster, self.clock = make(send_timeout=0.3)
        await self.gw.start(poll=0.01)
        self.app = make_asgi(lambda: Api(self.gw, ApiKeys([KEY])))

    async def asyncTearDown(self):
        await self.gw.stop()

    async def test_health_is_open_everything_else_needs_a_key(self):
        s, b, _ = await call(self.app, "GET", "/healthz", headers={})
        self.assertEqual((s, b["ok"]), (200, True))
        for hdr in ({}, {"X-API-Key": "gw_wrong_key_wrong_key_wrong"}, {"Authorization": "Basic abc"}):
            s, b, _ = await call(self.app, "GET", "/v1/platforms", headers=hdr)
            self.assertEqual((s, b["error"]["code"]), (401, "UNAUTHORIZED"))
        for hdr in ({"X-API-Key": KEY}, {"Authorization": f"Bearer {KEY}"}):
            s, b, _ = await call(self.app, "GET", "/v1/platforms", headers=hdr)
            self.assertEqual(s, 200)

    async def test_send_documented_request(self):
        s, b, h = await call(self.app, "POST", "/v1/messages", req())
        self.assertEqual((s, b["success"], b["status"], b["platform"]), (200, True, "sent", "mock"))
        self.assertTrue(b["message_id"])
        self.assertIn(b"application/json", h[b"content-type"])
        self.assertEqual(h[b"cache-control"], b"no-store")

    async def test_failure_shapes_and_status_codes(self):
        cases = [(req(session="garbage"), 422, "failed", "SESSION_INVALID"),
                 (req(session=None), 422, "failed", "SESSION_INVALID"),
                 (req(type="video", media={"base64": "aGk="}), 501, "failed", "UNSUPPORTED"),
                 (req(to="abc"), 422, "failed", "INVALID_REQUEST"),
                 (req(platform="nope"), 422, "failed", "INVALID_REQUEST"),
                 (req(to="09000000000"), 404, "failed", "RECIPIENT_NOT_FOUND")]
        for body, st, outcome, code in cases:
            s, b, _ = await call(self.app, "POST", "/v1/messages", body)
            self.assertEqual((s, b["success"], b["status"], b["error"]["code"]), (st, False, outcome, code), body)

    async def test_unknown_outcome_is_504_with_status_unknown(self):
        await call(self.app, "POST", "/v1/messages", req())
        self.adapter.hang_next()
        s, b, _ = await call(self.app, "POST", "/v1/messages", req())
        self.assertEqual((s, b["status"], b["error"]["code"]), (504, "unknown", "OUTCOME_UNKNOWN"))

    async def test_bad_json_routes_and_methods(self):
        for raw in (b"{not json", b"[]", b'"x"', b""):
            s, b, _ = await call(self.app, "POST", "/v1/messages", raw=raw)
            self.assertEqual((s, b["error"]["code"]), (422, "INVALID_REQUEST"), raw)
        self.assertEqual((await call(self.app, "GET", "/nope"))[0], 404)
        self.assertEqual((await call(self.app, "GET", "/v1/messages"))[0], 405)
        self.assertEqual((await call(self.app, "POST", "/v1/platforms"))[0], 405)
        self.assertEqual((await call(self.app, "PATCH", "/v1/listeners/a"))[0], 405)

    async def test_idempotent_send_and_lookup(self):
        await call(self.app, "POST", "/v1/messages", req(idempotency_key="o-1"))
        s, b, _ = await call(self.app, "GET", "/v1/messages/o-1")
        self.assertEqual((s, b["status"]), (200, "sent"))
        s, b, _ = await call(self.app, "GET", "/v1/messages/missing")
        self.assertEqual(s, 404)
        s, b, _ = await call(self.app, "POST", "/v1/messages", req(idempotency_key="o-1", text="different"))
        self.assertEqual((s, b["error"]["code"]), (409, "DUPLICATE"))

    async def test_listener_lifecycle_over_http(self):
        s, b, _ = await call(self.app, "PUT", "/v1/listeners/shop", {"platform": "mock", "session": SESSION})
        self.assertEqual((s, b["status"], b["ref"]), (200, "connected", "shop"))
        s, b, _ = await call(self.app, "GET", "/v1/listeners")
        self.assertEqual([x["ref"] for x in b["listeners"]], ["shop"])
        self.assertNotIn("session", json.dumps(b))
        s, b, _ = await call(self.app, "PUT", "/v1/listeners/bad", {"platform": "mock", "session": "garbage"})
        self.assertEqual((s, b["error"]["code"]), (422, "SESSION_INVALID"))
        s, b, _ = await call(self.app, "DELETE", "/v1/listeners/shop")
        self.assertEqual((s, b["removed"]), (200, True))
        s, b, _ = await call(self.app, "DELETE", "/v1/listeners/shop")
        self.assertEqual(s, 404)

    async def test_deliveries_and_replay(self):
        await call(self.app, "PUT", "/v1/listeners/shop", {"platform": "mock", "session": SESSION})
        await settle(0.1)                                   # let service.started / listener.status drain
        self.poster.plan = [400]                            # the next delivery attempt is rejected for good
        await self.adapter.connections[0].incoming(text="hi")
        await settle(0.1)
        s, b, _ = await call(self.app, "GET", "/v1/webhook/deliveries?status=failed")
        self.assertEqual(s, 200)
        self.assertEqual([d["type"] for d in b["deliveries"]], ["message.received"])
        s, b, _ = await call(self.app, "POST", "/v1/webhook/replay")
        self.assertEqual((s, b["requeued"]), (200, 1))
        await settle(0.1)
        s, b, _ = await call(self.app, "GET", "/v1/webhook/deliveries?status=failed")
        self.assertEqual(b["deliveries"], [], "replayed event was delivered")
        s, b, _ = await call(self.app, "GET", "/v1/webhook/deliveries?limit=abc")
        self.assertEqual(s, 422)

    async def test_oversized_body_rejected(self):
        s, b, _ = await call(self.app, "POST", "/v1/messages", raw=b"x" * (16 * 1024 * 1024 + 1))
        self.assertEqual(s, 413)

    async def test_unexpected_error_is_generic_and_leaks_nothing(self):
        async def boom(body):
            raise RuntimeError("leak: mock:+98912:TOPSECRET")
        self.gw.send_message = boom
        with self.assertLogs("gateway.http", level="ERROR"):
            s, b, _ = await call(self.app, "POST", "/v1/messages", req())
        self.assertEqual((s, b["error"]["code"]), (500, "INTERNAL"))
        self.assertNotIn("TOPSECRET", json.dumps(b))


class NoWebhookTests(unittest.IsolatedAsyncioTestCase):
    async def test_listener_requires_webhook_config(self):
        gw, *_ = make(webhook=False)
        gw.inbox_retention = 0
        app = make_asgi(lambda: Api(gw, ApiKeys([KEY])))
        s, b, _ = await call(app, "PUT", "/v1/listeners/a", {"platform": "mock", "session": SESSION})
        self.assertEqual((s, b["error"]["code"]), (409, "WEBHOOK_NOT_CONFIGURED"))
        s, b, _ = await call(app, "POST", "/v1/messages", req())
        self.assertEqual(s, 200, "sending works without any webhook")


class Receiver:
    """A real HTTP server on localhost that verifies the signature exactly as Yii2/PHP would."""

    def __init__(self, secret, statuses=None, fail_first=None):
        self.received, self.secret, self.statuses = [], secret, statuses or []
        self.fail_first, self._failed = fail_first, False
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                ts = self.headers["X-Gateway-Timestamp"]
                expected = "sha256=" + hmac.new(outer.secret.encode(), f"{ts}.".encode() + body,
                                                hashlib.sha256).hexdigest()
                ok = hmac.compare_digest(expected, self.headers["X-Gateway-Signature"])
                outer.received.append((self.path, json.loads(body), ok, dict(self.headers)))
                code = outer.statuses.pop(0) if outer.statuses else 200
                if outer.fail_first and not outer._failed and json.loads(body)["event"] == outer.fail_first:
                    outer._failed, code = True, 503
                self.send_response(code)
                if code in (301, 302):
                    self.send_header("Location", "http://127.0.0.1:1/x")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}/incoming"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class RealHttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_poster_returns_status_and_never_follows_redirects(self):
        r = Receiver("x" * 20, statuses=[200, 500, 302, 404])
        try:
            p = UrllibPoster()
            codes = [await p(r.url, {"Content-Type": "application/json", "X-Gateway-Timestamp": "1",
                                     "X-Gateway-Signature": "sha256=00"}, b"{}", 2) for _ in range(4)]
            self.assertEqual(codes, [200, 500, 302, 404])
            self.assertEqual(len(r.received), 4, "a redirect must not trigger a second request")
        finally:
            r.close()

    async def test_connection_refused_raises(self):
        with self.assertRaises(Exception):
            await UrllibPoster()("http://127.0.0.1:1/x", {}, b"{}", 1)

    async def test_end_to_end_inbound_message_to_a_real_receiver_with_valid_signature(self):
        secret = "e2e-secret-0123456789"
        r = Receiver(secret, fail_first="message.received")   # first attempt gets 503: retry must deliver
        try:
            store, reg = Store(), AdapterRegistry()
            adapter = MockAdapter()
            reg.register(adapter)
            wh = Webhook(store, r.url, secret, UrllibPoster(), backoff=lambda n: 0.05)
            gw = Gateway(store, reg, wh)
            await gw.start(poll=0.02)
            await gw.put_listener("crm-1", "mock", SESSION)
            await adapter.connections[0].incoming(text="سلام", sender_user_id="7", message_id="m1")
            for _ in range(60):
                if sum(x[1]["event"] == "message.received" for x in r.received) >= 2:
                    break
                await asyncio.sleep(0.05)
            await gw.stop()
            msgs = [x for x in r.received if x[1]["event"] == "message.received"]
            self.assertEqual(len(msgs), 2, "first attempt got 503, the retry succeeded")
            self.assertTrue(all(x[2] for x in r.received), "every delivery carried a valid HMAC signature")
            self.assertEqual(msgs[0][1]["event_id"], msgs[1][1]["event_id"], "retry keeps the same event id")
            self.assertEqual(msgs[1][1]["message"]["text"], "سلام")
            self.assertEqual(msgs[1][3]["X-Gateway-Event"], "message.received")
        finally:
            r.close()


class LifespanTests(unittest.IsolatedAsyncioTestCase):
    async def run_lifespan(self, env):
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            app = create_app()
            q = asyncio.Queue()
            out = []

            async def receive():
                return await q.get()

            async def send(m):
                out.append(m["type"])

            await q.put({"type": "lifespan.startup"})
            task = asyncio.create_task(app({"type": "lifespan"}, receive, send))
            await asyncio.sleep(0.1)
            status, body, _ = (None, None, None)
            if "lifespan.startup.complete" in out:
                status, body, _ = await call(app, "POST", "/v1/messages", req(), headers={"X-API-Key": env["GATEWAY_API_KEYS"]})
                await q.put({"type": "lifespan.shutdown"})
            await asyncio.wait_for(task, 2)
            return out, status, body
        finally:
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    async def test_boots_from_environment_and_serves(self):
        with tempfile.TemporaryDirectory() as d:
            out, status, body = await self.run_lifespan({"GATEWAY_API_KEYS": KEY, "GATEWAY_ENABLE_MOCK": "1",
                                                         "GATEWAY_DB_PATH": os.path.join(d, "g.db")})
        self.assertEqual(out, ["lifespan.startup.complete", "lifespan.shutdown.complete"])
        self.assertEqual((status, body["status"]), (200, "sent"))

    async def test_refuses_to_start_without_api_key_or_adapters(self):
        with tempfile.TemporaryDirectory() as d:
            for env in ({"GATEWAY_API_KEYS": "", "GATEWAY_ENABLE_MOCK": "1", "GATEWAY_DB_PATH": d + "/a.db"},
                        {"GATEWAY_API_KEYS": KEY, "GATEWAY_ENABLE_MOCK": "0", "GATEWAY_ADAPTER_MODULES": "",
                         "GATEWAY_DB_PATH": d + "/b.db"},
                        {"GATEWAY_API_KEYS": KEY, "GATEWAY_ENABLE_MOCK": "1", "GATEWAY_WEBHOOK_URL": "https://x.example.com",
                         "GATEWAY_WEBHOOK_SECRET": "short", "GATEWAY_DB_PATH": d + "/c.db"}):
                out, *_ = await self.run_lifespan(env)
                self.assertEqual(out, ["lifespan.startup.failed"], env)


if __name__ == "__main__":
    unittest.main()
