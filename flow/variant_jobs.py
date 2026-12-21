"""Dependent, independently controllable viewing versions and shared-source lifetime."""
from __future__ import annotations

import json
import shutil
import time
import uuid
from pathlib import Path

from .config import HOME, config, pretty_bytes
from .safety import FlowError, Lock, join, remote, safe_staging, require_volume
from .variants import PROFILES, VIDEO_SUFFIXES, copy_name, fingerprint, probe, settings
from .i18n import translate as _t


def split_family(options):
    return bool(options.get('split_variants') and any(k != 'original' and v
                for k,v in options.get('video_variants', {}).items()))


def retained_parent(job, path, db):
    parent = db.get(job['options'].get('variant_parent')) if job['options'].get('variant_parent') else job
    if not parent:
        return Path('.')
    try:
        if parent['kind'] == 'torrent':
            return path.relative_to(Path(parent['meta']['torrent_directory'])).parent
        if parent['kind'] == 'upload' and Path(parent['source']).is_dir():
            return path.relative_to(Path(parent['source'])).parent
    except (ValueError, KeyError):
        pass
    return Path('.')


def create_children(c, parent):
    options = json.loads(parent['options'])
    if not options.get('split_variants') or options.get('variant_parent'):
        return
    plan = options.get('video_variants') or {}
    if parent['kind'] == 'upload':
        path = Path(parent['source']).expanduser()
        if path.is_file() and path.suffix.lower() not in VIDEO_SUFFIXES:
            options['split_variants'] = False
            c.execute('UPDATE jobs SET options=? WHERE id=?', (json.dumps(options), parent['id']))
            return
    group = parent['group_id'] or parent['id']
    c.execute('UPDATE jobs SET group_id=? WHERE id=?', (group, parent['id']))
    for profile in PROFILES:
        if profile == 'original' or not plan.get(profile):
            continue
        jid = uuid.uuid5(uuid.NAMESPACE_URL, 'flow-version:' + parent['id'] + ':' + profile).hex
        opts = {**options, 'video_variants': {profile: plan[profile]}, 'split_variants': False,
                'variant_parent': parent['id'], 'variant_profile': profile, 'delete_original': False,
                'auto_cleanup': True, 'mode': 'safe'}
        opts.pop('expected_bytes', None)
        meta = {'variant_profile': profile, 'variant_parent': parent['id'],
                'original_title': parent['title'], 'original_bytes': parent['bytes_total'] or
                options.get('expected_bytes', 0)}
        inserted = c.execute('''INSERT OR IGNORE INTO jobs(id,kind,source,title,dest,options,meta,created,group_id,priority)
                     VALUES(?,?,?,?,?,?,?,?,?,?)''',
                  (jid, 'variant', parent['source'], parent['title'], parent['dest'], json.dumps(opts),
                   json.dumps(meta), time.time(), group, parent['priority']))
        if inserted.rowcount:
            c.execute("INSERT INTO events(job_id,at,state,message) VALUES(?,?,?,?)",
                      (jid, time.time(), 'queued', _t('Добавлена версия: ') + PROFILES[profile][0]))


def ordered(rows):
    by_id = {r['id']: r for r in rows}
    profiles = list(PROFILES)
    def key(row):
        options = row['options'] if isinstance(row['options'], dict) else json.loads(row['options'])
        parent = by_id.get(options.get('variant_parent'))
        return (-row['priority'], parent['created'] if parent else row['created'],
                profiles.index(options.get('variant_profile')) if parent else 0, row['created'])
    return sorted(rows, key=key)


def dependency_ready(row, by_id):
    options = row['options'] if isinstance(row['options'], dict) else json.loads(row['options'])
    pid = options.get('variant_parent')
    if not pid:
        return True
    parent = by_id.get(pid)
    if parent is None:
        return False
    meta = parent['meta'] if isinstance(parent['meta'], dict) else json.loads(parent['meta'])
    return bool(meta.get('variant_sources_ready') and (
        parent['state'] in ('done', 'seeding', 'cancelled') or row['run_requested']))


def children(db, pid):
    return [j for j in db.jobs() if j['options'].get('variant_parent') == pid]


