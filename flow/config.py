from __future__ import annotations

import math
import os
import shutil
import threading
from pathlib import Path
from .skip import DEFAULTS as SKIP_DEFAULTS
from .skip import MODES, selected
from .i18n import translate as _t

GIB = 1024**3
STRIP_LIMITS = (256, 512, 1024, 2048, 4096)
_CONFIG_WRITE = threading.RLock()
HOME = Path(os.environ.get("FLOW_HOME", Path.home() / "Library/Application Support/Flow")).expanduser()

DEFAULTS = {
    **SKIP_DEFAULTS,
    "destination": str(Path.home() / "Downloads"),
    "watch_root": "gdrive:",
    "strip_auto": True,
    "strip_limit_mb": 1024,
    "strip_folders": [],
    "header_volume": "",
    "check_updates": True,
    "mode": "safe",
    "parallelism": 2,
    "quality": "best",
    "container": "mkv",
    "audio_only": False,
    "audio_format": "m4a",
    "audio_language": "",
    "cookie_file": "",
    "youtube_safari": False,
    "youtube_chrome_flow": False,
    "youtube_chrome_first": False,
    "subtitles": "",
    "metadata": True,
    "thumbnail": False,
    "min_free_gib": 15,
    "temp_limit_gib": 0,  # Automatic: only the mandatory free-space reserve applies.
    "retries": 4,
    "rate_limit": "",
    "temp_dir": str(HOME / "staging"),
    "notifications": True,
    "background": True,
    "menu_bar": True,
    "autostart": True,
    "theme": "flow-dark",
    "ui_layout": "classic",
    "naming": "{title} [{id}]",
    "favorites": [],
    "recent": [],
    "collision": "error",
    "verify_hash": True,
    "auto_cleanup": True,
    "playlist_folders": True,
    "series_folders": True,
    "movie_folders": True,
    "watch_show_progress": True,
    "watch_table_background": True,
    "watch_port": 19080,
    "torrent_port": 19091,
    "torrent_transport": "tcp_first",
    "torrent_upload_kbps": 0,
    "torrent_port_mapping": False,
    "torrent_seed_ratio": 1.0,
    "torrent_seed_minutes": 60,
}


def init_paths() -> None:
    HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(HOME, 0o700)
    for name in ("logs", "staging", "transmission"):
        (HOME / name).mkdir(mode=0o700, exist_ok=True)


def config() -> dict:
    from .db import Database

    result = {**DEFAULTS, "strip_folders": []}
    saved = Database().setting("config", {})
    result.update(saved)
    # A legacy profile with all categories disabled cannot use Smart Skip.
    if "skip_mode" not in saved and not selected(result):
        result["skip_mode"] = "original"
    if saved and "header_volume" not in saved:
        result["header_volume"] = "/Volumes/Storage"  # Previous installations tracked this share.
    return result


def save_config(values: dict) -> int:
    """Persist preferences and return the number of workspace waits to recheck."""
    from .db import Database

    # Background folder changes and the settings form share a config row.
    with _CONFIG_WRITE:
        current = config()
        old_limit = float(current["temp_limit_gib"])
        changed = any(k in values and current[k] != values[k] for k in ("youtube_chrome_flow", "youtube_safari"))
        current.update(values)
        if not current["youtube_chrome_flow"] and "youtube_chrome_first" not in values:
            current["youtube_chrome_first"] = False
        validate_config(current)
        if values.get("youtube_chrome_flow") is False:
            from .chrome_access import forget
            forget()
        if changed:
            from .youtube_history import new_login
            new_login()
        db = Database()
        db.set_setting("config", current)
        limit = float(current["temp_limit_gib"])
        if old_limit and (not limit or limit > old_limit):
            return db.recheck_workspace()
        return 0


def valid_strip_folder(folder: object) -> bool:
    """Only an explicitly chosen subfolder of a remote or an absolute local path."""
    from .safety import remote

    if not isinstance(folder, str) or not folder or any(ord(c) < 32 or ord(c) == 127 for c in folder):
        return False
    if remote(folder):
        name, relative = folder.split(":", 1)
        if name.lower().startswith("flowshare-") or "\\" in relative:
            return False
    elif folder.startswith("/"):
        relative = folder[1:]
    else:
        return False
    return all(p not in ("", ".", "..") for p in relative.split("/"))


def set_strip_folder(folder: str, enabled: bool) -> list[str]:
    with _CONFIG_WRITE:
        folders = config()["strip_folders"]
        if enabled != (folder in folders):
            folders = folders + [folder] if enabled else [p for p in folders if p != folder]
            save_config({"strip_folders": folders})
        return folders


