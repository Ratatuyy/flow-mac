from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit
import httpx
from .config import tool
from .process import MediaStarted, monitored, run, terminate, video_request, video_session
from .safety import FlowError, extra_output_bytes, filename, remote, url
from .storage import stat_file
from .i18n import translate as _t


def video_format(options):
    quality = options.get("quality", "best")
    cap = "" if quality == "best" else f"[height<=?{int(quality)}]"
    language = "" if "preferred_audio" in options else options.get("audio_language", "").strip()
    if language and not re.fullmatch(r"[A-Za-z0-9_-]+", language):
        raise FlowError(_t("Неверный код языка аудиодорожки"))
    audio = f"[language^={language}]" if language else ""
    fmt = f"bv*{cap}+ba{audio}/b{cap}" if language else f"bv*{cap}+ba/b{cap}"
    if quality == "best":
        fmt = f"bv*+ba{audio}/bv*+ba/bv*" if language else "bv*+ba/bv*"
    return options.get("format_id") or ("ba/b" if options.get("audio_only") else fmt)


def video_format_args(options):
    args = ["--format", video_format(options)]
    if options.get("quality", "best") == "best" and not options.get("audio_only"):
        args += ["--format-sort-force", "--format-sort", "res"]
    return args


def embedded_audio_donor(info):
    # A video-only maximum can coexist with lower-resolution files carrying the only audio.
    if info.get("requested_formats") or info.get("acodec") != "none":
        return None
    return next((f for f in reversed(info.get("formats", [])) if f.get("vcodec") not in ("none", None)
                 and f.get("acodec") not in ("none", None) and not f.get("has_drm")), None)


def video(source, stage, options, guard, progress):
    # A yt-dlp "finished" event ends one component, not necessarily this job.
    # Preserve byte counters and only enter post-processing once all parts arrive.
    high = 0.0

    def report(value, speed=0, eta=0, state=None, **fields):
        nonlocal high
        if state == "processing":
            progress(1, 0, 0, state)
            return
        high = max(high, min(0.999, value))
        progress(high, speed, eta, state, **fields)

    with video_session():
        return _video(source, stage, options, guard, report)


def ready_video(stage):
    """Only a completed output directly inside this job can bypass the downloader."""
    marker = stage / "output.json"
    if marker.is_symlink():
        raise FlowError(_t("Небезопасный временный файл назначения"))
    if not marker.is_file():
        return None
    name = json.loads(marker.read_text())["name"]
    if not isinstance(name, str) or not name or Path(name).name != name or name == marker.name:
        raise FlowError(_t("Недопустимый путь"))
    path = stage / name
    if path.is_symlink():
        raise FlowError(_t("Небезопасный временный файл назначения"))
    return path if path.is_file() and path.stat().st_size else None


