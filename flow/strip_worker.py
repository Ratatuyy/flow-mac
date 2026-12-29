"""Best-effort filmstrips. Transfer threads only hand off tiny, private receipts."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from functools import cache
from pathlib import Path

from .config import GIB, HOME, valid_strip_folder
from .safety import join, remote, safe_relative
from .storage import listing
from .watch_library import VIDEO, media_kind

_PENDING = HOME / "strip-pending"
_IDLE = 20
_RESCAN = 1800
_DATALESS = getattr(stat, "SF_DATALESS", 0x40000000)
_HEADROOM = 80 * 1024**2  # One complete 600 x 128 KiB strip before the cache is trimmed.


def required_space(cfg):
    return float(cfg.get("min_free_gib", 15)) * GIB + _HEADROOM


def _generation():
    from .strip_cache import generation
    return generation()


def _write(path, value):
    _PENDING.mkdir(mode=0o700, exist_ok=True)
    if _PENDING.is_symlink():
        return
    fd, name = tempfile.mkstemp(dir=_PENDING)
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(value, out, separators=(",", ":"))
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def _stamp(path):
    try:
        s = Path(path).lstat()
        # Don't turn Finder cloud placeholders into implicit downloads.
        if stat.S_ISREG(s.st_mode) and s.st_size and not getattr(s, "st_flags", 0) & _DATALESS:
            return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]
    except OSError:
        pass


def _direct(path):
    # Never follow a selected directory that was replaced by a symlink.
    p = Path(path)
    try:
        return p.is_absolute() and p.resolve(strict=True) == p
    except (OSError, RuntimeError):
        return False


def _video(path):
    if not valid_strip_folder(path):
        return False
    media = Path(path.split(":", 1)[1] if remote(path) else path)
    return not media.name.startswith(".") and media.suffix.lower() in VIDEO


class Outputs:
    """Never keep a descriptor, a clone or a hard link to a file due for cleanup."""

    def __init__(self, cfg):
        self.enabled = cfg.get("strip_auto", True)
        self.items = {}

    def add(self, path, origin=None, md5=None):
        path = str(path)
        if self.enabled and _video(path):
            hint = None
            if origin and md5 and remote(path) and (stamp := _stamp(origin)):
                hint = [str(origin), stamp, md5]
            self.items[path] = hint

    def commit(self, job, db):
        if not self.enabled:
            return
        try:
            if job["kind"] == "cloud":
                # Cloud downloads publish directly on their destination volume.
                completed = db.get(job["id"])
                output = completed["output"]
                rows = completed["meta"].get("cloud_contents")
                if rows is None:
                    self.add(output)
                else:
                    for row in rows:
                        if not row["directory"]:
                            self.add(join(output, row["path"]))
            if self.items:
                queue = _PENDING / (hashlib.sha256(job["id"].encode()).hexdigest() + ".json")
                _write(queue, {"created": time.time_ns(), "items": self.items})
        except Exception:
            # An optional cache cannot change a completed job or delay cleanup on retry.
            pass


@cache
def _mac_probes():
    import ctypes as ct

    cg = ct.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    idle = cg.CGEventSourceSecondsSinceLastEventType
    idle.argtypes = [ct.c_int32, ct.c_uint32]
    idle.restype = ct.c_double
    ct.CDLL("/System/Library/Frameworks/Foundation.framework/Foundation")
    objc = ct.CDLL("/usr/lib/libobjc.A.dylib")
    objc.objc_getClass.argtypes = objc.sel_registerName.argtypes = [ct.c_char_p]
    objc.objc_getClass.restype = objc.sel_registerName.restype = ct.c_void_p
    return idle, objc


def _mac_idle():
    """No screen or input capture. Only elapsed idle seconds and thermal state."""
    import ctypes as ct

    if sys.platform != "darwin":
        return True
    idle, objc = _mac_probes()
    if idle(0, 0xFFFFFFFF) < _IDLE:
        return False
    send = objc.objc_msgSend
    send.argtypes = [ct.c_void_p, ct.c_void_p]
    send.restype = ct.c_void_p
    pool = send(objc.objc_getClass(b"NSAutoreleasePool"), objc.sel_registerName(b"new"))
    try:
        info = send(objc.objc_getClass(b"NSProcessInfo"), objc.sel_registerName(b"processInfo"))
        send.restype = ct.c_long
        return bool(info) and send(info, objc.sel_registerName(b"thermalState")) < 2
    finally:
        send.restype = None
        send(pool, objc.sel_registerName(b"drain"))


def _on_ac():
    return sys.platform != "darwin" or "AC Power" in subprocess.check_output(
        ["/usr/bin/pmset", "-g", "batt"], text=True, stderr=subprocess.DEVNULL, timeout=2
    )


class _Stop:
    def __init__(self, quit_event, pause, reserve):
        self.quit = quit_event
        self.pause = pause
        self.reserve = reserve
        self.generation = _generation()
        self.check_idle = self.check_power = 0

    def __call__(self):
        if self.quit.is_set() or self.pause.is_set():
            return True
        now = time.monotonic()
        if now >= self.check_idle:
            from .strip_prepare import watching

            self.check_idle = now + .5
            if (watching() or _generation() != self.generation or not _mac_idle()
                    or shutil.disk_usage(HOME).free < self.reserve):
                self.pause.set()
        if not self.pause.is_set() and now >= self.check_power:
            self.check_power = now + 15
            if not _on_ac():
                self.pause.set()
        return self.quit.is_set() or self.pause.is_set()


def _prepare(path, stop, hint=None):
    from .strip_prepare import prepare

    if not _video(path) or (not remote(path) and not _stamp(path)):
        return True
    origin = None
    if hint and len(hint) == 3 and hint[1] and _direct(hint[0]) and hint[1] == _stamp(hint[0]):
        origin = (hint[0], hint[2])
    return prepare(path, stop, origin=origin)


def _resume(file, stop):
    try:
        receipt = json.loads(file.read_text())
        items = receipt["items"]
        if not isinstance(items, dict) or receipt["created"] <= stop.generation:
            raise ValueError
    except (ValueError, TypeError, KeyError):
        file.unlink(missing_ok=True)
        return
    before = len(items)
    try:
        for path, hint in list(items.items()):
            if stop():
                break
            try:
                if _prepare(path, stop, hint):
                    del items[path]
            except Exception:
                continue  # A failed file must not block the rest of a series.
    finally:
        if not items:
            file.unlink(missing_ok=True)
        elif len(items) < before:
            _write(file, receipt)


def _folder(folder, stop, manifest):
    """Direct children only. Remember versions so eviction doesn't trigger a re-download."""
    if remote(folder):
        from .drive_upload import remote_config
        if not remote_config(folder) or stop():
            return
    elif not _direct(folder):
        return
    if manifest.is_symlink():
        return
    try:
        saved = json.loads(manifest.read_text())
        seen = set(saved["seen"])
        if saved["generation"] != stop.generation:
            # After a manual clear, skip the interrupted batch too. Files
            # arriving after the clear are still eligible.
            seen.update(saved.get("pending", []))
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        seen = set()
    versions = {}
    for row in listing(folder, cancel=stop):
        if stop():
            return
        name = row["Path"]
        if "/" in name or "\\" in name or name.startswith(".") or media_kind(row) != "video":
            continue
        path = join(folder, safe_relative(name))
        stamp = [row.get(k) for k in ("ID", "Size", "ModTime")] if remote(path) else _stamp(path)
        key = hashlib.sha256(json.dumps([path, stamp]).encode()).hexdigest()
        versions[key] = path
    seen.intersection_update(versions)
    try:
        for key, path in versions.items():
            if stop():
                return
            if key not in seen and _prepare(path, stop):
                seen.add(key)
    finally:
        _write(manifest, {"seen": sorted(seen), "pending": sorted(versions.keys() - seen),
                          "generation": stop.generation})


