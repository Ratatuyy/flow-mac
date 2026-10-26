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

    @optional_counter
    def received(self, path, amount):
        """Counter-only hot path; no sample allocation for each network block."""
        now = self.clock()
        with self.lock:
            item = self._file(path, now)
            item['received'] += amount
            points = item['points']
            if now - points[-1][0] >= .5:
                points.append((now, item['received']))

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
            while len(points) > 1 and points[1][0] <= now - 3:
                points.popleft()
            since, before = points[0]
            elapsed = now - since
            speed = (item['received'] - before) / elapsed if elapsed >= .5 else None
            if speed is not None:
                item['peak'] = max(item['peak'] or 0, speed)
                samples = item['samples']
                if samples and now - samples[-1][0] > 5:
                    samples.clear()  # Do not draw a line through unobserved time.
                if not samples or now - samples[-1][0] >= .9:
                    samples.append((now, speed))
            if now - points[-1][0] >= .5:
                points.append((now, item['received']))
            active = now - item['start']
            return {'source': item['source'], 'size': item['size'], 'speed': speed,
                    'received': item['received'], 'delivered': item['delivered'], 'peak': item['peak'],
                    'average': item['received'] / active if active > 0 else None,
                    'elapsed': active, 'samples': list(item['samples'])[-120:]}
