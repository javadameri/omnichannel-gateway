import os
import subprocess
import sys
import unittest


class PythonVersionGuardTests(unittest.TestCase):
    def run_with_version(self, version):
        code = ("import sys; sys.version_info = %r; import gateway" % (version,))
        return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=os.getcwd())

    def test_old_python_is_rejected_with_a_clear_message(self):
        # SIMULATED: we patch sys.version_info; real Python 3.6 is not available in this environment.
        for v in ((3, 6, 8, "final", 0), (3, 8, 18, "final", 0)):
            r = self.run_with_version(v)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("needs Python 3.9 or newer", r.stderr)
            self.assertIn("{}.{}".format(v[0], v[1]), r.stderr)

    def test_supported_python_imports_cleanly(self):
        self.assertEqual(self.run_with_version((3, 9, 0, "final", 0)).returncode, 0)


if __name__ == "__main__":
    unittest.main()
