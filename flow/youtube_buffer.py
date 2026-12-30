"""Bounded YouTube read-ahead policy and an optional private range store."""
from __future__ import annotations

from collections import OrderedDict
from contextlib import suppress
from dataclasses import dataclass
import fcntl
import hashlib
import os
from queue import Full, Queue
import secrets
import shutil
import stat
import struct
import threading
from urllib.parse import parse_qs, urlsplit

from .config import GIB, HOME, config
from .db import Database


# Seconds of demuxer read-ahead and separate memory ceilings (MiB) for
# mpv and the local relay. The disk store is additional and always bounded.
BUFFERS = {"auto": (90, 128, 32), "short": (15, 48, 8), "long": (300, 256, 64),
           "large": (900, 384, 128), "custom": (90, 256, 64), "maximum": (1800, 384, 128)}
MIB = 1024 ** 2
PAGE = 128 * 1024
CACHE_NAME = "youtube-buffer-v1"
MAGIC = b"FLOW-YT-RANGES\x01"
_RECORD = struct.Struct("<16s16sI")
_DATA = 2 * MIB  # Fixed, sparse index. No allocation proportional to the video.
_HEADROOM = 64 * MIB


@dataclass(frozen=True)
class BufferPolicy:
    minimum: int = 3
    maximum: int = 90
    adaptive: bool = True
    disk_mb: int = 256
    keep: bool = False
    priority: bool = True

    @classmethod
    def load(cls, mode):
        data = Database().setting("youtube_buffer_settings", {})
        return cls.from_settings(mode, data)

    @classmethod
    def from_settings(cls, mode, data):
        data = data if isinstance(data, dict) else {}

        def integer(key, low, high):
            value = data.get(key)
            return value if type(value) is int and low <= value <= high else getattr(cls, key)

        def toggle(key):
            value = data.get(key)
            return value if isinstance(value, bool) else getattr(cls, key)

        minimum = integer("minimum", 1, 60) if mode == "custom" else cls.minimum
        maximum = integer("maximum", 15, 1800) if mode == "custom" else BUFFERS.get(mode, BUFFERS["auto"])[0]
        disk = integer("disk_mb", 0, 4096)
        return cls(min(minimum, maximum), maximum, toggle("adaptive"), disk,
                   toggle("keep") and bool(disk), toggle("priority"))


def _digest(data):
    return hashlib.blake2b(data, digest_size=16).digest()


def _private(info, *, directory=False):
    return (info.st_uid == os.getuid() and not info.st_mode & 0o077 and
            (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1))


def _open_file(keep):
    # Never follow a cache symlink and never truncate an unrelated file.
    folder = HOME / "watch-browser"
    if HOME.is_symlink():
        raise OSError("Invalid cache root")
    folder.mkdir(mode=0o700, exist_ok=True)
    root = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not _private(os.fstat(root), directory=True):
            raise OSError("Invalid cache folder")
        flags = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDWR
        name = CACHE_NAME if keep else secrets.token_hex(16) + ".buffer"
        try:
            fd = os.open(name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=root)
            created = True
        except FileExistsError:
            if not keep:
                raise
            fd = os.open(name, flags, dir_fd=root)
            created = False
        try:
            info = os.fstat(fd)
            if not _private(info):
                raise OSError("Invalid cache permissions")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not os.path.samestat(info, os.stat(name, dir_fd=root, follow_symlinks=False)):
                raise OSError("Cache changed")
            if not keep:
                # The kernel releases the file even after a crash.
                os.unlink(name, dir_fd=root)
            if created:
                if os.pwrite(fd, MAGIC, 0) != len(MAGIC):
                    raise OSError("Short cache header")
            elif os.pread(fd, len(MAGIC), 0) != MAGIC:
                raise OSError("Invalid cache signature")
            return fd
        except BaseException:
            os.close(fd)
            raise
    finally:
        os.close(root)


