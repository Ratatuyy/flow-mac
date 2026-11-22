"""Queued cloud-to-local downloads, with verified resumable parts on the target disk."""
from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import time
from pathlib import Path

from .config import GIB, HOME
from .safety import FlowError, Lock, filename, join, remote, require_volume, safe_relative, volume_identity
from .storage import listing, publish_local, stat_file, transfer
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


def cloud_identity(info):
    return {key: info[key] for key in ('Size', 'ID', 'ModTime') if key in info}


def folder_contents(source):
    info = stat_file(source)
    if not info or not info.get('IsDir'):
        raise FlowError('Папка на Google Диске больше недоступна')
    rows = listing(source, recursive=True)
    entries = {}
    for item in rows:
        parts = safe_relative(item['Path']).split('/')
        if not all(parts):
            raise FlowError('Google Диск вернул недопустимое имя файла')
        directory = item['IsDir']
        local = '/'.join(filename(part) for part in parts[:-1])
        name = filename(parts[-1]) if directory else download_name(parts[-1])
        relative = f'{local}/{name}' if local else name
        key = relative.casefold()
        if key in entries:
            raise FlowError(f'В папке Google Диска совпадают имена для локального сохранения: {relative}')
        if not directory and item.get('Size', -1) < 0:
            raise FlowError(f'Файл нужно сначала экспортировать из Google Диска: {item["Name"]}')
        entries[key] = {'path': relative, 'source': item['Path'], 'directory': directory,
                        'identity': cloud_identity(item)}
    return sorted(entries.values(), key=lambda row: (not row['directory'], row['path']))


def enqueue(db, source, info, folder, *, contents=None):
    if not remote(source) or remote(folder):
        raise FlowError('Выберите источник на Google Диске и папку на Mac или внешнем накопителе')
    volume = volume_identity(folder)
    if not Path(folder).is_absolute() or not Path(folder).is_dir():
        raise FlowError('Выберите существующую локальную папку')
    name = filename(info['Name']) if contents is not None else download_name(info['Name'])
    size = (sum(item['identity']['Size'] for item in contents if not item['directory'])
            if contents is not None else info.get('Size', 0))
    if size < 0:
        raise FlowError('Сначала экспортируйте этот файл из Google Диска')
    options = {'name': name, 'volume': volume, 'expected_bytes': size, 'mode': 'safe',
               'video_variants': None, 'split_variants': False, 'delete_original': False,
               'auto_cleanup': True, 'movie_folders': False, 'audio_only': False}
    meta = {'title': name, 'extractor_key': 'GoogleDrive', 'cloud_identity': cloud_identity(info),
            '_size': {'bytes': size, 'approximate': False}}
    if contents is not None:
        meta['cloud_contents'] = contents
    existing = next((j for j in db.jobs() if j['kind'] == 'cloud' and j['source'] == source
                     and j['dest'] == folder and j['options'].get('name') == name
                     and j['state'] not in ('done', 'cancelled', 'error')), None)
    if existing:
        return existing['id'], False
    return db.add('cloud', source, name, folder, options, meta), True


def make_directory(path, base, guard):
    for part in path.relative_to(base).parts:
        base = base / part
        guard()
        if base.is_symlink() or (base.exists() and not base.is_dir()):
            raise FlowError(f'Вместо папки назначения уже существует другой объект: {base.name}')
        base.mkdir(exist_ok=True)


def download(ex):
    job, source, meta = ex.job, ex.job['source'], ex.job['meta']
    if not remote(source) or remote(job['dest']):
        raise FlowError('Выберите источник на Google Диске и локальную папку назначения')
    folder = Path(job['dest'])
    ex.guard()
    if not folder.is_dir():
        raise FlowError('Выбранная папка больше недоступна')
    contents = meta.get('cloud_contents')
    name = ex.options.get('name') or job['title']
    target = folder / (filename(name) if contents is not None else download_name(name))
    if contents is None:
        info = checked_file(source, meta.get('cloud_identity', {}))
        hashes = download_file(ex, source, info, target, 0, info['Size'])
        ex.db.record(meta, str(target), info['Size'], hashes)
        total = info['Size']
    else:
        total = sum(item['identity']['Size'] for item in contents if not item['directory'])
        make_directory(target, folder, ex.guard)
        offset = 0
        for item in contents:
            path = target / safe_relative(item['path'])
            make_directory(path if item['directory'] else path.parent, target, ex.guard)
            if item['directory']:
                continue
            remote_file = join(source, item['source'])
            info = checked_file(remote_file, item['identity'])
            hashes = download_file(ex, remote_file, info, path, offset, total)
            offset += info['Size']
            ex.progress(offset / max(1, total), downloaded=offset, total=total)
            ex.db.record({'title': path.name, 'extractor_key': 'GoogleDrive'},
                         str(path), info['Size'], hashes)
    ex.guard()
    ex.db.update(job['id'], output=str(target), bytes_done=total, bytes_total=total, bytes_approx=0)


