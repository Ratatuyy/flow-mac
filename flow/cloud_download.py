"""Queued cloud-to-local downloads, with verified resumable parts on the target disk."""
from __future__ import annotations

import hashlib
import shutil
import time
from pathlib import Path

from .config import GIB, HOME
from .safety import FlowError, Lock, filename, remote
from .storage import publish_local, stat_file, transfer
from .watch_cache import WatchCache, identity


def download_name(name):
    raw_suffix = Path(name).suffix
    suffix = '.' + filename(raw_suffix.lstrip('.'))[:15] if raw_suffix else ''
    return filename(Path(name).stem)[:160 - len(suffix)] + suffix if suffix else filename(name)


def digest(path, guard):
    result = hashlib.md5()
    with path.open('rb') as file:
        while block := file.read(4 * 1024**2):
            guard()
            result.update(block)
    return result.hexdigest()


def download(ex):
    job, source = ex.job, ex.job['source']
    if not remote(source) or remote(job['dest']):
        raise FlowError('Выберите облачный файл и локальную папку назначения')
    info = stat_file(source)
    if not info or info.get('IsDir') or info.get('Size', 0) <= 0:
        raise FlowError('Облачный файл не найден или пуст')
    original = job['meta'].get('cloud_identity', {})
    if any(original.get(k) is not None and original[k] != info.get(k) for k in ('Size', 'ID', 'ModTime')):
        raise FlowError('Облачный файл изменился после добавления. Добавьте его заново; частичная копия сохранена.')
    folder = Path(job['dest'])
    ex.guard()
    if not folder.is_dir():
        raise FlowError('Выбранная папка больше недоступна')
    target = folder / download_name(ex.options.get('name') or job['title'])
    total = info['Size']
    expected = (info.get('Hashes') or {}).get('md5')
    retained = min(total, max(0, job.get('bytes_done', 0)))
    ex.state('downloading', bytes_total=total, bytes_done=retained, progress=retained / total)
    # Serialize publication even when two independently queued sources share a filename.
    key = hashlib.sha256(str(target).encode()).hexdigest()
    locks = HOME / 'download-locks'
    locks.mkdir(mode=0o700, exist_ok=True)
    with Lock(locks / (key + '.lock'), 'Этот файл уже скачивается в выбранную папку. Дождитесь завершения или выберите другую папку.'):
        if target.is_symlink():
            raise FlowError('В назначении находится символическая ссылка; выберите другую папку')
        if target.exists():
            ex.state('verifying', bytes_total=total)
            if not target.is_file() or not expected or target.stat().st_size != total or digest(target, ex.guard) != expected:
                raise FlowError('В назначении уже есть другой файл. Перезапись запрещена; выберите другую папку.')
            hashes = {'md5': expected}
        else:
            cached = WatchCache().ready(source, info)
            if cached:
                ex.db.update_meta(job['id'], cloud_cached_source=True)
                hashes = transfer(cached, str(target), ex.guard, ex.upload_progress,
                                  identity=ex.options.get('volume'), on_verify=lambda: ex.state('verifying'))
            else:
                hashes = receive(ex, info, target)
        ex.guard()
        ex.db.record(job['meta'], str(target), total, hashes)
        ex.db.update(job['id'], output=str(target), bytes_done=total, bytes_total=total, bytes_approx=0)


def receive(ex, info, target):
    from .drive_stream import drive_ranges
    root = target.parent / ('.flow-download-' + ex.job['id'])
    manager = WatchCache(root, limit=max(1, info['Size']), reserve=int(float(ex.cfg['min_free_gib']) * GIB))
    source = ex.job['source']
    prior = manager.status(source, info)['received']
    try:
        manager.prepare(source, info, lambda: drive_ranges(source, info))
        previous, sampled = prior, time.monotonic()
        verifying = False
        while True:
            ex.guard()
            status = manager.status(source, info)
            if status['state'] == 'error':
                message = status.get('error', 'Не удалось скачать файл. Полученные части сохранены.')
                if status.get('error_kind') in ('ReadTimeout', 'ConnectTimeout', 'ConnectError', 'ConnectionError', 'TimeoutError', 'ReadError', 'RemoteProtocolError', 'PoolTimeout') or 'Google Drive не отвечает' in message:
                    raise ConnectionError(message)
                raise FlowError(message)
            if status['state'] == 'ready':
                break
            if status['state'] == 'verifying':
                if not verifying:
                    ex.state('verifying', bytes_done=info['Size'], bytes_total=info['Size'], progress=1)
                    verifying = True
            else:
                now = time.monotonic()
                if now - sampled >= .5:
                    done = max(previous, status['received'])
                    speed = (done - previous) / (now - sampled)
                    ex.progress(done / info['Size'], speed, (info['Size'] - done) / speed if speed else 0,
                                downloaded=done, total=info['Size'])
                    previous, sampled = done, now
            time.sleep(.1)
        ex.guard()
        part = manager.ready(source, info)
        state = manager.saved(identity(source, info))
        ex.state('verifying', bytes_done=info['Size'], bytes_total=info['Size'], progress=1)
        publish_local(part, target, ex.guard, ex.options.get('volume'))
        # Only this job's verified partial directory; never the shared playback cache.
        shutil.rmtree(root / identity(source, info))
        try:
            root.rmdir()
        except OSError:
            pass
        return {'md5': state['md5']}
    finally:
        manager.close()
