"""Build optional Watch previews, independently of transfer success and cleanup."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import closing, nullcontext
import os
from pathlib import Path
import stat
import time

from . import strip_cache as cache, strip_decode
from .config import HOME, config, tool, valid_strip_folder
from .drive_links import is_shared
from .safety import FlowError, remote, synced
from .storage import stat_file
from .watch_library import VIDEO

_ACTIVITY = HOME / ".watch-active"
_last = -10.0


def foreground():
    """Cross-process activity heartbeat. No path, player state or position is recorded."""
    global _last
    now = time.monotonic()
    if now - _last >= 3:
        _last = now
        try:
            fd = os.open(_ACTIVITY, os.O_CREAT | os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW, 0o600)
            try:
                os.utime(fd, None)
            finally:
                os.close(fd)
        except OSError:
            pass


def watching() -> bool:
    try:
        return 0 <= time.time() - _ACTIVITY.lstat().st_mtime < 12
    except OSError:
        return False


def _local(path):
    file = Path(path)
    if (not file.is_absolute() or file.resolve(strict=True) != file or synced(file)):
        return None
    attrs = file.lstat()
    if not stat.S_ISREG(attrs.st_mode) or getattr(attrs, "st_flags", 0) & 0x40000000:
        return None
    return dict(Size=attrs.st_size, mtime=attrs.st_mtime_ns)


def _source(path, entry, origin):
    if not remote(path):
        return Path(path)
    from .watch_cache import WatchCache
    if origin and origin[1] and (entry.get("Hashes") or {}).get("md5") == origin[1]:
        try:
            local = _local(origin[0])
            if local and local["Size"] == entry["Size"]:
                # The local stamp and the verified upload checksum must both
                # match. A same-size replacement at this path is a new movie.
                return Path(origin[0])
        except OSError:
            pass
    return WatchCache().ready(path, entry)


def _samples(file, path, entry, start, stop):
    if file is not None:
        from .watch_cache import using_prepared
        with using_prepared() if file.is_relative_to(HOME / "watch-cache") else nullcontext(True) as available:
            if not available:
                raise BlockingIOError("Playback cache busy")
            seconds = strip_decode.duration(file, stop)
            with closing(strip_decode.iter_frames(file, seconds, stop, start)) as frames:
                for at, jpeg in frames:
                    yield seconds, at, jpeg
    else:
        from .strip_cloud import iter_frames
        from .watch_catalog import cached
        entry["Info"] = cached(path, entry["Size"])
        yield from iter_frames(path, entry, stop, start)


def prepare(path: str, stop: Callable[[], bool], *, origin: tuple[str, str] | None = None) -> bool:
    """True means done/skipped. Interrupted jobs keep their last usable sample."""
    if is_shared(path) or Path(path).suffix.lower() not in VIDEO:
        return True
    if stop():
        return False
    try:
        tool("ffmpeg")
        tool("ffprobe")
    except RuntimeError:
        return False  # A fresh installation may still be downloading the tools.
    generation = cache.generation()
    cfg = config()
    cloud = remote(path)
    if cloud and not origin and path.rpartition("/")[0] not in cfg["strip_folders"]:
        return True  # Upload staging already removed. No implicit cloud request.
    try:
        entry = stat_file(path, cancel=stop) if cloud else _local(path)
        key = cache.fingerprint(path, entry or {})
        if not key:
            return True
        if stop():
            return False
        owner = cache.scope(path)
        if stop():
            return False
        if owner is None:
            return True
        previous = cache.read(key, owner)
        if previous and previous.complete:
            return True
        file = _source(path, entry, origin)
        if file is None:
            # No implicit second transfer for a cloud upload whose staging
            # file is already gone. Only a selected folder permits a read.
            folder = path.rpartition("/")[0]
            if not valid_strip_folder(folder) or folder not in cfg["strip_folders"]:
                return True
        stamp = file.stat() if file else None
    except FileNotFoundError:
        return True
    except (FlowError, OSError):
        return False
    strip = previous or cache.Strip(0, [])
    before = len(strip.frames)
    start = strip.frames[-1][0] + .001 if before else 0
    retry = False
    try:
        with closing(_samples(file, path, entry, start, stop)) as frames:
            for duration, at, jpeg in frames:
                if stop():
                    break
                if not 0 < duration <= 7 * 86400 or (strip.duration and abs(strip.duration - duration) > .5):
                    return True
                if not strip.frames or at > strip.frames[-1][0]:
                    strip.duration = duration
                    strip.frames.append((at, jpeg))
                    if len(strip.frames) >= 600:
                        break
    except (OSError, FlowError):
        retry = True
    if generation != cache.generation():
        return True
    if file:
        try:
            current = file.stat()
        except OSError:
            return True
        if (stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns) != (
                current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns):
            return True
    strip.complete = not retry and not stop()
    if cloud and strip.complete and strip.frames:
        try:
            if owner != cache.scope(path) or key != cache.fingerprint(path, stat_file(path, cancel=stop) or {}):
                return False
        except FlowError:
            strip.complete = False
    if len(strip.frames) > before or (before and strip.complete):
        if not cache.save(key, owner, strip, cfg["strip_limit_mb"], generation):
            return False
        # Show the timeline immediately even if the folder has never been opened.
        # Keep previously probed stream details when available.
        if strip.complete and not stop():
            from .watch_catalog import cached, remember
            metadata = cached(path, entry["Size"])
            if not metadata.get("duration") or metadata.get("mtime") != entry.get("mtime"):
                remember(path, entry["Size"], {"duration": strip.duration}, mtime=entry.get("mtime"))
    return strip.complete
