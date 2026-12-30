"""In-memory read history for one native viewing session."""
from bisect import bisect_left
from collections import deque
from math import isfinite
from typing import NamedTuple


def reading_rate(player, transfer):
    if transfer.get("source") != "local":
        return transfer.get("speed")
    rate = player.get("input_speed")
    # mpv omits raw-input-rate when its reader is idle. Missing telemetry
    # alone is not evidence of a zero read rate.
    if rate is None and (player.get("idle") or player.get("remaining_cached")):
        return 0
    return rate


class Reading(NamedTuple):
    elapsed: float  # horizontal axis excludes the time spent paused
    at: float       # real observation time for the cursor
    rate: float


def _thin(points, limit):
    """Bound the trace without losing the oldest/newest observation or peaks."""
    if len(points) <= limit:
        return points
    step = (len(points) - 2) / (limit - 2)
    return [points[0], *(max(points[1 + int(i * step):1 + int((i + 1) * step)],
                             key=lambda p: p.rate) for i in range(limit - 2)), points[-1]]


class ViewingTrace:
    def __init__(self):
        self.period = None
        self.paused = False
        self._points = []
        self.pauses = deque(maxlen=4096)
        self._resume = False
        self._cache = None

    @property
    def span(self):
        return self._points[-1].elapsed if self._points else 0

    def observe(self, player, transfer, now):
        if player.get("paused"):
            if self._points and not self._resume:
                self.pauses.append(self._points[-1])
            self.paused = self._resume = True
            return
        self.paused = False
        local = transfer.get("source") == "local"
        rate = reading_rate(player, transfer)
        if rate is None or not isfinite(rate) or rate < 0:
            return
        points = self._points
        samples = transfer.get("samples") if not local else None
        if not points and samples and len(samples) >= 2:
            # Seed just the current stream, never the whole cloud cache.
            (before, value), (latest, _) = samples[-2:]
            if 0 < latest - before <= 5 and isfinite(value) and value >= 0:
                points.append(Reading(0, now - (latest - before), value))
        elapsed = 0
        if points:
            delta = now - points[-1].at
            if delta < .45:
                return
            # Preserve the left side on resume, even if the player stopped
            # reporting for minutes or the cloud sampler reset its buffer.
            elapsed = self.span + (min(delta, 1) if self._resume else delta)
        self._resume = False
        points.append(Reading(elapsed, now, rate))
        if len(points) > 12288:
            # At most ~8001 readings fit in the last hour. Keep those intact.
            points[:4096] = _thin(points[:4096], 1024)
        self._cache = None

    def window(self):
        period = self.period if self.period is not None else (60 if self.span >= 60 else 0)
        if not self._cache or self._cache[0] != period:
            start = max(0, self.span - period) if period else 0
            index = bisect_left(self._points, (start,))
            self._cache = period, start, _thin(self._points[index:], 145)
        return self._cache