def _video(source, stage, options, guard, progress):
    from .audio import catalog, choose, format_selector, mux, preferred, streams
    from .catalog import video_details

    if path := ready_video(stage):
        return path
    if options.get("youtube_ticket"):
        from .youtube_reuse import reuse as reuse_playback
        if result := reuse_playback(source, stage, options, guard, progress):
            return result

    quality = options.get("quality", "best")
    choose_tracks = "preferred_audio" in options or "audio_tracks" in options
    single = options.get("single_audio_at")
    reuse = (isinstance(single, (float, int)) and 0 <= time.time() - single < 300
             and "audio_tracks" not in options and choose_tracks)
    if reuse or (quality != "best" and not choose_tracks) or options.get("audio_only") or options.get("format_id"):
        return _download_video(source, stage, options, guard, progress)
    def cancel():
        guard()
        return False

    info = video_details(source, options=options, cancel=cancel)
    rows = catalog(info, probe_embedded=True, quality=quality) if choose_tracks else []
    selected = choose(rows, preferred(options.get("preferred_audio", "")), options.get("audio_tracks"))
    if len(rows) == 1 and options.get("audio_tracks") is None:
        selected = []
    container = options.get("container", "mkv")
    donor = embedded_audio_donor(info) if quality == "best" and not selected else None
    if not selected and not donor:
        return _download_video(source, stage, options, guard, progress)

    embedded = selected and selected[0]["mode"] == "embedded"
    if embedded:
        audio_format = selected[0]["format"]
        picture_format = info.get("format_id") if quality == "best" else audio_format
        if info.get("requested_formats") and quality == "best":
            picture_format = info["requested_formats"][0].get("format_id")
        selector = format_selector(picture_format) if picture_format else ""
    elif donor:
        audio_format = donor["format_id"]
        selector = "bv*"
    else:
        cap = "" if quality == "best" else f"[height<=?{int(quality)}]"
        selector = "bv*" if quality == "best" else f"bv{cap}/bv*{cap}/bv*"

    media = _download_media_part(source, stage / "picture", {
        **options, "audio_language": "", "container": container, "format_id": selector,
    }, guard, progress)
    transferred = media.stat().st_size

    def audio_part(identifier):
        def audio_progress(value, speed=0, eta=0, state=None, *, downloaded=0, total=0, approximate=True):
            combined = max(options.get("expected_bytes") or 0, transferred + total)
            progress((transferred + downloaded) / combined if combined else 0, speed, eta, state,
                     downloaded=transferred + downloaded, total=combined, approximate=True)

        key = hashlib.sha256(("format:" + identifier).encode()).hexdigest()[:16]
        return _download_media_part(source, stage / ("audio-" + key), {
            **options, "expected_bytes": 0, "subtitles": "", "metadata": False, "thumbnail": False,
            "container": "mkv", "format_id": format_selector(identifier),
        }, guard, audio_progress)

    inputs = []
    if embedded or donor:
        separate = donor is not None or picture_format != audio_format
        sound = audio_part(audio_format) if separate else media
        if separate:
            inputs.append(sound)
        count = len(streams(sound))
        if not count or (embedded and count <= max(track["index"] for track in selected)):
            raise FlowError(_t("Источник перестал отдавать одну из выбранных аудиодорожек. Потоки сохранены."))
        tracks = [(f'{len(inputs)}:a:{track["index"]}', track) for track in selected] if embedded else [
            (f"1:a:{i}", None) for i in range(count)
        ]
    else:
        for track in selected:
            path = audio_part(track["id"].split(":", 1)[1])
            inputs.append(path)
            transferred += path.stat().st_size
        tracks = [(f"{i}:a:0", track) for i, track in enumerate(selected, 1)]
    if options.get("before_mux"):
        # An embedded audio donor may include another full video we won't map.
        needed = media.stat().st_size
        if not embedded and not donor:
            needed += sum(path.stat().st_size for path in inputs)
        options["before_mux"](extra_output_bytes(stage / ("media-audio.tmp." + container), needed))
    result = mux(stage, media, inputs, tracks, container, guard, progress)
    (stage / "output.json").write_text(json.dumps({"name": result.name}))
    return result


def _download_media_part(source, stage, options, guard, progress):
    stage.mkdir(exist_ok=True)
    # FFmpeg maps these inputs into the requested container at the very end.
    # Remuxing each first wastes an entire copy of the picture on disk.
    return _download_video(source, stage, options, guard, progress, intermediate=True)


def merge_growth(stage, container):
    """Remaining space for yt-dlp's two-track merge, including after an interruption."""
    if container not in ("mp4", "mkv") or stage.is_symlink():
        return 0
    if (stage / "output.json").exists() or (stage / ("media." + container)).exists():
        return 0
    # Only consider finished, separately numbered components written by our
    # output template. A .part, a subtitle or an ambiguous set is not a pair.
    inputs = []
    for path in stage.glob("media.f*"):
        if path.name.endswith(".part"):
            return 0
        if not re.fullmatch(r"media[.]f[0-9]+(?:-[a-z0-9]+)*[.](?:mp4|m4a|webm|opus|mkv)", path.name):
            continue
        try:
            info = path.lstat()
        except FileNotFoundError:
            # A short merge can complete before the reader drains stdout.
            return 0
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
            return 0
        inputs.append(info.st_size)
    if len(inputs) != 2:
        return 0
    return extra_output_bytes(stage / ("media.temp." + container), sum(inputs))