def validate_config(c: dict) -> None:
    if c.get("skip_mode", "original") not in MODES or (c.get("skip_mode", "original") != "original" and not selected(c)):
        raise ValueError(_t("Выберите хотя бы одну категорию Flow Skip."))
    for key in ("youtube_safari", "youtube_chrome_flow", "youtube_chrome_first", "torrent_port_mapping", "strip_auto"):
        if type(c.get(key, False)) is not bool:
            raise ValueError(f"{key}: true / false")
    limit = c.get("strip_limit_mb", DEFAULTS["strip_limit_mb"])
    if type(limit) is not int or limit not in STRIP_LIMITS:
        raise ValueError(_t("Выберите лимит для миниатюр."))
    folders = c.get("strip_folders", [])
    if not isinstance(folders, list) or not all(map(valid_strip_folder, folders)) or len(set(folders)) != len(folders):
        raise ValueError(_t("Выберите папку для миниатюр во вкладке «Смотреть»."))
    if c.get("youtube_chrome_flow") and c.get("youtube_safari"):
        raise ValueError(_t("Выберите один браузер для YouTube."))
    if c.get("youtube_chrome_first") and not c.get("youtube_chrome_flow"):
        raise ValueError(_t("Сначала выберите профиль Chrome для Flow."))
    volume = c.get("header_volume")
    if not isinstance(volume, str) or (volume and (
        Path(volume).parent != Path("/Volumes") or Path(volume).name in (".", "..")
        or str(Path(volume)) != volume or not volume.isprintable()
    )):
        raise ValueError(_t("Выберите накопитель в настройках Flow"))
    if c.get("torrent_transport", "tcp_first") not in ("tcp_first", "native"):
        raise ValueError(_t("Транспорт торрентов: tcp_first или native"))
    limit = c.get("torrent_upload_kbps", 0)
    if type(limit) is not int or not 0 <= limit <= 1_000_000:
        raise ValueError(_t("Лимит отдачи должен быть целым числом от 0 до 1 000 000 КБ/с."))
    if c["mode"] not in ("safe", "fast", "stream"):
        raise ValueError(_t("Режим: safe, fast или stream"))
    if not 1 <= int(c["parallelism"]) <= 4:
        raise ValueError(_t("Параллелизм должен быть от 1 до 4"))
    reserve, limit = float(c["min_free_gib"]), float(c["temp_limit_gib"])
    if isinstance(c["min_free_gib"], bool) or not math.isfinite(reserve) or reserve < 1:
        raise ValueError(_t("Укажите не меньше 1,074 ГБ."))
    if isinstance(c["temp_limit_gib"], bool) or not math.isfinite(limit) or (limit != 0 and limit < 1):
        raise ValueError(_t("Укажите 0 для автоматического режима или не меньше 1,074 ГБ."))
    if str(c["quality"]) not in ("best", "2160", "1440", "1080", "720", "480", "360"):
        raise ValueError(_t("Качество: best или 2160/1440/1080/720/480/360"))
    from .appearance import PALETTES, LAYOUTS
    if c.get("ui_layout", "classic") not in LAYOUTS:
        raise ValueError(_t("Неизвестный вид интерфейса"))
    if c["theme"] not in PALETTES:
        raise ValueError(_t("Неизвестная тема"))
    if c["container"] not in ("mkv", "mp4"):
        raise ValueError(_t("Контейнер: mkv или mp4"))
    if c["audio_format"] not in ("m4a", "mp3", "opus", "flac"):
        raise ValueError(_t("Неподдерживаемый аудиоформат"))
    if not 0 <= int(c["retries"]) <= 20:
        raise ValueError(_t("Повторные попытки: от 0 до 20"))
    from .safety import safe_staging

    safe_staging(Path(c["temp_dir"]).expanduser())


def tool(name: str) -> str:
    if name == "yt-dlp":
        managed = HOME / "tools" / name
        if managed.is_file() and not managed.is_symlink() and os.access(managed, os.X_OK):
            return str(managed)
    p = shutil.which(name)
    if p:
        return p
    for base in (Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path.home() / ".local/bin", Path("/usr/bin")):
        if (base / name).is_file() and os.access(base / name, os.X_OK):
            return str(base / name)
    raise RuntimeError(_t('Не найден инструмент {}. Откройте «Помощь» → «Быстрая настройка».').format(name))


def pretty_bytes(value: float) -> str:
    for unit in (_t("Б"), _t("КБ"), _t("МБ"), _t("ГБ"), _t("ТБ")):
        if abs(value) < 1000:
            return f"{value:.1f} {unit}"
        value /= 1000
    return _t('{:.1f} ПБ').format(value)
