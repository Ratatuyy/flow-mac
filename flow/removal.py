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


def stopped_torrent(client, tid, directory):
    # torrent-stop acknowledges the request before the disk cache is flushed.
    for _ in range(51):
        info = client.info(tid)
        if info['hashString'] != tid or Path(info['downloadDir']) != Path(directory):
            raise ValueError("Ownership changed")
        if info['status'] == 0:
            return info
        time.sleep(.1)
    raise FlowError(_t("Transmission не подтвердил остановку. Файлы сохранены."))


def folder_stamp(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("Directory changed")
    return ["empty", info.st_dev, info.st_ino, getattr(info, "st_birthtime", None)]


def torrent_parts(ex, client, tid, directory):
    """Inventory only this unfinished torrent, after the writer has closed its files."""
    info = stopped_torrent(client, tid, directory)
    jid = ex.job['id']
    if info['percentDone'] >= 1 or not ex.job['meta'].get('torrent_exclusive'):
        return
    if remote(ex.job['dest']):
        ex.db.update_meta(jid, incomplete_torrent_inventory=False)
        return
    # A writer can stop because the selected volume went away. Never adopt a
    # same-named disk's files just because they match Transmission's listing.
    require_volume(str(directory), ex.options.get('volume'))
    paths = []
    chosen = ex.options.get('torrent_files')
    root = directory.resolve()
    for index, entry in enumerate(info['files']):
        path = directory / safe_relative(entry['name'])
        if path.parent.resolve() != root / path.parent.relative_to(directory):
            raise ValueError("Torrent folder changed")
        partial = path.with_name(path.name + '.part')
        # A boundary piece can spill into an unselected file's .part.
        selected = chosen is None or index in chosen
        completed = entry.get("bytesCompleted", 0)
        if (selected or completed) and partial.is_file() and not partial.is_symlink():
            if partial.stat().st_size <= entry['length']:
                paths.append(partial)
        elif selected and (completed or not entry['length']) and path.is_file() and not path.is_symlink():
            # Transmission can finish an individual file or preallocate its entire
            # length while most of the multi-file job is still missing.
            if path.stat().st_size in (completed, entry['length']):
                paths.append(path)
    remember(ex.db, jid, paths)
    with ex.db.connect() as conn:
        for name in ex.job['meta'].get('torrent_new_folders', []):
            folder = directory / safe_relative(name)
            if folder != directory and folder.is_dir() and folder.resolve() == root / name:
                conn.execute("INSERT OR REPLACE INTO job_parts VALUES(?,?,?)",
                             (jid, str(folder), json.dumps(folder_stamp(folder))))
    ex.db.update_meta(jid, incomplete_torrent_inventory=False)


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
        stopped_torrent(tr, tid, directory)
    tr.call('torrent-remove', {'ids': [tid], 'delete-local-data': False})


def cleanup(db, job):
    jid = job['id']
    if not re.fullmatch('[0-9a-f]{32}', jid):
        raise ValueError("Invalid job ID")
    if job['kind'] == 'torrent':
        try:
            detach(job)
        except FlowError:
            # A paused download may outlive its daemon. Never restart it to delete
            # files. Only trust an inventory made after a confirmed stop and hold
            # the supervisor lock to keep another writer out. Report leftover RPC state.
            if job['meta'].get('incomplete_torrent_inventory') is False:
                from .safety import Lock
                with Lock(HOME / "torrent-supervisor.lock"):
                    cleanup_parts(db, job)
            raise
    cleanup_parts(db, job)


def _check_part_volume(job, path):
    # Session state may be internal even when the output is on another drive.
    for key in ('volume', 'variants_local_volume'):
        volume = job['options'].get(key)
        if volume and path.is_relative_to(volume['mount']):
            require_volume(str(path), volume)
            return
    require_volume(str(path))


def cleanup_parts(db, job):
    jid = job['id']
    with db.connect() as conn:
        parts = conn.execute("SELECT path,stamp FROM job_parts WHERE job_id=?", (jid,)).fetchall()
    changed = bool(job['meta'].get('incomplete_torrent_inventory'))
    folders = []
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
            _check_part_volume(job, path)
            if expected[0] == "empty":
                folders.append((path, expected))
                continue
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
        except (OSError, FlowError, ValueError):
            changed = True  # Keep working through independent parts.
    for path, expected in sorted(folders, key=lambda item: len(item[0].parts), reverse=True):
        try:
            _check_part_volume(job, path)
            if folder_stamp(path) == expected:
                path.rmdir()  # Never recurse into a torrent's destination.
        except OSError:
            pass  # Not empty, missing, or no longer accessible.
        except (FlowError, ValueError):
            changed = True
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
