"""Honest source-size estimates and byte progress; unknown is never zero."""

import math
from .config import pretty_bytes
from .i18n import translate as _t


def positive(value):
    try:
        value = float(value)
        return int(value) if math.isfinite(value) and value > 0 else 0
    except (ValueError, TypeError, OverflowError):
        return 0


def selected_size(data, duration=None):
    duration = data.get("duration") or duration
    parts = data.get("requested_formats") or data.get("requested_downloads")
    if parts:
        estimates = [selected_size(part, duration) for part in parts]
        if any(not n for n, _ in estimates):
            return 0, True
        return sum(n for n, _ in estimates), any(a for _, a in estimates)
    exact = positive(data.get("filesize"))
    if exact:
        return exact, False
    approximate = positive(data.get("filesize_approx"))
    if not approximate:
        approximate = positive(positive(duration) * positive(data.get("tbr")) * 1000 / 8)
    return approximate, True


def picture_resolution(data):
    if data.get("vcodec") == "none" or data.get("has_drm") or data.get("protocol") == "mhtml":
        return None
    width, height = positive(data.get("width")), positive(data.get("height"))
    return (width, height) if width or height else None


def resolution_rank(dimensions):
    width, height = dimensions
    return min(width, height) if width and height else width or height


def resolution_label(dimensions):
    width, height = dimensions
    short_edge = resolution_rank(dimensions)
    label = f"{width}×{height}" if width and height else f"{short_edge}p"
    name = {2160: "4K", 4320: "8K", 8640: "16K"}.get(short_edge)
    return f"{label} ({name})" if name else label


def size_label(info):
    if not info:
        return _t("Уточняется…")
    if not info.get("bytes") and not info.get("known"):
        return _t("Не сообщён")
    return ("≈ " if info.get("approximate") else "") + pretty_bytes(info["bytes"])


def total_label(items):
    known = [i["_size"] for i in items if i.get("_size", {}).get("bytes") or i.get("_size", {}).get("known")]
    unknown = len(items) - len(known)
    if not known:
        return _t("уточняется") if any("_size" not in i for i in items) else _t("размер не сообщён")
    prefix = "≥ " if unknown else ("≈ " if any(i.get("approximate") for i in known) else "")
    return prefix + pretty_bytes(sum(i["bytes"] for i in known)) + (_t(' · ещё {} без размера').format(unknown) if unknown else "")


def byte_progress(job):
    done, total = positive(job.get("bytes_done")), positive(job.get("bytes_total"))
    if total:
        return pretty_bytes(done) + " / " + ("≈ " if job.get("bytes_approx") else "") + pretty_bytes(total)
    if done:
        return pretty_bytes(done) + " / ?"
    return _t("Размер не сообщён") if "_size" in job.get("meta", {}) else _t("Размер уточняется")
