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
            subprocess.run(args, check=True, timeout=1200, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           env={**os.environ, "HOMEBREW_NO_INSTALL_UPGRADE": "1",
                                "HOMEBREW_NO_INSTALL_CLEANUP": "1"})
        except (OSError, subprocess.SubprocessError):
            failed.append(package)
    return failed
