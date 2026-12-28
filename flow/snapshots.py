"""Private, standalone SQLite snapshots. No raw reads of a live SQLite file."""
from contextlib import closing, contextmanager, suppress
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile
import threading
import time

DB = "flow.sqlite3"
PENDING = "restore.pending"
NAME = re.compile(r"flow-(\d{19})-([0-9a-f]{64})\.sqlite3")
INTERVAL = 4 * 3600
_guard = threading.Lock()
_next = {False: 0., True: 0.}


def regular(path):
    st = path.lstat()
    return stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1


def private(folder):
    folder.mkdir(mode=0o700, exist_ok=True)
    st = folder.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise PermissionError("Unsafe profile folder")
    return folder


@contextmanager
def lock(path, *, exclusive=False):
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+b") as handle:
        if not regular(path):
            raise PermissionError("Unsafe profile lock")
        fcntl.flock(handle, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        yield


@contextmanager
def access(base):
    # Every connection, including language detection and installation, holds
    # a shared lease until close. Only the recovery screen may swap a database.
    with lock(base / "database.lock"):
        if os.path.lexists(base / PENDING):
            raise InterruptedRestore()
        yield


class InterruptedRestore(sqlite3.DatabaseError):
    pass


class Damaged(sqlite3.DatabaseError):
    pass


def damaged(error):
    return isinstance(error, Damaged) or getattr(error, "sqlite_errorcode", 0) & 255 in (
        sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def readonly(path, *, immutable=False):
    query = "?mode=ro" + ("&immutable=1" if immutable else "")
    return closing(sqlite3.connect(path.absolute().as_uri() + query, uri=True, timeout=2))


def validate(conn):
    if conn.execute("PRAGMA integrity_check(1)").fetchone() != ("ok",):
        raise Damaged()
    if conn.execute("PRAGMA user_version").fetchone()[0] != 5:
        raise Damaged()
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"jobs", "settings", "events", "removals", "media", "job_parts", "queue_members",
            "playlists", "transfer_samples"} <= tables:
        raise Damaged()
    for key, value in conn.execute("SELECT key, value FROM settings"):
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            raise Damaged() from None
        if key == "config" and not isinstance(parsed, dict):
            raise Damaged()
    if conn.execute("""SELECT 1 FROM jobs WHERE NOT json_valid(meta) OR NOT json_valid(options)
                        OR json_type(meta) != 'object' OR json_type(options) != 'object' LIMIT 1""").fetchone():
        raise Damaged()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sync(path):
    with path.open("rb") as stream:
        os.fsync(stream)


def copies(base):
    folder = base / "backups"
    if not folder.exists() or folder.is_symlink():
        return []
    return sorted((p for p in folder.iterdir() if NAME.fullmatch(p.name) and regular(p)), reverse=True)


def verified(path):
    match = NAME.fullmatch(path.name)
    if not match or not regular(path) or digest(path) != match[2]:
        return False
    with readonly(path, immutable=True) as conn:
        validate(conn)
    return True


def newest(base):
    for path in copies(base):
        with suppress(sqlite3.Error, OSError):
            if verified(path):
                return path


def copy_database(source, target):
    # The online backup API includes committed WAL frames. Yield between
    # batches and abandon a busy backup rather than holding up downloads.
    deadline = time.monotonic() + 60

    def progress(status, remaining, total):
        if time.monotonic() > deadline:
            raise TimeoutError("Snapshot busy")

    with readonly(source) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst, pages=128, progress=progress, sleep=.04)
        if dst.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
            raise sqlite3.DatabaseError("Snapshot journal")
    target.chmod(0o600)


def check_presence(base):
    path = base / DB
    for suffix in ("", "-wal", "-shm", "-journal"):
        item = base / (DB + suffix)
        if item.is_symlink():
            raise PermissionError("Unexpected database link")
    if os.path.lexists(path) and not regular(path):
        raise PermissionError("Unexpected database path")
    if not path.exists() or not path.stat().st_size:
        # Never silently create an empty profile on top of a lost main file.
        if copies(base) or any((base / (DB + s)).exists() for s in ("-wal", "-journal")):
            raise Damaged()


def snapshot(base, *, interval=INTERVAL):
    source = base / DB
    with lock(base / "snapshot.lock", exclusive=True), access(base):
        if not source.exists() or not regular(source) or not source.stat().st_size:
            return
        folder = private(base / "backups")
        old = copies(base)
        if old and interval and 0 <= time.time() - old[0].stat().st_mtime < interval:
            return
        if shutil.disk_usage(base).free < source.stat().st_size * 2 + 256 * 1024**2:
            raise OSError("Insufficient space for backup")
        if interval:
            with readonly(source) as src:
                if not src.execute("""SELECT 1 FROM jobs UNION ALL
                       SELECT 1 FROM settings WHERE key IN ('config','setup_done','setup_deferred') LIMIT 1""").fetchone():
                    return
        with tempfile.TemporaryDirectory(dir=folder) as directory:
            tmp = Path(directory) / DB
            copy_database(source, tmp)
            with readonly(tmp, immutable=True) as conn:
                validate(conn)
            sync(tmp)
            result = folder / f"flow-{time.time_ns()}-{digest(tmp)}.sqlite3"
            tmp.rename(result)
        # Three recent checkpoints plus one per day for three earlier days.
        days = {int(time.time() // 86400)}
        for i, path in enumerate(old):
            day = int(path.stat().st_mtime // 86400)
            if i < 2 or (day not in days and len(days) < 4):
                days.add(day)
            else:
                path.unlink()
        return result


def best_effort(base, interval=INTERVAL):
    try:
        return snapshot(base, interval=interval)
    except (sqlite3.Error, OSError):
        # Never evict a healthy backup on a failed run or abort a transfer.
        return None


def schedule(base, *, important=False):
    """Coalesce frequent worker writes. One writer across menu, CLI and worker."""
    if time.monotonic() < _next[important]:
        return
    with _guard:
        if time.monotonic() < _next[important]:
            return
        _next[important] = time.monotonic() + 60
        from .services import owns_services
        if owns_services():
            with suppress(RuntimeError):
                threading.Thread(target=best_effort, args=(base, 900 if important else INTERVAL),
                                 name="Flow backup", daemon=True).start()
