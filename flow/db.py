from __future__ import annotations

import json
import sqlite3
import time
import uuid
import threading
from contextlib import contextmanager
from .config import HOME, init_paths

STATES = {
    "queued": "Ожидает",
    "analyzing": "Анализируется",
    "downloading": "Скачивается",
    "processing": "Обрабатывается",
    "uploading": "Загружается в облако",
    "verifying": "Проверяется",
    "done": "Завершено",
    "paused": "Приостановлено",
    "waiting_network": "Ожидает сеть / сервис",
    "waiting_disk": "Ожидает накопитель",
    "waiting_space": "Ожидает место",
    "error": "Ошибка",
    "cancelled": "Отменено",
    "seeding": "Раздаётся",
}
ACTIVE = ("analyzing", "downloading", "processing", "uploading", "verifying", "seeding")


class Database:
    _schemas = set()
    _schema_lock = threading.RLock()

    def __init__(self):
        init_paths()
        self.path = HOME / "flow.sqlite3"
        with self._schema_lock:
            if self.path in self._schemas:
                return
            with self.connect() as c:
                c.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, source TEXT NOT NULL, title TEXT NOT NULL,
                    dest TEXT NOT NULL, options TEXT NOT NULL, meta TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'queued', progress REAL DEFAULT 0, speed REAL DEFAULT 0,
                    eta REAL DEFAULT 0, error TEXT DEFAULT '', attempts INTEGER DEFAULT 0,
                    priority INTEGER DEFAULT 0, created REAL NOT NULL, finished REAL, next_try REAL DEFAULT 0,
                    group_id TEXT, output TEXT DEFAULT '', control TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, job_id TEXT, at REAL, state TEXT, message TEXT);
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS media (
                    key TEXT PRIMARY KEY, source_id TEXT, extractor TEXT, source TEXT, playlist_id TEXT,
                    title TEXT, dest TEXT NOT NULL, size INTEGER, hashes TEXT, metadata TEXT, verified REAL
                );
                CREATE TABLE IF NOT EXISTS playlists (source TEXT PRIMARY KEY, metadata TEXT, items TEXT, analyzed REAL);
                CREATE INDEX IF NOT EXISTS job_queue ON jobs(state, priority, created);
                CREATE INDEX IF NOT EXISTS media_id ON media(source_id, extractor);
                PRAGMA user_version=1;
                """)
                columns = {row[1] for row in c.execute("PRAGMA table_info(jobs)")}
                migrating = "bytes_total" not in columns
                for name in ("bytes_done", "bytes_total", "bytes_approx"):
                    if name not in columns:
                        c.execute(f"ALTER TABLE jobs ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0")
                if "progress_at" not in columns:
                    c.execute("ALTER TABLE jobs ADD COLUMN progress_at REAL NOT NULL DEFAULT 0")
                if migrating:
                    c.execute("""UPDATE jobs SET
                        bytes_done=(SELECT size FROM media WHERE media.dest=jobs.output),
                        bytes_total=(SELECT size FROM media WHERE media.dest=jobs.output)
                        WHERE state='done' AND EXISTS(SELECT 1 FROM media WHERE media.dest=jobs.output AND size>0)""")
                c.execute("PRAGMA user_version=3")
            self._schemas.add(self.path)
        self.path.chmod(0o600)

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.path, timeout=20)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=FULL")
        c.execute("PRAGMA busy_timeout=20000")
        try:
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    def setting(self, key, default=None):
        with self.connect() as c:
            r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else default

    def set_setting(self, key, value):
        with self.connect() as c:
            c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, json.dumps(value, ensure_ascii=False)))

    def add(self, kind, source, title, dest, options, meta=None, group_id=None):
        jid = uuid.uuid4().hex
        with self.connect() as c:
            c.execute(
                """INSERT INTO jobs(id,kind,source,title,dest,options,meta,created,group_id)
                         VALUES(?,?,?,?,?,?,?,?,?)""",
                (jid, kind, source, title, dest, json.dumps(options), json.dumps(meta or {}), time.time(), group_id),
            )
            c.execute(
                "INSERT INTO events(job_id,at,state,message) VALUES(?,?,?,?)", (jid, time.time(), "queued", "Добавлено")
            )
            if options.get("expected_bytes"):
                c.execute(
                    "UPDATE jobs SET bytes_total=?, bytes_approx=? WHERE id=?",
                    (int(options["expected_bytes"]), int((meta or {}).get("_size", {}).get("approximate", True)), jid),
                )
        return jid

    @staticmethod
    def decode(r):
        if r is None:
            return None
        d = dict(r)
        for k in ("options", "meta"):
            d[k] = json.loads(d[k])
        return d

    def jobs(self, history=False):
        with self.connect() as c:
            q = "SELECT * FROM jobs" + (" WHERE state IN ('done','cancelled')" if history else "")
            rows = c.execute(q + " ORDER BY priority DESC, created").fetchall()
        return [self.decode(r) for r in rows]

    def get(self, jid):
        with self.connect() as c:
            r = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        return self.decode(r)

    def job_events(self, ids):
        result = {jid: [] for jid in ids}
        with self.connect() as c:
            for offset in range(0, len(ids), 500):
                batch = ids[offset:offset + 500]
                rows = c.execute("SELECT job_id,at,state FROM events WHERE job_id IN ("
                                 + ",".join("?" for _ in batch) + ") ORDER BY at,id", batch).fetchall()
                for row in rows:
                    result[row["job_id"]].append(dict(row))
        return result

    def update(self, jid, **values):
        allowed = {
            "state",
            "progress",
            "speed",
            "eta",
            "error",
            "attempts",
            "priority",
            "finished",
            "next_try",
            "output",
            "control",
            "meta",
            "options",
            "bytes_done",
            "bytes_total",
            "bytes_approx",
            "progress_at",
        }
        if not values or not set(values) <= allowed:
            raise ValueError("Недопустимое поле задания")
        with self.connect() as c:
            previous = c.execute("SELECT state FROM jobs WHERE id=?", (jid,)).fetchone()
            c.execute(
                "UPDATE jobs SET " + ",".join(k + "=?" for k in values) + " WHERE id=?",
                [json.dumps(v) if k in ("meta", "options") else v for k, v in values.items()] + [jid],
            )
            if "state" in values and (previous is None or previous[0] != values["state"]):
                c.execute(
                    "INSERT INTO events(job_id,at,state,message) VALUES(?,?,?,?)",
                    (jid, time.time(), values["state"], values.get("error", "")),
                )

    def claim(self):
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            r = c.execute(
                "SELECT * FROM jobs WHERE state IN ('queued','waiting_network','waiting_disk','waiting_space') "
                "AND next_try<=? AND control='' ORDER BY priority DESC,created LIMIT 1",
                (time.time(),),
            ).fetchone()
            if r:
                c.execute("UPDATE jobs SET state='analyzing', attempts=attempts+1 WHERE id=?", (r["id"],))
        return self.get(r["id"]) if r else None

    def size_estimate(self, jid, info):
        """Merge a background estimate without overwriting live transfer bytes.

        Re-read under the write lock: the job may have started, finished, or
        acquired new metadata while the source was being queried.
        """
        from .sizes import positive

        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
            if row is None or row["state"] in ("done", "cancelled"):
                return
            meta, options = json.loads(row["meta"]), json.loads(row["options"])
            if positive(meta.get("_size", {}).get("bytes")):
                return
            info = {"bytes": positive(info.get("bytes")), "approximate": bool(info.get("approximate", True))}
            meta.update(_size=info, _size_checked=time.time())
            if info["bytes"]:
                options["expected_bytes"] = info["bytes"]
            c.execute("UPDATE jobs SET meta=?,options=? WHERE id=?", (json.dumps(meta), json.dumps(options), jid))
            if row["state"] not in ACTIVE and not row["bytes_done"] and not row["bytes_total"] and info["bytes"]:
                c.execute("UPDATE jobs SET bytes_total=?,bytes_approx=? WHERE id=?",
                          (info["bytes"], int(info["approximate"]), jid))

    def claim_next(self, parallelism=2, *, allow_serial=True):
        """Claim in queue order, keeping a failed/waiting serial item as a barrier.

        A retry delay must never turn into permission to download the next episode.
        Pausing or exhausting retries also keeps the barrier until resume or cancel.
        """
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            rows = c.execute(
                "SELECT * FROM jobs WHERE state NOT IN ('done','cancelled','seeding') ORDER BY priority DESC,created"
            ).fetchall()
            rows = [
                r
                for r in rows
                if not (
                    r["state"] == "paused"
                    and r["kind"] == "torrent"
                    and json.loads(r["meta"]).get("torrent_download_complete")
                )
            ]
            active = [r for r in rows if r["state"] in ACTIVE]
            if any(json.loads(r["options"]).get("mode", "safe") != "fast" for r in active):
                return None
            if len(active) >= parallelism:
                return None
            head = next((r for r in rows if r["state"] not in ACTIVE), None)
            if not head or head["control"] or head["next_try"] > time.time():
                return None
            if head["state"] not in ("queued", "waiting_network", "waiting_disk", "waiting_space"):
                return None
            if json.loads(head["options"]).get("mode", "safe") != "fast" and (active or not allow_serial):
                return None
            c.execute("UPDATE jobs SET state='analyzing', attempts=attempts+1 WHERE id=?", (head["id"],))
            jid = head["id"]
        return self.get(jid)

    def control(self, jid, action):
        job = self.get(jid)
        if not job:
            raise ValueError("Задание не найдено")
        if action == "resume":
            if job["state"] in ACTIVE:
                return
            self.update(jid, state="queued", control="", error="", next_try=0, attempts=0)
        elif action in ("pause", "cancel"):
            if job["state"] in ("done", "cancelled"):
                return
            if job["state"] in ACTIVE:
                self.update(jid, control=action)
            else:
                self.update(jid, state="paused" if action == "pause" else "cancelled", control="")
        elif action == "up":
            self.update(jid, priority=job["priority"] + 1)
        elif action == "forget":
            if job["state"] not in ("done", "cancelled", "error", "paused"):
                raise ValueError("Сначала остановите задание")
            with self.connect() as c:
                c.execute("DELETE FROM jobs WHERE id=?", (jid,))
                c.execute("DELETE FROM events WHERE job_id=?", (jid,))

    def events(self, jid):
        with self.connect() as c:
            return [dict(r) for r in c.execute("SELECT * FROM events WHERE job_id=? ORDER BY at", (jid,))]

    def record(self, meta, dest, size, hashes):
        with self.connect() as c:
            c.execute(
                "INSERT OR REPLACE INTO media VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    dest,
                    str(meta.get("id", "")),
                    meta.get("extractor_key", ""),
                    meta.get("webpage_url", ""),
                    str(meta.get("playlist_id", "")),
                    meta.get("title", ""),
                    dest,
                    size,
                    json.dumps(hashes),
                    json.dumps(meta),
                    time.time(),
                ),
            )

    def media(self):
        with self.connect() as c:
            return [dict(r) for r in c.execute("SELECT * FROM media ORDER BY verified DESC")]

    def remember_playlist(self, source, meta, items):
        with self.connect() as c:
            c.execute(
                "INSERT OR REPLACE INTO playlists VALUES(?,?,?,?)",
                (source, json.dumps(meta), json.dumps(items), time.time()),
            )

    def playlists(self):
        with self.connect() as c:
            return [dict(r) for r in c.execute("SELECT * FROM playlists ORDER BY analyzed DESC")]
