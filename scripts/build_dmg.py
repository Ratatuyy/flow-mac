"""Build a native-architecture macOS installer in a new, empty output directory."""
from pathlib import Path
import argparse
import hashlib
from importlib import metadata
import os
import platform
import plistlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


def run(*args, **kwargs):
    subprocess.run(args, cwd=ROOT, check=True, **kwargs)


def notices(folder):
    folder.mkdir()
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        shutil.copyfile(ROOT / name, folder / name)
    shutil.copyfile(Path(os.__file__).parent / "LICENSE.txt", folder / "Python.txt")
    for dist in metadata.distributions():
        for f in dist.files or []:
            if ".dist-info" in str(f) and f.name.upper().startswith(("LICENSE", "COPYING", "NOTICE")):
                shutil.copyfile(dist.locate_file(f), folder / (dist.name + "-" + f.name))


def installer(dmg, app, work):
    import dmgbuild

    run("xcrun", "swift", ROOT / "scripts/Installer.swift", work)
    dmgbuild.build_dmg(str(dmg), "Flow", settings={
        "files": [str(app), str(ROOT / "docs/Install.md")],
        "symlinks": {"Applications": "/Applications"},
        "background": str(work / "Install.png"),
        "icon": str(ROOT / "flow/Flow.icns"),
        "window_rect": ((240, 160), (512, 406)), "text_size": 13, "icon_size": 96,
        "icon_locations": {"Flow.app": (125, 138), "Applications": (387, 138), "Install.md": (256, 216)},
        # Setting FinderInfo on an already signed .app invalidates strict verification.
        "show_icon_preview": False,
    })


def build(output, identity, profile):
    arch = platform.machine()
    if sys.platform != "darwin" or arch not in ("arm64", "x86_64") or sys.prefix == sys.base_prefix:
        raise SystemExit("Use a dedicated macOS build venv")
    if bool(identity) != bool(profile) or identity == "-":
        raise SystemExit("Supply both Developer ID Application and notarytool keychain profile, or neither for testing")
    # The DMG ships its own runtime. Require the WAL-reset fix even if a
    # build machine still provides an older Python distribution.
    if sqlite3.sqlite_version_info < (3, 51, 3):
        raise SystemExit("Use a build runtime with SQLite 3.51.3 or later")
    output.mkdir(parents=True, exist_ok=False)
    name = f"Flow-{VERSION}-{arch}" + ("" if identity else "-test")
    with tempfile.TemporaryDirectory(prefix="flow-package-") as temp:
        work = Path(temp)
        stage = work / "image"
        stage.mkdir()
        app = stage / "Flow.app"
        run(sys.executable, "-m", "PyInstaller", "--clean", "--noconfirm", "--windowed", "--onedir",
            "--name", "Flow", "--osx-bundle-identifier", "com.flow.manager.queue",
            "--specpath", work, "--distpath", work / "dist", "--workpath", work / "obj",
            "--paths", ROOT, "--icon", ROOT / "flow/Flow.icns", "--collect-submodules", "flow",
            "--collect-all", "textual", "--collect-all", "rich", "--collect-submodules", "pygments",
            "--add-data", f"{ROOT / 'flow/skip_plugin'}:flow/skip_plugin",
            "--collect-data", "certifi", "--exclude-module", "tkinter",
            *(["--codesign-identity", identity] if identity else []),
            *(a for item in sorted((ROOT / "flow").iterdir()) if item.suffix in
              (".tcss", ".md", ".html", ".js", ".VERSION", ".LICENSE", ".svg")
              for a in ("--add-data", f"{item}:flow")), ROOT / "scripts/desktop_entry.py")
        (work / "dist/Flow.app").rename(app)
        info = app / "Contents/Info.plist"
        data = plistlib.loads(info.read_bytes())
        data.update(LSUIElement=True, CFBundleVersion=VERSION, CFBundleShortVersionString=VERSION,
                    LSMinimumSystemVersion="13.0", NSHighResolutionCapable=True)
        info.write_bytes(plistlib.dumps(data))
        notices(app / "Contents/Resources/Licenses")
        menu = app / "Contents/MacOS/FlowMenu"
        run("xcrun", "swiftc", "-swift-version", "5", "-O", "-parse-as-library",
            "-target", arch + "-apple-macosx13.0", "flow/MenuBar.swift", "flow/MenuWorkspace.swift",
            "flow/GrainProgress.swift", "flow/TransferEffects.swift", "-o", menu)
        # A Homebrew runtime may silently target only the build Mac's OS.
        # Inspect the bundled interpreter and all extension modules too.
        libraries = [p for p in (app / "Contents/Frameworks").rglob("*")
                     if p.is_file() and not p.is_symlink() and (p.suffix in (".so", ".dylib") or p.name == "Python")]
        if not libraries:
            raise SystemExit("Missing Python runtime")
        for binary in [menu, menu.with_name("Flow"), *libraries]:
            commands = subprocess.check_output(["otool", "-arch", arch, "-l", binary], text=True)
            targets = re.findall(r"\bminos (\d+)\.(\d+)", commands)
            if not targets or any((int(a), int(b)) > (13, 0) for a, b in targets):
                raise SystemExit(f"Check macOS 13 compatibility of {binary.name}: {targets}")

        def sign(path):
            run("codesign", "--force", "--sign", identity or "-", *(
                ["--timestamp", "--options", "runtime"] if identity else ["--timestamp=none"]), path)
        sign(menu)
        sign(app)
        run("codesign", "--verify", "--deep", "--strict", app)
        run(menu.with_name("Flow"), "--check", env={"PATH": "/usr/bin:/bin", "FLOW_HOME": str(work / "state")})
        run(menu.with_name("Flow"), "--check-ui", timeout=45, env={"PATH": "/usr/bin:/bin", "HOME": str(work)})
        dmg = output / (name + ".dmg")
        installer(dmg, app, work)
        if identity:
            sign(dmg)
            run("xcrun", "notarytool", "submit", dmg, "--keychain-profile", profile, "--wait")
            run("xcrun", "stapler", "staple", dmg)
            run("xcrun", "stapler", "validate", dmg)
        run("hdiutil", "verify", dmg)
        mounted = work / "verify-image"
        mounted.mkdir()
        run("hdiutil", "attach", "-readonly", "-nobrowse", "-noautoopen", "-mountpoint", mounted, dmg)
        try:
            run("codesign", "--verify", "--deep", "--strict", mounted / "Flow.app")
            if os.readlink(mounted / "Applications") != "/Applications" or not (mounted / "Install.md").is_file():
                raise SystemExit("Incomplete installer")
        finally:
            run("hdiutil", "detach", mounted)
        with dmg.open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        dmg.with_suffix(".dmg.sha256").write_text(f"{digest}  {dmg.name}\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--identity")
    parser.add_argument("--profile")
    args = parser.parse_args()
    build(args.output.resolve(), args.identity, args.profile)