def _download_video(source, stage, options, guard, progress, *, intermediate=False):
    ready = stage / "output.json"
    if p := ready_video(stage):
        return p
    args = [
        tool("yt-dlp"),
        "--ignore-config",
        "--no-playlist",
        "--newline",
        "--progress",
        "--no-colors",
        "--continue",
        "--socket-timeout",
        "20",
        "--retries",
        "2",
        "--fragment-retries",
        "2",
        "--concurrent-fragments",
        "1" if options.get("rate_limit") else "4",
        "--paths",
        str(stage),
        "-o",
        "media.%(ext)s",
        "--print-to-file",
        "after_move:filepath",
        str(stage / "result.txt"),
        "--progress-template",
        # Full progress includes info_dict and headers. Only stream the
        # scalar counters and component name, even for public videos.
        "download:FLOW:%(progress.{filename,downloaded_bytes,total_bytes,total_bytes_estimate,speed,eta,status})j",
        *video_format_args(options),
    ]
    if options.get("audio_only"):
        args += ["--extract-audio", "--audio-format", options.get("audio_format", "m4a")]
    elif not intermediate:
        args += [
            "--merge-output-format",
            options.get("container", "mkv"),
            "--remux-video",
            options.get("container", "mkv"),
        ]
    if options.get("subtitles"):
        args += ["--write-auto-subs" if options.get("youtube_auto_sub") else "--write-subs",
                 "--sub-langs", options["subtitles"], "--embed-subs"]
    if options.get("metadata", True):
        args += ["--embed-metadata", "--write-info-json"]
    if options.get("skip_mode") in ("smart", "cut") and not options.get("audio_only"):
        from .source_issues import youtube_video_id
        if youtube_video_id(source):
            args += ["--embed-chapters"]
    if options.get("thumbnail"):
        args += ["--embed-thumbnail", "--write-thumbnail"]
    if options.get("rate_limit"):
        args += ["--limit-rate", str(options["rate_limit"])]
    args += ["--", url(source)]

    from .handoff import checkpoint

    parts = {}
    browser_session = False

    def on_line(line):
        if line.startswith("FLOW:"):
            try:
                d = json.loads(line[5:])
                # Only stop during a component download. A finished event may
                # already have started FFmpeg. Browser access can change on
                # app replacement, so let authenticated downloads finish.
                if (not browser_session and d.get("status") == "downloading"
                        and 0 < (d.get("downloaded_bytes") or 0) < (d.get("total_bytes") or 0)):
                    checkpoint()
                parts[d.get("filename", "media")] = d
                downloaded = sum(p.get("downloaded_bytes") or 0 for p in parts.values())
                known = sum(p.get("total_bytes") or p.get("total_bytes_estimate") or 0 for p in parts.values())
                total = max(known, options.get("expected_bytes") or 0)
                progress(
                    downloaded / total if total else 0,
                    d.get("speed") or 0,
                    d.get("eta") or 0,
                    "downloading",
                    downloaded=downloaded,
                    total=total,
                    approximate=total > known or any(not p.get("total_bytes") for p in parts.values()),
                )
            except (ValueError, TypeError):
                return
            if (d.get("status") == "finished" and not intermediate and options.get("before_mux")
                    and sum(p.get("status") == "finished" for p in parts.values()) == 2):
                growth = merge_growth(stage, options.get("container", "mkv"))
                if growth:
                    options["before_mux"](growth)

    def fetch(cookie_args):
        nonlocal browser_session
        command = args.copy()
        browser_session = "--cookies-from-browser" in cookie_args
        if browser_session:
            if "--write-info-json" in command:
                command.remove("--write-info-json")
        command[-2:-2] = cookie_args
        try:
            monitored(command, guard, on_line)
        except FlowError as error:
            if parts and type(error) is FlowError:
                raise MediaStarted(str(error)) from None
            raise
    video_request(source, options, fetch)
    candidates = [
        p
        for p in stage.iterdir()
        if p.is_file()
        and p.suffix.lower() in (".mp4", ".mkv", ".webm", ".m4a", ".mp3", ".opus", ".flac", ".ogg", ".mov", ".m4v", ".mka", ".oga", ".ts")
    ]
    if not candidates:
        raise FlowError(_t("Загрузчик не создал готовый медиафайл"))
    # A failed postprocessor can leave partial containers beside the actual
    # output. Prefer yt-dlp's after_move path, never a larger stale sibling.
    result = stage / "result.txt"
    lines = result.read_text().splitlines() if result.is_file() else []
    media = Path(lines[-1]) if lines else max(candidates, key=lambda p: p.stat().st_size)
    if media not in candidates or media.is_symlink():
        raise FlowError(_t("Загрузчик не создал готовый медиафайл"))
    probe = subprocess.run(
        [tool("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "json", str(media)],
        capture_output=True,
        text=True,
    )
    if probe.returncode:
        raise FlowError(_t("ffprobe не смог прочитать загруженный файл; он сохранён для проверки"))
    ready.write_text(json.dumps({"name": media.name}))
    return media


def direct_response(response, offset, previous):
    """Validate the response before touching a previously downloaded prefix."""
    response.raise_for_status()
    headers = response.headers
    if headers.get("content-encoding", "identity").lower() != "identity":
        raise FlowError(_t("Сервер изменил кодирование файла. Безопасное продолжение невозможно."))
    raw_length = headers.get("content-length")
    if raw_length is not None and not raw_length.isdecimal():
        raise FlowError(_t("Сервер вернул некорректный размер файла"))
    length = int(raw_length) if raw_length is not None else None
    if response.status_code == 200 and "content-range" not in headers:
        # The server ignored Range or If-Range no longer matched. Restart
        # from its complete representation, never append it to the old part.
        return 0, length, length
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", headers.get("content-range", ""), re.I)
    if response.status_code != 206 or not match:
        raise FlowError(_t("Сервер вернул неверный диапазон продолжения"))
    first, last, total = map(int, match.groups())
    if (first != offset or last < first or last >= total or
            (length is not None and length != last - first + 1)):
        raise FlowError(_t("Диапазон не соответствует размеру файла. Полученные части сохранены."))
    if offset and previous.get("total") not in (None, total):
        raise FlowError(_t("Изменился размер исходного файла. Создайте новое задание."))
    return first, last + 1, total


def direct_validator(metadata):
    tag = metadata.get("etag")
    return tag if tag and not tag.startswith("W/") else metadata.get("modified")


def direct(source, stage, options, guard, progress):
    source = url(source)
    name = filename(Path(urlsplit(source).path).name or "download")
    target = stage / name
    # Never confuse a file named after a control marker with the marker itself.
    control = stage / ".http" if name.casefold() in ("direct-ready", "resume.json", "resume.tmp") else stage
    control.mkdir(exist_ok=True)
    marker = control / "direct-ready"
    if target.is_file() and marker.is_file():
        return target
    part = stage / (name + ".part")
    from .handoff import checkpoint

    resume = control / "resume.json"
    try:
        previous = json.loads(resume.read_text())
        if not isinstance(previous, dict):
            previous = {}
    except (FileNotFoundError, ValueError):
        previous = {}
    offset = part.stat().st_size if part.exists() and direct_validator(previous) else 0
    if previous.get("total") is not None and offset >= previous["total"]:
        offset = 0  # An interrupted final flush is not a receipt.
    start, received = time.monotonic(), 0
    with httpx.Client(follow_redirects=True, timeout=30) as client:
        while True:
            guard()
            headers = {"Accept-Encoding": "identity"}
            if offset:
                headers.update({"Range": f"bytes={offset}-", "If-Range": direct_validator(previous)})
            with client.stream("GET", source, headers=headers) as response:
                offset, end, total = direct_response(response, offset, previous)
                metadata = {"etag": response.headers.get("etag"), "modified": response.headers.get("last-modified"),
                            "total": total}
                if offset and direct_validator(previous) != direct_validator(metadata):
                    raise FlowError(_t("Источник изменился во время продолжения. Частичный файл сохранён. Создайте новое задание."))
                if end != total and not direct_validator(metadata):
                    raise FlowError(_t("Сервер отправил часть файла без метки версии. Безопасное продолжение невозможно."))
                current = offset
                with part.open("ab" if offset else "wb") as out:
                    temporary = control / "resume.tmp"
                    temporary.write_text(json.dumps(metadata))
                    temporary.replace(resume)
                    for chunk in response.iter_bytes(256 * 1024):
                        guard()
                        if end is not None and current + len(chunk) > end:
                            raise FlowError(_t("Сервер передал данные за пределами запрошенного диапазона"))
                        out.write(chunk)
                        current += len(chunk)
                        received += len(chunk)
                        speed = received / max(0.01, time.monotonic() - start)
                        progress(current / total if total else 0, speed,
                                 (total - current) / speed if total and speed else 0,
                                 "downloading", downloaded=current, total=total or 0)
                        if total and current < total and direct_validator(metadata) and (
                                offset or response.headers.get("accept-ranges", "").lower() == "bytes"):
                            checkpoint()
                        limit = str(options.get("rate_limit", "")).strip()
                        if limit:
                            match = re.fullmatch(r"(\d+(?:\.\d+)?)([kKmMgG]?)", limit)
                            if not match:
                                raise FlowError(_t("Лимит скорости: число с необязательным K, M или G"))
                            rate = float(match[1]) * 1024 ** ({"": 0, "k": 1, "m": 2, "g": 3}[match[2].lower()])
                            delay = received / max(rate, 1) - (time.monotonic() - start)
                            if delay > 0:
                                time.sleep(min(delay, 0.5))
                    out.flush()
                    os.fsync(out.fileno())
                if end is not None and current != end:
                    raise ConnectionError(_t("Прямая загрузка оборвалась до конца фрагмента"))
                if total is None or current == total:
                    break
                offset, previous = current, metadata
    if part.stat().st_size != current:
        raise FlowError(_t("Размер временного файла изменился. Проверьте накопитель."))
    part.rename(target)
    marker.write_text("ready")
    return target


def stream_direct(source, dest, guard, progress):
    if not remote(dest):
        raise FlowError(_t("Потоковый режим предназначен для прямой ссылки → облако"))
    if stat_file(dest):
        raise FlowError(_t("В назначении уже есть файл; потоковая перезапись запрещена"))
    # Own uniquely named remote object is never published as the final file before verification.
    import uuid

    partial = dest + ".flow-" + uuid.uuid4().hex + ".partial"
    p = subprocess.Popen(
        [
            tool("rclone"),
            "rcat",
            partial,
            "--retries",
            "1",
            "--buffer-size",
            "1M",
            "--timeout",
            "20s",
            "--contimeout",
            "10s",
            "--low-level-retries",
            "1",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    count = 0
    h = hashlib.md5()
    sha = hashlib.sha256()
    start = time.monotonic()
    try:
        with httpx.stream(
            "GET", url(source), follow_redirects=True, timeout=30, headers={"Accept-Encoding": "identity"}
        ) as response:
            _, end, full = direct_response(response, 0, {})
            if end != full:
                raise FlowError(_t("Для передачи по частям выберите надёжный режим."))
            total = full or 0
            for chunk in response.iter_bytes(256 * 1024):
                guard()
                p.stdin.write(chunk)
                h.update(chunk)
                sha.update(chunk)
                count += len(chunk)
                speed = count / max(0.01, time.monotonic() - start)
                progress(
                    count / total if total else 0,
                    speed,
                    (total - count) / speed if speed else 0,
                    "uploading",
                    downloaded=count,
                    total=total,
                )
        if full is not None and count != full:
            raise ConnectionError(_t("Облачная передача прервалась до конца исходного файла"))
        p.stdin.close()
        deadline = time.monotonic() + 120
        while p.poll() is None:
            guard()
            if time.monotonic() > deadline:
                raise FlowError(
                    _t("Облако не завершило потоковую передачу вовремя; промежуточный объект сохранён: ") + partial
                )
            time.sleep(0.3)
        if p.returncode:
            from .safety import redacted

            detail = redacted(p.stderr.read().decode(errors="replace"))
            raise FlowError(detail + _t("\nПромежуточный объект: ") + partial)
        actual = stat_file(partial)
        if not actual or actual["Size"] != count or actual.get("Hashes", {}).get("md5") != h.hexdigest():
            raise FlowError(_t("Облако не подтвердило MD5 потоковой передачи; объект не опубликован: ") + partial)
        guard()
        run([tool("rclone"), "moveto", partial, dest, "--immutable"], timeout=180)
        actual = stat_file(dest)
        if not actual or actual.get("Hashes", {}).get("md5") != h.hexdigest():
            raise FlowError(_t("Не подтверждён конечный потоковый файл"))
        return count, {"md5": h.hexdigest(), "sha256": sha.hexdigest()}
    finally:
        terminate(p)
        p.stderr.close()
