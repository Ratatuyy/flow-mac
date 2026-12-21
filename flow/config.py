from __future__ import annotations

import os
import shutil
from pathlib import Path

GIB = 1024**3
HOME = Path(os.environ.get("FLOW_HOME", Path.home() / "Library/Application Support/Flow")).expanduser()
DEFAULTS = {
    "destination": str(Path.home() / "Downloads"),
    "watch_root": "gdrive:",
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
    "subtitles": "",
    "metadata": True,
    "thumbnail": False,
    "min_free_gib": 15,
    "temp_limit_gib": 20,
    "retries": 4,
    "rate_limit": "",
    "temp_dir": str(HOME / "staging"),
    "notifications": True,
    "background": True,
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

    result = DEFAULTS.copy()
    saved = Database().setting("config", {})
    result.update(saved)
    if saved and "header_volume" not in saved:
        result["header_volume"] = "/Volumes/Storage"  # Previous installations tracked this share.
    return result


def save_config(values: dict) -> None:
    from .db import Database

    current = config()
    current.update(values)
    validate_config(current)
    Database().set_setting("config", current)


def validate_config(c: dict) -> None:
    volume = c.get("header_volume")
    if not isinstance(volume, str) or (volume and (
        Path(volume).parent != Path("/Volumes") or Path(volume).name in (".", "..")
        or str(Path(volume)) != volume or not volume.isprintable()
    )):
        raise ValueError("Выберите накопитель в настройках Flow")
    if c.get("torrent_transport", "tcp_first") not in ("tcp_first", "native"):
        raise ValueError("Транспорт торрентов: tcp_first или native")
    if c["mode"] not in ("safe", "fast", "stream"):
        raise ValueError("Режим: safe, fast или stream")
    if not 1 <= int(c["parallelism"]) <= 4:
        raise ValueError("Параллелизм должен быть от 1 до 4")
    if float(c["min_free_gib"]) < 1 or float(c["temp_limit_gib"]) < 1:
        raise ValueError("Резерв и рабочая область должны быть не меньше 1.074 ГБ")
    if str(c["quality"]) not in ("best", "2160", "1440", "1080", "720", "480", "360"):
        raise ValueError("Качество: best или 2160/1440/1080/720/480/360")
    from .appearance import PALETTES, LAYOUTS
    if c.get("ui_layout", "classic") not in LAYOUTS:
        raise ValueError("Неизвестный вид интерфейса")
    if c["theme"] not in PALETTES:
        raise ValueError("Неизвестная тема")
    if c["container"] not in ("mkv", "mp4"):
        raise ValueError("Контейнер: mkv или mp4")
    if c["audio_format"] not in ("m4a", "mp3", "opus", "flac"):
        raise ValueError("Неподдерживаемый аудиоформат")
    if not 0 <= int(c["retries"]) <= 20:
        raise ValueError("Повторные попытки: от 0 до 20")
    from .safety import safe_staging

    safe_staging(Path(c["temp_dir"]).expanduser())


def tool(name: str) -> str:
    p = shutil.which(name)
    if p:
        return p
    for base in (Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path.home() / ".local/bin", Path("/usr/bin")):
        if (base / name).is_file() and os.access(base / name, os.X_OK):
            return str(base / name)
    raise RuntimeError(f"Не найден инструмент {name}. Откройте «Помощь» → «Быстрая настройка».")


def pretty_bytes(value: float) -> str:
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if abs(value) < 1000:
            return f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} ПБ"
