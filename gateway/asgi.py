"""HTTP layer: a plain ASGI app (no web framework). All logic lives in Api/Gateway."""
from __future__ import annotations

import json
import logging
from urllib.parse import parse_qs, unquote

from .adapters.registry import AdapterRegistry
from .config import Settings
from .core import Gateway
from .errors import ErrorCode, GatewayError
from .security import ApiKeys, RedactingFilter
from .store import Store
from .webhook import UrllibPoster, Webhook

log = logging.getLogger("gateway.http")
MAX_BODY = 16 * 1024 * 1024


def _err(err: GatewayError) -> tuple[int, dict]:
    return err.http_status, {"success": False, "status": err.outcome, "error": err.to_dict()}


class Api:
    def __init__(self, gw: Gateway, keys: ApiKeys):
        self.gw, self.keys = gw, keys

    async def handle(self, method: str, path: str, query: dict, raw_body: bytes, api_key: str | None):
        try:
            if path == "/healthz":
                return self._only(method, "GET") or (200, self.gw.health())
            if not self.keys.check(api_key):
                raise GatewayError(ErrorCode.UNAUTHORIZED, "missing or invalid API key")
            return await self._route(method, path, query, raw_body)
        except GatewayError as err:
            return _err(err)
        except Exception:  # noqa: BLE001
            log.exception("unhandled error")           # never logs the request body
            return _err(GatewayError(ErrorCode.INTERNAL, "internal error"))

    @staticmethod
    def _only(method, *allowed):
        if method not in allowed:
            return 405, {"success": False, "status": "failed",
                         "error": {"code": "METHOD_NOT_ALLOWED", "message": f"allowed: {', '.join(allowed)}"}}

    @staticmethod
    def _json(raw: bytes) -> dict:
        try:
            body = json.loads(raw.decode() or "null")
        except (ValueError, UnicodeDecodeError):
            raise GatewayError(ErrorCode.INVALID_REQUEST, "body must be valid JSON") from None
        if not isinstance(body, dict):
            raise GatewayError(ErrorCode.INVALID_REQUEST, "body must be a JSON object")
        return body

    async def _route(self, method, path, query, raw):
        gw = self.gw
        parts = [unquote(p) for p in path.strip("/").split("/")]
        if parts == ["v1", "platforms"]:
            return self._only(method, "GET") or (200, {"success": True, "platforms": gw.platforms()})
        if parts == ["v1", "messages"]:
            if (bad := self._only(method, "POST")):
                return bad
            resp, status = await gw.send_message(self._json(raw))
            return status, resp
        if len(parts) == 3 and parts[:2] == ["v1", "messages"]:
            if (bad := self._only(method, "GET")):
                return bad
            resp, status = gw.get_send(parts[2])
            return status, resp
        if parts == ["v1", "sessions", "login"]:
            if (bad := self._only(method, "POST")):
                return bad
            resp, status = await gw.login_start(self._json(raw))
            return status, resp
        if len(parts) == 5 and parts[:3] == ["v1", "sessions", "login"] and parts[4] == "verify":
            if (bad := self._only(method, "POST")):
                return bad
            resp, status = await gw.login_verify(parts[3], self._json(raw))
            return status, resp
        if len(parts) == 4 and parts[:3] == ["v1", "sessions", "login"]:
            if (bad := self._only(method, "DELETE")):
                return bad
            return 200, await gw.login_cancel(parts[3])
        if parts == ["v1", "listeners"]:
            return self._only(method, "GET") or (200, {"success": True, "listeners": gw.list_listeners()})
        if len(parts) == 3 and parts[:2] == ["v1", "listeners"]:
            ref = parts[2]
            if method == "PUT":
                b = self._json(raw)
                info = await gw.put_listener(ref, b.get("platform"), b.get("session"))
                return 200, {"success": True, **info}
            if method == "DELETE":
                await gw.delete_listener(ref)
                return 200, {"success": True, "ref": ref, "removed": True}
            return self._only(method, "PUT", "DELETE")
        if len(parts) == 4 and parts[:2] == ["v1", "listeners"] and parts[3] == "messages":
            if (bad := self._only(method, "GET")):
                return bad
            try:
                after = int(query.get("after", ["0"])[0])
                limit = int(query.get("limit", ["100"])[0])
            except ValueError:
                raise GatewayError(ErrorCode.INVALID_REQUEST, "after and limit must be integers") from None
            return 200, gw.messages(parts[2], after, limit)
        if parts == ["v1", "webhook", "deliveries"]:
            if (bad := self._only(method, "GET")):
                return bad
            try:
                limit = int(query.get("limit", ["100"])[0])
            except ValueError:
                raise GatewayError(ErrorCode.INVALID_REQUEST, "limit must be an integer") from None
            return 200, {"success": True, "deliveries": gw.deliveries((query.get("status") or [None])[0], limit)}
        if parts == ["v1", "webhook", "replay"]:
            if (bad := self._only(method, "POST")):
                return bad
            return 200, {"success": True, "requeued": gw.replay_failed()}
        raise GatewayError(ErrorCode.NOT_FOUND, "no such endpoint")