class DiskBuffer:
    """A private fixed-slot LRU. Media pages are optional, never an authority.

    Only opaque page keys, checksums and audio/video bytes reach the file.
    A new session must validate each rendition with the CDN before using
    retained bytes. Subtitles, cookies, relay tokens and URLs are never stored.
    """

    @classmethod
    def open(cls, policy, video_id, *, report_busy=False):
        if not 3 <= policy.disk_mb <= 4096:
            return None
        try:
            reserve = int(float(config()["min_free_gib"]) * GIB) + _HEADROOM
            if shutil.disk_usage(HOME).free <= reserve + PAGE:
                return None
            return cls(_open_file(policy.keep), policy.disk_mb * MIB, reserve, video_id)
        except BlockingIOError:
            if report_busy:
                raise
            return None
        except (OSError, RuntimeError, ValueError, OverflowError):
            return None  # A busy disk or another viewer must not prevent playback.

    def __init__(self, fd, limit, reserve, video_id):
        self.fd, self.reserve = fd, reserve
        self.video_id = video_id
        self.slots = (limit - _DATA) // PAGE
        self.capacity = self.slots * PAGE
        self.keys = {}
        self.index = OrderedDict()
        self.cached = 0
        self.seen = set()
        self.current = 0
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.writes = Queue(maxsize=16)
        self.full = False
        self.failed = False
        try:
            size = os.fstat(fd).st_size
            if size > limit:
                os.ftruncate(fd, limit)
                size = limit
            if size > _DATA:
                records = os.pread(fd, self.slots * _RECORD.size, len(MAGIC))
                for index, (key, check, length) in enumerate(_RECORD.iter_unpack(records)):
                    if 0 < length <= PAGE and _DATA + index * PAGE + length <= size and key not in self.index:
                        self.index[key] = (index, check, length)
                        self.cached += length
            occupied = {slot[0] for slot in self.index.values()}
            self.free = [i for i in reversed(range(self.slots)) if i not in occupied]
            self.thread = threading.Thread(target=self._writer, name="Flow video cache", daemon=True)
            self.thread.start()
        except BaseException:
            os.close(fd)
            raise

    def _key(self, name, offset):
        return _digest(self.keys[name] + offset.to_bytes(8, "little"))

    def _used(self, key, length):
        if key not in self.seen:
            self.seen.add(key)
            self.current += length

    def _forget(self, key, length):
        self.cached -= length
        if key in self.seen:
            self.seen.remove(key)
            self.current -= length

    def submit(self, name, offset, data, track):
        if self.failed or self.stopping.is_set() or name not in ("video", "audio"):
            return
        if name not in self.keys:
            # Require fresh upstream bytes first. For sources without a
            # revision timestamp bind to a verified first page instead.
            revision = parse_qs(urlsplit(track["url"]).query).get("lmt", [""])[0]
            if not revision.isdecimal():
                if offset:
                    return
                revision = _digest(data).hex()
            identity = (self.video_id, name, track["format_id"], track["ext"], track["size"], revision)
            self.keys[name] = _digest(repr(identity).encode())
        key = self._key(name, offset)
        with suppress(Full):
            self.writes.put_nowait((key, data))

    def contains(self, name, offset):
        return name in self.keys and self._key(name, offset) in self.index

    def read(self, name, offset):
        if self.stopping.is_set() or not self.contains(name, offset):
            return None
        key = self._key(name, offset)
        with self.lock:
            if self.stopping.is_set() or key not in self.index:
                return None
            slot, checksum, length = self.index[key]
            try:
                data = os.pread(self.fd, length, _DATA + slot * PAGE)
                if len(data) == length and _digest(key + data) == checksum:
                    self.index.move_to_end(key)
                    self._used(key, length)
                    return data
            except OSError:
                pass
            self.index.pop(key)
            self.free.append(slot)
            self._forget(key, length)
        return None

    def _store(self, key, data):
        if self.failed:
            return
        with self.lock:
            if key in self.index:
                self.index.move_to_end(key)
                self._used(key, self.index[key][2])
                return
        if shutil.disk_usage(HOME).free <= self.reserve + PAGE:
            self.full = True
            return
        self.full = False
        checksum = _digest(key + data)
        with self.lock:
            if self.free:
                slot = self.free.pop()
            else:
                old, (slot, _, length) = self.index.popitem(last=False)
                self._forget(old, length)
        # Disk writes do not hold the read lock or the relay's hot path.
        entry = _RECORD.pack(key, checksum, len(data))
        if (os.pwrite(self.fd, data, _DATA + slot * PAGE) != len(data)
                or os.pwrite(self.fd, entry, len(MAGIC) + slot * _RECORD.size) != len(entry)):
            raise OSError("Incomplete cache page")
        with self.lock:
            self.index[key] = (slot, checksum, len(data))
            self.cached += len(data)
            self._used(key, len(data))

    def _writer(self):
        try:
            while True:
                item = self.writes.get()
                try:
                    if item is None:
                        break
                    self._store(*item)
                except OSError:
                    self.failed = True
                finally:
                    self.writes.task_done()
                if self.stopping.is_set() and self.writes.empty():
                    break
        finally:
            with self.lock:
                os.close(self.fd)

    def close(self, *, wait=True):
        if not self.stopping.is_set():
            self.stopping.set()
            with suppress(Full):
                self.writes.put_nowait(None)
        if wait:
            self.thread.join(timeout=1)