def register_source(executor, path, dest, meta):
    """Persist an immutable local input before uploading its original."""
    if not executor.options.get('split_variants') or path.suffix.lower() not in VIDEO_SUFFIXES:
        return
    db, jid = executor.db, executor.job['id']
    prior = db.get(jid)['meta']
    entries = list(prior.get('variant_sources', []))
    entry = next((e for e in entries if e['path'] == str(path)), None)
    if entry is None:
        info = probe(path)
        entry = {'path': str(path), 'dest': dest, 'meta': meta, 'snapshot': fingerprint(path), 'info': info}
        entries.append(entry)
    elif entry['snapshot'] != fingerprint(path):
        raise FlowError(_t('Исходник версии изменился. Сохранённые копии не удалены.'))
    single = executor.job['kind'] in ('video', 'direct') or (
        executor.job['kind'] == 'upload' and Path(executor.job['source']).is_file())
    if executor.job['kind'] == 'torrent':
        files = executor.job['meta'].get('torrent_info', {}).get('files', [])
        selected = executor.options.get('torrent_files')
        wanted = [f for i,f in enumerate(files) if (selected is None or i in selected) and Path(f['name']).suffix.lower() in VIDEO_SUFFIXES]
        single = bool(wanted) and len(entries) >= len(wanted)
    db.update_meta(jid, variant_sources=entries, variant_sources_ready=single, variant_stage=str(executor.stage))
    original_size = sum(e['snapshot'][2] for e in entries)
    language = 'all' if 'preferred_audio' in executor.options else executor.options.get('audio_language', '')
    for child in children(db, jid):
        key = child['options']['variant_profile']
        estimate = sum(int(float(e['info']['format']['duration']) * (
            settings(e['info'], key, language)['bitrate'] + len(settings(e['info'], key, language)['audio']) * 256000) / 8)
                       for e in entries)
        estimate *= len(child['options']['video_variants'][key])
        db.update_meta(child['id'], original_bytes=original_size,
                       variant_dimensions=[(settings(e['info'], key)['width'], settings(e['info'], key)['height']) for e in entries],
                       _size={'bytes': estimate, 'approximate': True})
        if child['state'] == 'queued' and not child['bytes_done']:
            db.update(child['id'], bytes_total=estimate, bytes_approx=1)


def run_version(executor):
    parent = executor.db.get(executor.options['variant_parent'])
    if not parent or not parent['meta'].get('variant_sources_ready'):
        raise FlowError(_t('Исходник ещё не готов. Версия дождётся его в очереди.'))
    entries = parent['meta'].get('variant_sources', [])
    if not entries:
        executor.db.update_meta(executor.job['id'], no_video_source=True)
    for entry in entries:
        executor.guard()
        path = Path(entry['path'])
        if parent['kind'] == 'cloud' and not path.is_relative_to(executor.root):
            require_volume(str(path), parent['options'].get('volume'))
        else:
            require_volume(str(path))
        if not path.is_file() or fingerprint(path) != entry['snapshot']:
            raise FlowError(_t('Локальный исходник отсутствует или изменился. Подготовленные версии сохранены.'))
        executor.deliver(path, entry['dest'], entry['meta'])
    output = executor.db.get(executor.job['id'])['meta'].get('variant_primary_output', '')
    executor.db.update(executor.job['id'], output=output)


def cleanup_family(db, pid):
    """Only the last successful version may release the shared source."""
    parent = db.get(pid)
    if not parent or not split_family(parent['options']) or parent['meta'].get('variant_cleanup_done') or parent['state'] not in ('done', 'seeding'):
        return
    siblings = children(db, pid)
    expected = {k for k,v in parent['options'].get('video_variants', {}).items() if k != 'original' and v}
    if {j['options']['variant_profile'] for j in siblings} != expected or not siblings or any(j['state'] != 'done' for j in siblings):
        return
    folder = HOME / 'family-locks'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with Lock(folder / pid, _t('Исходник уже проверяется перед очисткой')):
        parent = db.get(pid)
        if parent['meta'].get('variant_cleanup_done'):
            return
        entries = parent['meta'].get('variant_sources', [])
        from .storage import remove_original, verify
        if parent['kind'] == 'upload' and parent['options'].get('delete_original'):
            for entry in entries:
                path = Path(entry['path'])
                receipt = parent['meta'].get('variant_receipts', {}).get(entry['dest'])
                if not receipt:
                    raise FlowError(_t('Оригинал не подтверждён в назначении; локальный источник сохранён.'))
                verify(path, entry['dest'], receipt['hashes'])
                remove_original(path, receipt['hashes'], tuple(entry['snapshot']))
        clean_torrent = parent['kind'] == 'torrent' and remote(parent['dest']) and parent['options'].get('torrent_policy') == 'cleanup'
        clean_stage = (parent['kind'] != 'torrent' and parent['options'].get('auto_cleanup', True)) or clean_torrent
        if clean_stage:
            stage = Path(parent['meta'].get('variant_stage') or (Path(config()['temp_dir']).expanduser() / parent['id']))
            safe_staging(stage.parent)
            if stage.name != parent['id']:
                raise FlowError(_t('Неверная временная папка источника; очистка запрещена'))
            # A requested local copy inside staging must never be erased with it.
            for job in [parent, *siblings]:
                for target in job['meta'].get('variant_receipts', {}):
                    if not remote(target) and Path(target).resolve().is_relative_to(stage.resolve()):
                        raise FlowError(_t('Сохраняемая копия расположена во временной папке; автоматическая очистка запрещена.'))
            if stage.is_dir() and not stage.is_symlink():
                shutil.rmtree(stage)
        db.update_meta(pid, variant_cleanup_done=True, variant_cleanup_error='')


