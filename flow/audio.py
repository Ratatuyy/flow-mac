"""Discover and select source audio without treating bitrate variants as tracks."""
import re

from .config import tool
from .process import json_run
from .safety import FlowError, Interrupted, WaitDisk, WaitSpace, url
from .i18n import translate as _t

LANGUAGES = {"rus": "ru", "eng": "en", "deu": "de", "ger": "de", "fra": "fr", "fre": "fr",
             "spa": "es", "ita": "it", "jpn": "ja", "ukr": "uk", "por": "pt", "zho": "zh"}
NAMES = {"ru": _t("Русский"), "en": _t("Английский"), "de": _t("Немецкий"), "fr": _t("Французский"),
         "es": _t("Испанский"), "it": _t("Итальянский"), "ja": _t("Японский"), "uk": _t("Украинский"),
         "pt": _t("Португальский"), "zh": _t("Китайский")}
DEFAULT = ("ru", "en")


def language(value):
    base = str(value or "").lower().replace("_", "-").split("-")[0]
    return LANGUAGES.get(base, base) if base not in ("und", "mul") else ""


def preferred(value):
    if not value or not value.strip():
        return DEFAULT
    values = re.split(r"[,\s/]+", value.strip())
    if any(not re.fullmatch(r"[a-zA-Z]{2,3}(?:[-_][a-zA-Z0-9]+)*", code) for code in values):
        raise FlowError(_t("Укажите языки дорожек через запятую, например ru,en"))
    return tuple(dict.fromkeys(language(code) for code in values))


def format_selector(identifier):
    if not re.fullmatch(r"[\w .-]+", identifier):
        raise FlowError(_t("Неподдерживаемый идентификатор аудиодорожки"))
    return f"all[format_id='{identifier}']"


def streams(source, *, remote_probe=False):
    args = [tool("ffprobe"), "-v", "error"]
    if remote_probe:
        args += ["-rw_timeout", "6000000", "-probesize", "1500000", "-analyzeduration", "3000000"]
    return json_run([*args, "-select_streams", "a", "-show_entries", "stream=index:stream_tags=language,title,handler_name",
                     "-of", "json", str(source)], timeout=14 if remote_probe else 45).get("streams", [])


def informative_note(value):
    note = str(value or "").strip()
    # YouTube describes bitrate variants as low/medium/high. These are the same track.
    note = re.sub(r"\b(?:ultralow|low|medium|high)\b", "", note, flags=re.I).strip(" ,")
    return note


def catalog(info, *, probe_embedded=False, quality="best"):
    separate = [f for f in info.get("formats", []) if f.get("vcodec") == "none"
                and f.get("acodec") != "none" and not f.get("has_drm")]
    if str(info.get("extractor_key") or "").lower() == "youtube":
        # YouTube describes the same rendition differently in DASH and HLS.
        # Prefer the standalone HTTP representation when HLS has one rendition for that exact language.
        http_languages = {f.get("language") for f in separate if f.get("protocol") in ("http", "https")}
        hls_labels = {}
        for f in separate:
            if str(f.get("protocol") or "").startswith("m3u8"):
                hls_labels.setdefault(f.get("language"), set()).add(informative_note(f.get("format_note")))
        separate = [f for f in separate if not (f.get("language") and f.get("language") in http_languages
                    and str(f.get("protocol") or "").startswith("m3u8") and len(hls_labels[f["language"]]) == 1)]
    known_languages = {language(f.get("language")) for f in separate} - {""}
    formats = [*separate, *(f for f in info.get("formats", []) if f.get("vcodec") not in ("none", None)
                             and f.get("acodec") not in ("none", None) and not f.get("has_drm")
                             and language(f.get("language")) not in known_languages | {""})]
    choices = {}
    # yt-dlp returns formats from least to most preferred within each rendition.
    for f in formats:
        ident = str(f.get("format_id") or "")
        if not re.fullmatch(r"[\w .-]+", ident):
            continue
        code = language(f.get("language"))
        note = informative_note(f.get("format_note"))
        label = NAMES.get(code, code.upper()) or _t("Язык не указан")
        if language(note) == code and code:
            note = ""
        exact_language = str(f.get("language") or "").lower()
        key = (exact_language, note.casefold())
        if "drc" in note.lower():
            continue
        choices[key] = {"id": "format:" + ident, "language": code, "mode": "format",
                        "label": " · ".join(dict.fromkeys(part for part in (label, note) if part)),
                        "combined": f.get("vcodec") != "none"}
    if choices:
        return list(reversed(choices.values()))
    if not probe_embedded or info.get("is_live"):
        return []
    fmt = next((f for f in reversed(info.get("formats", [])) if f.get("vcodec") not in ("none", None)
                and f.get("acodec") not in ("none", None) and not f.get("has_drm") and f.get("url")
                and (quality == "best" or not f.get("height") or f["height"] <= int(quality))), None)
    if not fmt:
        return []
    try:
        audio = streams(url(fmt["url"]), remote_probe=True)
    except (FlowError, OSError):
        return []
    rows = []
    for i, stream in enumerate(audio):
        tags = stream.get("tags") or {}
        code = language(tags.get("language"))
        title = tags.get("title") or tags.get("handler_name")
        label = (title if title and title not in ("SoundHandler", "AudioHandler") else None
                 ) or NAMES.get(code, code.upper()) or _t('Дорожка {}').format(i + 1)
        rows.append({"id": f"embedded:{i}", "index": i, "language": code, "mode": "embedded",
                     "label": label, "format": str(fmt.get("format_id") or "")})
    return rows


