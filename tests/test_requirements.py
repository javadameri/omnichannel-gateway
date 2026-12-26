import re
import unittest


class RequirementsTests(unittest.TestCase):
    def test_telethon_is_pinned_with_two_sha256_hashes(self):
        s = open("requirements-telegram.txt", encoding="utf-8").read()
        self.assertEqual(len(re.findall(r"telethon==\d+\.\d+\.\d+", s)), 1)
        self.assertEqual(len(re.findall(r"--hash=sha256:[0-9a-f]{64}", s)), 2)

    def test_dockerfile_installs_it_with_require_hashes_and_supports_a_mirror(self):
        d = open("Dockerfile", encoding="utf-8").read()
        self.assertIn("--require-hashes", d)
        self.assertIn("ARG PIP_INDEX_URL", d)
        self.assertNotIn("telethon", open("requirements.txt", encoding="utf-8").read().replace("Dependencies of Telethon", ""))

    def test_eitaa_is_optional_and_pinned_to_a_full_commit(self):
        d = open("Dockerfile", encoding="utf-8").read()
        self.assertIn("ARG WITH_EITAA=0", d)
        self.assertIn('"$WITH_EITAA" = "1"', d)
        r = open("requirements-eitaa.txt", encoding="utf-8").read()
        self.assertRegex(r, r"fnceitaa @ https://github\.com/Mehrab-dev/Fnc-Eitaa/archive/[0-9a-f]{40}\.tar\.gz")
        from gateway.adapters.eitaa import PINNED_COMMIT
        self.assertIn(PINNED_COMMIT, r, "the adapter and the requirement must name the same commit")


if __name__ == "__main__":
    unittest.main()
