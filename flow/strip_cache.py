"""Private, bounded filmstrips. One atomic file per version of a video."""
from __future__ import annotations

import bisect
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
import re
import stat
import struct
import tempfile
import time
import zlib

from .config import HOME
from .drive_links import is_shared
from .safety import remote

_ROOT = HOME / "preview-strips"
_HEADER = struct.Struct(">8s32s32sd?H")
_RECORD = struct.Struct(">dII")
_MAGIC = b"FLOWFR01"
_MAX = 128 * 1024
_MAX_BYTES = 600 * (_MAX + _RECORD.size) + _HEADER.size
_EMPTY = bytes(32)


def fingerprint(path: str, entry: dict) -> str | None:
    """Use only fields shared by the listing and the stat response."""
    size = entry.get("Size")
    if (not isinstance(size, int) or size <= 0 or entry.get("IsDir") or entry.get("Unavailable")
            or entry.get("CanDownload") is False or is_shared(path)):
        return None
    if remote(path):
        if not entry.get("ID") or not entry.get("ModTime"):
            return None
        version = [entry["ID"], entry["ModTime"], (entry.get("Hashes") or {}).get("md5")]
    elif os.path.isabs(path) and entry.get("mtime"):
        version = [entry["mtime"]]
    else:
        return None
    return hashlib.sha256(json.dumps([path, size, *version]).encode()).hexdigest()


def scope(path: str) -> bytes | None:
    if not remote(path):
        return _EMPTY
    if is_shared(path):
        return None
    from .drive_upload import remote_config
    settings = remote_config(path)
    if not settings:
        return None
    token = json.loads(settings.get("token", "{}"))
    account = token.get("refresh_token") or token.get("access_token")
    if not account:
        return None
    return hashlib.sha256(json.dumps(["filmstrip", settings.get("root_folder_id"), account]).encode()).digest()


@dataclass
class Strip:
    duration: float
    frames: list[tuple[float, bytes]]
    complete: bool = False

    def nearest(self, seconds: float) -> bytes:
        i = bisect.bisect_left(self.frames, (seconds,))
        at, jpeg = min(self.frames[max(0, i-1):i+1], key=lambda f: abs(f[0] - seconds))
        return jpeg if abs(at - seconds) <= max(2.5, self.duration / 150) else b""


def _path(key):
    if not re.fullmatch(r"[0-9a-f]{64}", key) or _ROOT.is_symlink():
        raise ValueError("Invalid filmstrip")
    return _ROOT / (key + ".strip")


def available(key):
    try:
        return bool(key and stat.S_ISREG(_path(key).lstat().st_mode))
    except (ValueError, OSError):
        return False


def _valid(at, jpeg, previous, duration):
    return (previous < at < duration and at >= 0 and 4 <= len(jpeg) <= _MAX
            and jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9"))


def read(key, account) -> Strip | None:
    """Read once per open sheet, never for each pointer movement."""
    if not key or account is None:
        return None
    try:
        path = _path(key)
        with open(path, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW | os.O_NONBLOCK)) as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
                return None
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
            magic, digest, owner, seconds, complete, n = _HEADER.unpack(file.read(_HEADER.size))
            if (magic != _MAGIC or digest.hex() != key or owner != account
                    or not 0 < seconds <= 7 * 86400 or not 1 <= n <= 600):
                return None
            result = Strip(seconds, [], complete)
            previous = -1
            for _ in range(n):
                at, size, checksum = _RECORD.unpack(file.read(_RECORD.size))
                if size > _MAX:
                    return None
                jpeg = file.read(size)
                if len(jpeg) != size or zlib.crc32(jpeg) != checksum or not _valid(at, jpeg, previous, seconds):
                    return None
                result.frames.append((at, jpeg))
                previous = at
            if file.read(1):
                return None
            with suppress(OSError):
                os.utime(file.fileno(), None)
            return result
    except (OSError, ValueError, struct.error):
        return None


def generation() -> int:
    try:
        return (_ROOT / "cleared").lstat().st_mtime_ns
    except OSError:
        return 0


@contextmanager
def _locked():
    _ROOT.mkdir(mode=0o700, exist_ok=True, parents=True)
    if _ROOT.is_symlink():
        raise ValueError("Unsafe preview folder")
    fd = os.open(_ROOT / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _entries(*, tidy=False):
    if _ROOT.is_symlink() or not _ROOT.is_dir():
        return
    for path in _ROOT.iterdir():
        with suppress(OSError):
            attrs = path.lstat()
            if not stat.S_ISREG(attrs.st_mode):
                continue
            if re.fullmatch(r"[0-9a-f]{64}\.strip", path.name):
                yield attrs.st_mtime_ns, path, attrs.st_size
            elif tidy and re.fullmatch(r"partial-[a-z0-9_]{8}", path.name) and time.time() - attrs.st_mtime > 3600:
                # An interrupted atomic write may have left a private temp file.
                path.unlink()


def usage() -> int:
    return sum(size for _, _, size in _entries())


def _prune(budget):
    files = sorted(_entries(tidy=True))
    total = sum(item[2] for item in files)
    for _, path, size in files:
        if total <= budget:
            break
        with suppress(FileNotFoundError):
            path.unlink()
        total -= size


def trim(limit_mb):
    with _locked():
        _prune(limit_mb * 1024**2)


def mark_cleared(directory=None):
    """Invalidate loaded strips and work in progress while holding the writer lock."""
    name = _ROOT / "cleared" if directory is None else "cleared"
    marker = os.open(name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
    try:
        attrs = os.fstat(marker)
        if not stat.S_ISREG(attrs.st_mode) or attrs.st_nlink != 1 or attrs.st_uid != os.getuid():
            raise ValueError("Unsafe preview marker")
        os.utime(marker, None)
    finally:
        os.close(marker)


def clear():
    from .cache_storage import clear_locked_strips

    with _locked():
        clear_locked_strips(_ROOT)


def save(key, account, strip: Strip, limit_mb, expected_generation) -> bool:
    if not key or account is None or not 1 <= len(strip.frames) <= 600 or not 0 < strip.duration <= 7 * 86400:
        return False
    path = _path(key)
    _ROOT.mkdir(mode=0o700, exist_ok=True, parents=True)
    fd, temp = tempfile.mkstemp(prefix="partial-", dir=_ROOT)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(_HEADER.pack(_MAGIC, bytes.fromhex(key), account, strip.duration,
                                    strip.complete, len(strip.frames)))
            previous = -1
            for at, jpeg in strip.frames:
                if not _valid(at, jpeg, previous, strip.duration):
                    return False
                file.write(_RECORD.pack(at, len(jpeg), zlib.crc32(jpeg)))
                file.write(jpeg)
                previous = at
        with _locked():
            if generation() != expected_generation:
                return False
            os.replace(temp, path)
            _prune(limit_mb * 1024**2)
            return available(key)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temp)
