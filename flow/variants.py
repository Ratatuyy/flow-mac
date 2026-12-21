"""Prepared viewing copies. Originals are never modified; only verified copies leave staging."""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import sys
from pathlib import Path

from .config import tool
from .process import json_run, monitored
from .safety import FlowError, Lock, WaitSpace, filename
from .i18n import translate as _t

PROFILES = {
    'original': (_t('Оригинал · все дорожки'), 0, 0, 0),
    'high': (_t('Лучшее сжатое · исходное разрешение, до 4K'), 3840, 2160, 20_000_000),
    'qhd': ('2K · 1440p', 2560, 1440, 9_000_000),
    'fhd': ('Full HD · 1080p', 1920, 1080, 4_500_000),
    'small': (_t('Экономное · 720p'), 1280, 720, 1_500_000),
}
DEFAULT_PROFILES = ('original',)
VIDEO_SUFFIXES = {'.mkv', '.mp4', '.mov', '.webm', '.m4v', '.avi', '.ts', '.mts', '.m2ts'}


def selection(options):
    """Old jobs keep their old behavior. New UI explicitly supplies a plan."""
    plan = options.get('video_variants')
    if plan is None:
        return None
    if not isinstance(plan, dict) or set(plan) - set(PROFILES):
        raise FlowError(_t('Неизвестная версия видео'))
    result = {}
    for key, targets in plan.items():
        if not isinstance(targets, list) or set(targets) - {'destination', 'local'}:
            raise FlowError(_t('Неизвестное место хранения версии'))
        if targets:
            result[key] = list(dict.fromkeys(targets))
    if not result:
        raise FlowError(_t('Выберите хотя бы одну версию и место хранения'))
    if any('local' in targets for targets in result.values()):
        folder = options.get('variants_local_dir', '')
        if not folder or ':' in folder or not Path(folder).expanduser().is_absolute():
            raise FlowError(_t('Выберите локальную папку для сохраняемых версий'))
    if options.get('delete_original') and 'destination' not in result.get('original', []):
        raise FlowError(_t('Для удаления исходника выберите оригинал в назначение'))
    if options.get('audio_only'):
        raise FlowError(_t('Версии просмотра доступны для видео. Отключите «Только аудио» или версии.'))
    if options.get('mode') == 'stream':
        raise FlowError(_t('Для подготовки версий выберите последовательный или параллельный режим вместо потока'))
    return result


