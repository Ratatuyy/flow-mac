"""One transient A/V head per YouTube draft. No listening socket before Play."""
import threading
import time

from .safety import FlowError
from .youtube_stream import Stream, _validate

_DEBOUNCE = .15
_MIN_INTERVAL = .7
_EXPIRE = 90


class Warmup:
    def __init__(self):
        self._lock = threading.Lock()
        self._tracks = self._stream = self._timer = None
        self._last = -float("inf")

    def _schedule(self, delay, target, argument):
        timer = threading.Timer(delay, target, args=(argument,))
        timer.name = "Flow YouTube warm-up"
        timer.daemon = True
        self._timer = timer
        timer.start()

    def _detach(self):
        if self._timer:
            self._timer.cancel()
        stream = self._stream
        self._tracks = self._stream = self._timer = None
        return stream

    def prepare(self, tracks):
        """Coalesce rapid changes, including repeated selection notifications."""
        try:
            av = _validate(tracks)
        except (FlowError, KeyError, ValueError, TypeError, AttributeError):
            self.cancel()
            return
        av.pop("sub", None)
        with self._lock:
            if av == self._tracks:
                return
            previous = self._detach()
            self._tracks = av
            delay = max(_DEBOUNCE, self._last + _MIN_INTERVAL - time.monotonic())
            try:
                self._schedule(delay, self._prepare, av)
            except RuntimeError:
                self._detach()  # Thread unavailable. Playback can still start cold.
        if previous:
            previous.close()

    def _prepare(self, tracks):
        stream = None
        try:
            with self._lock:
                if tracks is not self._tracks:
                    return
                self._last = time.monotonic()
            # TLS setup can touch the system trust store. Keep it off the UI.
            stream = Stream(tracks, None, cache_mb=1, standby=True)
            with self._lock:
                if tracks is not self._tracks:
                    return
                stream.prime()
                self._schedule(_EXPIRE, self._expire, tracks)
                self._stream, stream = stream, None
        except (FlowError, RuntimeError, OSError, ValueError):
            # Optional optimization. Never surface transport details or start
            # another attempt until the user changes tracks or presses Play.
            self._expire(tracks)
        finally:
            if stream:
                stream.close()

    def _expire(self, tracks):
        with self._lock:
            if self._tracks is not tracks:
                return
            stream = self._detach()
        if stream:
            stream.close()

    def cancel(self):
        with self._lock:
            stream = self._detach()
        if stream:
            stream.close()

    def cached_bytes(self):
        with self._lock:
            return self._stream.snapshot()["cached"] if self._stream else 0

    def total_size(self):
        """Content-Range can give the exact size when metadata only had an estimate."""
        with self._lock:
            return self._stream.snapshot()["size"] if self._stream else 0

    def take(self, tracks, refresh, *, cache_mb=64):
        """Hand off once, including in-flight reads. Never wait for priming."""
        with self._lock:
            stream = self._detach()
        if stream:
            try:
                return stream.activate(tracks, refresh, cache_mb=cache_mb)
            except (FlowError, RuntimeError, OSError, ValueError, TypeError, KeyError, AttributeError):
                stream.close()
        return Stream(tracks, refresh, cache_mb=cache_mb)
