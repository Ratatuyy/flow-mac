from __future__ import annotations

import json
import time
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from .config import tool, config
from .db import Database
from .process import PUBLIC_YOUTUBE, json_run, video_request
from .safety import FlowError, filename, join, redacted, url, remote
from .source_issues import youtube_video_id
from .skip import SUFFIXES, mode_for
from .storage import listing
from .i18n import translate as _t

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


def current_location(path, aliases=None):
    # Explicit aliases are saved only after matching the old/new Drive folder IDs.
    # Keep historical records unchanged while using the selected personal remote.
    prefix, separator, rest = path.partition(":")
    if not separator:
        return path
    if aliases is None:
        aliases = Database().setting("storage_aliases", {})
    return aliases.get(prefix, prefix) + separator + rest


def classify(source: str) -> str:
    source = source.strip()
    if source.startswith("magnet:?"):
        return "torrent"
    p = Path(source).expanduser()
    if not source.startswith(("https://", "http://")) and p.exists():
        return "torrent" if p.suffix.lower() == ".torrent" else "upload"
    url(source)
    return "direct" if Path(urlsplit(source).path).suffix.lower() in DIRECT_EXT else "video"


def upload_item(path):
    """A file's stat is available even when one-click start skips size probing."""
    path = Path(path).expanduser().absolute()
    item = {"id": str(path), "title": path.name, "webpage_url": str(path)}
    try:
        if path.is_file():
            item["_size"] = {"bytes": path.stat().st_size, "approximate": False}
    except OSError:
        pass  # A disconnected source stays queued for normal volume/retry checks.
    return item


def episode(meta: dict, options=None) -> dict:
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
    for key in ("series", "season", "episode"):
        if options and options.get(key):
            result[key] = options[key] if key == "series" else int(options[key])
    return result


def output_name(meta, options):
    ep = episode(meta, options)
    if all(ep.get(k) is not None for k in ("series", "season", "episode")) and ep["series"]:
        return filename(f"{ep['series']} - S{ep['season']:02}E{ep['episode']:02}")
    template = options.get("naming", "{title} [{id}]")
    allowed = {
        "title": meta.get("title", _t("Видео")),
        "id": meta.get("id", ""),
        "playlist": meta.get("playlist_title", ""),
    }
    try:
        return filename(template.format_map(allowed))
    except (KeyError, ValueError, AttributeError):
        raise FlowError(_t("Шаблон имени поддерживает только {title}, {id}, {playlist}")) from None


def season_folder_number(name):
    match = re.fullmatch(r"(?:сезон|season)\s*(\d+)|(\d+)\s*(?:сезон|season)", name.strip(), re.I)
    return int(match[1] or match[2]) if match else None


def folder_key(item, options):
    ep = episode(item, options)
    key = bool(options.get("series_folders")), ep.get("series"), ep.get("season")
    mode = mode_for(item, options)
    if mode != "original":
        key = (*key, mode)
    return key if ep.get("series") and ep.get("season") else (*key, bool(options.get("movie_folders")))


def suggested_folder(current, item, options):
    """Append only missing folder levels; repeated suggestions are idempotent."""
    ep = episode(item, options)
    parts = []
    if options.get("series_folders") and ep.get("series") and ep.get("season"):
        parts = [filename(ep["series"]), f"Сезон {int(ep['season']):02}"]
    elif options.get("playlist_folders") and item.get("playlist_title"):
        parts = [filename(item["playlist_title"])]
    if not parts:
        return None
    path = current.split(":", 1)[1] if remote(current) else current
    existing = path.strip("/").split("/") if path.strip("/") else []
    if len(parts) == 2 and existing and season_folder_number(existing[-1]) == ep["season"]:
        return current  # An explicitly selected season may have a custom series-parent name.
    if (len(parts) == 2 and len(existing) >= 2 and existing[-2].casefold() == parts[0].casefold()
            and season_folder_number(existing[-1]) is not None):
        if season_folder_number(existing[-1]) == ep["season"]:
            return current
        return join(current.rsplit("/", 1)[0], parts[1])
    for count in range(min(len(existing), len(parts)), 0, -1):
        if [p.casefold() for p in existing[-count:]] == [p.casefold() for p in parts[:count]]:
            parts = parts[count:]
            break
    proposed = current
    for part in parts:
        proposed = join(proposed, part)
    return proposed


