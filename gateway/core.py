"""Gateway: the three duties and nothing else.
  1. inbound messages from listeners  -> webhook
  2. send a message with a caller-supplied session
  3. every send ends as sent | failed | unknown, never silently lost
No HTTP and no messenger library in this module."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import secrets
from dataclasses import dataclass, field
import logging
import time
import uuid

from .backoff import exponential_backoff
from .errors import ErrorCode, GatewayError, http_status_for
from .hub import Hub
from .recipient import candidates
from .models import Capability, Media, MessageType, OutboundMessage, validate_session
from .store import Store
from .util import iso, normalize_phone
from .webhook import Webhook

log = logging.getLogger("gateway.core")
MAX_SEND_ATTEMPTS = 3          # only for TRANSIENT (nothing was sent)
IDEM_RETENTION = 7 * 86400


@dataclass
class PendingLogin:
    """One login in progress. Lives in memory only; gone after success, cancel, TTL, or restart."""
    id: str
    platform: str
    phone: str
    handle: object
    expires: float
    attempts_left: int
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


# Errors after which the login stays open (the caller may try again); everything else ends it.
_LOGIN_KEEPS_OPEN = {ErrorCode.LOGIN_CODE_INVALID, ErrorCode.PASSWORD_INVALID, ErrorCode.PASSWORD_REQUIRED,
                     ErrorCode.TRANSIENT, ErrorCode.OUTCOME_UNKNOWN}
_LOGIN_COUNTED = {ErrorCode.LOGIN_CODE_INVALID, ErrorCode.PASSWORD_INVALID}


def error_response(err: GatewayError, **extra) -> dict:
    return {"success": False, "status": err.outcome, **extra, "error": err.to_dict()}


class Gateway:
    def __init__(self, store: Store, registry, webhook: Webhook, *, clock=time.time, mono=time.monotonic,
                 send_timeout=30.0, idle_ttl=300.0, retry_sleep=lambda n: exponential_backoff(n, base=0.5, cap=2.0),
                 login_ttl=300.0, max_logins=20, max_code_attempts=5, inbox_retention=30 * 86400):
        self.inbox_retention = inbox_retention          # seconds; 0 = do not store inbound messages
        self.store, self.registry, self.webhook, self.clock = store, registry, webhook, clock
        self.send_timeout, self.retry_sleep = send_timeout, retry_sleep
        self.boot_id = uuid.uuid4().hex
        self.started_at = clock()
        self.hub = Hub(registry, self._emit, clock=mono, wall=clock, idle_ttl=idle_ttl)
        self._inflight: dict[str, asyncio.Future] = {}
        self._tasks: list[asyncio.Task] = []
        self.mono, self.login_ttl, self.max_logins, self.max_code_attempts = mono, login_ttl, max_logins, max_code_attempts
        self._logins: dict[str, PendingLogin] = {}

    def _emit(self, event: dict, *, durable: bool = True, dedup_key: str | None = None) -> None:
        if self.inbox_retention and event["event"].startswith("message."):
            self.store.inbox_insert(dedup_key or event["event_id"], event["ref"],
                                    json.dumps(event, ensure_ascii=False), self.clock())
        self.webhook.publish(event, durable=durable, dedup_key=dedup_key)

    # ------------------------------------------------------------ lifecycle
    async def start(self, poll: float = 0.5) -> None:
        self.store.outbox_recover()
        self.store.send_recover(json.dumps(error_response(
            GatewayError(ErrorCode.OUTCOME_UNKNOWN, "service restarted while this message was being sent"))))
        self._emit({"event": "service.started", "event_id": uuid.uuid4().hex, "boot_id": self.boot_id,
                    "timestamp": iso(self.clock())})
        self._tasks = [asyncio.create_task(self._loop(self.webhook.process_due, poll)),
                       asyncio.create_task(self._loop(self._upkeep, 30.0))]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for login in list(self._logins.values()):
            await self._end_login(login)
        await self.hub.close_all()

    async def _upkeep(self) -> None:
        await self.hub.sweep_idle()
        await self._sweep_logins()
        now = self.clock()
        self.store.purge(now - 7 * 86400, now - IDEM_RETENTION)
        if self.inbox_retention:
            self.store.inbox_purge(now - self.inbox_retention)

    @staticmethod
    async def _loop(fn, interval: float) -> None:
        while True:
            try:
                await fn()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("background loop failed")
            await asyncio.sleep(interval)

    def health(self) -> dict:
        return {"ok": True, "boot_id": self.boot_id, "started_at": iso(self.started_at),
                "webhook_configured": self.webhook.configured, "platforms": self.registry.platforms(),
                "listeners": len(self.hub.list_listeners()), "pending_logins": len(self._logins)}

    def platforms(self) -> list[dict]:
        out = []
        for p in self.registry.platforms():
            a = self.registry.get(p)
            out.append({"platform": p, "adapter_version": a.adapter_version,
                        "capabilities": {c.value: s.value for c, s in a.capabilities.items()}})
        return out

    # ------------------------------------------------------------- sending
    @staticmethod
    def _build(body: dict) -> OutboundMessage:
        try:
            mtype = MessageType(body.get("type", "text"))
        except ValueError as exc:
            raise GatewayError(ErrorCode.INVALID_REQUEST, "unknown message type") from exc
        try:
            media = Media(**body["media"]) if body.get("media") else None
        except TypeError as exc:
            raise GatewayError(ErrorCode.INVALID_REQUEST, "invalid media object") from exc
        loc = body.get("location") or {}
        return OutboundMessage(type=mtype, to_phone=normalize_phone(body["to"]) if body.get("to") else None,
                               chat_id=str(body["chat_id"]) if body.get("chat_id") else None,
                               text=body.get("text"), media=media, latitude=loc.get("latitude"),
                               longitude=loc.get("longitude"),
                               reply_to=str(body["reply_to"]) if body.get("reply_to") else None)

    async def send_message(self, body: dict) -> tuple[dict, int]:
        """Returns (response, http_status). Raises GatewayError only for requests rejected before
        any sending is attempted; everything after that is reported in the response."""
        platform = str(body.get("platform", "")).strip().lower()
        adapter = self.registry.get(platform)
        session = validate_session(body.get("session"))
        options = self._options(body, platform, adapter)     # [(kind, message)], best first
        key = body.get("idempotency_key")
        if key is None:
            return await self._send_safely(platform, session, options)
        if not isinstance(key, str) or not (1 <= len(key) <= 128):
            raise GatewayError(ErrorCode.INVALID_REQUEST, "idempotency_key must be 1-128 characters")
        h = options[0][1].request_hash(platform) if len(options) == 1 else \
            "|".join(m.request_hash(platform) for _, m in options)
        rec = self.store.send_get(key)
        if rec:
            if rec["request_hash"] != h:
                raise GatewayError(ErrorCode.DUPLICATE, "idempotency_key was used with a different request")
            fut = self._inflight.get(key)
            if rec["status"] == "in_progress" and fut is not None:
                return await asyncio.shield(fut)        # same request already running: share its outcome
            if rec["response"]:
                resp = json.loads(rec["response"])
                return resp, 200 if resp["success"] else http_status_for(resp["error"]["code"])
            err = GatewayError(ErrorCode.OUTCOME_UNKNOWN, "a previous attempt did not finish; delivery state unknown")
            return error_response(err), err.http_status
        self.store.send_begin(key, h, self.clock())
        fut = self._inflight[key] = asyncio.get_running_loop().create_future()
        try:
            resp, code = await self._send_safely(platform, session, options)
            stored = {k: v for k, v in resp.items() if k != "session_updated"}   # never persist credentials
            self.store.send_finish(key, resp["status"], json.dumps(stored))
            fut.set_result((resp, code))
            return resp, code
        except BaseException:
            if not fut.done():
                fut.cancel()
            raise
        finally:
            self._inflight.pop(key, None)

    def _options(self, body: dict, platform: str, adapter) -> list:
        recipient = body.get("recipient")
        if recipient is None:
            found = [(None, self._build(body))]
        else:
            if body.get("to") or body.get("chat_id"):
                raise GatewayError(ErrorCode.INVALID_REQUEST, "use either 'recipient' or 'to'/'chat_id'")
            base = self._build(body)
            found = [(kind, dataclasses.replace(base, to_phone=phone, chat_id=chat_id))
                     for kind, phone, chat_id in candidates(recipient, platform, adapter.user_chat_id)]
        options, unsupported = [], None
        for kind, msg in found:
            msg.validate()
            try:
                for cap in msg.required_capabilities():
                    adapter.require(cap)                    # never attempt the impossible
            except GatewayError as err:
                unsupported = err
                continue
            options.append((kind, msg))
        if not options:
            raise unsupported
        return options

    async def _send_safely(self, platform, session, options) -> tuple[dict, int]:
        """Try the next identifier ONLY after RECIPIENT_NOT_FOUND (nothing was delivered).
        All attempts share one deadline; any other outcome is final."""
        deadline = time.monotonic() + self.send_timeout
        tried: list[str] = []
        for i, (kind, msg) in enumerate(options):
            resp, code = await self._send_one(platform, session, msg, deadline)
            if kind is not None:
                tried.append(kind)
                resp.update(recipient_type=kind, tried=list(tried))
            not_found = not resp["success"] and resp["error"]["code"] == ErrorCode.RECIPIENT_NOT_FOUND.value
            if not not_found or i == len(options) - 1:
                return resp, code

    async def _send_one(self, platform, session, msg, deadline) -> tuple[dict, int]:
        try:
            return await self._send_once(platform, session, msg, deadline)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a bug here must not claim "nothing was sent"
            log.exception("unexpected error while sending")
            err = GatewayError(ErrorCode.OUTCOME_UNKNOWN, "internal error while sending; delivery state unknown")
            return error_response(err, platform=platform, recipient=msg.to_phone or msg.chat_id), err.http_status

    async def _attempt(self, platform, session, msg, deadline):
        """One try. Raises GatewayError. TRANSIENT means nothing reached the wire."""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise GatewayError(ErrorCode.TRANSIENT, "deadline reached before the message was sent")
        try:
            entry = await asyncio.wait_for(self.hub.acquire(platform, session), remaining)
        except asyncio.TimeoutError:
            raise GatewayError(ErrorCode.TRANSIENT, "could not connect to the messenger in time")
        conn = entry.conn
        if conn is None:
            raise GatewayError(ErrorCode.TRANSIENT, "connection was lost")
        try:
            res = await asyncio.wait_for(conn.send(msg), max(0.05, deadline - time.monotonic()))
        except asyncio.TimeoutError:
            raise GatewayError(ErrorCode.OUTCOME_UNKNOWN, "no acknowledgement from the messenger before the deadline")
        except GatewayError as err:
            if err.code == ErrorCode.SESSION_INVALID:
                await self.hub.mark_invalid(entry)
            raise
        except Exception:  # noqa: BLE001 - anything unexpected after the write is ambiguous
            log.exception("unexpected failure in %s adapter while sending", platform)
            raise GatewayError(ErrorCode.OUTCOME_UNKNOWN, "unexpected failure while sending")
        return res, entry

    async def _send_once(self, platform: str, session: str, msg: OutboundMessage,
                         deadline: float) -> tuple[dict, int]:
        base = {"platform": platform, "recipient": msg.to_phone or msg.chat_id}
        attempts = 0
        while True:
            attempts += 1
            try:
                res, entry = await self._attempt(platform, session, msg, deadline)
            except GatewayError as err:
                if err.code == ErrorCode.TRANSIENT and attempts < MAX_SEND_ATTEMPTS \
                        and deadline - time.monotonic() > 0.05:
                    await asyncio.sleep(self.retry_sleep(attempts))   # safe: nothing was sent
                    continue
                return error_response(err, **base, attempts=attempts), err.http_status
            out = {"success": True, "status": "sent", **base, "message_id": res.message_id,
                   "chat_id": res.chat_id, "attempts": attempts}
            updated = self.hub.take_session_update(entry)
            if updated:
                out["session_updated"] = updated        # caller must store the new session
            return out, 200

    def get_send(self, key: str) -> tuple[dict, int]:
        rec = self.store.send_get(key)
        if rec is None:
            raise GatewayError(ErrorCode.NOT_FOUND, "no send recorded for this idempotency_key")
        if rec["status"] == "in_progress":
            return {"success": True, "status": "in_progress"}, 202
        resp = json.loads(rec["response"])
        return resp, 200

    # ------------------------------------------------------- session acquisition (login)
    # The service never stores a session: the caller asks for one here, keeps it, and sends it back with
    # every later request. Only the short-lived, half-finished login lives here, in memory.
    async def _end_login(self, login: PendingLogin) -> None:
        self._logins.pop(login.id, None)
        try:
            await login.handle.close()
        except Exception:  # noqa: BLE001
            log.warning("could not close a pending %s login cleanly", login.platform)

    async def _sweep_logins(self) -> int:
        now, n = self.mono(), 0
        for login in [l for l in self._logins.values() if l.expires <= now]:
            await self._end_login(login)
            n += 1
        return n

    @staticmethod
    def _login_state(login: PendingLogin) -> str:
        return "awaiting_password" if login.handle.stage == "password" else "awaiting_code"

    async def login_start(self, body: dict) -> tuple[dict, int]:
        platform = str(body.get("platform", "")).strip().lower()
        adapter = self.registry.get(platform)
        adapter.require(Capability.LOGIN_CODE)
        phone = normalize_phone(body.get("phone"))
        await self._sweep_logins()
        for existing in self._logins.values():
            if existing.platform == platform and existing.phone == phone:
                err = GatewayError(ErrorCode.LOGIN_IN_PROGRESS,
                                   "a login for this number is already pending; verify or cancel it")
                return error_response(err, login_id=existing.id, state=self._login_state(existing),
                                      expires_in=max(0, int(existing.expires - self.mono()))), err.http_status
        if len(self._logins) >= self.max_logins:
            raise GatewayError(ErrorCode.RATE_LIMITED, "too many logins in progress", retry_after=30.0)
        handle = await adapter.login_start(phone)         # may raise: bad number, flood wait, network, ...
        login = PendingLogin(secrets.token_urlsafe(24), platform, phone, handle, self.mono() + self.login_ttl,
                             self.max_code_attempts)
        self._logins[login.id] = login
        return {"success": True, "login_id": login.id, "platform": platform, "phone": phone,
                "state": "awaiting_code", "hint": handle.hint, "expires_in": int(self.login_ttl)}, 200

    async def login_verify(self, login_id: str, body: dict) -> tuple[dict, int]:
        await self._sweep_logins()
        login = self._logins.get(login_id)
        if login is None:
            err = GatewayError(ErrorCode.LOGIN_EXPIRED, "unknown, expired or finished login_id; start again")
            return error_response(err), err.http_status
        code, password = body.get("code"), body.get("password")
        for name, value, limit in (("code", code, 32), ("password", password, 256)):
            if value is not None and (not isinstance(value, str) or not 0 < len(value) <= limit):
                raise GatewayError(ErrorCode.INVALID_REQUEST, "%s must be a non-empty string" % name)
        if code is None and password is None:
            raise GatewayError(ErrorCode.INVALID_REQUEST, "send the one-time code (or the password when asked)")
        adapter = self.registry.get(login.platform)
        async with login.lock:                            # one verification at a time per login
            if login_id not in self._logins:
                err = GatewayError(ErrorCode.LOGIN_EXPIRED, "this login has ended; start again")
                return error_response(err), err.http_status
            try:
                result = await adapter.login_verify(login.handle, code.strip() if code else None, password)
            except GatewayError as err:
                if err.code in _LOGIN_COUNTED:
                    login.attempts_left -= 1
                keep = err.code in _LOGIN_KEEPS_OPEN and login.attempts_left > 0
                extra = {"login_id": login_id}
                if keep:
                    extra.update(state=self._login_state(login), attempts_left=login.attempts_left,
                                 expires_in=max(0, int(login.expires - self.mono())))
                else:
                    await self._end_login(login)
                    extra["state"] = "ended"
                return error_response(err, **extra), err.http_status
            except Exception:  # noqa: BLE001 - never leave a half-open login behind
                log.exception("unexpected error while verifying a %s login", login.platform)
                await self._end_login(login)
                err = GatewayError(ErrorCode.INTERNAL, "internal error during login")
                return error_response(err, login_id=login_id, state="ended"), err.http_status
            await self._end_login(login)
        return {"success": True, "status": "ok", "platform": login.platform, "session": result.session,
                "account": result.identity}, 200

    async def login_cancel(self, login_id: str) -> dict:
        login = self._logins.get(login_id)
        if login is None:
            raise GatewayError(ErrorCode.NOT_FOUND, "no such pending login")
        await self._end_login(login)
        return {"success": True, "login_id": login_id, "cancelled": True}

    # ------------------------------------------------------------ listeners
    async def put_listener(self, ref: str, platform: str, session: str) -> dict:
        if not self.webhook.configured and not self.inbox_retention:
            raise GatewayError(ErrorCode.WEBHOOK_NOT_CONFIGURED,
                               "set GATEWAY_WEBHOOK_URL or enable the inbox to receive messages")
        platform = str(platform or "").strip().lower()
        return await self.hub.add_listener(ref, platform, validate_session(session))

    async def delete_listener(self, ref: str) -> None:
        await self.hub.remove_listener(ref)

    def list_listeners(self) -> list[dict]:
        return self.hub.list_listeners()

    # ---------------------------------------------------------------- inbox
    def messages(self, ref: str, after: int = 0, limit: int = 100) -> dict:
        if not 0 <= after < 2 ** 63 or limit < 1:
            raise GatewayError(ErrorCode.INVALID_REQUEST, "after must be >= 0 and limit >= 1")
        limit = min(limit, 500)
        rows = self.store.inbox_list(ref, after, limit + 1)
        page = rows[:limit]
        out = {"success": True, "ref": ref, "messages": [{"seq": r["id"], **json.loads(r["body"])} for r in page],
               "next_after": page[-1]["id"] if page else after, "has_more": len(rows) > limit}
        rotated = self.hub.rotated_session(ref)
        if rotated:
            out["session_updated"] = rotated            # caller must store the new session
        return out

    # -------------------------------------------------------------- webhook
    def deliveries(self, status: str | None = None, limit: int = 100) -> list[dict]:
        return [{"id": r["id"], "event_id": r["event_id"], "type": r["type"], "status": r["status"],
                 "attempts": r["attempts"], "last_status_code": r["last_status_code"],
                 "last_error": r["last_error"], "created_at": iso(r["created_at"])}
                for r in self.store.outbox_list(status, min(limit, 500))]

    def replay_failed(self) -> int:
        return self.store.outbox_replay_failed(self.clock())
