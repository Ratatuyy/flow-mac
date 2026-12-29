"""Entry points for the relocatable, self-contained macOS app."""
from __future__ import annotations

import asyncio
import fcntl
from functools import lru_cache
import os
from pathlib import Path
import plistlib
import sqlite3
import subprocess
import sys


def frozen():
    return bool(getattr(sys, "frozen", False)) and sys.platform == "darwin"


def application():
    app = Path(sys.executable).resolve().parents[2]
    if "AppTranslocation" in app.parts:
        return installed_original(app)
    return app


@lru_cache(maxsize=2)
def installed_original(app):
    """Map a Gatekeeper launch only to the identical, verified installed build."""
    from .desktop_update import check_bundle
    from .installation import InstallError, location
    from .mac_agent import MAIN
    from . import __version__
    if app.parent.name != "d" or app.parent.parent.parent.name != "AppTranslocation":
        return app
    try:
        _, launcher = location()
        # Never adopt a disk image or register a link to a temporary mount.
        # Refuse an ambiguous installation or a different release with the same ID.
        matches = [path for path in app_paths() if recognized(path / MAIN)
                   and (not os.path.lexists(launcher) or launcher.resolve() == path / MAIN)]
        if len(matches) == 1:
            original = matches[0]
            check_bundle(app, __version__)
            check_bundle(original, __version__)
            from .snapshots import digest
            if all(digest(app / part) == digest(original / part)
                   for part in (MAIN, "Contents/Info.plist", "Contents/_CodeSignature/CodeResources")):
                return original
    except (OSError, ValueError, InstallError, subprocess.SubprocessError, plistlib.InvalidFileException):
        pass
    return app


def app_paths():
    return (Path("/Applications/Flow.app"), Path.home().resolve() / "Applications/Flow.app")


def recognized(target):
    from .mac_agent import MAIN, IDENTIFIER
    for app in app_paths():
        if target == app / MAIN and app.resolve() == app:
            try:
                data = plistlib.loads((app / "Contents/Info.plist").read_bytes())
                return data.get("CFBundleIdentifier") == IDENTIFIER and data.get("CFBundleExecutable") == "Flow"
            except (OSError, ValueError, plistlib.InvalidFileException):
                return False
    return False


def profile_install():
    """Register the same CLI and worker as a source install. Never install off the image."""
    from . import __version__, services, mac_agent
    from .installation import activate, current_target, location
    from .config import config
    app = application()
    target = app / mac_agent.MAIN
    if not recognized(target):
        raise ValueError("location")
    base, launcher = location()
    from .recovery import startup
    if not startup(gui=True):
        raise SystemExit(1)
    with (base / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        marker = base / "desktop-version"
        replacing = marker.is_file() and marker.read_text().strip() != __version__
        if (current_target(base, launcher) != target or not marker.is_file()
                or marker.read_text().strip() != __version__):
            mac_agent.verify(app)
            activate(target)
            if not marker.is_symlink():
                import tempfile
                with tempfile.TemporaryDirectory(dir=base) as folder:
                    ready = Path(folder) / marker.name
                    ready.write_text(__version__ + "\n")
                    ready.replace(marker)
    from .shell import enable
    enable()
    if config()["background"]:
        services.ensure_worker()
    mac_agent.open_interface(after_update=replacing)


def parent_is(binary):
    import ctypes
    path = ctypes.create_string_buffer(4096)
    return (ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidpath(os.getppid(), path, len(path)) > 0
            and os.fsdecode(path.value) == str(binary))


def launch():
    from . import __version__
    from .mac_agent import MAIN
    from .installation import current_target, location, InstallError
    from .safety import FlowError
    os.environ["PATH"] = os.pathsep.join(dict.fromkeys([
        *os.environ.get("PATH", os.defpath).split(os.pathsep), "/opt/homebrew/bin", "/usr/local/bin"]))
    args = sys.argv[1:]
    if args[:1] == ["-I"] and args[1:3] in (["-m", "flow.trial"], ["-m", "flow"]):
        del sys.argv[1]
        args = sys.argv[1:]
    exe = application() / MAIN
    if args == ["--check"]:
        from .help_view import topics
        from . import worker, menu_ui, menubar
        assert worker.worker and menu_ui.main and menubar.main and list(topics())
        print(__version__)
        return
    if not args and not (sys.stdin and sys.stdin.isatty()):
        try:
            profile_install()
        except (InstallError, FlowError, OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
            from .i18n import LANGUAGE
            if "AppTranslocation" in application().parts:
                msg = ("macOS открыла временную копию Flow. Закройте образ и откройте Flow из «Программ». "
                       "Если установка не завершена, замените Flow в «Программах» через Finder."
                       if LANGUAGE != "en" else "macOS launched a temporary copy. Eject the disk image and open Flow "
                       "in Applications. If necessary, replace Flow there using Finder.")
            elif application() not in app_paths():
                msg = ("Перетащите Flow в «Программы» и откройте оттуда." if LANGUAGE != "en"
                       else "Drag Flow to Applications and open it there.")
            elif isinstance(exc, sqlite3.Error):
                from .recovery import explain
                msg = explain(exc)
            elif isinstance(exc, (InstallError, FlowError)):
                msg = str(exc)
            else:
                msg = ("Не удалось запустить Flow. Проверьте копию в «Программах» и доступ к папке пользователя."
                       if LANGUAGE != "en" else "Check your copy in Applications and access to your home folder.")
            subprocess.run(["/usr/bin/osascript", "-e", 'on run argv\ndisplay alert "Flow" message (item 1 of argv)\nend run', msg])
            raise SystemExit(1) from None
        return
    if args in (["--choose-chrome-folder"], ["--check-chrome-folder"]):
        if current_target(*location()) != exe:
            raise SystemExit(78)
        from .chrome_access import helper
        raise SystemExit(helper(choose=args == ["--choose-chrome-folder"]))
    if args in (["--workspace"], ["--prepare"], ["--menu"], ["--worker"]):
        if current_target(*location()) != exe:
            raise SystemExit(78)
        if args == ["--worker"]:
            from .worker import worker
            return worker()
        if args == ["--menu"]:
            from .menubar import main
            return main()
        if not parent_is(exe.with_name("FlowMenu")):
            raise SystemExit(77)
        from .menu_ui import main
        return asyncio.run(main())
    if args == ["--torrent-monitor"]:
        if not parent_is(exe):
            raise SystemExit(77)
        from .torrent_supervisor import monitor
        from .services import torrent_command
        return monitor(torrent_command())
    if len(args) == 2 and args[0] == "--focus-player":
        from .player_focus import activate
        raise SystemExit(0 if args[1].isdecimal() and activate(int(args[1])) else 1)
    if args[:2] == ["-m", "flow.trial"] and len(args) == 2:
        from .trial import run
        return run()
    if args[:2] == ["-m", "flow"]:
        del sys.argv[1:3]
    from .cli import main
    return main()
