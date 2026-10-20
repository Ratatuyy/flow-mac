from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlsplit
from .config import tool, config
from .db import Database
from .process import json_run, cookie_options
from .safety import FlowError, filename, join, url, remote
from .storage import listing

DIRECT_EXT = {
    ".mp4",
    ".mkv",
    ".webm",
    ".mp3",
    ".m4a",
    ".zip",
    ".gz",
    ".pdf",
    ".dmg",
    ".iso",
    ".bin",
    ".png",
    ".jpg",
    ".mov",
    ".flac",
}


def current_location(path):
    # Explicit aliases are saved only after matching the old/new Drive folder IDs.
    # Keep historical records unchanged while using the selected personal remote.
    prefix, separator, rest = path.partition(":")
    aliases = Database().setting("storage_aliases", {})
    return aliases.get(prefix, prefix) + separator + rest if separator else path


def classify(source: str) -> str:
    source = source.strip()
    if source.startswith("magnet:?"):
        return "torrent"
    p = Path(source).expanduser()
    if not source.startswith(("https://", "http://")) and p.exists():
        return "torrent" if p.suffix.lower() == ".torrent" else "upload"
    url(source)
    return "direct" if Path(urlsplit(source).path).suffix.lower() in DIRECT_EXT else "video"


def episode(meta: dict) -> dict:
    result = {}
    for a, b in (("series", "series"), ("season_number", "season"), ("episode_number", "episode")):
        if meta.get(a) is not None:
            result[b] = meta[a]
    title = meta.get("title", "")
    m = re.search(r"(?i)(.*?)\s*[-–—]?\s*S(\d{1,2})E(\d{1,3})", title)
    if m:
        result.update(series=m[1].strip() or result.get("series", ""), season=int(m[2]), episode=int(m[3]))
    else:
        s = re.search(r"(?i)(\d+)\s*сезон|сезон\s*(\d+)", title)
        e = re.search(r"(?i)(\d+)\s*сери[яию]|сери[яию]\s*(\d+)", title)
        if s:
            result["season"] = int(s[1] or s[2])
        if e:
            result["episode"] = int(e[1] or e[2])
    if not result.get("series"):
        explicit = re.search(r"(?i)^(?:сериал\s+)?(.+?)\s*[-–—]\s*\d+\s*сезон", title)
        if explicit:
            result["series"] = explicit[1].strip()
    return result


def output_name(meta, options):
    ep = episode(meta)
    if options.get("series"):
        ep["series"] = options["series"]
    if options.get("season"):
        ep["season"] = int(options["season"])
    if options.get("episode"):
        ep["episode"] = int(options["episode"])
    if all(ep.get(k) is not None for k in ("series", "season", "episode")) and ep["series"]:
        return filename(f"{ep['series']} - S{ep['season']:02}E{ep['episode']:02}")
    template = options.get("naming", "{title} [{id}]")
    allowed = {
        "title": meta.get("title", "Видео"),
        "id": meta.get("id", ""),
        "playlist": meta.get("playlist_title", ""),
    }
    try:
        return filename(template.format_map(allowed))
    except (KeyError, ValueError, AttributeError):
        raise FlowError("Шаблон имени поддерживает только {title}, {id}, {playlist}") from None


def suggested_folder(current, item, options):
    """Append only missing folder levels; repeated suggestions are idempotent."""
    ep = episode(item)
    parts = []
    if options.get("series_folders") and ep.get("series") and ep.get("season"):
        parts = [filename(ep["series"]), f"Сезон {int(ep['season']):02}"]
    elif options.get("playlist_folders") and item.get("playlist_title"):
        parts = [filename(item["playlist_title"])]
    if not parts:
        return None
    path = current.split(":", 1)[1] if remote(current) else current
    existing = path.strip("/").split("/") if path.strip("/") else []
    if len(parts) == 2 and len(existing) >= 2 and existing[-2] == parts[0] and re.fullmatch(r"Сезон \d+", existing[-1]):
        return join(current.rsplit("/", 1)[0], parts[1])
    for count in range(min(len(existing), len(parts)), 0, -1):
        if existing[-count:] == parts[:count]:
            parts = parts[count:]
            break
    proposed = current
    for part in parts:
        proposed = join(proposed, part)
    return proposed


