"""Opt-in installation from a stable GitHub release, never from a moving branch."""
from __future__ import annotations

from email.utils import parsedate_to_datetime
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

import httpx

from . import __version__
from .db import Database
from .desktop import frozen
from .installation import InstallError, current_target, idle_queue, install, location
from .i18n import translate as _t

REPO = "Ratatuyy/flow-mac"
ORIGIN = "https://github.com/" + REPO + ".git"
POLL_SECONDS = 60


def api(path):
    endpoint = f"repos/{REPO}/{path}"
    try:
        if gh := shutil.which("gh"):
            result = subprocess.run([gh, "api", "--hostname", "github.com", endpoint],
                                    capture_output=True, text=True, timeout=12, stdin=subprocess.DEVNULL,
                                    env={**os.environ, "GH_PROMPT_DISABLED": "1"})
            if not result.returncode:
                return json.loads(result.stdout)
        # A public release also works without gh. Never copy credentials from gh to HTTP.
        response = httpx.get("https://api.github.com/" + endpoint, timeout=8, trust_env=False)
        response.raise_for_status()
        return response.json()
    except (OSError, ValueError, httpx.HTTPError, subprocess.SubprocessError):
        raise InstallError(_t("Не удалось проверить обновления. Проверьте подключение к интернету или повторите попытку позже.")) from None


def version_tuple(tag):
    if not isinstance(tag, str) or not re.fullmatch(r"v(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}", tag):
        raise InstallError(_t("Неверный номер выпуска на GitHub."))
    return tuple(int(v) for v in tag[1:].split("."))


def cached_tag(db):
    tag = db.setting("available_release", "")
    try:
        if tag and version_tuple(tag) > version_tuple("v" + __version__):
            return tag
    except InstallError:
        pass
    return ""


def remember(db, tag):
    db.set_setting("available_release", tag)
    db.set_setting("last_release_check", time.time())
    db.set_setting("release_retry_after", 0)
    db.set_setting("release_verified_at", time.time())


def recently_verified(db, now):
    # A scheduled attempt is not evidence that GitHub answered.
    return 0 <= now - db.setting("release_verified_at", 0) < 2 * POLL_SECONDS


def latest():
    release = api("releases/latest")
    if not isinstance(release, dict) or release.get("draft") is not False or release.get("prerelease") is not False:
        raise InstallError(_t("Стабильный выпуск пока недоступен."))
    tag = release.get("tag_name")
    return tag if version_tuple(tag) > version_tuple("v" + __version__) else ""


def installed():
    try:
        base, launcher = location()
        target = Path(sys.executable) if frozen() else Path(sys.prefix) / "bin/flow"
        return current_target(base, launcher) == target
    except (OSError, InstallError):
        return False


def should_check():
    if not installed():
        return False
    # The terminal and menu can start together. Claim just one check, releasing
    # the database before any network I/O. Allow for small timer jitter.
    with Database().connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        now = time.time()
        times = {key: json.loads(value) for key, value in conn.execute(
            "SELECT key,value FROM settings WHERE key IN ('last_release_check','release_retry_after')")}
        last = times.get("last_release_check", 0)
        if last <= now < max(last + POLL_SECONDS - 3, times.get("release_retry_after", 0)):
            return False
        conn.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", ("last_release_check", json.dumps(now)))
        return True


def retry_after(value):
    now = time.time()
    try:
        until = now + int(value) if value.isdigit() else parsedate_to_datetime(value).timestamp()
    except (ValueError, OverflowError, TypeError, OSError):
        until = 0
    return max(now + 300, until)


def auto_check(db):
    """Probe the public release redirect. Confirm changes via the stable API."""
    if not should_check():
        return
    base = f"https://github.com/{REPO}/releases/"
    try:
        response = httpx.head(base + "latest", follow_redirects=False, timeout=6, trust_env=False)
        if response.status_code in (403, 429) or "retry-after" in response.headers:
            db.set_setting("release_verified_at", 0)
            db.set_setting("release_retry_after", retry_after(response.headers.get("retry-after", "")))
            return
        target = response.headers.get("location", "").removeprefix("https://github.com")
        prefix = f"/{REPO}/releases/tag/"
        if not response.is_redirect or not target.startswith(prefix):
            raise ValueError("Unexpected release redirect")
        tag = target[len(prefix):]
        candidate = tag if version_tuple(tag) > version_tuple("v" + __version__) else ""
        if candidate != cached_tag(db):
            db.set_setting("available_release", latest())
        db.set_setting("release_verified_at", time.time())
    except (httpx.HTTPError, OSError, ValueError, InstallError):
        # Preserve the last confirmed badge offline. Manual checks stay available.
        db.set_setting("release_verified_at", 0)
        db.set_setting("release_retry_after", time.time() + 300)


def authenticate(tag, artifact, digest):
    from . import release_auth

    name = (f"Flow-{tag[1:]}-source" if artifact == "source" else artifact) + ".sig"
    url = f"https://github.com/{REPO}/releases/download/{tag}/{name}"
    try:
        signature = bytearray()
        with httpx.stream("GET", url, follow_redirects=True, timeout=20, trust_env=False) as response:
            response.raise_for_status()
            if response.url.scheme != "https":
                raise ValueError
            for part in response.iter_bytes(4096):
                signature.extend(part)
                if len(signature) > 8192:
                    raise ValueError
    except (httpx.HTTPError, OSError, ValueError):
        raise InstallError(_t("Не удалось получить подпись выпуска. Повторите позже.")) from None
    release_auth.verify(release_auth.payload(tag, artifact, digest), signature)


