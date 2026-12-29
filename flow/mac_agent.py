"""Build a single-purpose native worker in this version's managed environment."""
from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from xml.parsers.expat import ExpatError

from . import __version__
from .installation import InstallError, current_target, location

IDENTIFIER = "com.flow.manager.queue"
MAIN = Path("Contents/MacOS/Flow")
SETTINGS_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"


def installed_bundle(*, strict=False):
    if sys.platform != "darwin":
        return None
    try:
        base, launcher = location()
        target = current_target(base, launcher)
    except (OSError, InstallError):
        return None
    from .desktop import frozen, application
    if frozen():
        return application() if target == application() / MAIN else None
    if target is None or target.parent.parent != Path(sys.prefix):
        return None
    bundle = target.parent.parent / "Flow.app"
    main = bundle / MAIN
    if not os.path.lexists(bundle):
        return None
    if (not bundle.is_dir() or bundle.resolve() != bundle or not main.is_file()
            or main.resolve() != main or not os.access(main, os.X_OK)):
        if strict:
            raise ValueError("Invalid Flow.app")
        return None
    return bundle


def reveal(bundle):
    if bundle is None or installed_bundle(strict=True) != bundle:
        raise ValueError("Not the active installation")
    verify(bundle)
    helper = (bundle / MAIN).with_name("FlowMenu")
    if not helper.exists() and Path(sys.prefix) == bundle.parent:
        helper = bundle.parent / "bin/FlowMenu"
    if helper.is_file() and helper.resolve() == helper and os.access(helper, os.X_OK):
        from .i18n import LANGUAGE
        subprocess.Popen([str(helper), "--privacy", LANGUAGE], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        _run("/usr/bin/open", "-R", str(bundle))
    _run("/usr/bin/open", SETTINGS_URL)


def open_from_finder():
    from .recovery import startup
    if startup(gui=True):
        open_interface()


def open_interface(*, after_update=False):
    """Finder requests presentation only. It never changes the menu preference."""
    from . import menubar
    from .safety import FlowError
    if installed_bundle(strict=True) is None:
        raise ValueError("Inactive Flow")
    if menubar.enabled():
        try:
            menubar.allow_launch()
            if after_update:
                menubar.reopen_after_update()
            else:
                menubar.request_panel()
            return
        except (FlowError, OSError, subprocess.SubprocessError):
            pass
    menubar.open_terminal(False)


def shortcut():
    return Path.home() / "Applications/Flow.app"


def _register_replacement(active, previous):
    """Keep obsolete virtualenv bundles out of Launch Services. Never touch TCC."""
    if not previous or previous.parts[-2:] != ("bin", "flow"):
        return
    old = previous.parent.parent / "Flow.app"
    if old == active:
        return
    tool = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
    try:
        base, launcher = location()
        versions = base / "versions"
        if (active.parent.parent != versions or old.parent.parent != versions
                or launcher.resolve(strict=True) != active.parent / "bin/flow"
                or shortcut().resolve(strict=True) != active):
            return
        for bundle in (active, old):
            if (bundle.resolve(strict=True) != bundle or bundle.stat().st_uid != os.getuid()
                    or not (bundle / MAIN).is_file()):
                return
            try:
                info = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
            except (plistlib.InvalidFileException, ExpatError, ValueError, TypeError, OverflowError):
                return
            if (not isinstance(info, dict) or info.get("CFBundleIdentifier") != IDENTIFIER
                    or info.get("CFBundleExecutable") != "Flow"):
                return
        _run(tool, "-f", str(active), timeout=4)
        _run(tool, "-u", str(old), timeout=4)
    except (OSError, RuntimeError, InstallError, ValueError, subprocess.SubprocessError):
        # An unavailable Launch Services utility must not invalidate an installation.
        return


def link_application(target, previous):
    """Only update a link we own. Never replace an existing application."""
    if sys.platform != "darwin" or target != Path(sys.prefix) / "bin/flow":
        return
    bundle = target.parent.parent / "Flow.app"
    link = shortcut()
    if not bundle.is_dir() or link.parent.is_symlink():
        return
    try:
        link.parent.mkdir(exist_ok=True)
        if not os.path.lexists(link):
            link.symlink_to(bundle)
        elif previous and link.is_symlink() and link.readlink() == previous.parent.parent / "Flow.app":
            if link.readlink() != bundle:
                from .installation import switch_link
                switch_link(link, bundle)
        if link.is_symlink() and link.readlink() == bundle:
            _register_replacement(bundle, previous)
    except OSError:
        # The optional shortcut must never prevent activation or roll back a working queue.
        return


def _run(*args, timeout=15):
    return subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, check=True,
                          text=True, timeout=timeout).stdout.strip()


def verify(bundle):
    info = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
    if (info.get("CFBundleIdentifier") != IDENTIFIER or info.get("CFBundleExecutable") != "Flow"
            or info.get("CFBundleShortVersionString") != __version__):
        raise ValueError("Unexpected Flow.app")
    _run("/usr/bin/codesign", "--verify", "--strict", str(bundle))
    if _run(str(bundle / MAIN), "--check") != __version__:
        raise ValueError("Unexpected runtime version")


def _library():
    framework = sysconfig.get_config_var("PYTHONFRAMEWORK")
    if framework:
        lib = Path(sys.base_prefix) / framework
    else:
        lib = Path(sysconfig.get_config_var("LIBDIR")) / sysconfig.get_config_var("LDLIBRARY")
    if not lib.is_file() or lib.suffix == ".a":
        raise OSError("Shared CPython runtime unavailable")
    return lib


def build(env):
    """Compile before activating. Publish only a complete, verified bundle."""
    target = env / "Flow.app"
    if target.is_symlink():
        raise ValueError("Unexpected symlink")
    if target.exists():
        verify(target)
        return
    with tempfile.TemporaryDirectory(prefix=".native-", dir=env) as directory:
        root = Path(directory)
        app = root / "Flow.app"
        (app / MAIN).parent.mkdir(parents=True)
        resources = app / "Contents/Resources"
        resources.mkdir()
        shutil.copyfile(Path(__file__).with_name("Flow.icns"), resources / "Flow.icns")
        paths = {"FLOW_ENV": env, "FLOW_PYTHON": env / "bin/python",
                 "FLOW_BASE": sys.base_prefix, "FLOW_PACKAGES": sysconfig.get_path("purelib")}
        (root / "FlowBuild.h").write_text("".join(
            f"#define {name} {json.dumps(str(path), ensure_ascii=False)}\n" for name, path in paths.items()))
        info = dict(CFBundleIdentifier=IDENTIFIER, CFBundlePackageType="APPL", CFBundleExecutable="Flow",
                    CFBundleDisplayName="Flow", CFBundleName="Flow", CFBundleIconFile="Flow.icns", LSUIElement=True,
                    CFBundleVersion=__version__, CFBundleShortVersionString=__version__)
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
        _run("/usr/bin/xcrun", "clang", "-O2", "-fobjc-arc", "-I", str(root),
             "-I", sysconfig.get_path("include"), str(Path(__file__).with_name("FlowAgent.m")),
             str(_library()), "-framework", "AppKit", "-o", str(app / MAIN), timeout=60)
        _run("/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none", str(app))
        verify(app)
        app.rename(target)


def prepare(target):
    if sys.platform != "darwin" or target != Path(sys.prefix) / "bin/flow":
        return
    # Command Line Tools are optional on older terminal-only installations.
    try:
        _run("/usr/bin/xcode-select", "-p")
    except (OSError, subprocess.SubprocessError):
        return
    build(target.parent.parent)
