import hashlib, hmac, logging, unittest

from gateway.security import ApiKeys, RedactingFilter, generate_api_key, redact, sign_webhook, verify_webhook


class SecurityTests(unittest.TestCase):
    def test_signature_matches_documented_scheme_independently(self):
        # contract for receivers: HMAC-SHA256 over "<timestamp>.<raw body>", prefixed "sha256="
        expected = "sha256=" + hmac.new(b"k" * 20, b"1000." + b'{"a":1}', hashlib.sha256).hexdigest()
        self.assertEqual(sign_webhook("k" * 20, 1000, b'{"a":1}'), expected)

    def test_verify_rejects_tampering_wrong_secret_and_replay(self):
        sig = sign_webhook("k" * 20, 1000, b"body")
        self.assertTrue(verify_webhook("k" * 20, 1000, b"body", sig, now=1000))
        self.assertFalse(verify_webhook("x" * 20, 1000, b"body", sig, now=1000))
        self.assertFalse(verify_webhook("k" * 20, 1000, b"bodY", sig, now=1000))
        self.assertFalse(verify_webhook("k" * 20, 1000, b"body", sig, now=1301))

    def test_api_keys(self):
        k1, k2 = generate_api_key(), generate_api_key()
        keys = ApiKeys([k1, k2])
        self.assertTrue(keys.check(k1) and keys.check(k2))
        self.assertFalse(keys.check("gw_" + "x" * 40))
        self.assertFalse(keys.check(None))
        self.assertFalse(keys.check(""))
        with self.assertRaises(ValueError):
            ApiKeys([])
        with self.assertRaises(ValueError):
            ApiKeys(["short"])

    def test_redaction(self):
        out = redact({"session": "S", "session_updated": "S2", "error_code": "X", "nested": [{"api_key": "k"}]})
        self.assertEqual((out["session"], out["session_updated"], out["error_code"]), ("***", "***", "X"))
        self.assertEqual(out["nested"][0]["api_key"], "***")
        key = generate_api_key()
        rec = logging.LogRecord("t", logging.INFO, "f", 1, f"Bearer {key} {key}", None, None)
        RedactingFilter().filter(rec)
        self.assertNotIn(key, rec.getMessage())


if __name__ == "__main__":
    unittest.main()