class StripWorker:
    """Polled by the existing queue owner. No dedicated watcher or transfer pool slot."""

    def __init__(self, quit_event):
        self.quit = quit_event
        self.cancel = threading.Event()
        self.thread = None
        self.options = None
        self.due = time.monotonic() + _IDLE
        self.scans = {}
        self.retry = 60

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.pause()
        if self.thread:
            self.thread.join()

    @property
    def running(self):
        return bool(self.thread and self.thread.is_alive())

    def pause(self):
        self.cancel.set()
        self.due = time.monotonic() + _IDLE

    def poll(self, cfg):
        folders = tuple(f for f in cfg.get("strip_folders", []) if valid_strip_folder(f))
        reserve = required_space(cfg)
        options = (cfg.get("strip_auto", True), folders, reserve, cfg.get("strip_limit_mb", 1024))
        if options != self.options:
            if self.options is not None:
                self.pause()
            self.options = options
        if self.running or self.quit.is_set() or time.monotonic() < self.due:
            return
        self.cancel = threading.Event()
        self.due = float("inf")
        self.thread = threading.Thread(target=self._run, args=(options,), name="flow-strips", daemon=True)
        try:
            self.thread.start()
        except RuntimeError:  # Thread exhaustion must not stall the queue.
            self.thread = None
            self.due = time.monotonic() + 300

    def _run(self, options):
        auto, folders, reserve, _ = options
        try:
            if sys.platform == "darwin":
                import ctypes
                ctypes.CDLL(None).pthread_set_qos_class_self_np(0x09, 0)  # QOS_CLASS_BACKGROUND
            if _PENDING.is_symlink():
                return
            stop = _Stop(self.quit, self.cancel, reserve)
            manifests = {_PENDING / (hashlib.sha256(f.encode()).hexdigest() + ".seen"): f for f in folders}
            for path in _PENDING.glob("*.seen"):
                if path not in manifests:
                    path.unlink(missing_ok=True)
            pending = False
            for path in _PENDING.glob("*.json"):
                if path.is_symlink():
                    continue
                if not auto:
                    path.unlink(missing_ok=True)
                else:
                    _resume(path, stop)
                    pending |= path.exists()
                    if stop():
                        return
            if pending:
                self.due = min(self.due, time.monotonic() + self.retry)
                self.retry = min(_RESCAN, self.retry * 2)
            else:
                self.retry = 60
            for old in self.scans.keys() - set(folders):
                self.scans.pop(old, None)
            for manifest, folder in manifests.items():
                if time.monotonic() < self.scans.get(folder, 0):
                    continue
                if stop():
                    return
                try:
                    _folder(folder, stop, manifest)
                except Exception:
                    self.due = min(self.due, time.monotonic() + 300)
                    continue
                if not stop():
                    self.scans[folder] = time.monotonic() + _RESCAN
        except Exception:
            # Never log a private path or fail a user transfer on a cache error.
            self.due = min(self.due, time.monotonic() + 300)
        finally:
            if self.cancel.is_set():
                self.due = min(self.due, time.monotonic() + 30)
            for stamp in self.scans.values():
                if stamp > time.monotonic():
                    self.due = min(self.due, stamp)
