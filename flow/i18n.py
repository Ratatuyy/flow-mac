"""Localize Flow's own messages. Never translate user input, paths or file metadata."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from . import snapshots


def saved_language():
    # Labels used by argparse, Textual bindings and menu constants are built at import.
    # Avoid importing Database here or creating a profile for --help / build checks.
    home = Path(os.environ.get("FLOW_HOME", Path.home() / "Library/Application Support/Flow")).expanduser()
    try:
        if not (home / snapshots.DB).is_file():
            return "ru"
        uri = (home / snapshots.DB).absolute().as_uri()
        with snapshots.access(home), closing(sqlite3.connect(uri + "?mode=ro", uri=True, timeout=.5)) as db:
            row = db.execute("SELECT value FROM settings WHERE key = 'language'").fetchone()
            if row and json.loads(row[0]) == "en":
                return "en"
    except (OSError, ValueError, sqlite3.Error):
        pass
    return "ru"


LANGUAGE = saved_language()
OTHER_LANGUAGE = "ru" if LANGUAGE == "en" else "en"
SWITCH = "Русский" if LANGUAGE == "en" else "English"


def translate(source: str) -> str:
    if LANGUAGE == "en":
        from .english import EN
        return EN.get(source, source)
    return source


def set_language(language):
    from .db import Database
    if language not in ("ru", "en"):
        raise ValueError("flow language ru | en")
    Database().set_setting("language", language)


def help_path(name):
    suffix = "-en.md" if LANGUAGE == "en" else ".md"
    return Path(__file__).with_name(name + suffix)
