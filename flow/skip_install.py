"""Offer the bundled extension through IINA. Never edit its preferences or plugin files."""
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from . import i18n
from .config import HOME
from .i18n import translate as _t

ROOT = Path(__file__).with_name("skip_plugin")
FILES = ("Info.json", "main.js", "overlay.html", "pref.html", "grains.js", "lettering.js", "Dictator.LICENSE")


def package(target, language="ru"):
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for name in FILES:
            source = ROOT.parent if name == "Dictator.LICENSE" else ROOT
            text = (source/name).read_text()
            if name == "Info.json":
                info = json.loads(text)
                info["preferenceDefaults"]["language"] = language
                text = json.dumps(info, ensure_ascii=False, indent=2)
            bundle.writestr(name, text)


def version(value):
    return tuple(map(int, value.split(".")))


def installed(identifier):
    root = Path.home()/"Library/Application Support/com.colliderli.iina/plugins"
    for path in root.glob(identifier+"*.iinaplugin/Info.json"):
        data = json.loads(path.read_text())
        if data.get("identifier") == identifier:
            return data.get("version")


def offer(*, manual=False):
    from .player_sync import iina_cli
    from .services import owns_services
    if sys.platform != "darwin" or not owns_services():
        return _t("Откройте Flow на Mac для установки Flow Skip.")
    cli = iina_cli()
    if not cli:
        return _t("Сначала установите IINA.")
    try:
        info = json.loads((ROOT/"Info.json").read_text())
        identifier, latest = info["identifier"], info["version"]
        current = installed(identifier)
        if current and version(current) >= version(latest):
            return _t("Flow Skip установлен. Включить его можно в настройках плагинов IINA.")
        folder = HOME/"extensions"
        folder.mkdir(exist_ok=True, mode=0o700)
        marker = folder/"skip-offered"
        if not manual:
            if marker.exists() and (not current or marker.read_text().strip() == latest):
                return ""
            if current:
                enabled = subprocess.run(["/usr/bin/defaults", "read", "com.colliderli.iina",
                                          "PluginEnabled."+identifier], capture_output=True, timeout=3)
                if enabled.stdout.strip() != b"1":
                    return ""
        path = folder/"Flow-Skip.iinaplgz"
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            pending = Path(tmp)/path.name
            package(pending, i18n.LANGUAGE)
            os.replace(pending, path)
        subprocess.run(["/usr/bin/open", "-a", str(cli.parents[2]), str(path)], timeout=8,
                       check=True, capture_output=True)
        marker.write_text(latest)
        return _t("Подтвердите установку Flow Skip в IINA.")
    except (OSError, KeyError, ValueError, AttributeError, TypeError, subprocess.SubprocessError):
        return _t("Установку Flow Skip можно повторить в настройках Flow.")
