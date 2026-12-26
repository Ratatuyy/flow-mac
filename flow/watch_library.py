"""Library data for Watch. Local paths never enter the web player or change its cloud root."""
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import time

from .config import config, tool
from .db import Database
from .i18n import translate as _t
from .safety import FlowError, join, remote, require_volume, safe_relative
from .variants import VIDEO_SUFFIXES

AUDIO = {'.mp3', '.m4a', '.flac', '.opus', '.ogg', '.wav', '.aac', '.aiff'}
VIDEO = VIDEO_SUFFIXES | {'.mpeg', '.mpg'}


def media_kind(entry):
    if entry['IsDir']:
        return 'folder'
    suffix = PurePosixPath(entry['Name']).suffix.lower()
    if suffix in AUDIO:
        return 'audio'
    return 'video' if suffix in VIDEO else 'file'


def with_info(folder, entries):
    """Read all cached durations with one connection, even in very large directories."""
    keys = {'watch-info:' + join(folder, e['Path']): e for e in entries
            if media_kind(e) in ('video', 'audio')}
    info = {}
    if keys:
        names = list(keys)
        with Database().connect() as db:
            for start in range(0, len(names), 400):
                batch = names[start:start+400]
                sql = 'SELECT key,value FROM settings WHERE key IN (' + ','.join('?' * len(batch)) + ')'
                for key, raw in db.execute(sql, batch):
                    value = json.loads(raw)
                    item = keys[key]
                    if (value.get('size') == item.get('Size', 0)
                            and value.get('mtime') == item.get('mtime')):
                        info[item['Path']] = value
    return [{**e, 'Info': info.get(e['Path'], {})} for e in entries]


class FolderCache:
    """Small, process-only snapshot of recent Drive directories. No media or positions."""
    def __init__(self):
        self.rows = {}

    def get(self, root, path):
        row = self.rows.get((root, path))
        if row and time.monotonic() - row[0] < 120:
            return row[1]
        return None

    def put(self, root, path, entries):
        self.rows.pop((root, path), None)
        if len(entries) <= 2000:
            self.rows[root, path] = (time.monotonic(), entries)
        while len(self.rows) > 24 or sum(len(row[1]) for row in self.rows.values()) > 6000:
            self.rows.pop(next(iter(self.rows)))


def download_root():
    folder = config()['destination']
    return folder if not remote(folder) else str(Path.home() / 'Downloads')


def local_item(root, rel):
    base = Path(root)
    if not base.is_absolute() or not base.is_dir():
        raise FlowError(_t('Выбранная папка недоступна. Проверьте подключение накопителя.'))
    require_volume(root)
    item = base / safe_relative(rel)
    if item.resolve(strict=True) != item:
        raise FlowError(_t('Недопустимый путь'))
    return item


def local_entries(root, rel):
    folder = local_item(root, rel)
    entries = []
    with os.scandir(folder) as children:
        for child in children:
            if child.name.startswith('.') or '\\' in child.name:
                continue
            try:
                attrs = child.stat(follow_symlinks=False)
            except (FileNotFoundError, PermissionError):
                continue
            directory = stat.S_ISDIR(attrs.st_mode)
            if directory or stat.S_ISREG(attrs.st_mode):
                entries.append(dict(Path=child.name, Name=child.name, IsDir=directory,
                                    Size=0 if directory else attrs.st_size, mtime=attrs.st_mtime_ns))
    return with_info(str(folder), entries)


def local_info(root, entry):
    """Probe only a selected file, never a whole disk or a URL referenced by a playlist."""
    from .watch_catalog import remember
    item = local_item(root, entry['rel'])
    if not item.is_file() or media_kind(entry) not in ('video', 'audio'):
        return {}
    output = subprocess.run([tool('ffprobe'), '-v', 'error', '-protocol_whitelist', 'file',
                             '-show_streams', '-show_format', '-of', 'json', str(item)],
                            capture_output=True, timeout=12, check=True)
    return remember(str(item), entry['Size'], json.loads(output.stdout), mtime=entry['mtime']) or {}
