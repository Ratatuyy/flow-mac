"""Install an authenticated DMG only for the active desktop installation."""
import ctypes
import fcntl
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile
import time

from . import __version__, desktop, handoff, mac_agent, snapshots
from .installation import InstallError, idle_queue, location
from .i18n import translate as _t


def swap(a, b):
    """RENAME_SWAP leaves both bundles intact even if the updater is interrupted."""
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(os.fsencode(a), os.fsencode(b), 2):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def run(*args):
    subprocess.run(args, check=True, timeout=60, capture_output=True, stdin=subprocess.DEVNULL)


def quarantine(path):
    import uuid
    value = f"0081;{int(time.time()):x};Flow;{uuid.uuid4()}"
    run("/usr/bin/xattr", "-w", "com.apple.quarantine", value, str(path))


def ensure_quarantine(path):
    # Python's os.listxattr is Linux-only. Ask macOS which attributes ditto
    # copied, preserving the original flag, timestamp and download source.
    names = subprocess.check_output(["/usr/bin/xattr", str(path)], timeout=10,
                                    stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if b"com.apple.quarantine" not in names.splitlines():
        quarantine(path)


def check_bundle(candidate, version):
    info = plistlib.loads((candidate / "Contents/Info.plist").read_bytes())
    exe = candidate / mac_agent.MAIN
    if (candidate.resolve() != candidate or not exe.is_file() or exe.resolve() != exe
            or info.get("CFBundleIdentifier") != mac_agent.IDENTIFIER or info.get("CFBundleExecutable") != "Flow"
            or info.get("CFBundleShortVersionString") != version or info.get("CFBundleVersion") != version):
        raise InstallError(_t("Сборка не соответствует выбранной версии Flow."))
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", str(candidate))


def switch_and_launch(base, app, candidate, version, report=lambda message: None):
    with handoff.switch_window(base, version, report):
        snapshots.best_effort(base, interval=0)
        _switch_and_launch(base, app, candidate, version)


def _switch_and_launch(base, app, candidate, version):
    marker = base / "desktop-version"
    with (base / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with idle_queue(base, switching=True):
            if (mac_agent.installed_bundle(strict=True) != app or marker.is_symlink()
                    or marker.read_text().strip() != __version__):
                raise InstallError(_t("Установка Flow изменилась. Откройте приложение заново."))
            swap(app, candidate)
    # Use Launch Services and the normal first-launch path, including macOS
    # checks and service registration. Never run the copied binary directly.
    try:
        run("/usr/bin/open", "-n", str(app))
        for _ in range(600):
            if marker.read_text().strip() == version:
                return
            time.sleep(.2)
    except (OSError, subprocess.SubprocessError):
        pass
    with (base / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if marker.read_text().strip() == version:
            return
        if marker.read_text().strip() == __version__:
            with idle_queue(base, switching=True):
                check_bundle(app, version)
                swap(app, candidate)
    raise InstallError(_t("macOS не подтвердила запуск новой версии. Откройте Flow из «Программ» и проверьте обновления."))


def install_image(file, version, report):
    app = desktop.application()
    base, _ = location()
    if not desktop.frozen() or not desktop.recognized(app / mac_agent.MAIN):
        return False
    if not os.access(app.parent, os.W_OK) or base.stat().st_dev != app.stat().st_dev:
        return False
    report(_t("Проверяем приложение…"))
    with tempfile.TemporaryDirectory() as folder:
        mount = Path(folder).resolve() / "disk"
        mount.mkdir()
        run("/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-noautoopen",
            "-mountpoint", str(mount), str(file))
        try:
            source = mount / "Flow.app"
            check_bundle(source, version)
            # Keep a private rollback copy across process / power loss. Never
            # recursively clean this folder when switching ownership can race.
            backup = Path(tempfile.mkdtemp(prefix=".previous-", dir=base))
            candidate = backup / "Flow.app"
            run("/usr/bin/ditto", str(source), str(candidate))
            ensure_quarantine(candidate)
            check_bundle(candidate, version)
        finally:
            run("/usr/bin/hdiutil", "detach", str(mount))
    switch_and_launch(base, app, candidate, version, report)
    return True
