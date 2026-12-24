"""Local checks and an explicit, fixed list of optional Homebrew packages."""
from __future__ import annotations

import os
import platform
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .config import tool
from .i18n import translate as _t

PACKAGES = {
    "yt-dlp": (_t("Видео с сайтов"), ("yt-dlp",)),
    "deno": (_t("Поддержка YouTube"), ("deno",)),
    "ffmpeg": (_t("Звук и обработка видео"), ("ffmpeg", "ffprobe")),
    "rclone": (_t("Google Диск"), ("rclone",)),
    "iina": (_t("Просмотр видео"), ()),
    "transmission-cli": (_t("Торренты"), ("transmission-daemon",)),
}
BREW_SITE = "https://brew.sh/"
BREW_RELEASE = "https://github.com/Homebrew/brew/releases/latest"
IINA_SITE = "https://iina.io/"


def brew_page():
    return BREW_RELEASE if platform.machine() == "arm64" else BREW_SITE


def probe(name):
    if name == "iina":
        for folder in (Path("/Applications"), Path.home() / "Applications"):
            app = folder / "IINA.app/Contents/MacOS/IINA"
            if app.is_file():
                return "ok" if os.access(app, os.X_OK) else "broken"
        return "missing"
    try:
        path = tool(name)
    except RuntimeError:
        return "missing"
    flag = {"ffmpeg": "-version", "ffprobe": "-version", "rclone": "version"}.get(name, "--version")
    try:
        subprocess.run([path, flag], check=True, timeout=25 if name == "yt-dlp" else 8, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return "broken"
    return "ok"


def check_tools():
    commands = ["brew", "iina", *(n for _, names in PACKAGES.values() for n in names)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = dict(zip(commands, pool.map(probe, commands), strict=True))
    states = {"brew": results["brew"]}
    for package, (_, names) in PACKAGES.items():
        statuses = {results[name] for name in names or (package,)}
        states[package] = "broken" if "broken" in statuses else "missing" if "missing" in statuses else "ok"
    return states


def installation_status(db, now):
    """A crashed installer must not leave a permanent percentage in the menu."""
    record = db.setting("package_installation", {})
    if not isinstance(record, dict) or not record:
        return None
    try:
        if not (0 <= now - record["at"] < 1250 and isinstance(record["name"], str)
                and isinstance(record["pid"], int) and record["pid"] > 0
                and isinstance(record["done"], int) and isinstance(record["total"], int)
                and 0 <= record["done"] <= record["total"] <= len(PACKAGES) and record["total"]):
            return None
        os.kill(record["pid"], 0)
    except (KeyError, TypeError, OverflowError, OSError):
        return None
    result = {k: record[k] for k in ("done", "total", "name")}
    fraction = record.get("fraction")
    if isinstance(fraction, (int, float)) and 0 <= fraction <= 1:
        result["fraction"] = fraction
    return result


def download_fraction(package, line):
    # Homebrew prints one row per concurrent download. Never apply a manifest,
    # dependency or auto-update's byte counts to the selected program.
    import re

    line = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line)
    if not re.search(r"\b(?:Bottle|Formula|Cask) +" + re.escape(package) + r"(?= |\()", line):
        return None
    size = r"(\d+(?:[.,]\d+)?)\s*([kmgt]?)(?:i?B)"
    match = re.search(r"\b(?:Downloading|Verifying|Downloaded)\s+" + size + r"\s*/\s*" + size, line, re.I)
    if not match:
        return None

    def amount(n):
        exponent = ("", "k", "m", "g", "t").index(match[n + 1].lower())
        return float(match[n].replace(",", ".")) * 1000**exponent

    total = amount(3)
    return min(1.0, amount(1) / total) if total > 0 else None


def run_brew(args, package, progress):
    """Capture brew's progress without opening a Terminal window or saving its output."""
    import fcntl
    import pty
    import re
    import select
    import struct
    import termios
    import threading

    env = {**os.environ, "HOMEBREW_NO_INSTALL_UPGRADE": "1", "HOMEBREW_NO_INSTALL_CLEANUP": "1"}
    def run(terminal):
        subprocess.run(args, check=True, timeout=1200, stdin=subprocess.DEVNULL, stdout=terminal,
                       stderr=terminal, env=env)

    try:
        reader, writer = pty.openpty()
    except OSError:
        return run(subprocess.DEVNULL)
    stop = threading.Event()

    def consume():
        pending, last = "", -1
        while not stop.is_set():
            try:
                if not select.select([reader], [], [], .15)[0]:
                    continue
                data = os.read(reader, 32768)
                if not data:
                    return
            except OSError:
                return
            lines = re.split(r"[\r\n]|\x1b\[\??(?:2026l|[0-9]*[AB])", pending + data.decode("utf8", "replace"))
            pending = lines.pop()[-1024:]
            for line in lines:
                fraction = download_fraction(package, line)
                if fraction is not None and int(fraction * 100) > last:
                    last = int(fraction * 100)
                    try:
                        progress(package, fraction)
                    except RuntimeError:
                        pass  # Keep draining even if the setup window was closed.

    try:
        env["TERM"] = "xterm-256color"
        fcntl.ioctl(writer, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 128, 0, 0))
        thread = threading.Thread(target=consume, daemon=True)
        thread.start()
        try:
            run(writer)
        finally:
            os.close(writer)
            writer = None
            thread.join(.3)
            stop.set()
            thread.join(.3)
    finally:
        if writer is not None:
            os.close(writer)
        os.close(reader)


def install_tools(selected, progress):
    """Never run a shell, start a service, or install a package supplied by a form."""
    if not selected or set(selected) - PACKAGES.keys():
        raise ValueError(_t("Выберите программы из списка"))
    brew = tool("brew")
    failed = []
    for package in PACKAGES:
        if package not in selected:
            continue
        progress(package)
        args = [brew, "install", *(["--cask"] if package == "iina" else []), package]
        try:
            run_brew(args, package, progress)
        except (OSError, subprocess.SubprocessError):
            failed.append(package)
    return failed
