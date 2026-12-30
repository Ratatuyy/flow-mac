"""Opt-in access to exactly the Chrome folder bound to Flow, never a browser root.

Both the picker and the background reader run in the installed Flow.app. macOS
owns the permission. The selection is stored as a read-only, app-scoped URL
bookmark, never copied into the database or passed in argv or environment.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager, suppress
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import tempfile
import time

from .config import HOME, config
from .i18n import translate as _t
from .safety import FlowError

_GRANT = HOME / "youtube-chrome-access.bookmark"
_CHECKS = HOME / "youtube-access-checks"
_LIMIT = 65536


def blocked_message():
    return _t("macOS не разрешила Flow читать профиль Chrome.")


class QueueUnavailable(FlowError):
    """Background diagnostics timed out, with no evidence of a permission problem."""


def _bound():
    from .youtube_profile import _binding
    if sys.platform != "darwin" or not config().get("youtube_chrome_flow"):
        return None
    path = _binding(False)
    if path and not path.is_symlink() and path.is_dir() and path.resolve() == path:
        return path
    return None


def offered():
    try:
        return _bound() is not None
    except (OSError, RuntimeError, FlowError):
        return False


def forget():
    _GRANT.unlink(missing_ok=True)


def _save(data):
    if not 0 < len(data) <= _LIMIT:
        raise ValueError("bookmark size")
    with tempfile.TemporaryDirectory(dir=HOME) as temp:
        path = Path(temp) / "selection"
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as fp:
            fp.write(data)
        path.replace(_GRANT)


def _load():
    with os.fdopen(os.open(_GRANT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as fp:
        st = os.fstat(fp.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077
                or st.st_nlink != 1 or not 0 < st.st_size <= _LIMIT):
            raise ValueError("invalid bookmark")
        return fp.read(_LIMIT)


def _readable(folder):
    if not os.access(folder, os.R_OK | os.X_OK):
        return False
    # macOS may allow stat/access but deny directory enumeration to launchd.
    # Open and close the directory without collecting any names.
    try:
        with os.scandir(folder):
            pass
        network = folder / "Network"
        if network.is_symlink():
            return False
        for store in (folder / "Cookies", network / "Cookies"):
            try:
                mode = store.lstat().st_mode
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(mode) or not os.access(store, os.R_OK):
                return False
    except OSError:
        return False
    return True


@contextmanager
def read_access(folder):
    # Usual case, including other operating systems and unmanaged profiles.
    if sys.platform != "darwin" or not folder.is_dir():
        yield
        return
    with ExitStack() as stack:
        # Access is process-wide. Each concurrent request must hold its own
        # reference even if another transfer has already made it readable.
        if _GRANT.exists() and folder == _bound():
            try:
                stack.enter_context(_resolve(folder, _load()))
            except (ValueError, OSError, AttributeError):
                # The user may already have access independent of this bookmark.
                pass
        if not _readable(folder):
            raise FlowError(blocked_message())
        # Keep unrelated downloader errors outside the permission handler.
        yield


def verify_background(*, timeout=6):
    """Ask the active queue to check its own permission, only on explicit diagnostics.

    Only empty markers cross the process boundary. No caller-supplied paths,
    credentials or video links. Each caller waits for its own one-shot reply.
    """
    from . import services
    if (sys.platform != "darwin" or not services.owns_services()
            or not services.running("worker") or not offered()):
        return
    pending = _CHECKS / (secrets.token_hex(12) + ".pending")
    allowed, denied = pending.with_suffix(".ok"), pending.with_suffix(".blocked")
    for attempt in range(2):
        _CHECKS.mkdir(mode=0o700, exist_ok=True)
        if _CHECKS.is_symlink():
            raise OSError("invalid check directory")
        try:
            pending.touch(mode=0o600, exist_ok=False)
            break
        except FileNotFoundError:
            if attempt:
                raise  # Last concurrent check just removed the empty directory.
    try:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if allowed.exists():
                return
            if denied.exists():
                raise FlowError(blocked_message())
            time.sleep(.08)
        raise QueueUnavailable(_t("Очередь не ответила на проверку. Повторите попытку через несколько секунд."))
    finally:
        for marker in (pending, allowed, denied):
            with suppress(OSError):
                marker.unlink()
        with suppress(OSError):
            _CHECKS.rmdir()


def check_pending():
    try:
        return _CHECKS.is_dir() and not _CHECKS.is_symlink()
    except OSError:
        return False


def answer_checks():
    """Worker only. Probe the currently configured folder without opening a UI."""
    if not check_pending():
        return
    with suppress(OSError):
        for pending in _CHECKS.iterdir():
            if (len(pending.stem) != 24 or pending.suffix not in {".pending", ".ok", ".blocked"}
                    or any(c not in "0123456789abcdef" for c in pending.stem)):
                continue
            with suppress(OSError):
                entry = pending.lstat()
                if not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.getuid():
                    continue
                if not 0 <= time.time() - entry.st_mtime <= 12:
                    pending.unlink()
                    continue
                if pending.suffix != ".pending":
                    continue
                allowed = False
                try:
                    folder = _bound()
                    if folder:
                        with read_access(folder):
                            allowed = _readable(folder)
                except (OSError, RuntimeError, FlowError):
                    pass
                pending.replace(pending.with_suffix(".ok" if allowed else ".blocked"))
        with suppress(OSError):
            _CHECKS.rmdir()


def request():
    """UI worker: only the explicit button may launch the system picker."""
    from . import mac_agent
    if not offered() or not (bundle := mac_agent.installed_bundle()):
        raise FlowError(blocked_message())
    try:
        mac_agent.verify(bundle)

        def invoke(mode):
            return subprocess.run([str(bundle / mac_agent.MAIN), mode], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=600 if mode == "--choose-chrome-folder" else 15).returncode

        result = invoke("--choose-chrome-folder")
        if result == 2:
            return _t("Выбор отменён. Доступ не изменён.")
        if result == 3:
            raise FlowError(_t("Выберите только предложенную папку «Flow YouTube-…»."))
        if result or invoke("--check-chrome-folder"):
            raise FlowError(blocked_message())
    except (ValueError, OSError, subprocess.SubprocessError):
        raise FlowError(blocked_message()) from None
    return _t("Flow видит папку Chrome. Нажмите «Проверить доступ к YouTube» или повторите загрузку.")


def helper(*, choose):
    """Entry point of the installed app. No caller-supplied paths or grants."""
    from . import mac_agent
    try:
        folder = _bound()
        if not folder or not mac_agent.installed_bundle():
            return 1
        if choose:
            selection = _choose(folder)
            if not selection:
                return 2
            path, data = selection
            if folder != path or folder != _bound() or not data:
                return 3
            with _resolve(folder, data):
                if not _readable(folder):
                    return 1
            if folder != _bound():
                return 1
            _save(data)
        else:
            with read_access(folder):
                if not _readable(folder):
                    return 1
        return 0
    except (OSError, AttributeError, ValueError, RuntimeError, FlowError):
        return 1


# Foundation is part of macOS. Use a typed message signature per call so that
# concurrent queue and preview threads do not modify a shared ctypes prototype.
@contextmanager
def _foundation():
    import ctypes as c
    c.CDLL("/System/Library/Frameworks/Foundation.framework/Foundation")
    objc = c.CDLL("/usr/lib/libobjc.A.dylib")
    ptr = c.c_void_p
    for fn in (objc.objc_getClass, objc.sel_registerName):
        fn.argtypes = [c.c_char_p]
        fn.restype = ptr

    def send(receiver, selector, *args, result=ptr):
        if isinstance(receiver, str):
            receiver = objc.objc_getClass(receiver.encode())
        if not receiver:
            raise ValueError("missing Objective-C object")
        types = [type(a) for a in args]
        fn = c.CFUNCTYPE(result, ptr, ptr, *types)(("objc_msgSend", objc))
        return fn(receiver, objc.sel_registerName(selector.encode()), *args)

    pool = send("NSAutoreleasePool", "new")
    try:
        yield send
    finally:
        send(pool, "drain", result=None)


def _path(send, url):
    import ctypes as c
    raw = send(url, "fileSystemRepresentation", result=c.c_char_p)
    if not raw:
        raise ValueError("not a file URL")
    return Path(os.fsdecode(raw))


def _same_folder(path, folder):
    # NSURL can decompose letters in a macOS home directory. Only accept a
    # different spelling if it is canonically equivalent AND the same inode.
    import unicodedata
    if path.resolve() != path or folder.resolve() != folder:
        return False
    return path == folder or (
        unicodedata.normalize("NFC", str(path)) == unicodedata.normalize("NFC", str(folder))
        and path.samefile(folder)
    )


def _choose(folder):
    import ctypes as c
    c.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
    ptr = c.c_void_p
    with _foundation() as send:
        def string(text):
            return ptr(send("NSString", "stringWithUTF8String:", c.c_char_p(text.encode())))
        app = send("NSApplication", "sharedApplication")
        send(app, "setActivationPolicy:", c.c_long(1), result=c.c_bool)
        dialog = send("NSOpenPanel", "openPanel")
        for option, value in (("CanChooseDirectories", True), ("CanChooseFiles", False),
                              ("CanCreateDirectories", False), ("AllowsMultipleSelection", False),
                              ("ResolvesAliases", False)):
            send(dialog, "set" + option + ":", c.c_bool(value), result=None)
        url = send("NSURL", "fileURLWithPath:isDirectory:", string(str(folder)), c.c_bool(True))
        send(dialog, "setDirectoryURL:", ptr(url), result=None)
        send(dialog, "setPrompt:", string(_t("Выбрать")), result=None)
        send(dialog, "setMessage:", string(_t("Выберите папку «Flow YouTube-…». Flow запомнит доступ на чтение только к этому профилю.")), result=None)
        send(app, "activateIgnoringOtherApps:", c.c_bool(True), result=None)
        if send(dialog, "runModal", result=c.c_long) != 1:
            return None
        selected = send(dialog, "URL")
        path = _path(send, selected)
        if not _same_folder(path, folder):
            return path, b""
        return folder, _bookmark(send, selected)


def _bookmark(send, url):
    import ctypes as c
    # NSURLBookmarkCreationWithSecurityScope | SecurityScopeAllowOnlyReadAccess
    data = send(url, "bookmarkDataWithOptions:includingResourceValuesForKeys:relativeToURL:error:",
                c.c_ulong((1 << 11) | (1 << 12)), c.c_void_p(), c.c_void_p(), c.c_void_p())
    size = send(data, "length", result=c.c_ulong)
    if not 0 < size <= _LIMIT:
        raise ValueError("invalid bookmark")
    return c.string_at(send(data, "bytes"), size)


@contextmanager
def _resolve(folder, data):
    import ctypes as c
    with _foundation() as send:
        blob = send("NSData", "dataWithBytes:length:", c.c_char_p(data), c.c_ulong(len(data)))
        # WithSecurityScope | WithoutUI | WithoutMounting. Never follow a move.
        stale = c.c_bool()
        url = send("NSURL", "URLByResolvingBookmarkData:options:relativeToURL:bookmarkDataIsStale:error:",
                   c.c_void_p(blob), c.c_ulong((1 << 10) | (1 << 9) | (1 << 8)),
                   c.c_void_p(), c.pointer(stale), c.c_void_p())
        if (stale.value or not _same_folder(_path(send, url), folder)
                or not send(url, "startAccessingSecurityScopedResource", result=c.c_bool)):
            raise ValueError("denied or moved")
        try:
            yield
        finally:
            send(url, "stopAccessingSecurityScopedResource", result=None)
