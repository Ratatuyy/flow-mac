"""Small in-memory counters. Recording never reads media, disk or network."""
from collections import deque
from functools import wraps
import math
import threading
import time


def number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0 else None


def optional_counter(method):
    @wraps(method)
    def record(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except Exception:
            return None  # A failed visual observer must never abort a media response.
    return record


class PlaybackStats:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.files = {}
        self.browsers = {}

    def browser_report(self, path, data):
        """Keep only bounded, numeric player observations in memory, never in history."""
        fields = ("position", "duration", "reserve", "width", "height")
        values = {k: number(data.get(k)) for k in fields}
        if any(value is not None and value > 10**8 for value in values.values()):
            return
        values.update(sampled=self.clock(), paused=data.get("paused") is True,
                      buffering=data.get("buffering") is True, ended=data.get("ended") is True)
        with self.lock:
            previous = self.browsers.pop(path, {})
            transfer = self.files.get(path)
            if transfer and transfer["source"] == "local":
                values["delivered"] = transfer["delivered"]
                delta = values["sampled"] - previous.get("sampled", values["sampled"])
                if .5 <= delta <= 5 and "delivered" in previous:
                    values["input_speed"] = number((values["delivered"] - previous["delivered"]) / delta)
            self.browsers[path] = values
            if len(self.browsers) > 8:
                self.browsers.pop(next(iter(self.browsers)))

    def browser_snapshot(self, path):
        with self.lock:
            item = self.browsers.get(path)
            if item and self.clock() - item["sampled"] < 8:
                return dict(item, fresh=True)
            return {"fresh": False, "state": "waiting"}

    def _file(self, path, now):
        if path in self.files:
            item = self.files.pop(path)
            self.files[path] = item
            return item
        if path not in self.files:
            while len(self.files) >= 8:
                self.files.pop(next(iter(self.files)))
            self.files[path] = {'start': now, 'received': 0, 'delivered': 0, 'source': 'cloud',
                                'size': None, 'peak': None, 'points': deque([(now, 0)], maxlen=24),
                                'samples': deque(maxlen=600)}
        return self.files[path]

    @optional_counter
    def source(self, path, kind, size):
        with self.lock:
            item = self._file(path, self.clock())
            item['source'], item['size'] = kind, size

    @staticmethod
    def _sample(item, now):
        points = item['points']
        while len(points) > 1 and points[1][0] <= now - 3:
            points.popleft()
        since, before = points[0]
        elapsed = now - since
        if elapsed < .5:
            return None
        speed = (item['received'] - before) / elapsed
        item['peak'] = max(item['peak'] or 0, speed)
        samples = item['samples']
        if samples and now - samples[-1][0] > 5:
            samples.clear()  # Do not draw a line through unobserved time.
        if not samples or now - samples[-1][0] >= .9:
            samples.append((now, speed))
        return speed

    @optional_counter
    def received(self, path, amount):
        """Keep recent readings when the menu closes. No polling or per-block allocations."""
        now = self.clock()
        with self.lock:
            item = self._file(path, now)
            item['received'] += amount
            points = item['points']
            if now - points[-1][0] >= .5:
                points.append((now, item['received']))
                self._sample(item, now)

    @optional_counter
    def delivered(self, path, amount):
        with self.lock:
            self._file(path, self.clock())['delivered'] += amount

    def snapshot(self, path):
        now = self.clock()
        with self.lock:
            item = self.files.get(path)
            if not item:
                return {'source': 'unknown', 'speed': None, 'received': 0, 'samples': []}
            self.files.pop(path)
            self.files[path] = item
            points = item['points']
            # A short real-byte window smooths chunk arrivals, not fabricated values.
            speed = self._sample(item, now)
            if now - points[-1][0] >= .5:
                points.append((now, item['received']))
            active = now - item['start']
            return {'source': item['source'], 'size': item['size'], 'speed': speed,
                    'received': item['received'], 'delivered': item['delivered'], 'peak': item['peak'],
                    'average': item['received'] / active if active > 0 else None,
                    'elapsed': active, 'samples': list(item['samples'])[-120:]}
