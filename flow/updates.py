"""Opt-in installation from a stable GitHub release, never from a moving branch."""
from __future__ import annotations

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
    db = Database()
    now = time.time()
    last = db.setting("last_release_check", 0)
    if last <= now < last + 86400:
        return False
    db.set_setting("last_release_check", now)
    return True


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


def desktop_instructions():
    return _t("Скачайте DMG для вашего Mac. Когда очередь свободна, замените Flow.app в «Программах» и откройте её снова.")


def apply_release(tag, report=print):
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