def planned_destinations(items, base, options, *, cancel=None):
    """Resolve episode folders once per season, reusing existing folder names.

    The resolved path is retained on each comparison row and used verbatim when
    enqueuing. Ordinary videos and explicit non-series downloads keep their base.
    """
    from .safety import WaitDisk

    targets, folders = [], {}
    for item in items:
        ep = episode(item, options)
        target = base
        if options.get("series_folders") and ep.get("series") and ep.get("season"):
            target = suggested_folder(base, item, options)
            parent = target.rsplit("/", 1)[0]
            if parent not in folders:
                try:
                    folders[parent] = [f for f in listing(parent, cancel=cancel) if f["IsDir"]]
                except WaitDisk:
                    folders[parent] = []
            matches = [f for f in folders[parent] if season_folder_number(f["Name"]) == ep["season"]]
            exact = [f for f in matches if join(parent, f["Name"]) == target]
            candidates = exact or matches
            if len(candidates) > 1:
                raise FlowError(_t("Найдено несколько папок одного сезона. Выберите нужную папку явно."))
            if candidates:
                target = join(parent, candidates[0]["Name"])
        elif options.get('movie_folders') and remote(base):
            from .movie_folders import grouped_target
            proposed = grouped_target(join(base, filename(item.get('title', _t('Видео'))) + '.mkv'), options, item)
            target = proposed.rsplit('/', 1)[0]
        targets.append(target)
    return targets


def _youtube_record(data, video_id):
    """Only durable facts used by naming, matching, space checks and Flow Skip."""
    # The same item goes to the playlist catalog, job metadata and media history.
    # yt-dlp may add signed URLs and account fields anywhere in its response.
    record = {"id": video_id, "extractor_key": "Youtube"}
    for key in ("title", "series", "playlist_title", "playlist_id"):
        if isinstance(value := data.get(key), str) and value:
            record[key] = redacted(value)
    for key in ("duration", "filesize", "filesize_approx", "season_number", "episode_number", "playlist_index"):
        if type(value := data.get(key)) in (int, float):
            record[key] = value
    return record


def remember_analysis(source, result):
    Database().remember_playlist(source, {"title": result["title"], "id": result["id"]}, result["items"])