def checkout(tag, folder):
    version_tuple(tag)
    commit = api("commits/" + tag)
    sha = commit.get("sha") if isinstance(commit, dict) else ""
    if not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{40}", sha):
        raise InstallError(_t("Не удалось сверить коммит релиза."))
    git = ["git", "-c", "core.hooksPath=/dev/null"]
    if shutil.which("gh"):
        git += ["-c", "credential.https://github.com.helper=",
                "-c", "credential.https://github.com.helper=!gh auth git-credential"]
    options = dict(capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
                   env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"})
    try:
        subprocess.run([*git, "clone", "--quiet", "--depth=1", "--branch", tag, ORIGIN, str(folder)],
                       timeout=90, **options)
        actual = subprocess.run(["git", "-C", str(folder), "rev-parse", "HEAD"], timeout=10, **options)
    except (OSError, subprocess.SubprocessError):
        raise InstallError(_t("Не удалось получить выпуск. Проверьте Git и доступ к репозиторию.")) from None
    if actual.stdout.strip() != sha:
        raise InstallError(_t("Коммит не совпал с GitHub. Установка отменена."))
    authenticate(tag, "source", sha)


def desktop_instructions():
    return _t("Скачайте DMG для вашего Mac. Когда очередь свободна, замените Flow.app в «Программах» и откройте её снова.")


def download_image(tag, report):
    """Authenticate before mounting or opening an image. No elevation."""
    import hashlib
    import platform
    import uuid

    version_tuple(tag)
    release = api("releases/tags/" + tag)
    if release.get("tag_name") != tag or release.get("draft") or release.get("prerelease"):
        raise InstallError(_t("Список выпусков изменился. Проверьте обновления заново."))
    base = f"Flow-{tag[1:]}-{platform.machine()}"
    candidates = {a.get("name"): a for a in release.get("assets", [])}
    for name in (base + ".dmg", base + "-test.dmg"):
        if name in candidates:
            break
    else:
        return False
    asset = candidates[name]
    size, checksum = asset.get("size"), asset.get("digest") or ""
    if not (isinstance(size, int) and 0 < size <= 512 * 1024**2 and re.fullmatch(r"sha256:[0-9a-f]{64}", checksum)):
        return False
    url = f"https://github.com/{REPO}/releases/download/{tag}/{name}"
    directory = Path.home() / "Downloads"
    directory.mkdir(exist_ok=True)
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        file = Path(temp) / name
        received, previous = 0, -1
        with httpx.stream("GET", url, follow_redirects=True, timeout=30, trust_env=False) as response, file.open("xb") as out:
            response.raise_for_status()
            if response.url.scheme != "https":
                return False
            for chunk in response.iter_bytes(256 * 1024):
                received += len(chunk)
                if received > size:
                    break
                out.write(chunk)
                digest.update(chunk)
                percent = received * 100 // size
                if percent != previous:
                    report(f"Flow {tag[1:]} · {percent}%")
                    previous = percent
        if received != size or "sha256:" + digest.hexdigest() != checksum:
            raise InstallError(_t("Не совпала контрольная сумма DMG. Образ не открыт."))
        authenticate(tag, name, digest.hexdigest())
        # Preserve Gatekeeper checks and never replace an existing download.
        from .desktop_update import quarantine
        quarantine(file)
        if frozen():
            from .desktop_update import install_image
            try:
                if install_image(file, tag[1:], report):
                    return "installed"
            except (OSError, subprocess.SubprocessError):
                pass  # Insufficient privileges or system policy. Offer a manual install.
        target = directory / name
        try:
            os.link(file, target)
        except FileExistsError:
            target = directory / (file.stem + "-" + uuid.uuid4().hex[:8] + ".dmg")
            os.link(file, target)
        subprocess.run(["/usr/bin/open", str(target)], check=True, timeout=15)
        return True


def apply_release(tag, report=print, *, image=False):
    if not installed():
        raise InstallError(_t("Откройте установленный Flow через ~/.local/bin/flow."))
    version_tuple(tag)
    try:
        with idle_queue(location()[0]):
            pass
        report(_t("Проверяем выпуск на GitHub…"))
        if latest() != tag:
            raise InstallError(_t("Список выпусков изменился. Проверьте обновления заново."))
        if frozen():
            if image:
                try:
                    result = download_image(tag, report)
                    if result:
                        return result
                except (OSError, httpx.HTTPError, subprocess.SubprocessError):
                    pass  # Browser fallback retains macOS download protections.
            try:
                subprocess.run(["/usr/bin/open", f"https://github.com/{REPO}/releases/tag/{tag}"],
                               check=True, timeout=10)
            except subprocess.SubprocessError:
                raise InstallError(_t("Не удалось открыть страницу выпуска на GitHub.")) from None
            return None
        with tempfile.TemporaryDirectory(prefix="flow-release-") as directory:
            folder = Path(directory) / "source"
            report(_t("Получаем исходники выпуска ") + tag + "…")
            checkout(tag, folder)
            return install(folder, expected=tag[1:], report=report)
    except (OSError, sqlite3.Error):
        raise InstallError(_t("Нет доступа к папке Flow или очереди. Проверьте свободное место и повторите.")) from None
