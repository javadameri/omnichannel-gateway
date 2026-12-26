import os
import subprocess
import sys
import tempfile
import unittest

PROBE = os.path.join("tools", "eitaa_probe.py")

SAMPLE = '''
"""sample lib"""
import keyring
API_URL = "https://example.invalid/api"
API_SECRET_HASH = "TOPSECRET-VALUE-123"
__all__ = ["AccountClient"]

class FooError(Exception): pass

class AccountClient:
    """Personal account client."""
    def __init__(self, session_path, *, auto_login: bool = True): ...
    async def send_message(self, chat_id: str, text: str, reply_to_msg_id: int | None = None) -> "Msg": ...
    def _private(self): ...

raise RuntimeError("the probe must NEVER execute the target code")
'''


class ProbeTests(unittest.TestCase):
    def run_probe(self, files):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "pkg"))
            for name, body in files.items():
                with open(os.path.join(d, "pkg", name), "w", encoding="utf-8") as f:
                    f.write(body)
            with open(os.path.join(d, "LICENSE"), "w") as f:
                f.write("MIT License\nCopyright x\n")
            return subprocess.run([sys.executable, PROBE, d], capture_output=True, text=True)

    def test_extracts_signatures_without_executing_or_leaking_values(self):
        r = self.run_probe({"client.py": SAMPLE})
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout
        self.assertIn("class AccountClient()", out)
        self.assertIn("async def send_message(self, chat_id: str, text: str, reply_to_msg_id: int | None=None)", out)
        self.assertIn("def __init__(self, session_path, *, auto_login: bool=True)", out)
        self.assertIn("const API_URL = 'https://example.invalid/api'", out)
        self.assertIn("uses: keyring", out)
        self.assertIn("pkg/client.py: FooError(Exception)", out)
        self.assertIn("license: MIT License", out)
        self.assertNotIn("_private", out)
        self.assertNotIn("TOPSECRET", out, "constant values must not be printed")
        self.assertNotIn("imported", r.stdout + r.stderr.replace("never execute", ""), "target code must not run")

    def test_unparseable_file_is_reported_not_fatal(self):
        r = self.run_probe({"bad.py": "def (:\n", "ok.py": "def f(a): ...\n"})
        self.assertEqual(r.returncode, 0)
        self.assertIn("cannot parse", r.stdout)
        self.assertIn("def f(a)", r.stdout)

    def run_args(self, files, *args):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "pkg"))
            for name, body in files.items():
                with open(os.path.join(d, "pkg", name), "w", encoding="utf-8") as f:
                    f.write(body)
            return subprocess.run([sys.executable, PROBE, d, *args], capture_output=True, text=True)

    def test_show_prints_named_methods_including_private_ones_and_never_executes(self):
        r = self.run_args({"client.py": SAMPLE}, "--show", "pkg/client.py:AccountClient.__init__,AccountClient._private,AccountClient.nope")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("def __init__(self, session_path, *, auto_login: bool = True)", r.stdout)
        self.assertIn("def _private(self)", r.stdout)
        self.assertIn("AccountClient.nope: NOT FOUND", r.stdout)
        self.assertNotIn("def send_message", r.stdout, "only the requested members are printed")

    def test_show_line_ranges_mixed_with_names(self):
        body = "A = 1\nB = 2\nC = 3\n\nclass K:\n    def m(self): ...\n"
        r = self.run_args({"k.py": body}, "--show", "pkg/k.py:1-2,K.m")
        self.assertIn("lines 1-2", r.stdout)
        self.assertIn("    2  B = 2", r.stdout)
        self.assertNotIn("C = 3", r.stdout)
        self.assertIn("def m(self)", r.stdout)

    def test_show_whole_file_and_missing_file(self):
        r = self.run_args({"a.py": "x = 1\ny = 2\n"}, "--show", "pkg/a.py", "pkg/zzz.py")
        self.assertIn("    1  x = 1", r.stdout)
        self.assertIn("file not found", r.stdout)

    def test_defs_lists_private_members_with_line_numbers(self):
        r = self.run_args({"client.py": SAMPLE}, "--defs", "pkg/client.py")
        self.assertIn("def _private(self)", r.stdout)
        self.assertIn("async def send_message(", r.stdout)
        self.assertRegex(r.stdout, r"L\d+\s+class AccountClient")

    def test_unknown_argument_is_rejected(self):
        self.assertEqual(self.run_args({"a.py": "x=1\n"}, "--bogus-looking").returncode, 2)

    def test_bad_usage(self):
        self.assertEqual(subprocess.run([sys.executable, PROBE, "/nonexistent"], capture_output=True).returncode, 2)


if __name__ == "__main__":
    unittest.main()