def finish_cleanup(db, job):
    pid = job['options'].get('variant_parent') or job['id']
    try:
        cleanup_family(db, pid)
    except (FlowError, OSError) as error:
        db.update_meta(pid, variant_cleanup_error=str(error))


def visible_queue(jobs):
    by_id = {j['id']: j for j in jobs}
    active_families = set()
    for job in jobs:
        pid = job['options'].get('variant_parent')
        if pid and (job['state'] not in ('done', 'cancelled') or by_id.get(pid, {}).get('state') not in ('done', 'cancelled', 'seeding')):
            active_families.add(pid)
    return [j for j in jobs if j['state'] not in ('done', 'cancelled') or j['id'] in active_families
            or j['options'].get('variant_parent') in active_families]


def profile_key(job):
    if job['options'].get('variant_profile'):
        return job['options']['variant_profile']
    if job['options'].get('split_variants'):
        return 'original' if job['options'].get('video_variants', {}).get('original') else 'source'
    return None


def title(job):
    key = profile_key(job)
    labels = {'original': _t('Оригинал'), 'high': _t('4K · сжатое'), 'qhd': _t('1440p · сжатое'),
              'fhd': _t('Full HD · сжатое'), 'small': _t('720p · экономное'), 'source': _t('Исходник · временный')}
    dimensions = job['meta'].get('variant_dimensions', [])
    if key not in (None, 'source', 'original') and len(dimensions) == 1:
        w, h = dimensions[0]
        resolution = '4K' if w > 2560 or h > 1440 else '1440p' if w > 1920 or h > 1080 else 'Full HD' if w > 1280 or h > 720 else f'{w}×{h}'
        tier = {'high': _t('лучшее сжатое'), 'qhd': _t('баланс'), 'fhd': _t('компактное'), 'small': _t('экономное')}[key]
        return resolution + ' · ' + tier
    return labels.get(key, '')


def status(job, by_id):
    pid = job['options'].get('variant_parent')
    if job['meta'].get('no_video_source'):
        return _t('Нет видео')
    if job['state'] == 'queued' and pid:
        parent = by_id.get(pid)
        if not parent:
            return _t('Нет исходного задания')
        if not parent['meta'].get('variant_sources_ready'):
            return _t('Ждёт исходник')
        if parent['state'] not in ('done', 'seeding') and not job['run_requested']:
            return _t('После оригинала')
    if job['state'] == 'processing':
        if profile_key(job) and job['meta'].get('variant_step') == 'encode':
            return _t('Сжимается')
        local_status = {'checking_source': _t('Проверка исходника'), 'copying': _t('Копируется'),
                        'checking_partial': _t('Проверка копии'), 'final_copy': _t('Запись на диск')}
        if label := local_status.get(job['meta'].get('local_copy_step')):
            return label
    from .db import STATES
    return STATES[job['state']]


