from __future__ import annotations

import json
import sqlite3
import time
import uuid
import threading
from contextlib import closing, contextmanager
from . import snapshots
from .config import HOME, init_paths
from .i18n import translate as _t

STATES = {
    "queued": _t("Ожидает"),
    "analyzing": _t("Анализируется"),
    "downloading": _t("Скачивается"),
    "processing": _t("Обрабатывается"),
    "uploading": _t("Загружается в облако"),
    "verifying": _t("Проверяется"),
    "done": _t("Завершено"),
    "paused": _t("Приостановлено"),
    "waiting_network": _t("Ожидает сеть / сервис"),
    "waiting_disk": _t("Ожидает накопитель"),
    "waiting_space": _t("Ожидает место"),
    "error": _t("Ошибка"),
    "cancelled": _t("Отменено"),
    "seeding": _t("Раздаётся"),
}
ACTIVE = ("analyzing", "downloading", "processing", "uploading", "verifying", "seeding")


class Database:
    _schemas = set()
    _schema_lock = threading.RLock()

    def __init__(self):
        init_paths()
        self.path = HOME / snapshots.DB
        with self._schema_lock:
            if self.path in self._schemas:
                return
            with self.connect(initial=True) as c:
                c.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, source TEXT NOT NULL, title TEXT NOT NULL,
                    dest TEXT NOT NULL, options TEXT NOT NULL, meta TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'queued', progress REAL DEFAULT 0, speed REAL DEFAULT 0,
                    eta REAL DEFAULT 0, error TEXT DEFAULT '', attempts INTEGER DEFAULT 0,
                    priority INTEGER DEFAULT 0, created REAL NOT NULL, finished REAL, next_try REAL DEFAULT 0,
                    group_id TEXT, output TEXT DEFAULT '', control TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS removals (job_id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS job_parts (job_id TEXT, path TEXT, stamp TEXT,
                                                     PRIMARY KEY(job_id, path));
                CREATE TABLE IF NOT EXISTS queue_members (job_id TEXT PRIMARY KEY, batch TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, job_id TEXT, at REAL, state TEXT, message TEXT);
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS media (
                    key TEXT PRIMARY KEY, source_id TEXT, extractor TEXT, source TEXT, playlist_id TEXT,
                    title TEXT, dest TEXT NOT NULL, size INTEGER, hashes TEXT, metadata TEXT, verified REAL
                );
                CREATE TABLE IF NOT EXISTS youtube_views (video TEXT PRIMARY KEY, details TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS playlists (source TEXT PRIMARY KEY, metadata TEXT, items TEXT, analyzed REAL);
                CREATE INDEX IF NOT EXISTS job_queue ON jobs(state, priority, created);
                CREATE INDEX IF NOT EXISTS media_id ON media(source_id, extractor);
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
                if "run_requested" not in columns:
                    c.execute("ALTER TABLE jobs ADD COLUMN run_requested INTEGER NOT NULL DEFAULT 0")
                from .history import install_history
                install_history(c)
                if c.execute("INSERT OR IGNORE INTO settings VALUES ('torrent_downloads_restored', 'true')").rowcount:
                    c.execute("""UPDATE jobs SET state='paused', control='', run_requested=0, speed=0, eta=0
                                 WHERE kind='torrent' AND state NOT IN ('done','cancelled','paused','error')""")
                if c.execute("PRAGMA user_version").fetchone()[0] != 5:
                    c.execute("PRAGMA user_version=5")
            self._schemas.add(self.path)
        self.path.chmod(0o600)

    @contextmanager
    def connect(self, *, initial=False):
        base = self.path.parent
        with snapshots.access(base):
            if initial:
                snapshots.check_presence(base)
            uri = self.path.absolute().as_uri() + ("?mode=rwc" if initial else "?mode=rw")
            with closing(sqlite3.connect(uri, uri=True, timeout=20)) as c:
                c.row_factory = sqlite3.Row
                if initial and c.execute("PRAGMA user_version").fetchone()[0] > 5:
                    raise sqlite3.DatabaseError("Newer Flow schema")
                if initial:
                    c.execute("PRAGMA journal_mode=WAL")
                c.execute("PRAGMA synchronous=FULL")
                c.execute("PRAGMA checkpoint_fullfsync=ON")
                with c:
                    yield c
                changed = c.total_changes
        if changed and not initial:
            snapshots.schedule(base)

    def setting(self, key, default=None):
        with self.connect() as c:
            r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else default

    def set_setting(self, key, value):
        with self.connect() as c:
            c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, json.dumps(value, ensure_ascii=False)))
        if key in ("config", "setup_done"):
            snapshots.schedule(self.path.parent, important=True)

    def add(self, kind, source, title, dest, options, meta=None, group_id=None):
        jid = uuid.uuid4().hex
        with self.connect() as c:
            # A batch lives until the last job finishes, including separate additions,
            # pauses and restarts. Do not conflate it with playlist scheduling groups.
            c.execute("BEGIN IMMEDIATE")
            batch = c.execute("""SELECT batch FROM queue_members JOIN jobs ON job_id=jobs.id
                                 WHERE state NOT IN ('done','cancelled','seeding') LIMIT 1""").fetchone()
            if not batch:
                c.execute("""INSERT OR IGNORE INTO queue_members SELECT id, ? FROM jobs
                             WHERE state NOT IN ('done','cancelled','seeding')""", (jid,))
            c.execute("INSERT INTO queue_members VALUES(?,?)", (jid, batch[0] if batch else jid))
            c.execute(
                """INSERT INTO jobs(id,kind,source,title,dest,options,meta,created,group_id)
                         VALUES(?,?,?,?,?,?,?,?,?)""",
                (jid, kind, source, title, dest, json.dumps(options), json.dumps(meta or {}), time.time(), group_id),
            )
            c.execute(
                "INSERT INTO events(job_id,at,state,message) VALUES(?,?,?,?)", (jid, time.time(), "queued", _t("Добавлено"))
            )
            if options.get("expected_bytes"):
                c.execute(
                    "UPDATE jobs SET bytes_total=?, bytes_approx=? WHERE id=?",
                    (int(options["expected_bytes"]), int((meta or {}).get("_size", {}).get("approximate", True)), jid),
                )
            from .variant_jobs import create_children
            create_children(c, c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone())
        snapshots.schedule(self.path.parent, important=True)
        return jid

    def expand_versions(self, jid):
        """Idempotent migration of a quiescent existing family; no transfer state changes."""
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
            if not row:
                raise ValueError(_t("Задание не найдено"))
            if row["state"] in ACTIVE:
                raise ValueError(_t("Для разделения версий сначала приостановите задание"))
            options = {**json.loads(row["options"]), "split_variants": True}
            c.execute("UPDATE jobs SET options=? WHERE id=?", (json.dumps(options), jid))
            from .variant_jobs import create_children
            create_children(c, c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone())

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
            q = "SELECT jobs.*, batch FROM jobs LEFT JOIN queue_members ON jobs.id=job_id" + (" WHERE state IN ('done','cancelled')" if history else "")
            rows = c.execute(q).fetchall()
        from .variant_jobs import ordered
        return ordered([self.decode(r) for r in rows])

    def get(self, jid):
        with self.connect() as c:
            r = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        return self.decode(r)

    def job_control(self, jid):
        with self.connect() as c:
            row = c.execute("SELECT control FROM jobs WHERE id=?", (jid,)).fetchone()
        return row[0] if row is not None else None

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

    def update(self, jid, *, torrent_stats=None, **values):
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
            "run_requested",
        }
        if not values or not set(values) <= allowed or (torrent_stats is not None and "meta" in values):
            raise ValueError(_t("Недопустимое поле задания"))
        updates = [k + "=?" for k in values]
        params = [json.dumps(v) if k in ("meta", "options") else v for k, v in values.items()]
        if torrent_stats is not None:
            # Publish the same observation as the progress timestamp without
            # overwriting other metadata that changed during the RPC.
            updates.append("meta=json_set(meta,'$.torrent_stats',json(?))")
            params.append(json.dumps(torrent_stats))
        with self.connect() as c:
            previous = c.execute("SELECT state FROM jobs WHERE id=?", (jid,)).fetchone()
            c.execute("UPDATE jobs SET " + ",".join(updates) + " WHERE id=?", [*params, jid])
            if values.get("state") == "done":
                c.execute("DELETE FROM job_parts WHERE job_id=?", (jid,))
            if "state" in values and (previous is None or previous[0] != values["state"]):
                c.execute(
                    "INSERT INTO events(job_id,at,state,message) VALUES(?,?,?,?)",
                    (jid, time.time(), values["state"], values.get("error", "")),
                )

    def update_meta(self, jid, **values):
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT meta FROM jobs WHERE id=?", (jid,)).fetchone()
            if row:
                meta = json.loads(row[0])
                meta.update(values)
                c.execute("UPDATE jobs SET meta=? WHERE id=?", (json.dumps(meta), jid))

    def interrupted(self, jid, *, updating=False, recovering=False):
        """Return the same job to its lane. A simultaneous user command wins."""
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT kind,state,control FROM jobs WHERE id=?", (jid,)).fetchone()
            if not row or row["state"] not in ACTIVE:
                return
            state = "queued"
            if row["control"] == "cancel":
                state = "cancelled"
            elif row["control"] == "pause" or row["state"] == "seeding" or (
                    row["kind"] == "torrent" and not (updating or recovering)):
                state = "paused"
            c.execute("UPDATE jobs SET state=?,control='',speed=0,eta=0 WHERE id=?", (state, jid))
            c.execute("INSERT INTO events(job_id,at,state,message) VALUES(?,?,?,?)", (jid, time.time(), state, ""))

    def recheck_workspace(self):
        """Bring the next check forward without changing queue order or user controls."""
        from .safety import LEGACY_WORKSPACE_ERRORS

        with self.connect() as c:
            return c.execute("""UPDATE jobs SET next_try=0
                                WHERE state='waiting_space' AND control=''
                                  AND (json_extract(meta, '$.workspace_limit') > 0 OR error IN (?,?))""",
                             LEGACY_WORKSPACE_ERRORS).rowcount

    def fail_attempt(self, jid, state, message, next_try, retry, *, workspace_limit=None):
        """Do not strand a pause/cancel that raced with the last I/O failure."""
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT state, control, meta FROM jobs WHERE id=?", (jid,)).fetchone()
            if not row or row['state'] not in ACTIVE:
                return False
            if row['control'] in ('pause', 'cancel'):
                state = 'paused' if row['control'] == 'pause' else 'cancelled'
                message, next_try = '', 0
            meta = json.loads(row['meta'])
            meta['network_retry'] = retry
            meta.pop("workspace_limit", None)
            if state == "waiting_space" and workspace_limit:
                meta["workspace_limit"] = workspace_limit
                # Cover an edit while this attempt was still running, before
                # recheck_workspace could see the waiting row.
                saved = c.execute("SELECT value FROM settings WHERE key='config'").fetchone()
                limit = float(json.loads(saved[0]).get("temp_limit_gib", 0)) if saved else 0
                if not limit or limit > workspace_limit:
                    next_try = 0
            c.execute("UPDATE jobs SET state=?, error=?, next_try=?, speed=0, eta=0, control='', meta=? WHERE id=?",
                      (state, message, next_try, json.dumps(meta), jid))
            c.execute("INSERT INTO events(job_id,at,state,message) VALUES(?,?,?,?)", (jid, time.time(), state, message))
            return not row['control']

    def claim(self):
        from .variant_jobs import ordered, dependency_ready
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            rows = ordered(c.execute("SELECT * FROM jobs").fetchall())
            by_id = {r["id"]: r for r in rows}
            r = next((r for r in rows if r["state"] in ("queued", "waiting_network", "waiting_disk", "waiting_space")
                      and r["next_try"] <= time.time() and not r["control"] and dependency_ready(r, by_id)), None)
            if r:
                self._claim(c, r["id"])
        return self.get(r["id"]) if r else None

    @staticmethod
    def _claim(c, jid):
        c.execute("""UPDATE jobs SET state='analyzing', attempts=attempts+1,
                     meta=CASE WHEN instr(meta, '"workspace_limit"') THEN json_remove(meta,'$.workspace_limit')
                               ELSE meta END WHERE id=?""", (jid,))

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
        """One automatic serial lane, plus explicitly requested independent jobs."""
        parallelism = max(1, min(4, int(parallelism)))
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            from .variant_jobs import ordered, dependency_ready
            all_rows = ordered(c.execute("SELECT * FROM jobs").fetchall())
            by_id = {r["id"]: r for r in all_rows}
            rows = [r for r in all_rows if r["state"] not in ('done', 'cancelled', 'seeding')]
            active = [r for r in rows if r["state"] in ACTIVE]
            if len(active) >= parallelism:
                return None
            runnable = ("queued", "waiting_network", "waiting_disk", "waiting_space")
            now = time.time()
            requested = [r for r in rows if r["run_requested"] and r["state"] in runnable
                         and not r["control"] and r["next_try"] <= now and dependency_ready(r, by_id)]
            head = requested[0] if requested else None
            if head is None:
                if not allow_serial or any(not r["run_requested"] and
                        json.loads(r["options"]).get("mode", "safe") != "fast" for r in active):
                    return None
                # An intentional pause affects only that file. Failures/retry
                # delays still preserve the order of the automatic serial lane.
                head = next((r for r in rows if r["state"] not in (*ACTIVE, "paused")
                             and not r["run_requested"] and dependency_ready(r, by_id)), None)
                if not head or head["control"] or head["next_try"] > now or head["state"] not in runnable:
                    return None
                if json.loads(head["options"]).get("mode", "safe") != "fast" and any(
                        not r["run_requested"] for r in active):
                    return None
            self._claim(c, head["id"])
            jid = head["id"]
        return self.get(jid)

    def control(self, jid, action, *, guard=None):
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            job = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
            if not job:
                raise ValueError(_t("Задание не найдено"))
            if guard is not None and not guard(self.decode(job)):
                return False
            if action == "remove":
                from .removal import request
                return request(c, job)
            if c.execute("SELECT 1 FROM removals WHERE job_id=?", (jid,)).fetchone():
                return False
            values = {}
            if action == "resume":
                if job["state"] in (*ACTIVE, "done", "cancelled"):
                    return
                values = dict(state="queued", control="", error="", next_try=0, attempts=0, run_requested=1)
            elif action == "queue":
                if job["state"] in (*ACTIVE, "done", "cancelled"):
                    return
                options = {**json.loads(job["options"]), "mode": "safe"}
                values = dict(state="queued", control="", error="", next_try=0, attempts=0,
                              run_requested=0, options=json.dumps(options))
                # Running manual starts become a serial scheduling barrier.
                # Only their scheduling flag changes: never pause, restart,
                # reset progress, or replace options of an active transfer.
                c.execute("UPDATE jobs SET run_requested=0 WHERE state IN "
                          "('analyzing','downloading','processing','uploading','verifying')")
            elif action in ("pause", "cancel"):
                if job["state"] in ("done", "cancelled"):
                    return
                values = dict(run_requested=0)
                if job["state"] in ACTIVE:
                    values["control"] = action
                else:
                    values.update(state="paused" if action == "pause" else "cancelled", control="")
            elif action == "up":
                values["priority"] = job["priority"] + 1
            elif action == "forget":
                dependent = c.execute("SELECT state,options FROM jobs WHERE kind='variant'").fetchall()
                if any(json.loads(r['options']).get('variant_parent') == jid and r['state'] not in ('done','cancelled') for r in dependent):
                    raise ValueError(_t("Сначала завершите зависимые версии: им нужен исходник этого задания"))
                pid = json.loads(job['options']).get('variant_parent', jid)
                parent = c.execute("SELECT * FROM jobs WHERE id=?", (pid,)).fetchone()
                siblings = [r for r in dependent if json.loads(r['options']).get('variant_parent') == pid]
                if parent and siblings and all(r['state'] == 'done' for r in siblings) and parent['state'] in ('done','seeding') and not json.loads(parent['meta']).get('variant_cleanup_done'):
                    raise ValueError(_t("Подождите завершения проверки и очистки исходника всех версий"))
                if job["state"] not in ("done", "cancelled", "error", "paused"):
                    raise ValueError(_t("Сначала остановите задание"))
                c.execute("DELETE FROM job_parts WHERE job_id=?", (jid,))
                c.execute("DELETE FROM queue_members WHERE job_id=?", (jid,))
                c.execute("DELETE FROM jobs WHERE id=?", (jid,))
                c.execute("DELETE FROM events WHERE job_id=?", (jid,))
                return
            if action == "cancel" and not json.loads(job["meta"]).get("variant_sources_ready"):
                for child in c.execute("SELECT id,state,options FROM jobs WHERE kind='variant'").fetchall():
                    if json.loads(child['options']).get('variant_parent') == jid and child['state'] not in ('done','cancelled'):
                        c.execute("UPDATE jobs SET state='cancelled',control='',error=?,finished=? WHERE id=?",
                                  (_t('Исходник отменён до завершения скачивания'), time.time(), child['id']))
            if values:
                c.execute("UPDATE jobs SET " + ",".join(k + "=?" for k in values) + " WHERE id=?",
                          [*values.values(), jid])
                if "state" in values and values["state"] != job["state"]:
                    c.execute("INSERT INTO events(job_id,at,state,message) VALUES(?,?,?,?)",
                              (jid, time.time(), values["state"], _t("Запущено вручную") if action == "resume" else _t("В последовательную очередь") if action == "queue" else ""))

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
