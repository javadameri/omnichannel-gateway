"""A working directory that is guaranteed to live in RAM.

Some messenger libraries (balelink/aiobale) can only read a session from a FILE. The gateway's rule is
that a session never reaches a disk, so for such adapters the file is written into a directory on a
memory-backed filesystem (tmpfs/ramfs), used for the lifetime of one connection, then overwritten and
removed. If no memory-backed location exists the adapter refuses to start; it never falls back to disk
unless the operator explicitly allows it (GATEWAY_ALLOW_DISK_SESSION_FILES=1).
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
from pathlib import Path

MEMORY_FSTYPES = {"tmpfs", "ramfs"}
DEFAULT_CANDIDATES = ("/dev/shm", "/tmp")


def _unescape(field: str) -> str:
    # /proc/mounts escapes space, tab, newline and backslash as \040 \011 \012 \134
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def parse_mounts(text: str) -> list[tuple[str, str]]:
    """/proc/mounts text -> [(mountpoint, fstype)]."""
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            out.append((_unescape(parts[1]), parts[2]))
    return out


def read_mounts() -> list[tuple[str, str]]:
    try:
        with open("/proc/mounts", encoding="utf-8") as f:
            return parse_mounts(f.read())
    except OSError:
        return []


def fstype_of(path: str, mounts: list[tuple[str, str]]) -> str | None:
    """Filesystem type of the longest mountpoint that contains `path` (symlinks resolved)."""
    real = os.path.realpath(path)
    best, kind = -1, None
    for mountpoint, fstype in mounts:
        mp = mountpoint.rstrip("/") or "/"
        inside = real == mp or real.startswith(mp + "/") or mp == "/"
        if inside and len(mp) > best:
            best, kind = len(mp), fstype
    return kind


def is_memory_backed(path: str, mounts: list[tuple[str, str]] | None = None) -> bool:
    return fstype_of(path, mounts if mounts is not None else read_mounts()) in MEMORY_FSTYPES


def find_memory_parent(candidates=DEFAULT_CANDIDATES, mounts=None, allow_disk: bool = False) -> str:
    """The first candidate directory that exists and is memory-backed. Raises RuntimeError otherwise
    (unless allow_disk, which then accepts the first existing directory and is meant for development only)."""
    mounts = mounts if mounts is not None else read_mounts()
    existing = [c for c in candidates if os.path.isdir(c)]
    for c in existing:
        if is_memory_backed(c, mounts):
            return c
    if allow_disk and existing:
        return existing[0]
    raise RuntimeError(
        "no memory-backed directory (tmpfs) is available for session files; mount one at /tmp or /dev/shm "
        "(docker-compose.yml does: tmpfs: /tmp). To accept disk for development only, set "
        "GATEWAY_ALLOW_DISK_SESSION_FILES=1")


class SecretWorkdir:
    """A 0700 directory under `parent` holding 0600 files; wiped on close()."""

    def __init__(self, parent: str, prefix: str = "gw-"):
        self.path = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))   # mkdtemp creates it 0700
        self._closed = False

    def file(self, name: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name) or name in (".", ".."):
            raise ValueError("unsafe file name")
        return self.path / name

    def write(self, name: str, data: bytes) -> Path:
        p = self.file(name)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return p

    def read(self, name: str) -> bytes | None:
        try:
            return self.file(name).read_bytes()
        except FileNotFoundError:
            return None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for p in sorted(self.path.rglob("*"), reverse=True):
            try:
                if p.is_file() and not p.is_symlink():
                    size = p.stat().st_size
                    with open(p, "r+b") as f:        # overwrite first: the page may linger in RAM otherwise
                        f.write(b"\0" * size)
                        f.flush()
                        os.fsync(f.fileno())
            except OSError:
                pass
        shutil.rmtree(self.path, ignore_errors=True)

    def __enter__(self) -> "SecretWorkdir":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
