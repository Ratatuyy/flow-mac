"""Verified, resumable preparation of cloud videos for network-independent viewing."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

import httpx

from .config import HOME
from .safety import FlowError, NetworkInterruption, WaitSpace
from .i18n import translate as _t

CHUNK = 4 * 1024**2
LIMIT = 30 * 1000**3
RESERVE = 5 * 1000**3
_CACHE_AVAILABLE = ContextVar("prepared_cache_available", default=True)


@contextmanager
def using_prepared(*, playback=False):
    """Keep cleanup out of the gap between finding a prepared copy and opening it."""
    directory = token = None
    try:
        try:
            directory = os.open(HOME / 'watch-cache', os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK)
            # A prepared player URL requires this exact file. Let a concurrent
            # local inventory release its probe lock before rejecting a range.
            for attempt in range(6):
                try:
                    fcntl.flock(directory, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if not playback or attempt == 5:
                        raise
                    time.sleep(.003)
        except OSError:
            # The cache is optional. Never wait for a cleaner or turn failure to
            # open this directory into an error in an unrelated cloud download.
            token = _CACHE_AVAILABLE.set(False)
        yield _CACHE_AVAILABLE.get()
    finally:
        if token is not None:
            _CACHE_AVAILABLE.reset(token)
        if directory is not None:
            os.close(directory)


def list_next(items, count):
    from itertools import islice
    return list(islice(items, count))


def identity(path, info):
    return hashlib.sha256(json.dumps([path, info.get('ID'), info['Size'], info.get('ModTime')],
                                    ensure_ascii=True).encode()).hexdigest()


class WatchCache:
    def __init__(self, root=None, *, limit=LIMIT, reserve=RESERVE, workers=8, download=False):
        self.root = Path(root) if root else HOME / 'watch-cache'
        self.limit, self.reserve, self.workers = limit, reserve, workers
        self.queued_download = download
        self.lock = threading.RLock()
        self.jobs = {}
        self.closed = threading.Event()
        self.pinned = None

    def folder(self, key):
        if self.root.is_symlink():
            raise FlowError(_t('Небезопасная папка подготовки видео'))
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder = self.root / key
        if folder.is_symlink():
            raise FlowError(_t('Небезопасная папка подготовки видео'))
        folder.mkdir(mode=0o700, exist_ok=True)
        return folder

    def saved(self, key):
        folder = self.root / key
        if self.root.is_symlink() or folder.is_symlink():
            raise FlowError(_t('Небезопасная папка подготовки видео'))
        try:
            if (folder / 'state.json').is_symlink():
                return {}
            state = json.loads((folder / 'state.json').read_text())
            return state if isinstance(state, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, folder, state):
        temporary = folder / 'state.tmp'
        fd = os.open(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as out:
            json.dump(state, out)
            out.flush()
            os.fsync(out.fileno())
        temporary.replace(folder / 'state.json')

    def ready(self, path, info):
        if self.root == HOME / 'watch-cache' and not _CACHE_AVAILABLE.get():
            return None
        key = identity(path, info)
        with self.lock:
            state = self.saved(key)
            target = self.root / key / 'video'
            if state.get('ready') and not target.is_symlink() and target.is_file():
                stat = target.stat()
                checksum = (info.get('Hashes') or {}).get('md5')
                if (stat.st_size == info['Size'] and stat.st_mtime_ns == state.get('mtime_ns')
                        and (not checksum or checksum == state.get('md5'))):
                    os.utime(target.parent, None)
                    return target
        return None

    def snapshot(self, path, key):
        if not isinstance(key, str) or not re.fullmatch('[a-f0-9]{64}', key):
            return None
        state = self.saved(key)
        info = state.get('info')
        if not isinstance(info, dict) or info.get('Size', 0) <= 0 or identity(path, info) != key:
            return None
        target = self.ready(path, info)
        return (target, info) if target else None

    def status(self, path, info):
        key = identity(path, info)
        with self.lock:
            job = self.jobs.get(key)
            if job and (job['state'] != 'ready' or self.ready(path, info)):
                return {k: v for k, v in job.items() if k not in ('stop', 'thread')}
            ready = bool(self.ready(path, info))
            state = self.saved(key)
            done = state.get('done', [])
            received = info['Size'] if ready else sum(min(CHUNK, info['Size'] - i * CHUNK)
                        for i in done if isinstance(i, int) and 0 <= i * CHUNK < info['Size'])
            return {'state': 'ready' if ready else 'paused' if received else 'none',
                    'received': received, 'total': info['Size'], 'speed': 0, 'eta': None}

    def make_room(self, key, size):
        # A download folder belongs to the queue. Never evict other partial
        # files here, even when the playback cache would do so.
        own = self.folder(key) / 'video'
        allocated = own.stat().st_blocks * 512 if own.is_file() and not own.is_symlink() else 0
        need = max(0, size - allocated)
        if self.queued_download:
            if shutil.disk_usage(self.root).free < need + self.reserve:
                raise WaitSpace(_t('Не хватает места на накопителе с учётом резерва. Полученные части сохранены.'))
            return
        if size > self.limit:
            raise FlowError(_t('Файл больше лимита подготовки 30 ГБ. Используйте потоковый просмотр или скачайте его в выбранную папку.'))
        candidates, used = [], 0
        for folder in self.root.iterdir():
            if folder.is_symlink() or not folder.is_dir() or not re.fullmatch('[a-f0-9]{64}', folder.name):
                continue
            state = self.saved(folder.name)
            amount = state.get('size', 0)
            if (not isinstance(amount, int) or amount <= 0 or state.get('info', {}).get('Size') != amount
                    or not re.fullmatch('[a-f0-9]{32}', str(state.get('md5', '')))):
                continue
            if folder.name != key:
                used += amount
                active = self.jobs.get(folder.name, {}).get('state') in ('preparing', 'verifying')
                if not active and folder.name != self.pinned:
                    candidates.append((folder.stat().st_mtime, folder, amount))
        # Reserve the entire new file, including sparse portions not written yet.
        for _, folder, amount in sorted(candidates):
            if used + size <= self.limit and shutil.disk_usage(self.root).free >= need + self.reserve:
                break
            shutil.rmtree(folder)
            used -= amount
        if used + size > self.limit or shutil.disk_usage(self.root).free < need + self.reserve:
            raise FlowError(_t('Для подготовки не хватает места на Mac. Освободите место; резерв 5 ГБ сохраняется.'))

    def prepare(self, path, info, source_factory):
        key = identity(path, info)
        with self.lock:
            if self.closed.is_set():
                raise FlowError(_t('Служба просмотра останавливается'))
            if self.ready(path, info) or self.jobs.get(key, {}).get('state') in ('preparing', 'verifying'):
                return self.status(path, info)
            if any(k != key and j['state'] in ('preparing', 'verifying') for k, j in self.jobs.items()):
                raise FlowError(_t('Уже подготавливается другое видео. Дождитесь завершения или приостановите его.'))
            self.folder(key)
            self.make_room(key, info['Size'])
            stop = threading.Event()
            self.jobs.pop(key, None)
            prior = self.status(path, info)['received']
            job = {'state': 'preparing', 'received': prior, 'total': info['Size'], 'speed': 0,
                   'eta': None, 'stop': stop}
            self.jobs[key] = job
            thread = threading.Thread(target=self.download, args=(key, info, source_factory), daemon=True)
            job['thread'] = thread
            thread.start()
            return self.status(path, info)

    def download(self, key, info, source_factory):
        from .power import active_transfer
        try:
            with active_transfer():
                self._download(key, info, source_factory)
        except Exception as error:
            # Include setup failures (e.g. unplug between prepare and thread
            # start), otherwise the UI keeps polling 'preparing' forever.
            job = self.jobs[key]
            job.update(state='paused' if job['stop'].is_set() else 'error', error_kind=type(error).__name__,
                       error_errno=getattr(error, 'errno', None),
                       retryable=isinstance(error, (TimeoutError, ConnectionError, httpx.TransportError)),
                       error=str(error) if isinstance(error, FlowError) else _t('Не удалось получить файл. Уже проверенные части сохранены.'),
                       speed=0, eta=None)

    def _download(self, key, info, source_factory):
        job, folder = self.jobs[key], self.folder(key)
        target, source, fd = folder / 'video', None, None
        try:
            if target.is_symlink():
                raise FlowError(_t('Небезопасный файл подготовки'))
            source = source_factory()
            if source is None:
                raise FlowError(_t('Подготовка пока доступна для личного подключения Google Drive'))
            # A remote checksum verifies both resumed and newly downloaded bytes.
            response = source.drive.request('GET', source.url, params={'fields': 'md5Checksum,size'})
            response.raise_for_status()
            remote = response.json()
            expected = remote.get('md5Checksum', '')
            if (int(remote.get('size', -1)) != info['Size'] or not isinstance(expected, str)
                    or not re.fullmatch('[a-f0-9]{32}', expected)):
                raise FlowError(_t('Google Drive не предоставил проверочную сумму видео'))
            checksum = (info.get('Hashes') or {}).get('md5')
            if checksum and checksum != expected:
                raise FlowError(_t('Файл на Google Диске изменился. Добавьте его в очередь заново.'))
            count = (info['Size'] + CHUNK - 1) // CHUNK
            saved = self.saved(key)
            done = {i for i in saved.get('done', []) if isinstance(i, int) and 0 <= i < count}
            if (not target.is_file() or target.stat().st_size != info['Size'] or saved.get('md5') != expected
                    or (saved.get('ready') and target.stat().st_mtime_ns != saved.get('mtime_ns'))):
                done.clear()
            fd = os.open(target, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            os.ftruncate(fd, info['Size'])
            state = {'size': info['Size'], 'info': info, 'md5': expected, 'done': sorted(done), 'ready': False}
            self.save(folder, state)
            baseline = sum(min(CHUNK, info['Size'] - i * CHUNK) for i in done)
            job['received'] = baseline
            begin = time.monotonic()
            # Each writer waits for its own durable checkpoint. Overlapping
            # completions can share the next flush, without blocking progress
            # reports, cancellation or another file on the global cache lock.
            checkpoint = threading.Lock()
            completed = set()

            def persist(i):
                with self.lock:
                    completed.add(i)
                with checkpoint:
                    if i in done:
                        return
                    with self.lock:
                        batch = completed | {i}
                        completed.clear()
                    os.fsync(fd)
                    state['done'] = sorted(done | batch)
                    self.save(folder, state)
                    done.update(batch)

            def fetch(i):
                if job['stop'].is_set():
                    raise FlowError(_t('Подготовка приостановлена'))
                start = i * CHUNK
                offset = start
                length = min(CHUNK, info['Size'] - start)
                for block in source.iter_range(start, length, job['stop']):
                    from .strip_prepare import foreground
                    foreground()
                    if offset + len(block) > start + length:
                        raise FlowError(_t('Получены лишние данные фрагмента файла.'))
                    view = memoryview(block)
                    while view:
                        wrote = os.pwrite(fd, view, offset)
                        if wrote <= 0:
                            raise OSError('Short cache write')
                        offset += wrote
                        view = view[wrote:]
                    with self.lock:
                        job['received'] += len(block)
                        elapsed = time.monotonic() - begin
                        speed = (job['received'] - baseline) / max(elapsed, .001)
                        job['speed'] = speed
                        job['eta'] = (info['Size'] - job['received']) / speed if speed else None
                if offset != start + length:
                    raise NetworkInterruption(_t('Соединение прервалось до получения всего фрагмента.'))
                persist(i)
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                remaining = iter(i for i in range(count) if i not in done)
                pending = {pool.submit(fetch, i) for i in list_next(remaining, self.workers)}
                try:
                    while pending:
                        finished, pending = wait(pending, return_when=FIRST_COMPLETED)
                        for future in finished:
                            future.result()
                        if not job['stop'].is_set():
                            pending.update(pool.submit(fetch, i) for i in list_next(remaining, len(finished)))
                finally:
                    for future in pending:
                        future.cancel()
            if job['stop'].is_set():
                raise FlowError(_t('Подготовка приостановлена'))
            # SMB can finalize the write timestamp only when the write handle closes.
            written, fd = fd, None
            os.close(written)
            job.update(state='verifying', verified=0)
            digest = hashlib.md5()
            with target.open('rb') as media:
                while block := media.read(4 * 1024**2):
                    if job['stop'].is_set():
                        raise FlowError(_t('Подготовка приостановлена'))
                    digest.update(block)
                    job['verified'] += len(block)
            if digest.hexdigest() != expected:
                state['done'] = []
                self.save(folder, state)
                raise FlowError(_t('Проверка копии не совпала. Повторите подготовку; исходник на Google Drive сохранён.'))
            state.update(ready=True, mtime_ns=target.stat().st_mtime_ns)
            self.save(folder, state)
            job.update(state='ready', received=info['Size'], speed=0, eta=0)
        finally:
            if fd is not None:
                os.close(fd)
            if source:
                source.close()

    def cancel(self, path, info):
        with self.lock:
            job = self.jobs.get(identity(path, info))
            if job:
                job['stop'].set()

    def close(self):
        self.closed.set()
        with self.lock:
            jobs = list(self.jobs.values())
            for job in jobs:
                job['stop'].set()
        for job in jobs:
            job['thread'].join(timeout=20)
