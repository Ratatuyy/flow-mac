from __future__ import annotations

import concurrent.futures
import json
import logging
import logging.handlers
import shutil
import signal
import threading
import time
from pathlib import Path
import httpx
from . import engines
from .catalog import output_name
from .config import HOME, GIB, config
from .db import ACTIVE, Database
from .safety import (
    FlowError,
    Interrupted,
    Lock,
    WaitDisk,
    WaitSpace,
    join,
    remote,
    require_volume,
    safe_relative,
    safe_staging,
    space_guard,
    synced,
)
from .services import notify
from .storage import remove_original, transfer, verify
from .power import active_transfer
from .queue_sizes import QueueSizes

STOP = threading.Event()


class Executor:
    def __init__(self, job):
        self.db = Database()
        self.job = job
        self.cfg = config()
        self.options = {**self.cfg, **job["options"]}
        self.root = safe_staging(Path(self.cfg["temp_dir"]).expanduser())
        self.stage = self.root / job["id"]
        self.stage.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.last_progress = 0
        self.writing_stage = False

    def guard(self):
        current = self.db.get(self.job["id"])
        if STOP.is_set() or not current or current["control"] in ("pause", "cancel"):
            raise Interrupted("Остановлено")
        # A full staging area must stop new downloads, not prevent draining an
        # already downloaded file to the cloud (including after a retry).
        if self.writing_stage:
            space_guard(self.root, float(self.cfg["min_free_gib"]), float(self.cfg["temp_limit_gib"]))
        require_volume(self.job["dest"], self.options.get("volume"))
        if not remote(self.job["dest"]):
            p = Path(self.job["dest"])
            while not p.exists():
                p = p.parent
            if shutil.disk_usage(p).free < float(self.cfg["min_free_gib"]) * GIB:
                raise WaitSpace("На накопителе назначения достигнут резерв свободного места")

    def progress(self, value, speed=0, eta=0, state=None, *, downloaded=None, total=None, approximate=False):
        if value < 1 and time.monotonic() - self.last_progress < 0.4:
            return
        self.last_progress = time.monotonic()
        fields = {"progress": min(1, max(0, value)), "speed": speed, "eta": eta, "progress_at": time.time()}
        if state:
            fields["state"] = state
        if downloaded is not None:
            fields.update(
                bytes_done=max(0, int(downloaded)), bytes_total=max(0, int(total or 0)), bytes_approx=int(approximate)
            )
        self.db.update(self.job["id"], **fields)

    def state(self, s, **retained):
        self.last_progress = 0
        fields = {"state": s, "speed": 0, "eta": 0, "error": "", "progress_at": time.time()}
        if s in ("downloading", "uploading", "processing"):
            fields.update(progress=0, bytes_done=0, bytes_total=0, bytes_approx=0)
        fields.update(retained)
        self.db.update(self.job["id"], **fields)

    def upload_progress(self, line):
        try:
            data = json.loads(line)
            event = {k: data[k] for k in ("upload_resume_supported", "upload_restart_key", "upload_resumed_bytes", "upload_confirmed_bytes", "upload_dest") if k in data}
            if event:
                self.db.update_meta(self.job["id"], **event)
            stats = data.get("stats")
            if not isinstance(stats, dict):
                return
            total = getattr(self, "torrent_transfer_total", 0) or stats.get("totalBytes") or getattr(self, "transfer_total", 0)
            done = getattr(self, "torrent_transfer_offset", 0) + stats.get("bytes", 0)
            self.progress(
                done / total if total else 0,
                stats.get("speed", 0),
                stats.get("eta") or 0,
                downloaded=done,
                total=total,
            )
        except (ValueError, TypeError):
            return

    def publish(self, path, dest, meta):
        self.guard()
        self.transfer_total = path.stat().st_size
        total = getattr(self, "torrent_transfer_total", 0) or self.transfer_total
        offset = getattr(self, "torrent_transfer_offset", 0)
        prior = self.db.get(self.job["id"])["meta"]
        confirmed = min(self.transfer_total, max(0, prior.get("upload_confirmed_bytes", 0))) if (
            prior.get("upload_resume_supported") and prior.get("upload_dest") == dest) else 0
        self.state("uploading" if remote(dest) else "processing", bytes_total=total,
                   bytes_done=offset + confirmed, progress=(offset + confirmed) / total if total else 0)
        hs = transfer(
            path,
            dest,
            self.guard,
            self.upload_progress,
            self.options.get("rate_limit", ""),
            self.options.get("volume"),
            on_verify=lambda: self.state("verifying"),
        )
        self.db.record(meta, dest, path.stat().st_size, hs)
        self.db.update(self.job["id"], bytes_done=offset + path.stat().st_size, bytes_total=total, bytes_approx=0)
        return hs

    def execute(self):
        self.guard()
        kind = self.job["kind"]
        meta = self.job["meta"]
        dest = self.job["dest"]
        if remote(dest):
            from .process import json_run
            from .config import tool

            # Authenticate before downloading, and permit a new destination
            # folder without listing every existing media file and its hashes.
            from .storage import stat_file, mkdir

            folder = stat_file(dest)
            if folder is None:
                mkdir(dest)
            elif not folder.get("IsDir"):
                raise FlowError("Выберите папку назначения, а не существующий файл")
            try:
                quota = json_run(
                    [tool("rclone"), "about", dest.split(":", 1)[0] + ":", "--json", "--retries", "1"], timeout=30
                )
                expected = int(meta.get("filesize") or meta.get("filesize_approx") or 0)
                if quota.get("free") is not None and quota["free"] < max(expected, 1024**2):
                    raise WaitSpace("Недостаточно свободного места в облаке")
            except FlowError as e:
                if isinstance(e, WaitSpace):
                    raise
                if "not supported" not in str(e).lower() and "doesn't support" not in str(e).lower():
                    raise

        if kind == "upload":
            self.local_upload()
        elif kind == "torrent":
            if self.torrent():
                meta = {**self.db.get(self.job["id"])["meta"], "torrent_download_complete": True}
                self.db.update(
                    self.job["id"], state="seeding", progress=1, speed=0, eta=0, control="", error="", meta=meta
                )
                if self.options.get("notifications", True):
                    notify(
                        "Flow · торрент сохранён",
                        "Файлы готовы. Раздача продолжается отдельно от очереди.",
                        key=self.job["id"],
                    )
                return
        elif kind == "direct" and self.options.get("mode") == "stream" and remote(dest):
            name = self.options.get("name") or meta.get("title") or "download"
            final = join(dest, safe_relative(name))
            size, hs = engines.stream_direct(self.job["source"], final, self.guard, self.progress)
            self.db.record(meta, final, size, hs)
            self.db.update(self.job["id"], output=final)
        else:
            self.state("downloading")
            self.writing_stage = True
            if kind == "video":
                if self.options.get("mode") == "stream":
                    # Separate audio/video and muxing require a seekable file. Fall back transparently and visibly.
                    self.db.update(
                        self.job["id"], error="Источник требует объединения потоков: используется надёжный режим"
                    )
                path = engines.video(self.job["source"], self.stage, self.options, self.guard, self.progress)
                name = self.options.get("name") or output_name(meta, self.options)
                name = (
                    Path(name).stem
                    if Path(name).suffix.lower() in (".mp4", ".mkv", ".m4a", ".mp3", ".opus", ".flac")
                    else name
                )
                name += path.suffix
            else:
                path = engines.direct(self.job["source"], self.stage, self.options, self.guard, self.progress)
                name = self.options.get("name") or path.name
            self.writing_stage = False
            final = join(dest, safe_relative(name))
            self.publish(path, final, meta)
            self.db.update(self.job["id"], output=final)
        self.guard()
        self.db.update(
            self.job["id"], state="done", progress=1, speed=0, eta=0, finished=time.time(), control="", error=""
        )
        # Only this job's app-owned staging directory; no original or user destination is deleted here.
        clean_torrent = kind == "torrent" and remote(dest) and self.options.get("torrent_policy") == "cleanup"
        if (self.options.get("auto_cleanup", True) and kind != "torrent") or clean_torrent:
            shutil.rmtree(self.stage)
        self.completed_notice()

    def local_upload(self):
        source = Path(self.job["source"]).expanduser().absolute()
        require_volume(str(source), self.options.get("source_volume"))
        if source.is_symlink():
            raise FlowError("Для загрузки выберите оригинал, а не символическую ссылку")
        if not source.exists():
            raise FlowError("Исходный файл отсутствует")
        if not remote(self.job["dest"]):
            target = Path(self.job["dest"]).expanduser().resolve()
            if source.is_dir() and target.is_relative_to(source.resolve()):
                raise FlowError("Нельзя копировать или перемещать папку внутрь самой себя")
            if source.is_file() and (target / source.name).resolve() == source.resolve():
                raise FlowError("Источник и назначение совпадают; оригинал сохранён")
        if self.options.get("delete_original") and synced(source):
            raise FlowError("Удаление из синхронизируемой папки запрещено. Выберите копирование.")
        paths = (
            [source] if source.is_file() else sorted(p for p in source.rglob("*") if p.is_file() and not p.is_symlink())
        )
        for i, p in enumerate(paths):
            self.guard()
            require_volume(str(source), self.options.get("source_volume"))
            s = p.stat()
            snapshot = (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
            rel = p.name if source.is_file() else str(p.relative_to(source))
            final = join(self.job["dest"], safe_relative(rel))
            meta = {**self.job["meta"], "id": str(p), "title": p.name, "webpage_url": str(p)}
            hs = self.publish(p, final, meta)
            if self.options.get("delete_original"):
                self.guard()
                verify(p, final, hs)
                remove_original(p, hs, snapshot)
            self.progress((i + 1) / max(1, len(paths)))
        self.db.update(self.job["id"], output=self.job["dest"])

    def torrent(self):
        from .torrent import Transmission

        tr = Transmission()
        tr.ensure()
        tid = self.job["meta"].get("torrent_id")
        # Cleanup of torrent payload is an explicit per-job choice made in review.
        directory = self.stage / "torrent" if remote(self.job["dest"]) else Path(self.job["dest"])
        directory.mkdir(parents=True, exist_ok=True)
        if not tid:
            from .torrent import inspect

            tid, _ = inspect(self.job["source"], cancel=lambda: self.guard() or False)
            meta = {**self.job["meta"], "torrent_id": tid}
            self.db.update(self.job["id"], meta=meta)
            self.job["meta"] = meta
        info = tr.info(tid)
        previous = Path(info.get("downloadDir", str(directory))).absolute()
        preview = previous.name.startswith("metadata-") and previous.parent in (self.root, HOME / "staging")
        owned = self.job["meta"].get("torrent_directory") == str(directory)
        if not owned and previous != directory.absolute() and not preview:
            raise FlowError(
                "Этот торрент уже открыт в другой папке Flow. Используйте его готовые файлы или остановите прежнее задание."
            )
        if not owned:
            for f in info.get("files", []):
                rel = safe_relative(f["name"])
                target = directory / rel
                if not target.resolve().is_relative_to(directory.resolve()) or target.exists():
                    raise FlowError(
                        "В папке назначения уже есть файлы этого торрента. Выберите другую или пустую папку; существующие файлы сохранены."
                    )
            meta = {**self.job["meta"], "torrent_directory": str(directory)}
            self.db.update(self.job["id"], meta=meta)
            self.job["meta"] = meta
        tr.pause(tid)
        tr.call("torrent-set-location", {"ids": [tid], "location": str(directory), "move": preview})
        if preview and previous != directory.absolute() and previous.is_dir() and not previous.is_symlink():
            # Transmission may move asynchronously. Never remove payload still being moved.
            try:
                previous.rmdir()
            except OSError:
                pass
        seeding = False
        try:
            info = tr.info(tid)
            if info.get("metadataPercentComplete", 0) < 1:
                raise FlowError("Список файлов торрента ещё не получен. Повторите подготовку источника.")
            chosen = self.options.get("torrent_files")
            if chosen is not None:
                tr.select(tid, chosen)
            info = tr.info(tid)
            wanted = [f for i, f in enumerate(info["files"]) if chosen is None or i in chosen]
            total_size = sum(f["length"] for f in wanted)
            meta = {**self.db.get(self.job["id"])["meta"], "torrent_total_bytes": total_size,
                    "torrent_downloaded_bytes": sum(f.get("bytesCompleted", 0) for f in wanted)}
            self.db.update(self.job["id"], meta=meta)
            expected = sum(f["length"] - f.get("bytesCompleted", 0) for f in wanted)
            if remote(self.job["dest"]):
                space_guard(self.root, self.cfg["min_free_gib"], self.cfg["temp_limit_gib"], expected)
            elif shutil.disk_usage(directory).free < expected + self.cfg["min_free_gib"] * GIB:
                raise WaitSpace("Торрент не помещается с учётом резерва; выберите другой накопитель")
            self.state("downloading")
            self.writing_stage = remote(self.job["dest"])
            tr.call("torrent-set", {"ids": [tid], "downloadLimited": False})
            tr.start(tid)
            restarts = 0
            while True:
                self.guard()
                info = tr.info(tid)
                if info.get("errorString"):
                    raise FlowError(info["errorString"])
                if info.get("status") == 0 and info["percentDone"] < 1:
                    # A daemon restart can restore a late paused resume state.
                    # Never leave the queue saying "downloading" indefinitely.
                    self.guard()
                    if restarts >= 3:
                        raise FlowError("Transmission повторно останавливает торрент. Данные сохранены; повторите запуск.")
                    tr.start(tid)
                    restarts += 1
                    time.sleep(1)
                    continue
                current = [f for i, f in enumerate(info["files"]) if chosen is None or i in chosen]
                total = sum(f["length"] for f in current)
                done = total if info["percentDone"] >= 1 else sum(f.get("bytesCompleted", 0) for f in current)
                self.progress(
                    info["percentDone"], info.get("rateDownload", 0), info.get("eta", 0), downloaded=done, total=total
                )
                if info["percentDone"] >= 1:
                    break
                time.sleep(1)
            self.writing_stage = False
            meta = {**self.db.get(self.job["id"])["meta"], "torrent_downloaded_bytes": total_size}
            self.db.update(self.job["id"], meta=meta)
            tr.pause(tid)
            if remote(self.job["dest"]):
                self.writing_stage = False
                self.torrent_transfer_total = total_size
                self.torrent_transfer_offset = 0
                for f in wanted:
                    rel = safe_relative(f["name"])
                    self.publish(directory / rel, join(self.job["dest"], rel), {"id": tid + ":" + rel, "title": rel})
                    self.torrent_transfer_offset += f["length"]
            self.db.update(self.job["id"], output=self.job["dest"] if remote(self.job["dest"]) else str(directory))
            if self.options.get("torrent_policy", "seed") == "seed":
                tr.start(tid)
                seeding = True
                return True
            tr.call("torrent-remove", {"ids": [tid], "delete-local-data": False})
            return False
        finally:
            if not seeding:
                # Error/interrupt must pause; a successful seed is left to maintenance.
                try:
                    tr.pause(tid)
                except FlowError:
                    pass

    def completed_notice(self):
        if not self.options.get("notifications", True):
            return
        pending = [j for j in self.db.jobs() if j["state"] not in ("done", "cancelled", "paused", "error")]
        group = self.job.get("group_id")
        if group:
            siblings = [j for j in self.db.jobs() if j.get("group_id") == group]
            if all(j["state"] == "done" for j in siblings):
                notify("Flow · подборка готова", f"Завершено файлов: {len(siblings)}", key=group)
        elif not pending:
            notify("Flow · очередь готова", "Все задания успешно завершены", key="queue", cooldown=10)


def maintain_seeding(db):
    """Seeding does not occupy a download worker or hold a serial queue."""
    jobs = [j for j in db.jobs() if j["state"] == "seeding"]
    if not jobs:
        return
    from .torrent import Transmission

    tr = Transmission()
    try:
        tr.ensure()
        result = tr.call(
            "torrent-get",
            {
                "ids": [j["meta"].get("torrent_id") for j in jobs],
                "fields": ["hashString", "status", "isFinished", "rateUpload", "errorString"],
            },
        )
        torrents = {t["hashString"]: t for t in result.get("torrents", [])}
        for job in jobs:
            tid = job["meta"].get("torrent_id")
            if job["control"] in ("pause", "cancel"):
                tr.pause(tid)
                db.update(
                    job["id"],
                    state="paused" if job["control"] == "pause" else "cancelled",
                    control="",
                    speed=0,
                    meta={**job["meta"], "torrent_download_complete": True},
                )
                continue
            info = torrents.get(tid)
            if not info:
                db.update(
                    job["id"],
                    state="error",
                    error="Раздача отсутствует в службе Flow. Сохранённые файлы не удалены.",
                    speed=0,
                )
            elif info.get("status") == 0 or info.get("isFinished"):
                db.update(job["id"], state="done", progress=1, finished=time.time(), speed=0, error="")
            else:
                db.update(job["id"], speed=info.get("rateUpload", 0), error=info.get("errorString", ""))
    except FlowError:
        for job in jobs:
            db.update(job["id"], error="Служба раздачи временно недоступна. Готовые файлы сохранены.", speed=0)


def perform(job):
    db = Database()
    try:
        with active_transfer():
            Executor(job).execute()
    except Interrupted:
        current = db.get(job["id"])
        if current:
            state = (
                "cancelled"
                if current["control"] == "cancel"
                else "paused"
                if current["control"] == "pause"
                else "queued"
            )
            db.update(job["id"], state=state, control="", speed=0, eta=0)
    except Exception as e:
        from .safety import redacted

        message = redacted(str(e))
        technical = message
        attempts = db.get(job["id"])["attempts"]
        limit = int(job["options"].get("retries", config()["retries"]))
        if isinstance(e, WaitDisk):
            state = "waiting_disk"
        elif isinstance(e, WaitSpace):
            state = "waiting_space"
        elif any(s in message.lower() for s in ("storagequotaexceeded", "storage quota has been exceeded")):
            state = "waiting_space"
        elif isinstance(e, (httpx.HTTPError, TimeoutError, ConnectionError)) or any(
            s in message.lower()
            for s in (
                "timeout",
                "timed out",
                "network",
                "connection",
                "temporary",
                "no such host",
                "quota exceeded",
                "ratelimit",
                "rate_limit",
                "too many requests",
                "429",
            )
        ):
            state = "waiting_network" if attempts <= limit else "error"
        else:
            state = "error"
        if any(x in message.lower() for x in ("quota exceeded", "ratelimit", "rate_limit")):
            action = (
                "Flow повторит попытку автоматически."
                if state == "waiting_network"
                else "Нажмите «Возобновить / повторить»."
            )
            message = "Google Drive ограничил запросы OAuth-проекта rclone. Файлы сохранены. " + action
        elif any(
            x in message.lower()
            for x in ("invalid_grant", "invalid credentials", "unauthorized", "token has been expired")
        ):
            message = "Облаку нужна повторная авторизация rclone. Оригиналы сохранены; откройте диагностику."
        elif "requested format is not available" in message.lower():
            message = "Источник не предлагает выбранное качество или формат. Выберите «Лучшее» или другой формат. Временные файлы сохранены."
        elif any(s in message.lower() for s in ("clip was deleted", "video has been removed", "video is unavailable")):
            message = "Источник сообщает, что видео удалено или недоступно. Проверьте ссылку и доступ к нему на сайте."
        delay = min(900, max(60, 10 * 2 ** min(attempts, 6)))
        db.update(job["id"], state=state, error=message, next_try=time.time() + delay, speed=0, eta=0)
        if job["options"].get("notifications", True):
            notify("Flow · требуется внимание", message[:180], key=state, cooldown=300)
        logging.warning("job=%s state=%s %s detail=%s", job["id"], state, message, technical)


def worker():
    STOP.clear()
    db = Database()
    log = logging.getLogger()
    handler = logging.handlers.RotatingFileHandler(HOME / "logs/flow.log", maxBytes=2 * 1024**2, backupCount=3)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)

    def stop(*_):
        STOP.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with Lock(HOME / "worker.lock"):
        for j in db.jobs():
            clean_torrent = (
                j["kind"] == "torrent" and remote(j["dest"]) and j["options"].get("torrent_policy") == "cleanup"
            )
            if j["state"] == "done" and (
                clean_torrent or (j["kind"] != "torrent" and j["options"].get("auto_cleanup", True))
            ):
                stage = safe_staging(Path(config()["temp_dir"]).expanduser()) / j["id"]
                if stage.is_dir() and not stage.is_symlink():
                    shutil.rmtree(stage)
            if j["state"] in ACTIVE and j["state"] != "seeding":
                state = "paused" if j["control"] == "pause" else "cancelled" if j["control"] == "cancel" else "queued"
                db.update(j["id"], state=state, control="", error="Восстановлено после остановки", next_try=0)
        with QueueSizes(db, STOP) as sizes, concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futures = {}
            last_seed_check = 0
            while not STOP.is_set():
                if time.monotonic() - last_seed_check >= 5:
                    maintain_seeding(db)
                    last_seed_check = time.monotonic()
                futures = {f: job for f, job in futures.items() if not f.done()}
                cfg = config()
                sizes.poll()
                limit = max(1, min(4, int(cfg["parallelism"])))
                if len(futures) < limit:
                    automatic_serial = any(not job.get("run_requested") and
                                           job["options"].get("mode", "safe") != "fast"
                                           for job in futures.values())
                    job = db.claim_next(limit, allow_serial=not automatic_serial)
                    if job:
                        futures[pool.submit(perform, job)] = job
                        continue
                STOP.wait(0.5)
