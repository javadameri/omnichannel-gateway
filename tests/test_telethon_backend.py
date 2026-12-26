"""TelethonBackend against a STUB `telethon` module. This locks the exact arguments we pass to the
library (as documented for Telethon 1.x). It does NOT prove the real library behaves that way."""
import sys
import types
import unittest
from types import SimpleNamespace
from unittest import mock

from gateway.adapters.telegram import TelethonBackend


def stub_telethon():
    tl = types.ModuleType("telethon")

    class TelegramClient:
        def __init__(self, session, api_id, api_hash, **kw):
            self.session, self.api_id, self.api_hash, self.kw, self.parse_mode = session, api_id, api_hash, kw, "md"

    class _Ev:
        def __init__(self, **kw): self.kind, self.kw = type(self).__name__, kw

    events = types.ModuleType("telethon.events")
    for n in ("NewMessage", "MessageEdited", "MessageDeleted"):
        setattr(events, n, type(n, (_Ev,), {}))

    sessions = types.ModuleType("telethon.sessions")

    class StringSession:
        def __init__(self, s=None):
            if s and not s.startswith("1"):
                raise ValueError("Not a valid string")
            self.s = s

        def save(self): return self.s

    sessions.StringSession = StringSession
    mk = lambda name: type(name, (), {"__init__": lambda self, **kw: self.__dict__.update(kw)})
    tl.functions = SimpleNamespace(contacts=SimpleNamespace(ImportContactsRequest=mk("ImportContactsRequest"),
                                                            DeleteContactsRequest=mk("DeleteContactsRequest")))
    tl.types = SimpleNamespace(InputPhoneContact=mk("InputPhoneContact"), InputMediaGeoPoint=type(
        "InputMediaGeoPoint", (), {"__init__": lambda self, geo: setattr(self, "geo", geo)}),
        InputGeoPoint=type("InputGeoPoint", (), {"__init__": lambda self, lat, lon: self.__dict__.update(lat=lat, long=lon)}))
    tl.TelegramClient, tl.events, tl.sessions = TelegramClient, events, sessions
    return {"telethon": tl, "telethon.events": events, "telethon.sessions": sessions}


class BackendTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(sys.modules, stub_telethon())
        p.start()
        self.addCleanup(p.stop)
        self.b = TelethonBackend()

    def test_client_is_configured_for_our_delivery_guarantee(self):
        proxy = {"proxy_type": "socks5", "addr": "h", "port": 1080, "rdns": True}
        c = self.b.make_client("1abc", 12345, "hash", proxy)
        self.assertEqual((c.api_id, c.api_hash, c.session.s), (12345, "hash", "1abc"))
        self.assertEqual(c.kw["flood_sleep_threshold"], 0, "FloodWait must be reported, never slept through")
        self.assertEqual(c.kw["proxy"], proxy)
        self.assertTrue(c.kw["auto_reconnect"] and c.kw["sequential_updates"])
        self.assertEqual((c.kw["connection_retries"], c.kw["request_retries"]), (3, 2))
        self.assertIsNone(c.parse_mode, "default Markdown would mangle customer text")

    def test_malformed_session_becomes_value_error(self):
        with self.assertRaises(ValueError):
            self.b.make_client("garbage", 1, "h", None)

    def test_event_builders_ignore_our_own_outgoing_messages(self):
        self.assertEqual((self.b.new_message().kind, self.b.new_message().kw), ("NewMessage", {"incoming": True}))
        self.assertEqual((self.b.message_edited().kind, self.b.message_edited().kw), ("MessageEdited", {"incoming": True}))
        self.assertEqual(self.b.message_deleted().kind, "MessageDeleted")

    def test_contact_requests_and_geo(self):
        r = self.b.import_contact("+989352222222")
        c, = r.contacts
        self.assertEqual((c.client_id, c.phone, c.first_name, c.last_name), (0, "+989352222222", "+989352222222", ""))
        peer = object()
        self.assertEqual(self.b.delete_contact(peer).id, [peer])
        g = self.b.geo_media(35.7, 51.4)
        self.assertEqual((g.geo.lat, g.geo.long), (35.7, 51.4))

    def test_missing_library_is_reported_clearly(self):
        with mock.patch.dict(sys.modules, {"telethon": None}):
            with self.assertRaises(RuntimeError) as cm:
                TelethonBackend().ensure_available()
        self.assertIn("telethon", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
