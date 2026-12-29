"""Small public YouTube posters for the link preview. No account or disk access."""
from __future__ import annotations

import re
import time
from contextlib import closing
from functools import lru_cache

import httpx

_MAX_BYTES = 96 * 1024
_SIZES = {(320, 180), (480, 360)}


def _poster(data):
    # Reject the generic tiny "unavailable" image and unexpected dimensions
    # before passing bytes to the native decoder. Skip APP/EXIF segments.
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        return False
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 255:
        marker = data[pos + 1]
        size = int.from_bytes(data[pos + 2:pos + 4], "big")
        if size < 2 or pos + 2 + size > len(data) or marker == 0xDA:
            return False
        if marker in (0xC0, 0xC1, 0xC2) and size >= 8:
            height = int.from_bytes(data[pos + 5:pos + 7], "big")
            width = int.from_bytes(data[pos + 7:pos + 9], "big")
            return (width, height) in _SIZES
        pos += size + 2
    return False


@lru_cache(maxsize=8)
def _load(video_id, period):
    # The time bucket refreshes recently edited covers. Only successes are
    # cached, so a transient connection failure won't poison the next paste.
    deadline = time.monotonic() + 7
    with httpx.HTTPTransport(trust_env=False) as pool:
        for name in ("mqdefault", "hqdefault"):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            url = f"https://i.ytimg.com/vi/{video_id}/{name}.jpg"
            request = httpx.Request("GET", url, headers={"Accept": "image/jpeg", "Accept-Encoding": "identity"},
                                    extensions={"timeout": httpx.Timeout(min(5, remaining)).as_dict()})
            # The transport neither follows redirects nor logs the video ID
            # via HTTPX's client request logger. Never forward browser headers.
            with closing(pool.handle_request(request)) as response:
                if response.status_code == 404:
                    continue
                if (response.status_code != 200
                        or response.headers.get("content-type", "").partition(";")[0].lower() != "image/jpeg"
                        or response.headers.get("content-encoding", "identity").lower() != "identity"
                        or int(response.headers.get("content-length", 0)) > _MAX_BYTES):
                    break
                data = bytearray()
                for block in response.iter_raw():
                    if len(data) + len(block) > _MAX_BYTES or time.monotonic() > deadline:
                        raise ValueError
                    data.extend(block)
                if _poster(data):
                    return bytes(data)
    raise ValueError


def fetch(video_id: str) -> bytes | None:
    """Call off the UI thread as soon as a single video link is confirmed."""
    if not isinstance(video_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{11}", video_id):
        return None
    try:
        return _load(video_id, int(time.monotonic() // 600))
    except (OSError, ValueError, httpx.HTTPError):
        return None
