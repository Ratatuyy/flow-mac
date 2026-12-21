"""A bounded, disposable read-ahead buffer for cloud playback."""

from __future__ import annotations

import queue
import selectors
import os
import threading
import time

from .safety import FlowError
from .process import terminate
from .i18n import translate as _t


class BufferedCloudStream:
    CHUNK = 256 * 1024

    def __init__(
        self, process, count, errors, *, capacity=32 * 1024**2, prefill=1024**2, idle_timeout=35, restart=None
    ):
        self.process = process
        self.count = count
        self.errors = errors
        self.queue = queue.Queue(maxsize=max(1, capacity // self.CHUNK))
        self.prefill = min(count, prefill, capacity)
        self.idle_timeout = idle_timeout
        self.process_lock = threading.RLock()
        self.restart = restart
        self.retries = 0
        self.retry_offset = 0
        self.ready = threading.Event()
        self.stop = threading.Event()
        self.failure = None
        self.thread = threading.Thread(target=self._read, daemon=True)

    def _put(self, value):
        while not self.stop.is_set():
            try:
                self.queue.put(value, timeout=0.2)
                return True
            except queue.Full:
                pass
        return False

    def cancel(self):
        self.stop.set()
        with self.process_lock:
            terminate(self.process)

    def _read(self):
        produced = 0
        pending = bytearray()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(self.process.stdout, selectors.EVENT_READ)
                last = time.monotonic()
                while produced < self.count and not self.stop.is_set():
                    if not selector.select(timeout=0.2):
                        if time.monotonic() - last > self.idle_timeout:
                            if self._resume(selector, produced):
                                last = time.monotonic()
                                continue
                            raise FlowError(_t("Облачный поток долго не отвечает. Повторите открытие видео."))
                        continue
                    block = os.read(self.process.stdout.fileno(), min(self.CHUNK - len(pending), self.count - produced))
                    if not block:
                        self.process.wait(timeout=5)
                        if self._resume(selector, produced):
                            last = time.monotonic()
                            continue
                        raise FlowError(self.errors() or _t("Облачный поток прерван. Повторите открытие видео."))
                    last = time.monotonic()
                    produced += len(block)
                    pending.extend(block)
                    if len(pending) == self.CHUNK or produced == self.count:
                        if not self._put(bytes(pending)):
                            return
                        pending.clear()
                        last = time.monotonic()  # Consumer backpressure is not a network timeout.
                    if produced >= self.prefill:
                        self.ready.set()
        except Exception as error:
            self.failure = error
        finally:
            self.ready.set()
            self._put(None)

    def _resume(self, selector, produced):
        with self.process_lock:
            if self.stop.is_set() or self.restart is None:
                return False
            if produced - self.retry_offset >= 4 * 1024**2:
                self.retries = 0
            detail = self.errors().lower()
            if self.retries >= 2 or any(
                x in detail for x in ("invalid_grant", "unauthorized", "quota", "not found", "permission denied")
            ):
                return False
            selector.unregister(self.process.stdout)
            terminate(self.process)
            self.process.stdout.close()

            self.process = self.restart(produced)
            selector.register(self.process.stdout, selectors.EVENT_READ)
            self.retries += 1
            self.retry_offset = produced
            return True

    def __iter__(self):
        self.thread.start()
        try:
            while not self.ready.wait(0.2):
                if self.stop.is_set():
                    return
            if self.failure:
                raise self.failure
            while True:
                try:
                    block = self.queue.get(timeout=0.5)
                except queue.Empty:
                    if not self.thread.is_alive():
                        if self.failure:
                            raise self.failure from None
                        return
                    continue
                if block is None:
                    if self.failure:
                        raise self.failure
                    return
                yield block
        finally:
            self.stop.set()
            with self.process_lock:
                terminate(self.process)
            self.thread.join(timeout=2)
            self.process.stdout.close()


class ParallelCloudStream:
    """Fetch bounded ranges concurrently; publish exact bytes in source order."""

    def __init__(self, command, count, *, prefill=1024**2, chunk=4 * 1024**2, workers=4, fetch=None, lookahead=None, cancelled=None):
        self.command, self.count = command, count
        self.chunk, self.workers = chunk, workers
        self.lookahead = max(workers, min(64, lookahead or workers))
        self.prefill = min(count, prefill, chunk * self.lookahead)
        self.stop = threading.Event()
        self.lock = threading.RLock()
        self.processes = set()
        self.fetch = fetch
        self.cancelled = cancelled

    def cancel(self):
        self.stop.set()
        with self.lock:
            children = list(self.processes)
        for child in children:
            terminate(child)

    def _fetch(self, offset, length=None):
        import subprocess

        length = min(length or self.chunk, self.count - offset)
        if self.fetch:
            return self.fetch(offset, length, self.stop)
        detail = ""
        for _attempt in range(3):
            with self.lock:
                if self.stop.is_set():
                    raise FlowError(_t("Просмотр завершён"))
                process = subprocess.Popen(
                    self.command(offset, length),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    start_new_session=True,
                )
                self.processes.add(process)
            try:
                try:
                    data, errors = process.communicate(timeout=40)
                except subprocess.TimeoutExpired:
                    terminate(process)
                    data, errors = process.communicate()
                detail = errors.decode(errors="replace")[-2048:]
                if process.returncode == 0 and len(data) == length:
                    return data
                if any(
                    x in detail.lower()
                    for x in ("invalid_grant", "unauthorized", "quota", "not found", "permission denied")
                ):
                    break
            finally:
                terminate(process)
                with self.lock:
                    self.processes.discard(process)
                process.stdout.close()
                process.stderr.close()
        raise FlowError(detail or _t("Не удалось получить полный фрагмент из облака"))

    def _result(self, future):
        while True:
            if self.stop.is_set() or (self.cancelled and self.cancelled()):
                self.cancel()
                raise FlowError(_t('Просмотр завершён'))
            try:
                return future.result(timeout=.2)
            except TimeoutError:
                if future.done():
                    return future.result()  # Propagate a timeout raised by the fetch itself.

    def __iter__(self):
        from concurrent.futures import ThreadPoolExecutor

        pool = ThreadPoolExecutor(max_workers=self.workers)
        pending = []
        next_offset = 0

        def submit():
            nonlocal next_offset
            length = min(self.chunk, self.count - next_offset)
            if next_offset == 0 and self.prefill <= 1024**2:
                length = min(length, 1024**2)
            pending.append((length, pool.submit(self._fetch, next_offset, length)))
            next_offset += length

        try:
            initial = 1 if self.prefill <= min(self.chunk, 1024**2) else self.workers
            if self.lookahead > self.workers:
                initial = self.lookahead
            while next_offset < self.count and len(pending) < initial:
                submit()
            # IINA gets a real initial reserve; no disk cache is created.
            ready = 0
            for length, future in pending:
                self._result(future)
                ready += length
                if ready >= self.prefill:
                    break
            del future
            while pending:
                data = self._result(pending.pop(0)[1])
                # Keep workers busy even when an early range stalls or the
                # player applies backpressure. Results remain strictly ordered.
                while next_offset < self.count and len(pending) < self.lookahead:
                    submit()
                for offset in range(0, len(data), BufferedCloudStream.CHUNK):
                    yield data[offset : offset + BufferedCloudStream.CHUNK]
                del data
        finally:
            self.cancel()
            for _, future in pending:
                future.cancel()
            pool.shutdown(wait=True, cancel_futures=True)
