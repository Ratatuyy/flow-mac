"""Small persistent metadata cache. Probing is on demand, never in a listing request."""
import math
from pathlib import PurePosixPath
from .db import Database
from .config import pretty_bytes
from .i18n import translate as _t


def remember(location, size, info):
    if 'streams' in info:
        from .variants import video_stream
        stream = video_stream(info) or {}
        info = {'duration': float(info.get('format', {}).get('duration') or 0),
                'width': stream.get('width', 0), 'height': stream.get('height', 0),
                'codec': stream.get('codec_name', ''), 'audio_only': not bool(stream)}
    duration = float(info.get('duration') or 0)
    if not math.isfinite(duration) or duration <= 0:
        return
    Database().set_setting('watch-info:' + location, {'size': size, **info})


def cached(location, size):
    value = Database().setting('watch-info:' + location, {})
    return value if value.get('size') == size else {}


def clock(seconds):
    seconds = max(0, int(seconds or 0))
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return (_t('{} ч ').format(hours) if hours else '') + _t('{} мин').format(minutes) + (_t(' {} с').format(seconds) if not hours else '')


def file_label(entry, info=None, position=0, show_progress=True):
    if entry['IsDir']:
        return _t('Папка · открыть')
    info = info or {}
    suffix = PurePosixPath(entry['Name']).suffix.lower()
    from .variants import VIDEO_SUFFIXES
    timed = suffix in VIDEO_SUFFIXES or suffix in ('.mp3', '.m4a', '.flac', '.opus', '.ogg')
    parts = ([clock(info['duration']) if info.get('duration') else _t('Длительность уточняется')] if timed else [])
    parts.append(pretty_bytes(entry.get('Size', 0)))
    if info.get('width') and info.get('height'):
        w, h = info['width'], info['height']
        quality = '4K' if w >= 3800 else '2K' if w > 1920 else 'Full HD' if w > 1280 else '720p' if w >= 1280 else ''
        parts.append((quality + ' · ' if quality else '') + f'{w}×{h}')
    parts.append(PurePosixPath(entry['Name']).suffix.lstrip('.').upper())
    if show_progress and position > 0:
        duration = info.get('duration')
        if duration and position >= duration - 10:
            parts.append(_t('Просмотрено'))
        else:
            parts.append(_t('Просмотрено ') + clock(position) + (f' / {clock(duration)}' if duration else ''))
    return ' · '.join(parts)


def relocate(old, new):
    """Repair local catalog/resume references only after a verified cloud rename."""
    import json

    def replaced(value):
        if isinstance(value, str):
            return new if value == old else value
        if isinstance(value, list):
            return [replaced(v) for v in value]
        if isinstance(value, dict):
            return {new if k == old else k: replaced(v) for k, v in value.items()}
        return value

    with Database().connect() as c:
        c.execute('BEGIN IMMEDIATE')
        for row in c.execute('SELECT key,dest,metadata FROM media').fetchall():
            meta = json.loads(row['metadata'] or '{}')
            changed = replaced(meta)
            if row['dest'] == old:
                c.execute('UPDATE media SET key=?,dest=?,metadata=? WHERE key=?',
                          (new, new, json.dumps(changed), row['key']))
            elif changed != meta:
                c.execute('UPDATE media SET metadata=? WHERE key=?', (json.dumps(changed), row['key']))
        for row in c.execute('SELECT id,options,meta,output FROM jobs').fetchall():
            options, meta = json.loads(row['options']), json.loads(row['meta'])
            changed = replaced(options), replaced(meta), replaced(row['output'])
            if changed != (options, meta, row['output']):
                c.execute('UPDATE jobs SET options=?,meta=?,output=? WHERE id=?',
                          (json.dumps(changed[0]), json.dumps(changed[1]), changed[2], row['id']))
        positions = c.execute("SELECT value FROM settings WHERE key='watch_positions_v2'").fetchone()
        if positions:
            libraries = json.loads(positions['value'])
            for root, values in libraries.items():
                prefix = root if root.endswith(':') else root.rstrip('/') + '/'
                if old.startswith(prefix) and new.startswith(prefix):
                    before, after = old[len(prefix):], new[len(prefix):]
                    if before in values:
                        values[after] = values.pop(before)
            c.execute("UPDATE settings SET value=? WHERE key='watch_positions_v2'", (json.dumps(libraries),))
        # Include metadata saved by past workers and duration saved by IINA.
        for prefix in ('watch-info:',):
            c.execute('UPDATE settings SET key=? WHERE key=?', (prefix + new, prefix + old))