def checked_file(source, original):
    info = stat_file(source)
    if not info or info.get('IsDir') or info.get('Size', -1) < 0:
        raise FlowError('Облачный файл недоступен или требует экспорта')
    if any(original.get(key) is not None and original[key] != info.get(key) for key in ('Size', 'ID', 'ModTime')):
        raise FlowError('Облачный файл изменился после добавления. Добавьте его заново; частичная копия сохранена.')
    return info


def download_file(ex, source, info, target, offset, total):
    size = info['Size']
    expected = {k.lower(): v for k, v in (info.get('Hashes') or {}).items()}.get('md5')
    if not size:
        expected = hashlib.md5(b'').hexdigest()
    # Serialize publication even when two independently queued sources share a filename.
    key = hashlib.sha256(str(target).casefold().encode()).hexdigest()
    locks = HOME / 'download-locks'
    locks.mkdir(mode=0o700, exist_ok=True)
    with Lock(locks / (key + '.lock'), 'Этот файл уже скачивается в выбранную папку.'):
        require_volume(str(target), ex.options.get('volume'))
        if target.is_symlink():
            raise FlowError('В назначении находится символическая ссылка; выберите другую папку')
        if target.exists():
            if not target.is_file() or not expected or target.stat().st_size != size or digest(target, ex.guard) != expected:
                raise FlowError(f'В назначении уже есть другой файл: {target.name}. Перезапись запрещена.')
            return {'md5': expected}
        if not size:
            with tempfile.NamedTemporaryFile(dir=target.parent, prefix='.flow-empty-', delete=False) as file:
                partial = Path(file.name)
            try:
                publish_local(partial, target, ex.guard, ex.options.get('volume'))
            finally:
                partial.unlink(missing_ok=True)
            return {'md5': expected}
        cached = WatchCache().ready(source, info)
        if cached:
            ex.state('downloading', bytes_done=offset, bytes_total=total, progress=offset / total)
            ex.db.update_meta(ex.job['id'], cloud_cached_source=True)

            def progress(line):
                stats = json.loads(line).get('stats', {})
                done = offset + stats.get('bytes', 0)
                speed = stats.get('speed', 0)
                ex.progress(done / total, speed, (total - done) / speed if speed else 0,
                            downloaded=done, total=total)

            return transfer(cached, str(target), ex.guard, progress, identity=ex.options.get('volume'),
                            on_verify=lambda: ex.state('verifying'))
        return receive(ex, source, info, target, offset, total)


def receive(ex, source, info, target, offset, total):
    from .drive_stream import drive_ranges
    root = target.parent / ('.flow-download-' + ex.job['id'])
    manager = WatchCache(root, limit=max(1, info['Size']), reserve=int(float(ex.cfg['min_free_gib']) * GIB))
    prior = manager.status(source, info)['received']
    ex.state('downloading', bytes_done=offset + prior, bytes_total=total, progress=(offset + prior) / total)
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
                    ex.state('verifying', bytes_done=offset + info['Size'], bytes_total=total,
                             progress=(offset + info['Size']) / total)
                    verifying = True
            else:
                now = time.monotonic()
                if now - sampled >= .5:
                    done = max(previous, status['received'])
                    speed = (done - previous) / (now - sampled)
                    ex.progress((offset + done) / total, speed, (total - offset - done) / speed if speed else 0,
                                downloaded=offset + done, total=total)
                    previous, sampled = done, now
            time.sleep(.1)
        ex.guard()
        part = manager.ready(source, info)
        state = manager.saved(identity(source, info))
        ex.state('verifying', bytes_done=offset + info['Size'], bytes_total=total,
                             progress=(offset + info['Size']) / total)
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
