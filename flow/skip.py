"""SponsorBlock intervals. The same normalized timeline drives preview, mux and IINA."""
import hashlib
import json
import math
import time


from .i18n import translate as _t
from .source_issues import youtube_video_id

MODES = {"original": _t("Оригинал"), "smart": _t("Умный пропуск"), "cut": _t("Без интеграций")}
CATEGORIES = {
    "sponsor": _t("Рекламные интеграции"), "selfpromo": _t("Самореклама"),
    "intro": _t("Вступления"), "outro": _t("Концовки"),
    "interaction": _t("Просьбы подписаться"), "preview": _t("Анонсы"), "filler": _t("Лишние фрагменты"),
}
SUFFIXES = {"smart": " · Flow Skip", "cut": " · Flow Cut"}


def mode_for(item, options):
    mode = options.get("skip_mode")
    if mode in SUFFIXES and not options.get("audio_only") and youtube_video_id(item.get("webpage_url", "")):
        return mode
    return "original"


DEFAULTS = {"skip_mode": "original", **{"skip_"+k: k == "sponsor" for k in CATEGORIES}}
POINT = "poi_highlight"
CREDIT = "SponsorBlock • https://sponsor.ajay.app • CC BY-NC-SA 4.0 • https://creativecommons.org/licenses/by-nc-sa/4.0/"
PREFIX = "FlowSkip1:"
API = "https://sponsor.ajay.app/api/skipSegments/"


def selected(opts):
    return [k for k in CATEGORIES if opts.get("skip_"+k, k == "sponsor")]


def prefix(video):
    return hashlib.sha256(video.encode()).hexdigest()[:4]


def seconds(value):
    try:
        n = float(value)
        return round(n, 3) if 0 < n < 604800 and math.isfinite(n) else 0
    except (ValueError, OverflowError, TypeError):
        return 0


def clock(n):
    m, s = divmod(round(n), 60)
    return f"{m//60}:{m%60:02d}:{s:02d}" if m >= 60 else f"{m}:{s:02d}"


def fetch(video):
    import httpx
    # No user agent from the downloader, proxy credentials, cookies or full URL.
    params = {"categories": json.dumps([*CATEGORIES, POINT]), "actionTypes": '["skip","poi"]'}
    started = time.monotonic()
    try:
        with httpx.stream("GET", API + prefix(video), params=params, trust_env=False, timeout=3) as r:
            if r.status_code == 404:
                return []
            r.raise_for_status()
            data = bytearray()
            for part in r.iter_bytes():
                data.extend(part)
                if len(data) > 2_000_000 or time.monotonic()-started > 5:
                    return None
            payload = json.loads(data)
            if isinstance(payload, list):
                for row in payload:
                    if isinstance(row, dict) and row.get("videoID") == video:
                        marks = row.get("segments")
                        if not isinstance(marks, list):
                            return None
                        result = []
                        for mark in marks[:512]:
                            if not isinstance(mark, dict) or mark.get("category") not in (*CATEGORIES, POINT):
                                continue
                            points = mark.get("segment")
                            if (not isinstance(points, list) or len(points) != 2
                                    or not all(type(t) in (int, float) and 0 <= t < 604800 for t in points)
                                    or mark.get("actionType") not in ("skip", "poi")):
                                continue
                            result.append(dict(segment=points, category=mark["category"], actionType=mark["actionType"],
                                               videoDuration=seconds(mark.get("videoDuration"))))
                        return result
                return []
    except (httpx.HTTPError, ValueError, RecursionError):
        pass
    return None


def normalize(raw, duration):
    marks, highlight = set(), None
    for row in (raw or [])[:512]:
        if not isinstance(row, dict):
            continue
        pair, cat = row.get("segment"), row.get("category")
        if not isinstance(pair, list) or len(pair) != 2 or not isinstance(cat, str):
            continue
        if not all(type(n) in (float, int) and 0 <= n <= duration+0.5 for n in pair):
            continue
        ref = seconds(row.get("videoDuration"))
        if ref and abs(ref-duration) > 1:
            continue
        start, end = seconds(pair[0]), min(duration, seconds(pair[1]))
        if cat == POINT and row.get("actionType") == "poi" and start < duration:
            highlight = start
        if cat in CATEGORIES and row.get("actionType") == "skip" and end-start >= .1:
            marks.add((start, end, cat))
    return [list(mark) for mark in sorted(marks)[:128]], highlight


def key(mark):
    return f"{round(mark[0]*1000)}-{round(mark[1]*1000)}-{mark[2]}"


def intervals(marks):
    merged = []
    for a, b, cat in sorted(marks):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b, cat])
    return merged


def report(video, duration, options, raw):
    duration = seconds(duration)
    marks, highlight = normalize(raw, duration)
    cats = selected(options)
    disabled = set(options.get("skip_excluded", []))
    candidates = [m for m in marks if m[2] in cats]
    enabled = [m for m in candidates if key(m) not in disabled]
    spans = intervals(enabled)
    return dict(id=video, prefix=prefix(video), duration=duration, cats=cats, mode=options.get("skip_mode", "original"),
                segments=enabled, candidates=candidates, excluded=sorted(disabled), highlight=highlight, spans=spans,
                total=round(sum(b-a for a, b, _ in spans), 3), available=raw is not None)


def comment(info):
    return PREFIX + json.dumps({k: info[k] for k in ("id", "prefix", "duration", "cats", "segments", "excluded", "highlight")},
                               separators=(",", ":"))


def begin(executor):
    opts, job = executor.options, executor.job
    video = youtube_video_id(job["source"])
    if not video or opts.get("skip_mode") not in ("smart", "cut") or opts.get("audio_only") or not selected(opts):
        return None
    executor.guard()
    previous = job["meta"].get("flow_skip") or {}
    if previous.get("applied") and previous.get("id") == video:
        return video, None
    raw = opts.get("skip_snapshot")
    if raw is None:
        raw = fetch(video)
    executor.guard()
    duration = job["meta"].get("duration") or (job["meta"].get("_size") or {}).get("duration")
    data = report(video, duration, opts, raw)
    executor.db.update_meta(job["id"], flow_skip=data)
    return video, raw