def analyze(source: str, *, cancel=None, preview=None, remember=True):
    kind = classify(source)
    if kind == "video":
        from .engines import video_format_args

        video_id = youtube_video_id(source)
        # A watch link copied from a Mix still identifies a single video.
        # Leave explicit playlist URLs and other extractors intact.
        probe = preview is not None and bool(video_id)
        flags = ["--no-playlist"] if video_id else []
        request_url = source
        if video_id and (not remember or "list" in parse_qs(urlsplit(source).query, keep_blank_values=True)):
            request_url = "https://www.youtube.com/watch?v=" + video_id
        if not remember:
            flags.append("--no-mark-watched")
        if probe:
            flags.extend(video_format_args(preview))

        def fetch(cookie_args):
            if not remember and video_id and "--use-extractors" not in cookie_args:
                cookie_args = [*PUBLIC_YOUTUBE, *cookie_args]
            return json_run(
                [
                    tool("yt-dlp"),
                    "--ignore-config",
                    "--flat-playlist",
                    *flags,
                    "--dump-single-json",
                    "--skip-download",
                    "--socket-timeout",
                    "20",
                    "--retries",
                    "1",
                    *cookie_args,
                    "--",
                    request_url,
                ],
                timeout=90,
                cancel=cancel,
            )
        details = video_request(source, config(), fetch)
        data = details
        if video_id:
            # Reject an unexpected collection before persisting it, scanning
            # folders, probing sizes or handing any entries to the queue.
            actual = data.get("id") or youtube_video_id(data.get("webpage_url") or "")
            if "entries" in data or actual != video_id:
                raise FlowError(_t("YouTube вернул другой ролик или подборку. Проверьте ссылку на одно видео."))
            data = _youtube_record(details, video_id)
            # Drop sharing parameters, fragments and any extractor-supplied URL.
            # Do not grant browser access to a previously unauthenticated HTTP link.
            source = request_url = urlsplit(source).scheme + "://www.youtube.com/watch?v=" + video_id
        entries = data.get("entries") if "entries" in data else [data]
        items = []
        for i, e in enumerate(entries or [], 1):
            if not e:
                continue
            e = dict(e)
            target = request_url if video_id else e.get("webpage_url") or e.get("url")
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
            raise FlowError(_t("Источник не вернул доступных видео"))
        result = {
            "kind": kind,
            "title": data.get("title") or source,
            "id": data.get("id"),
            "items": items,
            "is_playlist": "entries" in data,
        }
        if remember:
            remember_analysis(source, result)
        if probe and details.get("formats"):
            # Keep derived facts out of the stored catalog and the job options.
            result["preview"] = size_from_details(items[0], preview, details)
        return result
    if kind == "direct":
        name = Path(urlsplit(source).path).name or "download"
        return {"kind": kind, "title": name, "items": [{"id": source, "title": name, "webpage_url": source}]}
    if kind == "upload":
        p = Path(source).expanduser().resolve()
        return {"kind": kind, "title": p.name, "items": [upload_item(p)]}
    return {
        "kind": kind,
        "title": _t("Торрент"),
        "items": [
            {
                "id": source,
                "title": Path(source).name if not source.startswith("magnet:") else "Magnet",
                "webpage_url": source,
            }
        ],
    }


def video_details(source, *, options=None, cancel=None, public_only=False):
    from .engines import video_format_args

    def fetch(cookie_args):
        return json_run(
            [
                tool("yt-dlp"),
                "--ignore-config",
                "--no-playlist",
                "--dump-single-json",
                "--skip-download",
                "--socket-timeout",
                "20",
                *video_format_args(options if options is not None else {}),
                *cookie_args,
                "--",
                url(source),
            ],
            timeout=120,
            cancel=cancel,
        )
    return video_request(source, config() if options is None else options, fetch, public_only=public_only)


def size_details(item, options, *, cancel=None, public_only=False):
    data = video_details(item["webpage_url"], options=options, cancel=cancel, public_only=public_only)
    return size_from_details(item, options, data)


def size_from_details(item, options, data):
    from .engines import embedded_audio_donor
    from .sizes import picture_resolution, resolution_rank, selected_size

    fast = {}
    size, _approximate = selected_size(data)
    resolution = None
    if not options.get("audio_only"):
        resolutions = filter(None, map(picture_resolution, data.get("formats") or [data]))
        resolution = max(resolutions, key=resolution_rank, default=None)
        if options.get("quality", "best") == "best" and not options.get("format_id"):
            donor = embedded_audio_donor(data)
            if donor:
                audio_source_size = selected_size(donor, data.get("duration"))[0]
                size = size + audio_source_size if size and audio_source_size else 0
    if "preferred_audio" in options and not options.get("audio_only") and not options.get("format_id"):
        from .audio import catalog, choose, preferred

        choices = catalog(data)
        # Only cache the time of this fact, never URLs, headers or extractor JSON.
        if (len(choices) == 1 and not choices[0]["combined"] and not options.get("audio_tracks")
                and youtube_video_id(item.get("webpage_url", "")) and not data.get("is_live")
                and any(f.get("vcodec") == "none" and f.get("acodec") not in ("none", None)
                        for f in data.get("requested_formats") or [])):
            fast["single_audio_at"] = time.time()
        try:
            tracks = choose(choices, preferred(options["preferred_audio"]), options.get("audio_tracks"))
        except FlowError:
            tracks = []
        if tracks and not any(track["combined"] for track in tracks):
            lookup = {f.get("format_id"): f for f in data.get("formats", [])}
            video = next((f for f in data.get("requested_formats", []) if f.get("vcodec") != "none"), data)
            parts = [selected_size(lookup.get(track["id"].split(":", 1)[1], {}), data.get("duration"))[0]
                     for track in tracks]
            if video and all(parts):
                video_size = selected_size(video, data.get("duration"))[0]
                if video_size:
                    size = video_size + sum(parts)
    # A final remux/transcode can differ from the source streams' sum.
    chosen = data.get("requested_formats") or data.get("requested_downloads") or [data]
    picture = None if options.get("audio_only") else next(filter(None, map(picture_resolution, chosen)), None)
    duration = data.get("duration") or item.get("duration")
    # The preview is later persisted as job metadata too.
    if youtube_video_id(item.get("webpage_url", "")) and type(duration) not in (int, float):
        duration = None
    return {**fast, "bytes": size, "approximate": True, "resolution": resolution,
            "picture": picture, "duration": duration}