def analyze(source: str, *, cancel=None):
    kind = classify(source)
    if kind == "video":
        with cookie_options(config().get("cookie_file", "")) as cookie_args:
            data = json_run(
                [
                    tool("yt-dlp"),
                    "--ignore-config",
                    "--flat-playlist",
                    "--dump-single-json",
                    "--skip-download",
                    "--no-warnings",
                    "--socket-timeout",
                    "20",
                    "--retries",
                    "1",
                    *cookie_args,
                    "--",
                    source,
                ],
                timeout=90,
                cancel=cancel,
            )
        entries = data.get("entries") if "entries" in data else [data]
        items = []
        for i, e in enumerate(entries or [], 1):
            if not e:
                continue
            e = dict(e)
            target = e.get("webpage_url") or e.get("url")
            if target and not target.startswith(("http://", "https://")):
                if "youtube" in str(e.get("ie_key", data.get("extractor_key", ""))).lower():
                    target = "https://www.youtube.com/watch?v=" + str(e.get("id"))
            if not target or not target.startswith(("http://", "https://")):
                continue
            e.update(
                webpage_url=target,
                playlist_id=data.get("id") if "entries" in data else e.get("playlist_id"),
                playlist_title=data.get("title") if "entries" in data else e.get("playlist_title"),
                extractor_key=e.get("ie_key") or e.get("extractor_key") or data.get("extractor_key", ""),
                playlist_index=e.get("playlist_index", i),
            )
            items.append(e)
        if not items:
            raise FlowError("Источник не вернул доступных видео")
        result = {
            "kind": kind,
            "title": data.get("title") or source,
            "id": data.get("id"),
            "items": items,
            "is_playlist": "entries" in data,
        }
        Database().remember_playlist(source, {"title": result["title"], "id": result["id"]}, items)
        return result
    if kind == "direct":
        name = Path(urlsplit(source).path).name or "download"
        return {"kind": kind, "title": name, "items": [{"id": source, "title": name, "webpage_url": source}]}
    if kind == "upload":
        p = Path(source).expanduser().resolve()
        return {"kind": kind, "title": p.name, "items": [{"id": str(p), "title": p.name, "webpage_url": str(p)}]}
    return {
        "kind": kind,
        "title": "Торрент",
        "items": [
            {
                "id": source,
                "title": Path(source).name if not source.startswith("magnet:") else "Magnet",
                "webpage_url": source,
            }
        ],
    }


def video_details(source, *, options=None, cancel=None):
    from .engines import video_format

    with cookie_options((config() if options is None else options).get("cookie_file", "")) as cookie_args:
        return json_run(
            [
                tool("yt-dlp"),
                "--ignore-config",
                "--no-playlist",
                "--dump-single-json",
                "--skip-download",
                "--socket-timeout",
                "20",
                *(["--format", video_format(options)] if options is not None else []),
                *cookie_args,
                "--",
                url(source),
            ],
            timeout=120,
            cancel=cancel,
        )


def size_details(item, options, *, cancel=None):
    from .sizes import selected_size

    data = video_details(item["webpage_url"], options=options, cancel=cancel)
    size, _approximate = selected_size(data)
    # A final remux/transcode can differ from the source streams' sum.
    return {"bytes": size, "approximate": True}


def compare(items: list[dict], dest: str, *, cancel=None) -> list[dict]:
    files = [
        f
        for f in listing(dest, recursive=True, cancel=cancel)
        if not f["IsDir"] and not f["Name"].endswith(".flow.json")
    ]
    history = Database().media()
    index = {current_location(m["dest"]): m for m in history}
    result = []
    for item in items:
        if cancel and cancel():
            from .safety import Interrupted

            raise Interrupted("Подготовка отменена")
        exact = []
        probable = []
        for f in files:
            if cancel and cancel():
                from .safety import Interrupted

                raise Interrupted("Подготовка отменена")
            target = join(dest, f["Path"])
            known = index.get(current_location(target))
            has_id = bool(item.get("id")) and ("[" + str(item["id"]) + "]") in f["Name"]
            if known and known["source_id"] == str(item.get("id")):
                hs = json.loads(known["hashes"] or "{}")
                actual = f.get("Hashes", {})
                if f["Size"] != known["size"] or any(actual.get(k) and actual[k] != v for k, v in hs.items()):
                    exact.append((f, "corrupt"))
                else:
                    exact.append((f, "present"))
            elif has_id:
                exact.append((f, "present" if f["Size"] > 0 else "corrupt"))
            elif filename(item.get("title", "")).casefold() == Path(f["Name"]).stem.casefold():
                probable.append(f)
            elif episode(item) and episode(item) == episode({"title": f["Name"]}):
                probable.append(f)
        if len(exact) == 1:
            f, state = exact[0]
        elif exact or probable:
            f = exact[0][0] if exact else probable[0]
            state = "uncertain"
        else:
            f = None
            state = "missing"
        result.append({"item": item, "state": state, "file": f, "selected": state in ("missing", "corrupt")})
    return result


def import_library(dest: str):
    files = listing(dest, recursive=True)
    imported = 0
    unidentified = 0
    for f in files:
        if f["IsDir"] or f["Name"].endswith(".flow.json"):
            continue
        m = re.search(r"\[([^\[\]]+)\]", Path(f["Name"]).stem)
        if m:
            meta = {"id": m[1], "title": Path(f["Name"]).stem, "extractor_key": "", "imported": True}
            Database().record(meta, join(dest, f["Path"]), f["Size"], f.get("Hashes", {}))
            imported += 1
        else:
            unidentified += 1
    return imported, unidentified


def audit():
    groups = {}
    from .storage import stat_file

    for m in Database().media():
        try:
            actual = stat_file(current_location(m["dest"]))
            expected = json.loads(m["hashes"] or "{}")
            state = "missing" if actual is None else "present"
            if actual and (
                actual["Size"] != m["size"]
                or any(actual.get("Hashes", {}).get(k) and actual["Hashes"][k] != v for k, v in expected.items())
            ):
                state = "corrupt"
        except Exception as e:
            state = "error: " + str(e)
        groups[m["dest"]] = state
    return groups


def compare_or_wait(items, dest, *, cancel=None):
    from .safety import WaitDisk

    try:
        return compare(items, dest, cancel=cancel)
    except WaitDisk:
        return [
            {"item": item, "state": "missing", "file": None, "selected": True, "waiting_disk": True} for item in items
        ]
