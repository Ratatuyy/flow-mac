"""Queued cloud-to-local downloads, with verified resumable parts on the target disk."""
from __future__ import annotations

import errno
import hashlib
import json
import shutil
import stat
import tempfile
import time
from pathlib import Path

from .config import GIB, HOME
from .safety import FlowError, Lock, WaitDisk, WaitSpace, filename, hashes, join, remote, require_volume, safe_relative, volume_identity
from .storage import listing, publish_local, stat_file, transfer
from .variants import VIDEO_SUFFIXES, selection
from .watch_cache import WatchCache, identity, using_prepared
from .i18n import translate as _t


def download_name(name):
    raw_suffix = Path(name).suffix
    suffix = '.' + filename(raw_suffix.lstrip('.'))[:15] if raw_suffix else ''
    return filename(Path(name).stem)[:160 - len(suffix)] + suffix if suffix else filename(name)


def cloud_identity(info):
    return {key: info[key] for key in ('Size', 'ID', 'ModTime') if key in info}


def folder_contents(source):
    info = stat_file(source)
    if not info or not info.get('IsDir'):
        raise FlowError(_t('Папка на Google Диске больше недоступна'))
    rows = listing(source, recursive=True)
    entries = {}
    for item in rows:
        parts = safe_relative(item['Path']).split('/')
        if not all(parts):
            raise FlowError(_t('Google Диск вернул недопустимое имя файла'))
        directory = item['IsDir']
        local = '/'.join(filename(part) for part in parts[:-1])
        name = filename(parts[-1]) if directory else download_name(parts[-1])
        relative = f'{local}/{name}' if local else name
        key = relative.casefold()
        if key in entries:
            raise FlowError(_t('В папке Google Диска совпадают имена для локального сохранения: {}').format(relative))
        if not directory and item.get('Size', -1) < 0:
            raise FlowError(_t('Файл нужно сначала экспортировать из Google Диска: {}').format(item["Name"]))
        entries[key] = {'path': relative, 'source': item['Path'], 'directory': directory,
                        'identity': cloud_identity(item)}
    return sorted(entries.values(), key=lambda row: (not row['directory'], row['path']))


def enqueue(db, source, info, folder, *, contents=None, variants=None):
    from . import drive_links
    if drive_links.is_shared(source):
        from .drive_stream import require_shared_file
        require_shared_file(info)
        if contents is not None:
            raise FlowError(_t("Выберите файл"))
    if not remote(source) or remote(folder):
        raise FlowError(_t('Выберите источник на Google Диске и папку на Mac или внешнем накопителе'))
    volume = volume_identity(folder)
    if not Path(folder).is_absolute() or not Path(folder).is_dir():
        raise FlowError(_t('Выберите существующую локальную папку'))
    is_folder = contents is not None or info.get('IsDir', False)
    name = filename(info['Name']) if is_folder else download_name(info['Name'])
    size = (sum(item['identity']['Size'] for item in contents if not item['directory'])
            if contents is not None else 0 if is_folder else info.get('Size', 0))
    if size < 0:
        raise FlowError(_t('Сначала экспортируйте этот файл из Google Диска'))
    options = {'name': name, 'volume': volume, 'expected_bytes': size, 'mode': 'safe',
               'video_variants': None, 'split_variants': False, 'delete_original': False,
               'auto_cleanup': True, 'movie_folders': False, 'audio_only': False}
    candidate = variants or {}
    contains_video = (is_folder or Path(name).suffix.lower() in VIDEO_SUFFIXES) if contents is None else any(
        not item['directory'] and Path(item['path']).suffix.lower() in VIDEO_SUFFIXES for item in contents
    )
    if contains_video and (plan := selection(candidate)):
        options.update({key: candidate[key] for key in ('variants_local_dir', 'variants_local_volume', 'movie_folders')
                        if key in candidate})
        options.update({'video_variants': plan,
                        'split_variants': any(profile != 'original' for profile in plan)})
    meta = {'title': name, 'extractor_key': 'GoogleDrive', 'cloud_identity': cloud_identity(info),
            '_size': {'bytes': size, 'approximate': False}}
    if contents is not None:
        meta['cloud_contents'] = contents
    elif is_folder:
        meta['cloud_folder'] = True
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
            raise FlowError(_t('Вместо папки назначения уже существует другой объект: {}').format(base.name))
        base.mkdir(exist_ok=True)


def download(ex):
    try:
        _download(ex)
    except OSError as error:
        raise_disk_error(error.errno)
        raise


def raise_disk_error(code):
    if code in (errno.ENXIO, errno.ENODEV, errno.ENOTCONN, errno.ESTALE):
        raise WaitDisk(_t('Накопитель отключился. Подключите его снова, чтобы продолжить загрузку.'))
    if code in (errno.ENOSPC, errno.EDQUOT):
        raise WaitSpace(_t('Недостаточно места для записи. Освободите место на накопителе.'))


