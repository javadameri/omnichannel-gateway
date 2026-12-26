import os
import stat
import tempfile
import unittest

from gateway import memfs

MOUNTS = """\
overlay / overlay rw,relatime 0 0
tmpfs /dev/shm tmpfs rw,nosuid,nodev 0 0
tmpfs /tmp tmpfs rw,nosuid,nodev,size=65536k 0 0
/dev/vda1 /data ext4 rw 0 0
tmpfs /run/with\\040space tmpfs rw 0 0
ramfs /secure ramfs rw 0 0
"""


class MountParsingTests(unittest.TestCase):
    def test_parse_and_unescape(self):
        m = memfs.parse_mounts(MOUNTS)
        self.assertIn(("/dev/shm", "tmpfs"), m)
        self.assertIn(("/run/with space", "tmpfs"), m)
        self.assertEqual(memfs.parse_mounts("garbage\n\n"), [])

    def test_longest_mountpoint_wins(self):
        m = memfs.parse_mounts(MOUNTS)
        self.assertEqual(memfs.fstype_of("/tmp/x/y", m), "tmpfs")
        self.assertEqual(memfs.fstype_of("/data/db", m), "ext4")
        self.assertEqual(memfs.fstype_of("/home/user", m), "overlay")
        self.assertEqual(memfs.fstype_of("/tmpfoo", m), "overlay", "'/tmp' must not match '/tmpfoo'")
        self.assertEqual(memfs.fstype_of("/run/with space/x", m), "tmpfs")

    def test_memory_backed(self):
        m = memfs.parse_mounts(MOUNTS)
        for p in ("/tmp", "/dev/shm/a", "/secure/b"):
            self.assertTrue(memfs.is_memory_backed(p, m), p)
        for p in ("/data", "/home", "/var/lib"):
            self.assertFalse(memfs.is_memory_backed(p, m), p)


class ParentSelectionTests(unittest.TestCase):
    def test_prefers_the_first_memory_backed_candidate(self):
        with tempfile.TemporaryDirectory() as d:
            mounts = [("/", "overlay"), (d, "tmpfs")]
            self.assertEqual(memfs.find_memory_parent([d], mounts), d)

    def test_refuses_disk_unless_explicitly_allowed(self):
        with tempfile.TemporaryDirectory() as d:
            mounts = [("/", "ext4")]
            with self.assertRaises(RuntimeError) as cm:
                memfs.find_memory_parent([d], mounts)
            self.assertIn("GATEWAY_ALLOW_DISK_SESSION_FILES", str(cm.exception))
            self.assertEqual(memfs.find_memory_parent([d], mounts, allow_disk=True), d)

    def test_missing_directories_are_not_candidates(self):
        with self.assertRaises(RuntimeError):
            memfs.find_memory_parent(["/definitely/not/here"], [("/", "tmpfs")], allow_disk=True)


class SecretWorkdirTests(unittest.TestCase):
    def test_permissions_roundtrip_and_wipe(self):
        with tempfile.TemporaryDirectory() as parent:
            w = memfs.SecretWorkdir(parent)
            self.assertEqual(stat.S_IMODE(os.stat(w.path).st_mode), 0o700)
            p = w.write("me.session", b"SECRET-BYTES")
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
            self.assertEqual(w.read("me.session"), b"SECRET-BYTES")
            self.assertIsNone(w.read("absent"))
            path = w.path
            w.close()
            w.close()
            self.assertFalse(path.exists())

    def test_wipe_overwrites_before_unlinking(self):
        with tempfile.TemporaryDirectory() as parent:
            w = memfs.SecretWorkdir(parent)
            p = w.write("s", b"TOPSECRET")
            fd = os.open(p, os.O_RDONLY)                    # keep the inode alive past unlink
            try:
                w.close()
                self.assertEqual(os.read(fd, 100), b"\0" * 9, "contents were zeroed, not merely unlinked")
            finally:
                os.close(fd)

    def test_unsafe_names_and_overwrite_are_refused(self):
        with tempfile.TemporaryDirectory() as parent:
            with memfs.SecretWorkdir(parent) as w:
                for bad in ("../x", "a/b", "", ".", "..", "x" * 200, "a b"):
                    with self.assertRaises(ValueError, msg=bad):
                        w.file(bad)
                w.write("ok", b"1")
                with self.assertRaises(FileExistsError):
                    w.write("ok", b"2")

    def test_context_manager_cleans_up_on_error(self):
        with tempfile.TemporaryDirectory() as parent:
            try:
                with memfs.SecretWorkdir(parent) as w:
                    w.write("s", b"x")
                    path = w.path
                    raise RuntimeError
            except RuntimeError:
                pass
            self.assertFalse(path.exists())

    def test_the_real_dev_shm_if_this_machine_has_one(self):
        if not (os.path.isdir("/dev/shm") and memfs.is_memory_backed("/dev/shm")):
            self.skipTest("no tmpfs /dev/shm here")
        with memfs.SecretWorkdir("/dev/shm") as w:
            w.write("probe", b"x")
            self.assertTrue(memfs.is_memory_backed(str(w.path)))


if __name__ == "__main__":
    unittest.main()
