"""Explicit cancellation with deferred cleanup. Only the worker unlinks owned parts."""
from __future__ import annotations

import json
import logging
import re
import shutil
import stat
import time
from pathlib import Path

from .config import HOME
from .db import ACTIVE
from .i18n import translate as _t
from .safety import FlowError, remote, require_volume, safe_relative, safe_staging


def request(conn, job):
    """Inside Database.control's write transaction, block further scheduling first."""
    if job['state'] in ('done', 'cancelled'):
        return False
    rows = [job]
    if job['kind'] != 'variant':
        rows.extend(r for r in conn.execute("SELECT * FROM jobs WHERE kind='variant' AND state NOT IN ('done','cancelled')")
                    if json.loads(r['options']).get('variant_parent') == job['id'])
    for row in rows:
        jid = row['id']
        conn.execute("INSERT OR IGNORE INTO removals VALUES(?)", (jid,))
        if row['state'] in ACTIVE:
            conn.execute("UPDATE jobs SET control='cancel',run_requested=0 WHERE id=?", (jid,))
        else:
            stopped(conn, jid)
    return True


def stopped(conn, jid):
    now = time.time()
    conn.execute("""UPDATE jobs SET state='cancelled',control='',error='',run_requested=0,
                    speed=0,eta=0,finished=? WHERE id=?""", (now, jid))
    conn.execute("INSERT INTO events(job_id,at,state,message) VALUES(?,?,?,?)",
                 (jid, now, 'cancelled', _t("Удалено из очереди")))


def fingerprint(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Not an exclusive file")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def stage_stamp(stage, jid):
    root = safe_staging(stage.parent)
    if (root.resolve() != HOME.resolve() / root.relative_to(HOME)
            or stage.name != jid or not stage.resolve().is_relative_to(HOME.resolve())
            or stage.is_symlink() or not stage.is_dir()):
        raise ValueError("Unsafe staging directory")
    info = stage.stat()
    return ["stage", info.st_dev, info.st_ino, getattr(info, "st_birthtime", None)]


def register_stage(db, jid, stage):
    with db.connect() as conn:
        conn.execute("INSERT OR IGNORE INTO job_parts VALUES(?,?,?)",
                     (jid, str(stage), json.dumps(stage_stamp(stage, jid))))


def remember(db, jid, paths):
    """Called after a writer closes, never derive deletion paths from imported metadata."""
    with db.connect() as conn:
        for path in paths:
            try:
                stamp = fingerprint(path)
            except (FileNotFoundError, ValueError):
                continue
            conn.execute("INSERT OR REPLACE INTO job_parts VALUES(?,?,?)",
                         (jid, str(path.absolute()), json.dumps(stamp)))


def torrent_parts(ex, client, tid, directory):
    """Only payloads absent at preflight, after a confirmed stop, never a completed download."""
    if remote(ex.job['dest']) or not ex.job['meta'].get('torrent_exclusive'):
        return
    info = client.info(tid)
    if (info['status'] != 0 or info['hashString'] != tid or info['percentDone'] >= 1
            or Path(info['downloadDir']) != directory):
        return
    paths = []
    chosen = ex.options.get('torrent_files')
    for index, entry in enumerate(info['files']):
        if chosen is not None and index not in chosen:
            continue
        if entry.get('bytesCompleted', 0) >= entry['length']:
            continue
        path = directory / safe_relative(entry['name'])
        if path.resolve().is_relative_to(directory.resolve()):
            paths.extend((path, path.with_name(path.name + '.part')))
    remember(ex.db, ex.job['id'], paths)


def detach(job):
    """Never start Transmission to clean a paused job. Never delegate file deletion."""
    from .torrent import Transmission

    tid = job['meta'].get('torrent_id')
    directory = job['meta'].get('torrent_directory')
    if not tid or not directory:
        return
    tr = Transmission()
    info = tr.call('torrent-get', {'ids': [tid], 'fields': ['hashString', 'downloadDir', 'status']})['torrents']
    if not info:
        return
    if len(info) != 1 or info[0]['hashString'] != tid or info[0]['downloadDir'] != directory:
        raise ValueError("Ownership changed")
    if info[0]['status'] != 0:
        tr.pause(tid)
        if tr.info(tid)['status'] != 0:
            raise FlowError(_t("Transmission не подтвердил остановку. Файлы сохранены."))
    tr.call('torrent-remove', {'ids': [tid], 'delete-local-data': False})


def cleanup(db, job):
    jid = job['id']
    if not re.fullmatch('[0-9a-f]{32}', jid):
        raise ValueError("Invalid job ID")
    if job['kind'] == 'torrent':
        detach(job)
    with db.connect() as conn:
        parts = conn.execute("SELECT path,stamp FROM job_parts WHERE job_id=?", (jid,)).fetchall()
    changed = False
    for name, stamp in parts:
        path = Path(name)
        expected = json.loads(stamp)
        try:
            if expected[0] == "stage":
                if stage_stamp(path, jid) != expected:
                    raise ValueError("Staging directory changed")
                for other in db.jobs():
                    if other['state'] in ('done', 'cancelled'):
                        continue
                    if other['options'].get('variant_parent') == jid or (
                            other['kind'] == 'upload' and Path(other['source']).expanduser().resolve().is_relative_to(path.resolve())):
                        raise ValueError("Source still needed")
                shutil.rmtree(path)
                continue
            require_volume(name)
            if fingerprint(path) != expected:
                changed = True
                continue
            path.unlink()
            if path.parent.parent.name == '.flow-download-' + jid:
                for parent in (path.parent, path.parent.parent):
                    try:
                        parent.rmdir()
                    except OSError:
                        pass  # Never remove unrelated contents.
        except FileNotFoundError:
            continue
    if changed:
        raise ValueError("File changed")


def drain(db, running):
    """Reconcile persisted requests after stop/restart. A completed transfer always wins."""
    with db.connect() as conn:
        pending = [r[0] for r in conn.execute("SELECT job_id FROM removals")]
    if not pending:
        return
    busy = set(running)
    for jid in running:
        job = db.get(jid)
        if job:
            busy.add(job['options'].get('variant_parent'))
    for jid in pending:
        if jid in busy:
            continue
        job = db.get(jid)
        message = ''
        if job and job['state'] != 'done':
            if job['state'] != 'cancelled':
                with db.connect() as conn:
                    stopped(conn, jid)
            try:
                cleanup(db, job)
            except (OSError, ValueError, KeyError, TypeError, FlowError) as exc:
                logging.warning("Partial cleanup skipped for %s (%s)", jid, type(exc).__name__)
                message = _t("Задание остановлено. Не все временные файлы удалось безопасно удалить.")
        with db.connect() as conn:
            if message:
                conn.execute("UPDATE jobs SET error=? WHERE id=?", (message, jid))
                conn.execute("INSERT INTO events(job_id,at,state,message) VALUES(?,?,?,?)",
                             (jid, time.time(), 'cancelled', message))
            conn.execute("DELETE FROM removals WHERE job_id=?", (jid,))
            if not message:
                conn.execute("DELETE FROM job_parts WHERE job_id=?", (jid,))