def compare(items: list[dict], dest: str, *, cancel=None) -> list[dict]:
    files = [
        f
        for f in listing(dest, recursive=True, cancel=cancel)
        if not f["IsDir"] and not f["Name"].endswith(".flow.json")
    ]
    # One consistent alias map per scan. Opening SQLite for each file in a
    # large library was more expensive than the directory listing itself.
    db = Database()
    aliases = db.setting("storage_aliases", {})
    index = {current_location(m["dest"], aliases): m for m in db.media()}
    # Classify once per file, not once per (playlist entry, file) pair.
    versions = {}
    for f in files:
        if cancel and cancel():
            from .safety import Interrupted
            raise Interrupted(_t("Подготовка отменена"))
        known = index.get(current_location(join(dest, f["Path"]), aliases))
        stored = json.loads(known.get("metadata") or "{}") if known else {}
        if stored.get("variant") not in (None, "original"):
            continue
        stem = Path(f["Name"]).stem
        detected = next((k for k, suffix in SUFFIXES.items() if stem.endswith(suffix)), "original")
        versions.setdefault(stored.get("flow_skip_mode", detected), []).append((f, known, stem.casefold()))
    result = []
    for item in items:
        if cancel and cancel():
            from .safety import Interrupted

            raise Interrupted(_t("Подготовка отменена"))
        exact = []
        probable = []
        title = filename(item.get("title", "")).casefold()
        episode_info = episode(item)
        for f, known, stem in versions.get(item.get("_skip_mode", "original"), ()):
            if cancel and cancel():
                from .safety import Interrupted
                raise Interrupted(_t("Подготовка отменена"))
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
            elif title == stem:
                probable.append(f)
            elif episode_info and episode_info == episode({"title": f["Name"]}):
                probable.append(f)
        if len(exact) == 1:
            f, state = exact[0]
        elif exact or probable:
            f = exact[0][0] if exact else probable[0]
            state = "uncertain"
        else:
            f = None
            state = "missing"
        result.append({"item": item, "state": state, "file": f, "selected": state == "missing"})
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


def compare_or_wait(items, dest, *, cancel=None, options=None):
    from .safety import WaitDisk

    if options is not None:
        prepared = []
        for item in items:
            mode = mode_for(item, options)
            prepared.append(dict(item, _skip_mode=mode) if mode != "original" or "_skip_mode" in item else item)
        items = prepared
        targets = planned_destinations(items, dest, options, cancel=cancel)
        groups = {}
        for index, target in enumerate(targets):
            groups.setdefault(target, []).append(index)
        result = [None] * len(items)
        for target, indices in groups.items():
            rows = compare_or_wait([items[i] for i in indices], target, cancel=cancel)
            for index, row in zip(indices, rows, strict=True):
                row.update(dest=target, folder_key=folder_key(row["item"], options))
                result[index] = row
        return result
    try:
        return compare(items, dest, cancel=cancel)
    except WaitDisk:
        return [
            {"item": item, "state": "missing", "file": None, "selected": True, "waiting_disk": True} for item in items
        ]
