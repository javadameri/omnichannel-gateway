from __future__ import annotations

import asyncio

from gateway.adapters.mock import MockAdapter
from gateway.adapters.registry import AdapterRegistry
from gateway.core import Gateway
from gateway.store import Store
from gateway.webhook import Webhook

SESSION = "mock:+989121111111:tok1"
SESSION_B = "mock:+989122222222:tok2"
SECRET = "s" * 20


class Clock:
    def __init__(self, t=1_700_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class FakePoster:
    def __init__(self):
        self.calls, self.plan = [], []

    async def __call__(self, url, headers, body, timeout):
        self.calls.append({"url": url, "headers": headers, "body": body})
        step = self.plan.pop(0) if self.plan else 200
        if isinstance(step, Exception):
            raise step
        return step

    def events(self, etype=None):
        import json
        evs = [json.loads(c["body"]) for c in self.calls]
        return [e for e in evs if etype is None or e["event"] == etype]


def make(store=None, webhook=True, send_timeout=2.0, idle_ttl=300.0, adapter=None):
    clock = Clock()
    registry = AdapterRegistry()
    adapter = adapter or MockAdapter()
    registry.register(adapter)
    poster = FakePoster()
    store = store or Store()
    wh = Webhook(store, "https://crm.example.com/in" if webhook else None, SECRET if webhook else None,
                 poster, clock=clock, backoff=lambda n: 10.0)
    gw = Gateway(store, registry, wh, clock=clock, mono=clock, send_timeout=send_timeout,
                 idle_ttl=idle_ttl, retry_sleep=lambda n: 0)
    gw.hub.reconnect_backoff = lambda n: 0.01
    return gw, adapter, poster, clock


def req(**kw):
    base = {"platform": "mock", "session": SESSION, "to": "09352222222", "type": "text", "text": "سلام"}
    base.update(kw)
    return base


async def settle(t=0.05):
    await asyncio.sleep(t)
