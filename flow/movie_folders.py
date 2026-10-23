"""Shared naming for originals and their viewing copies; no fuzzy movie matching."""
from pathlib import PurePosixPath
import re

from .safety import filename, join, remote
from .variants import VIDEO_SUFFIXES


def movie_name(name):
    stem = PurePosixPath(name).stem if PurePosixPath(name).suffix.lower() in VIDEO_SUFFIXES else name
    stem = re.sub(r'^\[(?:4K|2K|Full HD|720p|\d+x\d+)[^\]]*\]\s*', '', stem, flags=re.I)
    year = re.search(r'(?<!\d)((?:19|20)\d{2})(?!\d)', stem)
    if year:
        title = re.sub(r'[ ._\-(\[]+$', '', stem[:year.start()])
        return filename(re.sub(r'[._]+', ' ', title).strip() + ' (' + year[1] + ')')
    # Without a year, retain the whole title rather than guessing where it ends.
    return filename(re.sub(r'[._]+', ' ', stem))


def grouped_target(target, options, meta=None):
    if not options.get('movie_folders') or not remote(target):
        return target
    meta = meta or {}
    from .catalog import episode
    ep = episode(meta, options)
    name = target.rsplit('/', 1)[-1].split(':')[-1]
    if (PurePosixPath(name).suffix.lower() not in VIDEO_SUFFIXES
            or re.search(r'\bS\d{1,2}E\d{1,3}\b', name, re.I)
            or (ep.get('series') and ep.get('season'))):
        return target
    base = target.rsplit('/', 1)[0] if '/' in target else target.split(':', 1)[0] + ':'
    folder = movie_name(meta.get("title") or name)
    leaf = base.split(':', 1)[-1].rsplit('/', 1)[-1]
    if leaf.casefold() == folder.casefold() or movie_name(leaf + '.mkv').casefold() == folder.casefold():
        return target
    return join(join(base, folder), name)