def _download(ex):
    job, source, meta = ex.job, ex.job['source'], ex.job['meta']
    if not remote(source) or remote(job['dest']):
        raise FlowError(_t('Выберите источник на Google Диске и локальную папку назначения'))
    folder = Path(job['dest'])
    ex.guard()
    if not folder.is_dir():
        raise FlowError(_t('Выбранная папка больше недоступна'))
    contents = meta.get('cloud_contents')
    if contents is None and meta.get('cloud_folder'):
        contents = folder_contents(source)
        ex.guard()
        size = sum(item['identity']['Size'] for item in contents if not item['directory'])
        ex.db.update_meta(job['id'], cloud_contents=contents, _size={'bytes': size, 'approximate': False})
        ex.db.update(job['id'], bytes_total=size, bytes_approx=0)
    name = ex.options.get('name') or job['title']
    target = folder / (filename(name) if contents is not None else download_name(name))
    plan = selection(ex.options)
    if contents is None:
        info = checked_file(source, meta.get('cloud_identity', {}))
        total = info['Size']
        if plan and ex.options.get('movie_folders') and any(profile != 'original' for profile in plan):
            from .movie_folders import movie_name

            name = movie_name(target.name)
            if name.casefold() != folder.name.casefold():
                target = folder / name / target.name
                make_directory(target.parent, folder, ex.guard)
                meta = {**meta, 'cloud_relative_parent': name}
        output = complete_file(ex, source, info, target, 0, total, meta, plan)
    else:
        total = sum(item['identity']['Size'] for item in contents if not item['directory'])
        make_directory(target, folder, ex.guard)
        download_folder(ex, contents, target, total, plan)
        output = str(target)
    ex.guard()
    ex.db.update(job['id'], output=output, bytes_done=total, bytes_total=total, bytes_approx=0)


def local_stamp(path, size):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISREG(st.st_mode) and st.st_size == size:
        return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def download_folder(ex, contents, target, total, plan):
    job = ex.job
    # A receipt is scoped to this job's frozen listing and one verified output.
    # Encodes and extra local copies must still run their own delivery checks.
    simple = not plan or plan == {'original': ['destination']}
    receipts = dict(job['meta'].get('cloud_verified', {})) if simple else {}
    offset = 0
    completed = 0
    try:
        for item in contents:
            ex.guard()
            path = target / safe_relative(item['path'])
            make_directory(path if item['directory'] else path.parent, target, ex.guard)
            if item['directory']:
                continue
            size = item['identity']['Size']
            key = item['path']
            if receipts.get(key) and receipts[key] == local_stamp(path, size):
                offset += size
                completed += 1
                continue
            receipts.pop(key, None)
            remote_file = join(job['source'], item['source'])
            info = checked_file(remote_file, item['identity'])
            item_meta = {'title': path.name, 'extractor_key': 'GoogleDrive',
                         'cloud_relative_parent': path.parent.relative_to(Path(job['dest'])).as_posix()}
            complete_file(ex, remote_file, info, path, offset, total, item_meta, plan)
            if simple and (stamp := local_stamp(path, size)):
                receipts[key] = stamp
            completed += 1
            offset += size
            ex.progress(offset / max(1, total), downloaded=offset, total=total)
    except Exception:
        # Persist once on interruption, avoiding a full metadata rewrite per file.
        ex.db.update_meta(job['id'], cloud_verified=receipts, cloud_completed=completed)
        raise
    if 'cloud_verified' in job['meta']:
        ex.db.update_meta(job['id'], cloud_verified={}, cloud_completed=completed)


def complete_file(ex, source, info, target, offset, total, meta, plan):
    if not plan or target.suffix.lower() not in VIDEO_SUFFIXES:
        hashes = download_file(ex, source, info, target, offset, total)
        ex.db.record(meta, str(target), info['Size'], hashes)
        return str(target)
    original = plan.get('original', [])
    path = target
    temporary = 'destination' not in original
    if temporary:
        relative = target.relative_to(Path(ex.job['dest']))
        path = ex.stage / 'cloud-source' / relative
        make_directory(path.parent, ex.stage, ex.guard)
    ex.writing_stage = temporary
    try:
        hashes = download_file(ex, source, info, path, offset, total)
    finally:
        ex.writing_stage = False
    if not temporary:
        ex.db.record(meta, str(target), info['Size'], hashes)
    if original == ['destination']:
        from .variant_jobs import register_source

        register_source(ex, path, str(target), meta)
        return str(target)
    ex.deliver(path, str(target), meta)
    return str(target) if not temporary else ex.db.get(ex.job['id'])['meta'].get('variant_primary_output', '')


def checked_file(source, original):
    from . import drive_links
    info = stat_file(source)
    if drive_links.is_shared(source):
        from .drive_stream import require_shared_file
        require_shared_file(info)
    if not info or info.get('IsDir') or info.get('Size', -1) < 0:
        raise FlowError(_t('Облачный файл недоступен или требует экспорта'))
    if any(original.get(key) is not None and original[key] != info.get(key) for key in ('Size', 'ID', 'ModTime')):
        raise FlowError(_t('Облачный файл изменился после добавления. Добавьте его заново; частичная копия сохранена.'))
    return info


def download_volume(ex, target):
    return None if ex.writing_stage and target.is_relative_to(ex.stage) else ex.options.get('volume')


