"""Live connections, kept in MEMORY ONLY, keyed by a hash of (platform, session).

One connection per session is shared by sends and listeners, so a messenger never sees two
logins for one account. Sessions are never written to disk, logs or the database.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
import uuid
from dataclasses import dataclass, field

from .backoff import exponential_backoff
from .errors import ErrorCode, GatewayError
from .models import Hooks, InboundEvent, ListenerStatus as L, fingerprint
from .util import iso

log = logging.getLogger("gateway.hub")
REF_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")


@dataclass(eq=False)
class Entry:
    platform: str
    session: str                                  # in memory only
    conn: object = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    listeners: set = field(default_factory=set)
    last_used: float = 0.0
    status: L = L.DISCONNECTED
    task: asyncio.Task | None = None
    pending_session: str | None = None            # rotated credentials not yet reported in a send response
    rotated_session: str | None = None            # latest rotation, kept for callers that poll
    keys: set = field(default_factory=set)        # fingerprints (old + rotated session) pointing here


class Hub:
    def __init__(self, registry, emit, *, clock=time.monotonic, wall=time.time, idle_ttl=300.0,
                 open_timeout=20.0, reconnect_backoff=None):
        self.registry, self.emit, self.clock, self.wall = registry, emit, clock, wall
        self.idle_ttl, self.open_timeout = idle_ttl, open_timeout
        self.reconnect_backoff = reconnect_backoff or (lambda n: exponential_backoff(n, base=2.0, cap=60.0))
        self._entries: dict[str, Entry] = {}
        self._refs: dict[str, Entry] = {}

    # ------------------------------------------------------------ entries
    def _entry(self, platform: str, session: str) -> Entry:
        self.registry.get(platform)                   # raises INVALID_REQUEST for unknown platform
        fp = fingerprint(platform, session)
        e = self._entries.get(fp)
        if e is None:
            e = self._entries[fp] = Entry(platform=platform, session=session, keys={fp})
        return e

    def _drop_if_idle(self, e: Entry) -> None:
        if not e.listeners and e.conn is None:
            for k in e.keys:
                if self._entries.get(k) is e:
                    del self._entries[k]

    def _hooks(self, e: Entry) -> Hooks:
        async def on_message(ev: InboundEvent): await self._on_message(e, ev)
        async def on_status(st, detail): await self._on_status(e, st, detail)
        async def on_session(new): await self._on_session(e, new)
        return Hooks(on_message, on_status, on_session)

    async def _open(self, e: Entry) -> None:
        adapter = self.registry.get(e.platform)
        try:
            e.conn = await asyncio.wait_for(adapter.open(e.session, self._hooks(e)), self.open_timeout)
        except asyncio.TimeoutError as exc:
            raise GatewayError(ErrorCode.TRANSIENT, "connecting timed out") from exc
        if e.listeners:
            await self._sync_listening(e, True)

    async def _sync_listening(self, e: Entry, on: bool) -> None:
        conn = e.conn
        if conn is None:
            return
        try:
            await conn.set_listening(on)
        except GatewayError:
            if on:     # receiving could not start: drop this connection so the reconnect logic starts over
                e.conn = None
                try:
                    await conn.close()
                except Exception:  # noqa: BLE001
                    pass
                raise
        except Exception:  # noqa: BLE001
            log.warning("set_listening(%s) failed on a %s connection", on, e.platform)

    async def acquire(self, platform: str, session: str) -> Entry:
        """Return an entry with a live connection, opening one if needed."""
        e = self._entry(platform, session)
        async with e.lock:
            if e.conn is None:
                try:
                    await self._open(e)
                except GatewayError as err:
                    if err.code == ErrorCode.SESSION_INVALID:
                        await self._set_status(e, L.SESSION_INVALID, "session is not valid")
                    self._drop_if_idle(e)
                    raise
            e.last_used = self.clock()
        return e

    async def mark_invalid(self, e: Entry) -> None:
        conn, e.conn = e.conn, None
        if conn is not None:
            try:
                await conn.close()
            except Exception:  # noqa: BLE001
                pass
        await self._set_status(e, L.SESSION_INVALID, "session is not valid")
        if e.task:
            e.task.cancel()
            e.task = None
        self._drop_if_idle(e)

    # --------------------------------------------------------- status/events
    async def _set_status(self, e: Entry, status: L, detail: str | None = None) -> None:
        if e.status == status:
            return
        e.status = status
        for ref in sorted(e.listeners):
            self.emit({"event": "listener.status", "event_id": uuid.uuid4().hex, "ref": ref,
                       "platform": e.platform, "status": status.value, "detail": detail,
                       "timestamp": iso(self.wall())})

    async def _on_status(self, e: Entry, status: L, detail: str | None) -> None:
        if status == L.SESSION_INVALID:
            await self.mark_invalid(e)
        elif status == L.DISCONNECTED:
            e.conn = None
            await self._set_status(e, L.DISCONNECTED, detail)
            if e.listeners and (e.task is None or e.task.done()):
                e.task = asyncio.create_task(self._reconnect(e))
            else:
                self._drop_if_idle(e)
        else:
            await self._set_status(e, status, detail)

    async def _reconnect(self, e: Entry) -> None:
        n = 0
        while e.listeners:
            n += 1
            await asyncio.sleep(self.reconnect_backoff(n))
            try:
                async with e.lock:
                    if e.conn is None:
                        await self._open(e)
                return
            except GatewayError as err:
                if err.code == ErrorCode.SESSION_INVALID:
                    await self.mark_invalid(e)
                    return
            except Exception:  # noqa: BLE001
                log.warning("reconnect attempt %s failed for a %s listener", n, e.platform)

    async def _on_session(self, e: Entry, new_session: str) -> None:
        e.session = e.pending_session = e.rotated_session = new_session
        fp = fingerprint(e.platform, new_session)
        self._entries[fp] = e
        e.keys.add(fp)
        for ref in sorted(e.listeners):
            self.emit({"event": "session.updated", "event_id": uuid.uuid4().hex, "ref": ref,
                       "platform": e.platform, "session": new_session, "timestamp": iso(self.wall())},
                      durable=False)

    async def _on_message(self, e: Entry, ev: InboundEvent) -> None:
        identity = getattr(e.conn, "identity", None) or {}
        message = {"id": ev.message_id, "type": ev.type, "text": ev.text, "timestamp": iso(ev.timestamp)}
        if ev.media_info:
            message["media"] = ev.media_info
        if ev.reply_to:
            message["reply_to"] = ev.reply_to
        for ref in sorted(e.listeners):
            key = hashlib.sha256(f"{e.platform}|{ref}|{ev.kind}|{ev.chat_id}|{ev.message_id}|{ev.edit_marker or ''}"
                                 .encode()).hexdigest()
            self.emit({"event": f"message.{ev.kind}", "event_id": uuid.uuid4().hex, "ref": ref,
                       "platform": e.platform, "account": {"user_id": identity.get("user_id"),
                                                           "phone": identity.get("phone")},
                       "sender": {"phone": ev.sender_phone, "user_id": ev.sender_user_id, "name": ev.sender_name},
                       "chat": {"id": ev.chat_id, "type": ev.chat_type}, "message": message}, dedup_key=key)

    # ------------------------------------------------------------- listeners
    async def add_listener(self, ref: str, platform: str, session: str) -> dict:
        if not isinstance(ref, str) or not REF_RE.match(ref):
            raise GatewayError(ErrorCode.INVALID_REQUEST, "ref must match [A-Za-z0-9_.:-]{1,64}")
        if ref in self._refs:
            await self.remove_listener(ref)
        e = self._entry(platform, session)
        e.listeners.add(ref)
        self._refs[ref] = e
        try:
            async with e.lock:
                if e.conn is None:
                    await self._open(e)          # starts listening itself (the ref is already registered)
                else:
                    await self._sync_listening(e, True)
            e.last_used = self.clock()
        except GatewayError as err:
            if err.code == ErrorCode.SESSION_INVALID:
                e.listeners.discard(ref)
                self._refs.pop(ref, None)
                self._drop_if_idle(e)
                raise
            e.status = L.CONNECTING           # nothing sent yet; keep trying in the background
            if e.task is None or e.task.done():
                e.task = asyncio.create_task(self._reconnect(e))
        return self.describe(ref)

    async def remove_listener(self, ref: str) -> None:
        e = self._refs.pop(ref, None)
        if e is None:
            raise GatewayError(ErrorCode.NOT_FOUND, "no such listener")
        e.listeners.discard(ref)
        if not e.listeners and e.task:
            e.task.cancel()
            e.task = None
        if not e.listeners:
            await self._sync_listening(e, False)
        e.last_used = self.clock()            # connection lingers for pooled sends, then idles out

    def rotated_session(self, ref: str) -> str | None:
        e = self._refs.get(ref)
        return e.rotated_session if e else None

    def describe(self, ref: str) -> dict:
        e = self._refs[ref]
        ident = getattr(e.conn, "identity", None) or {}
        return {"ref": ref, "platform": e.platform, "status": e.status.value, "account": ident or None}

    def list_listeners(self) -> list[dict]:
        return [self.describe(r) for r in sorted(self._refs)]

    # --------------------------------------------------------------- upkeep
    def take_session_update(self, e: Entry) -> str | None:
        s, e.pending_session = e.pending_session, None
        return s

    async def sweep_idle(self) -> int:
        now, n = self.clock(), 0
        for e in {id(x): x for x in self._entries.values()}.values():
            if not e.listeners and e.last_used and now - e.last_used > self.idle_ttl:
                conn, e.conn = e.conn, None
                if conn is not None:
                    try:
                        await conn.close()
                    except Exception:  # noqa: BLE001
                        pass
                self._drop_if_idle(e)
                n += 1
        return n

    async def close_all(self) -> None:
        for e in {id(x): x for x in self._entries.values()}.values():
            if e.task:
                e.task.cancel()
            if e.conn is not None:
                try:
                    await e.conn.close()
                except Exception:  # noqa: BLE001
                    pass
                e.conn = None
        self._entries.clear()
        self._refs.clear()