def selection_for(choices, source):
    from .source_issues import youtube_video_id

    if source in choices:
        return choices[source]
    video = youtube_video_id(source)
    if video:
        return next((tracks for url, tracks in choices.items() if youtube_video_id(url) == video), None)


def choose(rows, languages, selected=None):
    if selected is not None:
        by_id = {row["id"]: row for row in rows}
        if not selected or any(track not in by_id for track in selected):
            raise FlowError(_t("Выбранные аудиодорожки недоступны. Откройте список дорожек и выберите заново."))
        return [by_id[track] for track in dict.fromkeys(selected)]
    result = []
    for code in languages:
        row = next((row for row in rows if row["language"] == code), None)
        if row is not None:
            result.append(row)
    return result or (rows[:1] if rows and rows[0]["mode"] == "embedded" else [])


def mux(stage, media, inputs, tracks, container, guard, progress):
    from .process import monitored

    result = stage / ("media-audio." + container)
    temporary = result.with_name("media-audio.tmp." + container)
    args = [tool("ffmpeg"), "-nostdin", "-v", "error", "-y", "-i", str(media)]
    for path in inputs:
        args += ["-i", str(path)]
    args += ["-map", "0:v", "-map", "0:s?", "-map_metadata", "0", "-map_chapters", "0"]
    if container == "mkv":
        args += ["-map", "0:t?"]
    for i, (stream, track) in enumerate(tracks):
        args += ["-map", stream]
        if track is None:
            continue
        args += [f"-disposition:a:{i}", "default" if i == 0 else "0"]
        if track["language"]:
            iso = next((code for code, short in LANGUAGES.items() if short == track["language"]), track["language"])
            args += [f"-metadata:s:a:{i}", "language=" + iso]
        args += [f"-metadata:s:a:{i}", "title=" + track["label"]]
        if container == "mp4":
            args += [f"-metadata:s:a:{i}", "handler_name=" + track["label"]]
    args += ["-c", "copy", str(temporary)]
    progress(1, 0, 0, "processing")
    monitored(args, guard)
    guard()
    if len(streams(temporary)) != len(tracks):
        raise FlowError(_t("Не все выбранные звуковые дорожки попали в файл. Исходные потоки сохранены."))
    # A stream header alone does not prove that the player can decode audio.
    # Decode a bounded prefix of every mapped track without changing the file.
    try:
        monitored([tool("ffmpeg"), "-nostdin", "-v", "error", "-xerror", "-abort_on", "empty_output_stream",
                   "-i", str(temporary), "-map", "0:a", "-t", "15", "-f", "null", "-"], guard, timeout=60)
    except (Interrupted, WaitDisk, WaitSpace):
        raise
    except FlowError as error:
        raise FlowError(_t("Не удалось декодировать выбранный звук. Откройте аудиодорожки и выберите другой вариант.")) from error
    temporary.replace(result)
    return result
