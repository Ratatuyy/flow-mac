"""Check video dependencies without running Homebrew updates or accessing accounts."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import fcntl
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

import httpx

from .config import HOME, tool
from .db import Database
from .installation import InstallError, idle_queue

NAMES = ("yt-dlp", "deno", "ffmpeg")
API = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"
LIMIT = 100 * 1024 * 1024


@dataclass(frozen=True)
class Program:
    name: str
    current: str
    latest: str
    brew: bool

    @property
    def outdated(self):
        return bool(self.latest and self.current and numbers(self.current) < numbers(self.latest))

    @property
    def can_upgrade(self):
        return self.outdated and (self.brew or self.name == "yt-dlp")


def numbers(text):
    return tuple(map(int, text.split(".")))


def local_version(name, binary):
    cmd = {"yt-dlp": ["--ignore-config", "--version"], "ffmpeg": ["-version"], "deno": ["--version"]}[name]
    try:
        result = subprocess.run([str(binary), *cmd], check=True, capture_output=True, text=True,
                                stdin=subprocess.DEVNULL, timeout=25)
        match = re.search(r"\b\d{1,6}(?:\.\d{1,6}){1,4}\b", result.stdout.partition("\n")[0])
        return match[0] if match else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def release(name):
    if name not in NAMES:
        raise ValueError(name)
    url = API if name == "yt-dlp" else f"https://formulae.brew.sh/api/formula/{name}.json"
    r = httpx.get(url, timeout=7, trust_env=False)
    r.raise_for_status()
    data = r.json()
    if name == "yt-dlp":
        if data.get("draft") is not False or data.get("prerelease") is not False:
            raise ValueError(name)
        version = data["tag_name"]
    else:
        version = data["versions"]["stable"]
    if not isinstance(version, str) or not re.fullmatch(r"\d{1,6}(?:\.\d{1,6}){1,4}", version):
        raise ValueError(name)
    return version, data


def check_one(name, refresh):
    try:
        path = Path(tool(name))
    except RuntimeError:
        return Program(name, "", "", False)
    resolved = path.resolve()
    brew = any(resolved.is_relative_to(Path(prefix) / "Cellar" / name)
               for prefix in ("/opt/homebrew", "/usr/local"))
    current = local_version(name, path)
    db = Database()
    key = "upstream." + name
    cached = db.setting(key, {})
    now = time.time()
    if (not refresh and isinstance(cached, dict) and isinstance(cached.get("time"), (int, float))
            and 0 <= now - cached["time"] < 86400
            and re.fullmatch(r"\d{1,6}(?:\.\d{1,6}){1,4}", str(cached.get("version", "")))):
        latest = cached["version"]
    else:
        try:
            latest, _ = release(name)
            db.set_setting(key, {"time": now, "version": latest})
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError):
            latest = ""
    return Program(name, current, latest, brew)


def inspect(refresh=False):
    with ThreadPoolExecutor(max_workers=3) as pool:
        return list(pool.map(lambda name: check_one(name, refresh), NAMES))


def install_loader(expected):
    # Third-party installations are left intact. Use an independent, verified
    # binary only for this Flow profile. Never run it before checking its digest.
    version, data = release("yt-dlp")
    if version != expected:
        raise ValueError("release changed")
    link = f"https://github.com/yt-dlp/yt-dlp/releases/download/{version}/yt-dlp_macos"
    asset = next((a for a in data["assets"] if a["name"] == "yt-dlp_macos"), None)
    if not asset or asset["browser_download_url"] != link or not 0 < asset["size"] <= LIMIT:
        raise ValueError("asset")
    folder = HOME / "tools"
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink():
        raise ValueError("tools folder")
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        path = Path(temp) / "yt-dlp"
        digest = hashlib.sha256()
        with httpx.stream("GET", link, follow_redirects=True, timeout=45, trust_env=False) as r:
            r.raise_for_status()
            with path.open("xb") as file:
                for chunk in r.iter_bytes():
                    if file.tell() + len(chunk) > asset["size"]:
                        raise ValueError("size")
                    file.write(chunk)
                    digest.update(chunk)
        if path.stat().st_size != asset["size"] or asset.get("digest") != "sha256:" + digest.hexdigest():
            raise ValueError("digest")
        path.chmod(0o700)
        if local_version("yt-dlp", path) != expected:
            raise ValueError("version")
        with idle_queue(HOME):
            path.replace(folder / "yt-dlp")


def upgrade(programs):
    with (HOME / "video-tools.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with idle_queue(HOME):
            pass
        packages = []
        for item in programs:
            if item.name not in NAMES or not item.can_upgrade:
                continue
            actual = check_one(item.name, False)
            if actual != item:
                raise InstallError("changed")
            if item.brew:
                packages.append(item.name)
            elif item.name == "yt-dlp":
                install_loader(item.latest)
        if packages:
            with idle_queue(HOME):
                pass  # Never keep a SQLite write lock while Homebrew runs.
            subprocess.run([tool("brew"), "upgrade", "--formula", *packages], timeout=1200, check=True,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           env={**os.environ, "HOMEBREW_NO_INSTALL_CLEANUP": "1"})