def _header(scope, name: bytes) -> str | None:
    for k, v in scope["headers"]:
        if k == name:
            return v.decode("latin-1")
    return None


def make_asgi(get_api):
    """`get_api()` returns the Api once startup finished."""

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            return await _lifespan(get_api, receive, send)
        if scope["type"] != "http":
            return
        raw, size = [], 0
        while True:
            msg = await receive()
            chunk = msg.get("body", b"")
            size += len(chunk)
            if size > MAX_BODY:
                return await _respond(send, 413, {"success": False, "status": "failed",
                                                  "error": {"code": "INVALID_REQUEST", "message": "body too large"}})
            raw.append(chunk)
            if not msg.get("more_body"):
                break
        key = _header(scope, b"x-api-key")
        auth = _header(scope, b"authorization")
        if not key and auth and auth.lower().startswith("bearer "):
            key = auth[7:].strip()
        api = get_api()
        if api is None:
            return await _respond(send, 503, {"success": False, "status": "failed",
                                              "error": {"code": "TRANSIENT", "message": "starting up"}})
        status, body = await api.handle(scope["method"], scope["path"],
                                        parse_qs(scope.get("query_string", b"").decode()), b"".join(raw), key)
        await _respond(send, status, body)

    return app


async def _respond(send, status: int, body: dict):
    data = json.dumps(body, ensure_ascii=False).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json; charset=utf-8"),
                            (b"content-length", str(len(data)).encode()), (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": data})


async def _lifespan(get_api, receive, send):
    while True:
        msg = await receive()
        if msg["type"] == "lifespan.startup":
            try:
                await get_api.startup()
                await send({"type": "lifespan.startup.complete"})
            except Exception as exc:  # noqa: BLE001
                await send({"type": "lifespan.startup.failed", "message": str(exc)})
                return
        elif msg["type"] == "lifespan.shutdown":
            await get_api.shutdown()
            await send({"type": "lifespan.shutdown.complete"})
            return


class _Runtime:
    """Builds everything from the environment at startup."""

    def __init__(self):
        self.api: Api | None = None
        self.gw: Gateway | None = None

    def __call__(self):
        return self.api

    async def startup(self):
        s = Settings.from_env()
        logging.basicConfig(level=s.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
        for h in logging.getLogger().handlers:
            h.addFilter(RedactingFilter())
        registry = AdapterRegistry()
        registry.load_modules(s.adapter_modules)
        if not registry.platforms():
            raise RuntimeError("no adapters enabled: set GATEWAY_ADAPTER_MODULES")
        store = Store(s.db_path)
        webhook = Webhook(store, s.webhook_url, s.webhook_secret, UrllibPoster())
        self.gw = Gateway(store, registry, webhook, send_timeout=s.send_timeout, idle_ttl=s.idle_ttl,
                          inbox_retention=s.inbox_retention_days * 86400)
        self.api = Api(self.gw, ApiKeys(s.api_keys))
        await self.gw.start()

    async def shutdown(self):
        if self.gw:
            await self.gw.stop()


def create_app():
    return make_asgi(_Runtime())
