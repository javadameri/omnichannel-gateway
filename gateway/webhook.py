"""Single webhook target. Durable outbox (SQLite) for messages/status; memory-only retry for
session.updated so a credential never touches the disk."""
from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.error
import urllib.request

from . import __version__
from . import __version__
from .backoff import exponential_backoff
from .security import sign_webhook

log = logging.getLogger("gateway.webhook")
RETRYABLE_STATUS = {408, 425, 429}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):   # never follow redirects with a signed payload
        return None


class UrllibPoster:
    """Stdlib HTTP client run in a thread; no third-party dependency."""

    async def __call__(self, url: str, headers: dict, body: bytes, timeout: float) -> int:
        return await asyncio.to_thread(self._post, url, headers, body, timeout)

    @staticmethod
    def _post(url, headers, body, timeout) -> int:
        opener = urllib.request.build_opener(_NoRedirect)
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with opener.open(req, timeout=timeout) as resp:
                return resp.status
        except urllib.error.HTTPError as err:   # 3xx/4xx/5xx
            return err.code


class Webhook:
    def __init__(self, store, url: str | None, secret: str | None, poster, *, timeout=10.0, max_attempts=12,
                 volatile_attempts=5, clock=time.time, backoff=None):
        self.store, self.url, self.secret, self.poster = store, url, secret, poster
        self.timeout, self.max_attempts, self.volatile_attempts, self.clock = timeout, max_attempts, volatile_attempts, clock
        self.backoff = backoff or (lambda n: exponential_backoff(n, base=5.0, cap=900.0))
        self._volatile: list[dict] = []

    @property
    def configured(self) -> bool:
        return bool(self.url)

    def publish(self, event: dict, *, durable: bool = True, dedup_key: str | None = None) -> bool:
        if not self.configured:
            return False
        body = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        if durable:
            return self.store.outbox_insert(dedup_key or event["event_id"], event["event_id"], event["event"],
                                            body, self.clock())
        self._volatile.append({"event_id": event["event_id"], "type": event["event"], "body": body,
                               "attempts": 0, "next": self.clock()})
        return True

    async def _post(self, etype: str, event_id: str, delivery_id: str, body: str):
        ts = int(self.clock())
        raw = body.encode()
        headers = {"Content-Type": "application/json", "User-Agent": f"omnichannel-gateway/{__version__}",
                   "X-Gateway-Event": etype, "X-Gateway-Event-Id": event_id, "X-Gateway-Delivery-Id": delivery_id,
                   "X-Gateway-Timestamp": str(ts), "X-Gateway-Signature": sign_webhook(self.secret, ts, raw)}
        try:
            return await self.poster(self.url, headers, raw, self.timeout), None
        except Exception as exc:  # noqa: BLE001
            return None, type(exc).__name__   # class name only: exception text may contain the URL

    @staticmethod
    def _classify(status, error):
        if status is not None and 200 <= status < 300:
            return "ok"
        if error is not None or status >= 500 or status in RETRYABLE_STATUS:
            return "retry"
        return "fail"

    async def process_due(self) -> int:
        if not self.configured:
            return 0
        rows = self.store.outbox_claim_due(self.clock())
        for r in rows:
            attempts = r["attempts"] + 1
            status, error = await self._post(r["type"], r["event_id"], str(r["id"]), r["body"])
            verdict = self._classify(status, error)
            err = error or (f"HTTP {status}" if verdict != "ok" else None)
            if verdict == "ok":
                self.store.outbox_update(r["id"], status="delivered", attempts=attempts, last_status_code=status,
                                         last_error=None, delivered_at=self.clock())
            elif verdict == "retry" and attempts < self.max_attempts:
                self.store.outbox_update(r["id"], status="pending", attempts=attempts, last_status_code=status,
                                         last_error=err, next_attempt_at=self.clock() + self.backoff(attempts))
            else:
                self.store.outbox_update(r["id"], status="failed", attempts=attempts, last_status_code=status,
                                         last_error=err)
                log.warning("webhook event %s failed permanently: %s", r["event_id"], err)
        n = len(rows)
        now = self.clock()
        for v in [v for v in self._volatile if v["next"] <= now]:
            v["attempts"] += 1
            status, error = await self._post(v["type"], v["event_id"], "volatile", v["body"])
            verdict = self._classify(status, error)
            if verdict == "ok" or verdict == "fail" or v["attempts"] >= self.volatile_attempts:
                self._volatile.remove(v)
            else:
                v["next"] = self.clock() + self.backoff(v["attempts"])
            n += 1
        return n
