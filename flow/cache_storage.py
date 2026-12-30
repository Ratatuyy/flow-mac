"""Conservative, local cache accounting for Settings. Run both operations off the UI thread."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
import fcntl
import json
import os
import re
import stat
import threading
import time

from . import strip_cache
from .browser_stream import BATCH
from .config import HOME, config
from .safety import FlowError, remote
from .strip_prepare import watching

_ROOTS = {"strips": "preview-strips", "offline": "watch-cache", "browser": "watch-browser"}
_FLAGS = os.O_NOFOLLOW | os.O_NONBLOCK
_DRIVE_SECONDS = 8
_CHECKING = threading.Lock()


@dataclass(frozen=True)
class _File:
    name: str
    device: int
    inode: int
    modified: int
    changed: int
    size: int
    allocated: int
    private: bool


@dataclass(frozen=True)
class _Unit:
    folder: tuple[str, ...]
    files: tuple[_File, ...]
    original: tuple[str, str] | None = field(default=None, repr=False)


@dataclass
class Snapshot:
    sizes: dict[str, int] = field(default_factory=lambda: dict.fromkeys((*_ROOTS, "protected"), 0))
    incomplete: bool = False
    preparing: int = 0
    _items: dict[str, list[_Unit]] = field(default_factory=dict, repr=False)

    @property
    def total(self):
        return sum(self.sizes.values())


def _stamp(name, s):
    private = stat.S_ISREG(s.st_mode) and s.st_uid == os.getuid() and s.st_nlink == 1
    if getattr(s, "st_flags", 0) & getattr(stat, "SF_DATALESS", 0x40000000):
        private = False  # Never materialize a cloud placeholder during a local scan.
    return _File(name, s.st_dev, s.st_ino, s.st_mtime_ns, s.st_ctime_ns, s.st_size,
                 s.st_blocks * 512, private)


@contextmanager
def _directory(parent, name):
    if parent is not None and (not name or "/" in name or name in (".", "..")):
        raise ValueError("Invalid cache folder")
    fd = os.open(name, os.O_DIRECTORY | _FLAGS, dir_fd=parent)
    try:
        s = os.fstat(fd)
        if s.st_uid != os.getuid() or (parent is not None and s.st_dev != os.fstat(parent).st_dev):
            raise ValueError("Not a private cache")
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _open(directory, item, *, exclusive=False):
    if not item.private or "/" in item.name or item.name in ("", ".", ".."):
        raise ValueError("Invalid cache file")
    fd = os.open(item.name, _FLAGS, dir_fd=directory)
    try:
        if _stamp(item.name, os.fstat(fd)) != item:
            raise ValueError("Cache file changed")
        fcntl.flock(fd, fcntl.LOCK_NB | (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH))
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _guard(home, root, kind, *, write=False):
    # Only contend with the corresponding producer, never the database or worker.
    if kind == "offline" and watching():
        raise BlockingIOError("Playback in progress")
    fd = root
    if kind != "offline":
        parent, name = (root, "lock") if kind == "strips" else (home, "watch.lock")
        try:
            fd = os.open(name, _FLAGS | (os.O_CREAT | os.O_RDWR if write else 0), 0o600, dir_fd=parent)
        except FileNotFoundError:
            yield
            return
    try:
        if fd != root and not _stamp(name, os.fstat(fd)).private:
            raise ValueError("Unsafe cache lock")
        fcntl.flock(fd, fcntl.LOCK_NB | fcntl.LOCK_EX)
        if kind == "offline" and watching():
            raise BlockingIOError("Playback in progress")
        yield
    finally:
        if fd != root:
            os.close(fd)
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)


def _offline(directory, files, result):
    if files.keys() != {"state.json", "video"}:
        return
    data, video = files["state.json"], files["video"]
    if not data.private or not video.private or not 0 < data.size <= 256 * 1024:
        return
    with _open(directory, data) as fd:
        state = json.loads(os.read(fd, data.size))
    if not isinstance(state, dict) or not isinstance(info := state.get("info"), dict):
        return
    if state.get("ready") is False and state.get("size") == info.get("Size") == video.size:
        result.preparing += data.allocated + video.allocated
        return
    fid, checksum = info.get("ID"), state.get("md5")
    if (state.get("ready") is True and 0 < video.size == info.get("Size") == state.get("size")
            and video.changed <= data.changed
            and video.modified == state.get("mtime_ns") and not info.get("IsDir")
            and isinstance(fid, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", fid)
            and isinstance(checksum, str) and re.fullmatch(r"[a-f0-9]{32}", checksum)):
        return fid, checksum


def _strip(directory, item):
    if (not re.fullmatch(r"[0-9a-f]{64}\.strip", item.name) or not item.private
            or not strip_cache._HEADER.size < item.size <= strip_cache._MAX_BYTES):
        return False
    with _open(directory, item) as fd:
        header = os.read(fd, strip_cache._HEADER.size)
    if len(header) != strip_cache._HEADER.size:
        return False
    magic, digest, _, duration, _, count = strip_cache._HEADER.unpack(header)
    return (magic == strip_cache._MAGIC and digest.hex() == item.name[:-6]
            and 0 < duration <= 7 * 86400 and 1 <= count <= 600)


def _batch(directory, folder, files):
    if (len(folder) != 2 or not 2 <= len(files) <= BATCH + 1 or not re.fullmatch("[a-f0-9]{32}", folder[0])
            or not re.fullmatch("[0-9]{1,6}", folder[1]) or "index.m3u8" not in files):
        return False
    for item in files.values():
        if item.name == "index.m3u8":
            magic = b"#EXTM3U"
        elif re.fullmatch(r"segment-[0-9]{6}\.ts", item.name) and int(item.name[8:14]) // BATCH == int(folder[1]):
            magic = b"\x47"
        else:
            return False
        with _open(directory, item) as fd:
            if os.read(fd, len(magic)) != magic:
                return False
    return True


def _walk(result, kind, directory, folder, busy):
    files = {}
    nested = False
    with os.scandir(directory) as entries:
        for entry in entries:
            try:
                attrs = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(attrs.st_mode) and len(folder) < 2:
                    nested = True
                    with _directory(directory, entry.name) as child:
                        _walk(result, kind, child, (*folder, entry.name), busy)
                elif stat.S_ISREG(attrs.st_mode):
                    if kind == "strips" and not folder and entry.name in ("lock", "cleared"):
                        continue
                    files[entry.name] = _stamp(entry.name, attrs)
                else:
                    result.incomplete = True
            except (OSError, ValueError):
                result.incomplete = True
    total = sum(item.allocated for item in files.values())
    result.sizes["protected"] += total
    if not total or busy:
        return

    def include(group, original=None):
        amount = sum(item.allocated for item in group)
        result.sizes["protected"] -= amount
        result.sizes[kind] += amount
        result._items.setdefault(kind, []).append(_Unit(folder, group, original))

    if kind == "strips" and not folder:
        for item in files.values():
            if _strip(directory, item):
                include((item,))
    elif not nested and kind == "offline" and len(folder) == 1 and re.fullmatch("[a-f0-9]{64}", folder[0]):
        if original := _offline(directory, files, result):
            include((files["video"], files["state.json"]), original)
    elif kind == "browser" and not folder:
        from .youtube_buffer import CACHE_NAME, MAGIC
        if item := files.get(CACHE_NAME):
            try:
                with _open(directory, item) as fd:
                    if os.read(fd, len(MAGIC)) == MAGIC:
                        include((item,))
            except (OSError, ValueError):
                pass  # Active playback or a changed file remains protected.
    elif not nested and kind == "browser" and _batch(directory, folder, files):
        include(tuple(files.values()))


def scan():
    """Read local headers and allocated blocks. Never query the cloud, hash media or create folders."""
    result = Snapshot()
    try:
        with _directory(None, HOME) as home:
            for kind, name in _ROOTS.items():
                try:
                    with _directory(home, name) as root:
                        try:
                            with _guard(home, root, kind):
                                busy = False
                        except BlockingIOError:
                            busy = True
                        _walk(result, kind, root, (), busy)
                except FileNotFoundError:
                    pass
                except (ValueError, OSError):
                    result.incomplete = True
    except FileNotFoundError:
        pass
    except (ValueError, OSError):
        result.incomplete = True
    return result


def _verified(units):
    """Check the original only after confirmation. No network I/O under a cache lock."""
    from .drive_upload import API, Drive, remote_config
    stop = time.monotonic() + _DRIVE_SECONDS
    found = set()

    def check():
        if not _CHECKING.acquire(blocking=False):
            return
        drive = None
        try:
            root = config()["watch_root"]
            if not remote(root) or not (settings := remote_config(root)):
                return
            drive = Drive(root, settings)
            for unit in units[:64]:
                if time.monotonic() >= stop:
                    break
                fid, checksum = unit.original
                response = drive.request("GET", API + "/drive/v3/files/" + fid, timeout=3,
                                         params={"fields": "id,size,md5Checksum,trashed,capabilities(canDownload)"})
                if response.status_code != 200:
                    continue
                data = response.json()
                if (data.get("id") == fid and data.get("trashed") is False
                        and data.get("capabilities", {}).get("canDownload") is True
                        and data.get("md5Checksum") == checksum and int(data.get("size", -1)) == unit.files[0].size):
                    found.add(unit)
        except (OSError, ValueError, FlowError, TypeError, AttributeError, RuntimeError):
            pass
        finally:
            try:
                if drive:
                    drive.close()
            finally:
                _CHECKING.release()

    # rclone may have to refresh an expired session. The helper only checks metadata;
    # a late response can never trigger a deletion.
    thread = threading.Thread(target=check, daemon=True)
    thread.start()
    thread.join(_DRIVE_SECONDS)
    return set() if thread.is_alive() else found


def _remove(root, unit):
    """Compare the confirmed inodes again. Do not traverse or recursively remove any directory."""
    with ExitStack() as stack:
        parent = directory = root
        for name in unit.folder:
            parent = directory
            directory = stack.enter_context(_directory(parent, name))
        if unit.folder and set(os.listdir(directory)) != {item.name for item in unit.files}:
            raise ValueError("Cache directory changed")
        for item in unit.files:
            stack.enter_context(_open(directory, item, exclusive=True))
        amount = 0
        for item in unit.files:
            try:
                if _stamp(item.name, os.stat(item.name, dir_fd=directory, follow_symlinks=False)) != item:
                    return amount, False
                os.unlink(item.name, dir_fd=directory)
                amount += item.allocated
            except OSError:
                return amount, False
        if unit.folder:
            try:
                if os.path.samestat(os.stat(unit.folder[-1], dir_fd=parent, follow_symlinks=False), os.fstat(directory)):
                    os.rmdir(unit.folder[-1], dir_fd=parent)
            except OSError:
                pass  # Another producer can have populated the directory again.
        return amount, True


def clear_locked_strips(path):
    """The existing frame-preview shortcut must respect the same exclusions."""
    result = Snapshot()
    with _directory(None, path) as root:
        strip_cache.mark_cleared(root)
        _walk(result, "strips", root, (), False)
        for unit in result._items.get("strips", ()):
            try:
                _remove(root, unit)
            except (OSError, ValueError):
                continue


def clear(snapshot, selected):
    """Remove only the requested, unchanged snapshot entries. Return a fresh scan and bytes removed."""
    removed = 0
    failed = False
    for kind, name in _ROOTS.items():
        if kind not in selected or not (units := snapshot._items.get(kind)):
            continue
        if kind == "offline":
            units = _verified(units)
        if not units:
            continue
        try:
            with _directory(None, HOME) as home, _directory(home, name) as root, _guard(home, root, kind, write=True):
                if kind == "strips":
                    strip_cache.mark_cleared(root)
                for unit in units:
                    try:
                        amount, complete = _remove(root, unit)
                        removed += amount
                        failed |= not complete
                    except (OSError, ValueError):
                        failed = True
        except (OSError, ValueError):
            failed = True
    fresh = scan()
    fresh.incomplete |= failed
    return fresh, removed