def probe(path):
    return json_run([tool('ffprobe'), '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path)], timeout=90)


def video_stream(info):
    return next((s for s in info.get('streams', []) if s.get('codec_type') == 'video'
                 and not s.get('disposition', {}).get('attached_pic')), None)


def geometry(stream, key):
    _, mw, mh, _ = PROFILES[key]
    w, h = int(stream['width']), int(stream['height'])
    factor = min(1, mw / w, mh / h)
    return max(2, int(w * factor) // 2 * 2), max(2, int(h * factor) // 2 * 2)


def settings(info, key, language=''):
    stream = video_stream(info)
    if not stream:
        raise FlowError(_t('В файле нет видеодорожки'))
    w, h = geometry(stream, key)
    fps = stream.get('avg_frame_rate') or stream.get('r_frame_rate') or '24/1'
    try:
        a, b = fps.split('/')
        fps = float(a) / float(b)
    except (ValueError, ZeroDivisionError):
        fps = 24
    _, mw, mh, bitrate = PROFILES[key]
    bitrate = int(bitrate * max(0.15, w * h / (mw * mh)) * (1.5 if fps > 40 else 1))
    hdr = stream.get('color_transfer') in ('smpte2084', 'arib-std-b67')
    dv = next((s for s in stream.get('side_data_list', []) if s.get('side_data_type') == 'DOVI configuration record'), {})
    if dv and dv.get('dv_bl_signal_compatibility_id') not in (1, 2, 4, 6):
        raise FlowError(_t('Этот Dolby Vision не имеет совместимой базовой HDR-дорожки. Оригинал сохранён; преобразование требует отдельной обработки цвета.'))
    audios = [s for s in info['streams'] if s.get('codec_type') == 'audio']
    chosen = audios if language == 'all' else []
    if language != 'all':
        for lang in ([{'ru': 'rus', 'en': 'eng'}.get(language, language)] if language else ['rus', 'eng']):
            match = next((s for s in audios if s.get('tags', {}).get('language') == lang), None)
            if match and match not in chosen:
                chosen.append(match)
        if not chosen and audios:
            chosen = audios[:1]
    subs = [s for s in info['streams'] if s.get('codec_type') == 'subtitle'
            and s.get('codec_name') in ('subrip', 'ass', 'ssa', 'mov_text', 'webvtt')
            and s.get('tags', {}).get('language', 'und') in ('rus', 'eng', 'und')][:4]
    return {'width': w, 'height': h, 'bitrate': bitrate, 'hdr': hdr,
            'audio': [s['index'] for s in chosen], 'subtitles': [s['index'] for s in subs],
            'video': stream['index'], 'dv_removed': bool(dv)}


def copy_name(name, info, key):
    s = settings(info, key)
    w, h = s['width'], s['height']
    resolution = '4K' if w > 2560 or h > 1440 else '2K' if w > 1920 or h > 1080 else 'Full HD' if w > 1280 or h > 720 else '720p' if w > 854 or h > 480 else f'{w}x{h}'
    # A scope 3840x1600 movie is still 4K; label actual geometry as well.
    tier = {'high': 'лучшее сжатое', 'qhd': 'баланс', 'fhd': 'компактное', 'small': 'экономное'}[key]
    result = filename(f'[{resolution} · {tier} · {w}x{h}] {Path(name).stem}')
    if len(result.encode()) > 240:
        result = result.encode()[:220].decode('utf-8', errors='ignore') + '-' + hashlib.sha256(name.encode()).hexdigest()[:10]
    return result + '.mp4'


def command(path, output, info, key, language=''):
    s = settings(info, key, language)
    args = [tool('ffmpeg'), '-hide_banner', '-nostdin', '-y', '-loglevel', 'warning', '-threads', '2', '-filter_threads', '2']
    if sys.platform == 'darwin':
        args += ['-hwaccel', 'videotoolbox']
    args += ['-i', str(path), '-map', f"0:{s['video']}"]
    for index in s['audio'] + s['subtitles']:
        args += ['-map', f'0:{index}']
    args += ['-map_metadata', '0', '-map_chapters', '0', '-vf', f"scale={s['width']}:{s['height']}:flags=lanczos",
             '-c:v', 'hevc_videotoolbox' if sys.platform == 'darwin' else 'libx265',
             '-pix_fmt', 'p010le' if sys.platform == 'darwin' and s['hdr'] else 'yuv420p10le' if s['hdr'] else 'yuv420p',
             '-profile:v', 'main10' if s['hdr'] else 'main', '-b:v', str(s['bitrate']),
             '-maxrate', str(int(s['bitrate'] * 1.2)), '-bufsize', str(s['bitrate'] * 2), '-tag:v', 'hvc1']
    if sys.platform != 'darwin':
        args += ['-preset', 'fast', '-threads', '2']
    stream = video_stream(info)
    for source, flag in [('color_primaries', '-color_primaries'), ('color_transfer', '-color_trc'), ('color_space', '-colorspace')]:
        if stream.get(source) and stream[source] != 'unknown':
            args += [flag, stream[source]]
    args += ['-c:a', 'aac', '-b:a', '256k', '-ac', '2', '-c:s', 'mov_text',
             '-movflags', '+faststart', '-progress', 'pipe:1', '-stats_period', '1', '-f', 'mp4', str(output)]
    return args


def fingerprint(path):
    st = path.stat()
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]


def validate_copy(path, source_info, key, language=""):
    info = probe(path)
    stream = video_stream(info)
    expected = settings(source_info, key, language)
    try:
        duration = float(info['format']['duration'])
        original = float(source_info['format']['duration'])
    except (KeyError, TypeError, ValueError):
        raise FlowError(_t('Не удалось проверить длительность подготовленной версии')) from None
    if (not stream or duration <= 0 or abs(duration - original) > max(3, original * .001)
            or (stream.get('width'), stream.get('height')) != (expected['width'], expected['height'])
            or stream.get('codec_name') != 'hevc'
            or len([s for s in info['streams'] if s.get('codec_type') == 'audio']) != len(expected['audio'])):
        raise FlowError(_t('Подготовленная версия не прошла проверку видео, звука или длительности; исходник сохранён'))
    if expected['hdr'] and (stream.get('color_primaries') != video_stream(source_info).get('color_primaries')
                            or stream.get('color_space') != video_stream(source_info).get('color_space')
                            or stream.get('color_transfer') != video_stream(source_info).get('color_transfer')
                            or '10' not in stream.get('pix_fmt', '')):
        raise FlowError(_t('HDR подготовленной версии не прошёл проверку; исходник сохранён'))
    return info


def encode(path, folder, info, key, guard, progress, reserve, language=''):
    """Atomic publication, bounded disk use, source-bound cache, and cancellation."""
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = {'source': fingerprint(path), 'profile': key, 'language': language, 'schema': 1}
    token = hashlib.sha256((str(path.resolve()) + key + language).encode()).hexdigest()[:24]
    output, receipt = folder / f'{token}.mp4', folder / f'{token}.json'
    with Lock(folder / f'{token}.lock', _t('Эта версия уже подготавливается')):
        if output.exists() and receipt.exists():
            try:
                data = json.loads(receipt.read_text())
                if data['stamp'] == stamp and data['output'] == fingerprint(output):
                    validate_copy(output, info, key, language)
                    return output
            except (ValueError, KeyError):
                pass
        partial = folder / f'{token}.partial.mp4'
        duration = float(info.get('format', {}).get('duration') or 0)
        if not math.isfinite(duration) or duration <= 0:
            raise FlowError(_t('Для подготовки версии нужна известная длительность видео'))
        s = settings(info, key, language)
        estimate = int(duration * (s['bitrate'] * 1.2 + len(s['audio']) * 256_000) / 8)
        if shutil.disk_usage(folder).free < reserve + estimate:
            raise WaitSpace(_t('Для выбранной версии не хватает места с учётом резерва. Исходник сохранён; освободите место или выберите внешний диск.'))
        def checked_guard():
            guard()
            if shutil.disk_usage(folder).free < reserve:
                raise WaitSpace(_t('Подготовка остановлена у резерва свободного места; исходник сохранён'))
        from fractions import Fraction
        try:
            stream = video_stream(info)
            fps = float(Fraction(stream.get('avg_frame_rate') or stream.get('r_frame_rate') or '0'))
        except (ValueError, ZeroDivisionError):
            fps = 0
        frames_seen = False
        def line(text):
            nonlocal frames_seen
            # Mux output time may be N/A or jump to a sparse subtitle cue.
            # Video frames keep advancing independently of those timestamps.
            if text.startswith('frame=') and fps > 0:
                try:
                    frames = int(text.split('=', 1)[1])
                    frames_seen = True
                    progress(min(.999, max(0, frames / fps / duration)))
                except ValueError:
                    pass
            elif text.startswith('out_time_us=') and not frames_seen:
                try:
                    progress(min(.999, max(0, int(text.split('=', 1)[1]) / 1_000_000 / duration)))
                except ValueError:
                    pass
        try:
            monitored(command(path, partial, info, key, language), checked_guard, line, timeout=7 * 86400)
            checked_guard()
            if fingerprint(path) != stamp['source']:
                raise FlowError(_t('Исходник изменился во время подготовки; версия не опубликована'))
            validate_copy(partial, info, key, language)
            partial.replace(output)
            data = {'stamp': stamp, 'output': fingerprint(output)}
            pending = receipt.with_suffix('.tmp')
            pending.write_text(json.dumps(data))
            pending.replace(receipt)
            return output
        finally:
            partial.unlink(missing_ok=True)