def phase_progress(ex, phase, size, offset, total, initial=0):
    ex.state(phase, bytes_done=offset + initial, bytes_total=total, progress=(offset + initial) / max(1, total))
    previous, sampled = initial, time.monotonic()

    def report(amount):
        nonlocal previous, sampled
        now = time.monotonic()
        if now - sampled < .5 and amount < size:
            return
        speed = max(0, amount - previous) / max(now - sampled, .001)
        ex.progress((offset + amount) / max(1, total), speed, (size - amount) / speed if speed else 0,
                    downloaded=offset + amount, total=total)
        previous, sampled = amount, now

    return report


@using_prepared()
def download_file(ex, source, info, target, offset, total):
    size = info['Size']
    expected = {k.lower(): v for k, v in (info.get('Hashes') or {}).items()}.get('md5')
    if not size:
        expected = hashlib.md5(b'').hexdigest()
    # Serialize publication even when two independently queued sources share a filename.
    key = hashlib.sha256(str(target).casefold().encode()).hexdigest()
    locks = HOME / 'download-locks'
    locks.mkdir(mode=0o700, exist_ok=True)
    with Lock(locks / (key + '.lock'), _t('Этот файл уже скачивается в выбранную папку.')):
        require_volume(str(target), download_volume(ex, target))
        if target.is_symlink():
            raise FlowError(_t('В назначении находится символическая ссылка; выберите другую папку'))
        if target.exists():
            if not target.is_file() or not expected or target.stat().st_size != size:
                raise FlowError(_t('В назначении уже есть другой файл: {}. Перезапись запрещена.').format(target.name))
            progress = phase_progress(ex, 'verifying', size, offset, total)
            if hashes(target, guard=ex.guard, algorithms=('md5',), progress=progress)['md5'] != expected:
                raise FlowError(_t('В назначении уже есть другой файл: {}. Перезапись запрещена.').format(target.name))
            return {'md5': expected}
        if not size:
            with tempfile.NamedTemporaryFile(dir=target.parent, prefix='.flow-empty-', delete=False) as file:
                partial = Path(file.name)
            try:
                publish_local(partial, target, ex.guard, download_volume(ex, target))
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

            return transfer(cached, str(target), ex.guard, progress, identity=download_volume(ex, target),
                            on_verify=lambda: ex.state('verifying'), owner=ex.job['id'])
        return receive(ex, source, info, target, offset, total)


def receive(ex, source, info, target, offset, total):
    from .drive_stream import drive_ranges
    from .handoff import checkpoint

    size = info['Size']
    root = target.parent / ('.flow-download-' + ex.job['id'])
    volume = download_volume(ex, target)
    manager = WatchCache(root, limit=size, reserve=int(float(ex.cfg['min_free_gib']) * GIB), download=True)
    prior = manager.status(source, info)['received']

    phase = 'downloading'
    report = phase_progress(ex, phase, size, offset, total, prior)
    try:
        manager.prepare(source, info, lambda: drive_ranges(source, info))
        while True:
            ex.guard()
            status = manager.status(source, info)
            if status['state'] == 'error':
                message = status.get('error', _t('Не удалось скачать файл. Полученные части сохранены.'))
                raise_disk_error(status.get('error_errno'))
                if status.get('retryable'):
                    raise ConnectionError(message)
                raise FlowError(message)
            if status['state'] == 'ready':
                break
            if status['state'] in ('paused', 'none'):
                raise FlowError(_t('Не удалось подтвердить временный файл на накопителе. Полученные части сохранены.'))
            if status['state'] == 'verifying' and phase != 'verifying':
                phase = 'verifying'
                report = phase_progress(ex, phase, size, offset, total)
            if phase == 'downloading':
                checkpoint()
            report(status.get('verified', 0) if phase == 'verifying' else status['received'])
            time.sleep(.1)
        ex.guard()
        part = manager.ready(source, info)
        state = manager.saved(identity(source, info))
        if not part or not state.get('md5'):
            raise FlowError(_t('Проверенный временный файл изменился. Полученные части сохранены.'))

        def copying():
            nonlocal report
            ex.db.update_meta(ex.job['id'], local_copy_step='final_copy')
            report = phase_progress(ex, 'processing', size, offset, total)

        def checking():
            nonlocal report
            ex.db.update_meta(ex.job['id'], local_copy_step='')
            report = phase_progress(ex, 'verifying', size, offset, total)

        publish_local(part, target, ex.guard, volume, expected={'md5': state['md5']},
                      progress=lambda line: report(json.loads(line)['stats']['bytes']),
                      on_copy=copying, on_verify=checking, verify_progress=lambda done: report(done))
        # Only this job's verified partial directory; never the shared playback cache.
        shutil.rmtree(root / identity(source, info))
        try:
            root.rmdir()
        except OSError:
            pass
        return {'md5': state['md5']}
    finally:
        manager.close()
        if not ex.writing_stage and root.exists():
            from .removal import remember
            part = root / identity(source, info)
            remember(ex.db, ex.job['id'], (part / name for name in ('video', 'state.json', 'state.tmp')))