def details(job, db):
    key = profile_key(job)
    if not key:
        return ''
    parent = db.get(job['options'].get('variant_parent', job['id'])) or job
    plan = job['options'].get('video_variants', {})
    targets = plan.get(key, [])
    label = title(job)
    lines = [_t('Версия: ') + label]
    if job['options'].get('variant_parent'):
        lines.append(_t('Порядок: ') + status(job, {parent['id']: parent}))
    if key == 'original':
        lines.append(_t('Сжатие: нет · исходный файл без изменений.'))
    if key == 'source':
        lines.append(_t('Только подготовка версий: исходник не отправляется в назначение.'))
    if key not in ('source', 'original'):
        lines.append(_t('Сжатие: HEVC / MP4 · разрешение не увеличивается'))
    entries = parent['meta'].get('variant_sources', [])
    for entry in entries:
        name = Path(entry['dest'].split(':', 1)[-1]).name
        name = name if key in ('original', 'source') else copy_name(name, entry['info'], key)
        if key not in ('original', 'source'):
            s = settings(entry['info'], key)
            lines.append(_t('Кадр: {}×{} · ').format(s['width'], s['height']) + ('HDR' if s['hdr'] else 'SDR'))
        if 'destination' in targets:
            base = entry['dest'].rsplit('/', 1)[0] if '/' in entry['dest'] else entry['dest'].split(':', 1)[0] + ':'
            lines.append(('Google Drive: ' if remote(entry['dest']) else _t('Папка назначения: ')) +
                         (entry['dest'] if key == 'original' else join(base, name)))
        if 'local' in targets:
            # Final receipts contain the exact path, including relative subfolders.
            local_receipts = [p for p in job['meta'].get('variant_receipts', {}) if not remote(p)]
            lines.append(_t('Сохранить на Mac: ') + (', '.join(local_receipts) or str(Path(job['options'].get('variants_local_dir', '')) / retained_parent(job, Path(entry['path']), db) / name)))
    if not entries:
        if 'destination' in targets:
            lines.append((_t('Google Drive · папка: ') if remote(job['dest']) else _t('Папка назначения: ')) + job['dest'])
        if 'local' in targets:
            lines.append(_t('Сохранить на Mac: ') + job['options'].get('variants_local_dir', ''))
    keeps_local = 'local' in targets or ('destination' in targets and not remote(job['dest']))
    if keeps_local:
        lines.append(_t('Локальная копия этой версии: остаётся в выбранной папке.'))
    else:
        lines.append(_t('Локальная копия этой версии: временная, удаляется после проверки отправки.'))
    original = job['meta'].get('original_bytes') or sum(e['snapshot'][2] for e in entries)
    if not original:
        original = parent['meta'].get('torrent_total_bytes') or parent['options'].get('expected_bytes', 0)
    receipts = job['meta'].get('variant_receipts', {})
    completed_sizes = {tuple(r['source']): r['size'] for r in receipts.values() if r.get('profile') == key}
    prepared = {tuple(r['source']): r['size'] for r in job['meta'].get('variant_prepared', {}).values() if r.get('profile') == key}
    prepared.update(completed_sizes)
    measured = sum(prepared.values())
    if measured:
        original = sum(stamp[2] for stamp in prepared)
    estimated = job.get('bytes_total', 0) // max(1, len(targets))
    output = measured or estimated
    if key not in ('source', 'original') and original and output:
        prefix = '' if measured else '≈ '
        difference = (1 - output / original) * 100
        lines.append(_t('Размер версии: {}{}; оригинал: {}').format(prefix, pretty_bytes(output), pretty_bytes(original)))
        lines.append((_t('Меньше оригинала на {}{:.1f}% · {}{:.1f}×').format(prefix, difference, prefix, original / output) if difference >= 0
                      else _t('Больше оригинала на {}{:.1f}%').format(prefix, -difference)) + (_t(' · предварительно') if not measured else _t(' · по готовым файлам')))
    elif key not in ('source', 'original'):
        lines.append(_t('Уменьшение размера: уточняется после получения исходника.'))
    policy = parent['options']
    if parent['kind'] == 'upload':
        retain = not policy.get('delete_original')
    elif parent['kind'] == 'torrent':
        retain = policy.get('torrent_policy') != 'cleanup' or not remote(parent['dest'])
    else:
        retain = not policy.get('auto_cleanup', True)
    lines.append(_t('Исходник на Mac: ') + (_t('остаётся по выбранным настройкам.') if retain
                 else _t('удалён после проверки всех копий.') if parent['meta'].get('variant_cleanup_done')
                 else _t('удаляется только после проверки всех выбранных копий.')))
    if entries and (retain or not parent['meta'].get('variant_cleanup_done')):
        lines.append((_t('Путь исходника на Mac: ') if retain else _t('Временный исходник на Mac: ')) + ', '.join(e['path'] for e in entries))
    siblings = children(db, parent['id'])
    if parent['state'] == 'cancelled' or any(j['state'] == 'cancelled' for j in siblings):
        lines.append(_t('Одна из версий отменена: исходник сохранён для восстановления.'))
    if parent['meta'].get('variant_cleanup_error'):
        lines.append(_t('Очистка отложена: ') + parent['meta']['variant_cleanup_error'])
    return '\n'.join(dict.fromkeys(lines))
