"""Read-only encoder inspection and estimates, including already running encoders."""
from __future__ import annotations

import hashlib
import math
import time
from pathlib import Path

from .config import config, pretty_bytes
from .queue_view import remaining_label
from .i18n import translate as _t, LANGUAGE


def is_encoding(job):
    return job['state'] == 'processing' and job['meta'].get('variant_step') == 'encode'


def rate_label(rate, estimated=False):
    return (('≈' if estimated else '') + f'{rate:.2f}'.replace('.', ',' if LANGUAGE == 'ru' else '.') + _t(' с/с')) if rate is not None else '—'


def percent_label(fraction):
    value = min(100, max(0, fraction * 100))
    return (f'{value:.1f}'.replace('.', ',' if LANGUAGE == 'ru' else '.') if 0 < value < 1 else str(int(value))) + '%'


def encoding_context(job, db):
    """Locate only this job's known output; never scan user folders or media."""
    if not is_encoding(job):
        return None
    meta, options = job['meta'], job['options']
    parent = db.get(options.get('variant_parent', job['id'])) or job
    key = meta.get('encoding_profile') or options.get('variant_profile')
    if not key:
        return None
    folder = Path(config()['temp_dir']).expanduser() / job['id'] / 'viewing'
    language = options.get('audio_language', '')
    source = meta.get('encoding_source')
    entries = parent['meta'].get('variant_sources', [])
    candidates = [e for e in entries if not source or str(Path(e['path']).resolve()) == source]
    if source and not candidates and meta.get('encoding_duration'):
        candidates = [dict(path=source, info={'format': {'duration': meta['encoding_duration']}},
                           snapshot=[0, 0, meta.get('encoding_original_bytes', 0)])]
    for entry in candidates:
        token = hashlib.sha256((str(Path(entry['path']).resolve()) + key + language).encode()).hexdigest()[:24]
        partial = folder / (token + '.partial.mp4')
        final = folder / (token + '.mp4')
        if not source and not partial.is_file():
            continue
        duration = float(meta.get('encoding_duration') or entry['info'].get('format', {}).get('duration') or 0)
        if duration <= 0:
            return None
        starts = [e['at'] for e in db.events(job['id']) if e['state'] == 'processing']
        started = meta.get('encoding_started_at') or (starts[-1] if starts else job['progress_at'])
        return dict(duration=duration, source=entry['path'], profile=key, started=started,
                    file=partial if partial.is_file() else final,
                    original=entry['snapshot'][2], targets=len(options.get('video_variants', {}).get(key, [])))
    return None


def register_running(job, db):
    """Enable SQL observations on an old worker without stopping or controlling it."""
    if not is_encoding(job):
        return
    starts = [e['at'] for e in db.events(job['id']) if e['state'] == 'processing']
    restarted = bool(starts and starts[-1] - job['meta'].get('encoding_started_at', 0) > 1)
    if job['meta'].get('encoding_duration') and not restarted:
        return
    inspect = job
    if restarted:
        inspect = {**job, 'meta': {k:v for k,v in job['meta'].items() if k not in
                   ('encoding_duration', 'encoding_source', 'encoding_started_at')}}
    context = encoding_context(inspect, db)
    if context:
        fields = dict(encoding_duration=context['duration'], encoding_source=str(Path(context['source']).resolve()),
                      encoding_profile=context['profile'], encoding_started_at=context['started'])
        db.update_meta(job['id'], **fields)
        job['meta'].update(fields)


def status(job, db, now=None):
    now = time.time() if now is None else now
    context = encoding_context(job, db)
    if not context:
        return None
    duration, started = context['duration'], context['started']
    fraction = min(1, max(0, job['progress']))
    processed = fraction * duration
    at = job.get('progress_at', 0)
    try:
        stat = context['file'].stat() if not context['file'].is_symlink() else None
    except OSError:
        stat = None
    size = stat.st_size if stat else 0
    writing = bool(stat and size >= 65536 and 0 <= now - stat.st_mtime < 15)
    fresh = 0 <= now - at < 8
    with db.connect() as c:
        points = c.execute("SELECT at,progress FROM transfer_samples WHERE job_id=? AND phase='encoding' AND at>=? ORDER BY at",
                           (job['id'], max(started, now - 30))).fetchall()
    rate = None
    recent = False
    if fresh and len(points) >= 2 and points[-1]['at'] - points[0]['at'] >= 3:
        rate = max(0, (points[-1]['progress'] - points[0]['progress']) * duration / (points[-1]['at'] - points[0]['at']))
        recent = True
    elif fresh and at - started >= 3:
        rate = processed / (at - started)
    delayed = bool(writing and (not fresh or rate == 0 or rate is None))
    estimated_rate = False
    if delayed and processed > 0 and now - started >= 3:
        # Sparse mux/subtitle timestamps can stand still while video is encoded.
        # Growing output is independent evidence of work: use the attempt mean,
        # explicitly estimated, rather than declaring a false instantaneous zero.
        rate = processed / (now - started)
        recent, estimated_rate = False, True
    estimate = int(job['meta'].get('_size', {}).get('bytes', 0) / max(1, context['targets']))
    if fraction >= .02 and size >= 65536:
        estimate = max(size, int(size / fraction))
    approximate_progress = False
    if fraction == 0 and writing and estimate and now - started >= 3:
        fraction = min(.99, size / estimate)
        processed = fraction * duration
        rate = processed / (now - started)
        approximate_progress, estimated_rate, recent = True, True, False
    finishing = fraction >= .995
    eta = math.ceil((duration - processed) / rate) if rate and not finishing else None
    return dict(**context, processed=processed, rate=rate, recent=recent, size=size,
                estimate=estimate, eta=eta, finishing=finishing, fresh=fresh or writing,
                estimated_rate=estimated_rate, delayed=delayed,
                fraction=fraction, approximate_progress=approximate_progress)


def amount_label(value):
    return pretty_bytes(value['size']) + ' / ' + ('≈ ' + pretty_bytes(value['estimate']) if value['estimate'] else '?')


def description(value):
    text = (_t('Обработано видео: {}{} / {}\nСоздано: {}\nТемп: {} · секунд видео за одну секунду работы\n').format('≈ ' if value['approximate_progress'] else '', remaining_label(value['processed']), remaining_label(value['duration']), amount_label(value), rate_label(value['rate'], value['estimated_rate']))
            + (_t('Темп рассчитан за последние 30 секунд.') if value['recent'] else _t('Темп рассчитан по текущей попытке сжатия.')) + '\n'
            + (_t('Завершается подготовка контейнера MP4; остаток времени пока неизвестен.') if value['finishing'] else
               _t('До конца сжатия: ') + ('≈ ' + remaining_label(value['eta']) if value['eta'] is not None else _t('уточняется'))))
    if value['original'] and value['estimate']:
        text += _t('\nИсходник: {} · ожидаемый размер {:.1f}% от оригинала.').format(pretty_bytes(value['original']), 100 * value['estimate'] / value['original'])
    if value['delayed']:
        text += _t('\nСчётчик времени кодировщика задерживается, но файл продолжает расти. Показан приблизительный средний темп текущей попытки.')
    return text + _t('\nИтоговый размер и время приблизительные. Отправка в облако выполняется следующим этапом.')
