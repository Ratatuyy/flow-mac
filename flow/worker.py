from __future__ import annotations

import concurrent.futures
import errno
import json
import logging
import logging.handlers
import os
import shutil
import signal
import stat
import threading
import time
from pathlib import Path
import httpx
from . import engines, handoff
from .catalog import output_name
from .config import HOME, GIB, config
from .db import ACTIVE, Database
from .safety import (
    FlowError,
    Interrupted,
    Lock,
    WaitDisk,
    WaitSpace,
    WorkspaceLimit,
    join,
    remote,
    require_volume,
    safe_relative,
    safe_staging,
    space_guard,
    space_message,
    synced,
    transfer_file,
    tree_size,
)
from .services import notify
from .storage import DestinationOccupied, remove_original, transfer, verify
from .power import active_transfer
from .process import DownloadInterrupted
from .queue_sizes import QueueSizes
from .strip_worker import Outputs, StripWorker
from .torrent import TorrentRetry, poll_download
from . import i18n
from .i18n import translate as _t

STOP = threading.Event()


def torrent_workspace_growth(directory, wanted):
    """Sparse pieces already count toward the logical cap, not toward free disk space."""
    if directory.is_symlink():
        raise FlowError(_t("Небезопасный временный файл назначения"))
    growth = 0
    seen = set()
    for item in wanted:
        rel = safe_relative(item["name"])
        target = directory / rel
        if not rel or any((directory / p).is_symlink() for p in reversed(Path(rel).parents)):
            raise FlowError(_t("Небезопасный временный файл назначения"))
        existing = []
        for path in (target, target.with_name(target.name + ".part")):
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise FlowError(_t("Небезопасный временный файл назначения"))
            existing.append(info)
        counted = item.get("bytesCompleted", 0)
        # If both names exist it is ambiguous which one will be extended.
        if len(existing) == 1:
            info = existing[0]
            identity = (info.st_dev, info.st_ino)
            if identity not in seen:
                seen.add(identity)
                counted = max(counted, info.st_size)
        growth += max(0, item["length"] - counted)
    return growth


class Executor:
    def __init__(self, job):
        self.db = Database()
        self.job = job
        self.cfg = config()
        self.outputs = Outputs(self.cfg)
        # Jobs queued before Flow Skip must never inherit a later destructive edit.
        self.options = {**self.cfg, "skip_mode": "original", **job["options"]}
        self.root = safe_staging(Path(self.cfg["temp_dir"]).expanduser())
        self.stage = self.root / job["id"]
        self.stage.mkdir(parents=True, exist_ok=True, mode=0o700)
        from .removal import register_stage
        register_stage(self.db, self.job["id"], self.stage)
        self.last_progress = 0
        self.last_stall = self.last_estimate = self.estimate_at = 0
        self.writing_stage = False
        self.source_volume = self.options.get("source_volume") if job["kind"] == "upload" else None
        self.source_checked_at = 0

    def guard(self, *, stage_growth=0):
        if STOP.is_set() or self.db.job_control(self.job["id"]) in (None, "pause", "cancel"):
            raise Interrupted(_t("Остановлено"))
        # A full staging area must stop new downloads, not prevent draining an
        # already downloaded file to the cloud (including after a retry).
        if self.writing_stage or stage_growth:
            space_guard(self.root, float(self.cfg["min_free_gib"]), float(self.cfg["temp_limit_gib"]), stage_growth)
        now = time.monotonic()
        # Record zero *reported* throughput only while the engine is polling an
        # active transfer. Never fill history across a pause, exit or sleep.
        if self.last_progress and now - self.last_progress > 3 and now - self.last_stall > 1:
            self.last_stall = now
            current = self.db.get(self.job["id"])
            if current and current["state"] in ("downloading", "uploading") and current["bytes_done"]:
                self.db.update(self.job["id"], speed=0, eta=self.recent_eta(now), progress_at=time.time())
        if self.source_volume and now - self.source_checked_at >= 1:
            require_volume(self.job["source"], self.source_volume)
            self.source_checked_at = now
        require_volume(self.job["dest"], self.options.get("volume"))
        if not remote(self.job["dest"]):
            p = Path(self.job["dest"])
            while not p.exists():
                p = p.parent
            free = shutil.disk_usage(p).free
            reserve = float(self.cfg["min_free_gib"]) * GIB
            if free < reserve:
                raise WaitSpace(space_message(free, reserve))

    def recent_eta(self, now):
        return self.last_estimate if now - self.estimate_at < 12 else 0

    def progress(self, value, speed=0, eta=0, state=None, *, downloaded=None, total=None, approximate=False,
                 torrent_stats=None):
        if value < 1 and time.monotonic() - self.last_progress < 0.4:
            return
        self.last_progress = time.monotonic()
        if value < 1:
            if not eta and speed and total and downloaded is not None:
                eta = max(0, (total - downloaded) / speed)
            if eta:
                self.last_estimate, self.estimate_at = eta, self.last_progress
            else:
                eta = self.recent_eta(self.last_progress)
        fields = {"progress": min(1, max(0, value)), "speed": speed, "eta": eta, "progress_at": time.time()}
        if torrent_stats is not None:
            fields["torrent_stats"] = dict(torrent_stats, at=fields["progress_at"])
        if state:
            fields["state"] = state
        if downloaded is not None:
            fields.update(
                bytes_done=max(0, int(downloaded)), bytes_total=max(0, int(total or 0)), bytes_approx=int(approximate)
            )
        self.db.update(self.job["id"], **fields)

    def state(self, s, **retained):
        self.last_progress = self.last_estimate = self.estimate_at = 0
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
            total = getattr(self, "transfer_batch_total", 0) or stats.get("totalBytes") or getattr(self, "transfer_total", 0)
            done = getattr(self, "transfer_batch_offset", 0) + stats.get("bytes", 0)
            self.progress(
                done / total if total else 0,
                stats.get("speed", 0),
                stats.get("eta") or 0,
                downloaded=done,
                total=total,
            )
        except (ValueError, TypeError):
            return

    def publish(self, path, dest, meta, *, identity=None):
        self.guard()
        self.transfer_total = path.stat().st_size
        total = getattr(self, "transfer_batch_total", 0) or self.transfer_total
        offset = getattr(self, "transfer_batch_offset", 0)
        prior = self.db.get(self.job["id"])["meta"]
        confirmed = min(self.transfer_total, max(0, prior.get("upload_confirmed_bytes", 0))) if (
            prior.get("upload_resume_supported") and prior.get("upload_dest") == dest) else 0
        # A staged video is already downloaded. Publishing it on the Mac is
        # a finalisation step, not a second download starting at zero.
        staged_video = (self.job["kind"] == "video" and not remote(dest) and
                        self.options.get("video_variants") in (None, {"original": ["destination"]}))
        received = total if staged_video else offset + confirmed
        self.state("uploading" if remote(dest) else "processing", bytes_total=total,
                   bytes_done=received, progress=received / total if total else 0)
        def local_step(step):
            self.db.update_meta(self.job["id"], local_copy_step=step)
            if staged_video:
                return
            if step == "checking_partial":
                self.db.update(self.job["id"], speed=0, eta=0)
            else:
                self.state("processing", bytes_total=total, bytes_done=offset,
                           progress=offset / total if total else 0)

        def publication_guard():
            self.guard()
            if not remote(dest):
                require_volume(dest, identity if identity is not None else self.options.get("volume"))
                folder = Path(dest).parent
                while not folder.exists():
                    folder = folder.parent
                if shutil.disk_usage(folder).free < float(self.cfg["min_free_gib"]) * GIB:
                    raise WaitSpace(_t("На локальном накопителе достигнут резерв; исходник сохранён"))
        hs = transfer(
            path,
            dest,
            publication_guard,
            None if staged_video else self.upload_progress,
            self.options.get("rate_limit", ""),
            identity if identity is not None else self.options.get("volume"),
            on_verify=lambda: self.state("verifying"),
            on_local_step=None if remote(dest) else local_step,
            owner=self.job["id"],
        )
        if not remote(dest):
            self.db.update_meta(self.job["id"], local_copy_step="")
        self.db.record(meta, dest, path.stat().st_size, hs)
        self.outputs.add(dest, path, (hs or {}).get("md5"))
        from .variants import VIDEO_SUFFIXES
        if path.suffix.lower() in VIDEO_SUFFIXES:
            try:
                from .variants import probe
                from .watch_catalog import remember
                remember(dest, path.stat().st_size, probe(path))
            except (FlowError, ValueError, OSError, RuntimeError):
                pass  # Optional display metadata cannot fail a verified transfer.
        self.db.update(self.job["id"], bytes_done=offset + path.stat().st_size, bytes_total=total, bytes_approx=0)
        return hs

    def movie_target(self, target, meta):
        from .movie_folders import grouped_target
        # Previously queued jobs keep their exact destination on resumption.
        prefix = self.job['dest'].rstrip('/') + ('' if self.job['dest'].endswith(':') else '/')
        relative = target[len(prefix):] if target.startswith(prefix) else ''
        if self.job['kind'] in ('torrent', 'upload') and '/' in relative:
            return target  # Preserve an existing torrent/upload directory structure.
        return grouped_target(target, self.job['options'], meta)

    def deliver(self, path, dest, meta):
        from .variants import VIDEO_SUFFIXES, selection, probe, encode, copy_name, fingerprint, PROFILES
        from .storage import stat_file, VerificationError

        plan = selection(self.options)
        if not plan or plan == {"original": ["destination"]} or path.suffix.lower() not in VIDEO_SUFFIXES:
            return self.publish(path, dest, meta)
        if not remote(dest) and self.options.get("variants_local_dir"):
            same_folder = Path(dest).parent.resolve() == Path(self.options["variants_local_dir"]).expanduser().resolve()
            if same_folder:
                plan = {k: [t for t in v if t != "local" or "destination" not in v] for k, v in plan.items()}
        if self.options.get("split_variants"):
            from .variant_jobs import register_source
            register_source(self, path, dest, meta)
            plan = {k: v for k, v in plan.items() if k == "original"}
            if not plan:
                self.db.update_meta(self.job["id"], original_download_only=True)
                return None
        info = probe(path)
        source_stamp = fingerprint(path)
        receipts = dict(self.db.get(self.job["id"])["meta"].get("variant_receipts", {}))
        original_hashes = None
        from .variants import settings

        audio_language = "all" if "preferred_audio" in self.options else self.options.get("audio_language", "")
        actual_sizes = dict(self.db.get(self.job["id"])["meta"].get("variant_sizes", {}))
        if self.options.get("split_variants"):
            actual_sizes = {k: v for k, v in actual_sizes.items() if "::original:" in k}
        sizes = actual_sizes.copy()
        size_prefix = str(path.resolve()) + "::"
        duration = float(info.get("format", {}).get("duration") or 0)
        for profile, targets in plan.items():
            estimate = path.stat().st_size if profile == "original" else int(duration * (
                settings(info, profile, audio_language)["bitrate"] + len(settings(info, profile, audio_language)["audio"]) * 256000) / 8)
            for target_kind in targets:
                label = size_prefix + profile + ":" + target_kind
                sizes[label] = actual_sizes.get(label, estimate)
        self.db.update_meta(self.job["id"], variant_sizes=sizes, variants_total_bytes=sum(sizes.values()),
                            variants_size_approximate=True, variants_complete=False)
        for key in PROFILES:
            if key not in plan:
                continue
            self.guard()
            self.db.update_meta(self.job["id"], active_variant=PROFILES[key][0])
            source_name = Path(dest.split(":", 1)[1] if remote(dest) else dest).name
            named = source_name if key == "original" else copy_name(source_name, info, key)
            base = dest.rsplit("/", 1)[0] if "/" in dest else dest.split(":", 1)[0] + ":"
            targets = []
            if "destination" in plan[key]:
                targets.append((dest if key == "original" else join(base, named), self.options.get("volume")))
            if "local" in plan[key]:
                local = Path(self.options["variants_local_dir"]).expanduser()
                require_volume(str(local), self.options.get("variants_local_volume"))
                relative_parent = safe_relative(meta.get("cloud_relative_parent", ""))
                try:
                    if self.job["kind"] == "torrent":
                        relative_parent = path.relative_to(Path(self.job["meta"]["torrent_directory"])).parent
                    elif self.job["kind"] == "variant" and "cloud_relative_parent" not in meta:
                        from .variant_jobs import retained_parent
                        relative_parent = retained_parent(self.job, path, self.db)
                    elif self.job["kind"] == "upload" and Path(self.job["source"]).is_dir():
                        relative_parent = path.relative_to(Path(self.job["source"])).parent
                except (ValueError, KeyError):
                    pass
                local_dest = str(local / relative_parent / named)
                if (local_dest, self.options.get("variants_local_volume")) not in targets:
                    targets.append((local_dest, self.options.get("variants_local_volume")))
            pending = []
            for target, identity in targets:
                receipt = receipts.get(target)
                if receipt and receipt.get("source") == source_stamp:
                    self.db.update_meta(self.job["id"], variant_active_target="")
                    self.state("verifying")
                    actual = stat_file(target)
                    common = [h for h in ("md5", "sha256", "sha1") if actual and actual.get("Hashes", {}).get(h) and receipt["hashes"].get(h)]
                    if actual and actual.get("Size") == receipt["size"] and common and all(
                            actual["Hashes"][h].lower() == receipt["hashes"][h].lower() for h in common):
                        if key == "original":
                            original_hashes = receipt["hashes"]
                        continue
                    if not actual:
                        receipts.pop(target, None)
                        self.db.update_meta(self.job["id"], variant_receipts=receipts)
                    if actual:
                        raise VerificationError(_t("Ранее отправленная версия изменилась. Исходник сохранён; проверьте назначение."))
                pending.append((target, identity))
            if not pending:
                continue
            if key == "original":
                prepared = path
            else:
                self.db.update_meta(self.job["id"], variant_step="encode", variant_active_target="",
                                    encoding_duration=duration, encoding_source=str(path.resolve()),
                                    encoding_started_at=time.time(), encoding_profile=key,
                                    encoding_original_bytes=path.stat().st_size)
                self.state("processing")
                prepared = encode(path, self.stage / "viewing", info, key, self.guard,
                                  lambda value: self.progress(value), float(self.cfg["min_free_gib"]) * GIB,
                                  audio_language)
            if key != "original":
                prepared_info = dict(self.db.get(self.job["id"])["meta"].get("variant_prepared", {}))
                prepared_info[size_prefix + key] = {"source": source_stamp, "size": prepared.stat().st_size, "profile": key}
                self.db.update_meta(self.job["id"], variant_prepared=prepared_info)
            for target_kind in plan[key]:
                sizes[size_prefix + key + ":" + target_kind] = prepared.stat().st_size
            self.db.update_meta(self.job["id"], variant_sizes=sizes, variants_total_bytes=sum(sizes.values()))
            for target, identity in pending:
                self.db.update_meta(self.job["id"], variant_active_target=target,
                                    variant_step="upload" if remote(target) else "copy")
                self.guard()
                if not remote(target) and Path(target).expanduser().resolve() == prepared.resolve():
                    from .safety import hashes
                    hs = hashes(prepared)
                else:
                    # A torrent's source-size aggregation does not apply to its smaller copies.
                    total = getattr(self, "transfer_batch_total", 0)
                    offset = getattr(self, "transfer_batch_offset", 0)
                    if key != "original":
                        self.transfer_batch_total = self.transfer_batch_offset = 0
                    try:
                        hs = self.publish(prepared, target, {**meta, "id": str(meta.get("id", "")) + ("::flow-" + key if key != "original" else ""), "variant": key,
                                          "variant_of": dest, "video_version": PROFILES[key][0]}, identity=identity)
                    finally:
                        self.transfer_batch_total, self.transfer_batch_offset = total, offset
                receipts[target] = {"source": source_stamp, "hashes": hs, "size": prepared.stat().st_size, "profile": key}
                self.db.update_meta(self.job["id"], variant_receipts=receipts)
                if key == "original":
                    original_hashes = hs
            # Only the app-created encoded cache, after every selected target is verified.
            if key != "original":
                prepared.unlink()
        self.db.update_meta(self.job["id"], active_variant="",
                            variant_primary_output=dest if dest in receipts else next(iter(receipts), dest))
        return original_hashes

    def deliver_local_video(self, path, dest, meta):
        """Keep both editions. Re-check numbered names on resume, never replace a file."""
        from .skip import SUFFIXES
        target = Path(dest)
        edition = SUFFIXES.get(meta.get("flow_skip_mode"), "")
        title = target.stem.removesuffix(edition)
        size = path.stat().st_size
        for number in range(1, 10001):
            self.guard()
            suffix = (f" ({number})" if number > 1 else "") + edition + target.suffix
            stem = title
            if len((stem + suffix).encode()) > 255:
                # Keep the trailing video ID and Flow Skip marker intact.
                tail = "…" + title.encode()[-64:].decode(errors="ignore")
                stem = title.encode()[:255 - len((tail + suffix).encode())].decode(errors="ignore") + tail
            candidate = target.with_name(stem + suffix)
            try:
                info = candidate.lstat()
            except FileNotFoundError:
                pass
            else:
                # Avoid reading gigabytes for obviously different versions.
                # Equal lengths still need transfer's byte verification.
                if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                    continue
            try:
                self.deliver(path, str(candidate), meta)
            except DestinationOccupied:
                # A different job may win the exclusive rename after lstat.
                continue
            return str(candidate)
        raise DestinationOccupied(_t("В назначении уже есть другой файл. Измените имя; перезапись запрещена."))

    def execute(self):
        # Recheck a retained pair before probing the source or clearing the
        # counters. Disk reserve alone is insufficient for a second attempt.
        growth = 0
        if self.job["kind"] == "video":
            growth = engines.merge_growth(self.stage, self.options.get("container", "mkv"))
        self.guard(stage_growth=growth)
        from .variants import selection
        plan = selection(self.options)
        kind = self.job["kind"]
        meta = self.job["meta"]
        dest = self.job["dest"]
        if remote(dest) and kind != "variant":
            from .process import json_run
            from .config import tool

            # Authenticate before downloading, and permit a new destination
            # folder without listing every existing media file and its hashes.
            from .storage import stat_file, mkdir

            folder = stat_file(dest)
            if folder is None:
                mkdir(dest)
            elif not folder.get("IsDir"):
                raise FlowError(_t("Выберите папку назначения, а не существующий файл"))
            try:
                quota = json_run(
                    [tool("rclone"), "about", dest.split(":", 1)[0] + ":", "--json", "--retries", "1"], timeout=30
                )
                expected = int(meta.get("filesize") or meta.get("filesize_approx") or 0)
                if self.options.get("split_variants") and "destination" not in self.options.get("video_variants", {}).get("original", []):
                    expected = 0
                if quota.get("free") is not None and quota["free"] < max(expected, 1024**2):
                    raise WaitSpace(_t("Недостаточно свободного места в облаке"))
            except FlowError as e:
                if isinstance(e, WaitSpace):
                    raise
                if "not supported" not in str(e).lower() and "doesn't support" not in str(e).lower():
                    raise

        if kind == "variant":
            from .variant_jobs import run_version
            run_version(self)
        elif kind == "cloud":
            from .cloud_download import download
            download(self)
        elif kind == "upload":
            self.local_upload()
        elif kind == "torrent":
            self.torrent()
        elif kind == "direct" and self.options.get("mode") == "stream" and remote(dest):
            name = self.options.get("name") or meta.get("title") or "download"
            final = self.movie_target(join(dest, safe_relative(name)), meta)
            size, hs = engines.stream_direct(self.job["source"], final, self.guard, self.progress)
            self.db.record(meta, final, size, hs)
            self.outputs.add(final)
            self.db.update(self.job["id"], output=final)
        else:
            if self.job["meta"].get("local_copy_step"):
                self.db.update_meta(self.job["id"], local_copy_step="")
            ready = engines.ready_video(self.stage) if kind == "video" else None
            if ready:
                size = ready.stat().st_size
                self.state("verifying", progress=1, bytes_done=size, bytes_total=size)
            else:
                if kind == "video":
                    # Check before resetting counters or contacting YouTube.
                    # Only an exact input size can block a new transfer; the
                    # muxer and Flow Skip check their own additional output.
                    expected = 0
                    if self.job["bytes_total"] and not self.job["bytes_approx"]:
                        staged = tree_size(self.stage, include=lambda p: (
                            p.name.startswith("media.") and not p.name.endswith((".json", ".ytdl"))
                            and not p.is_symlink() and p.is_file()))
                        expected = max(0, self.job["bytes_total"] - staged)
                    space_guard(self.root, float(self.cfg["min_free_gib"]), float(self.cfg["temp_limit_gib"]), expected)
                self.state("downloading")
            self.writing_stage = not ready
            if kind == "video":
                if self.options.get("mode") == "stream":
                    # Separate audio/video and muxing require a seekable file. Fall back transparently and visibly.
                    self.db.update(
                        self.job["id"], error=_t("Источник требует объединения потоков: используется надёжный режим")
                    )
                def before_mux(expected):
                    self.writing_stage = True
                    self.guard(stage_growth=expected)
                from . import skip, skip_media
                if not ready and skip.youtube_video_id(self.job["source"]):
                    from .youtube_history import binding
                    # Retain the initial generation across retries, even if the account changes.
                    current_login = binding(self.job["source"])
                    if self.options.get("youtube_ticket") and meta.get("flow_youtube_login") != current_login:
                        # A stream prepared under a previous account cannot supply this download.
                        self.options = dict(self.options, youtube_ticket="")
                    if "flow_youtube_login" not in meta:
                        meta["flow_youtube_login"] = current_login
                        self.db.update(self.job["id"], meta=meta)
                lookup = skip.begin(self)
                path = ready or engines.video(self.job["source"], self.stage, dict(self.options, before_mux=before_mux),
                                              self.guard, self.progress)
                path = skip_media.prepare(self, path, lookup, before_mux)
                self.state("verifying", progress=1)
                name = self.options.get("name") or output_name(meta, self.options)
                name = (
                    Path(name).stem
                    if Path(name).suffix.lower() in (".mp4", ".mkv", ".m4a", ".mp3", ".opus", ".flac")
                    else name
                )
                if lookup:
                    mode = self.options["skip_mode"]
                    name += skip.SUFFIXES[mode]
                    meta = dict(meta, flow_skip_mode=mode)
                name += path.suffix
            else:
                path = engines.direct(self.job["source"], self.stage, self.options, self.guard, self.progress)
                name = self.options.get("name") or path.name
            self.writing_stage = False
            final = self.movie_target(join(dest, safe_relative(name)), meta)
            if (kind == "video" and not remote(final) and not self.options.get("name")
                    and (not plan or plan == {"original": ["destination"]})):
                final = self.deliver_local_video(path, final, meta)
            else:
                self.deliver(path, final, meta)
            delivered = self.db.get(self.job["id"])["meta"]
            self.db.update(self.job["id"], output=delivered.get("variant_primary_output", "" if delivered.get("original_download_only") else final))
        self.guard()
        if self.options.get("video_variants"):
            self.db.update_meta(self.job["id"], variants_complete=True, variants_size_approximate=False,
                                variant_sources_ready=True)
            size = self.db.get(self.job["id"])["meta"].get("variants_total_bytes", 0)
            if size:
                self.db.update(self.job["id"], bytes_done=size, bytes_total=size, bytes_approx=0)
        self.db.update(
            self.job["id"], state="done", progress=1, speed=0, eta=0, finished=time.time(), control="", error=""
        )
        self.outputs.commit(self.job, self.db)
        # Only this job's app-owned staging directory; no original or user destination is deleted here.
        clean_torrent = kind == "torrent" and remote(dest) and self.options.get("torrent_policy") == "cleanup"
        from .variant_jobs import split_family, finish_cleanup
        if not split_family(self.options) and ((self.options.get("auto_cleanup", True) and kind != "torrent") or clean_torrent):
            shutil.rmtree(self.stage)
        finish_cleanup(self.db, self.job)
        self.completed_notice()

    def local_upload(self):
        source = Path(self.job["source"]).expanduser().absolute()
        require_volume(str(source), self.options.get("source_volume"))
        if source.is_symlink():
            raise FlowError(_t("Для загрузки выберите оригинал, а не символическую ссылку"))
        if not source.exists():
            raise FlowError(_t("Исходный файл отсутствует"))
        if not remote(self.job["dest"]):
            target = Path(self.job["dest"]).expanduser().resolve()
            if source.is_dir() and target.is_relative_to(source.resolve()):
                raise FlowError(_t("Нельзя копировать или перемещать папку внутрь самой себя"))
            if source.is_file() and (target / source.name).resolve() == source.resolve():
                raise FlowError(_t("Источник и назначение совпадают; оригинал сохранён"))
        if self.options.get("delete_original") and synced(source):
            raise FlowError(_t("Удаление из синхронизируемой папки запрещено. Выберите копирование."))
        is_file = source.is_file()
        if is_file and not transfer_file(source):
            raise FlowError(_t("Выбран служебный файл macOS. Выберите сам файл или папку."))
        base = self.job["dest"]
        preserve = not is_file and self.options.get("preserve_source_folder")
        if preserve:
            from .storage import mkdir

            base = join(base, safe_relative(source.name))
            if not remote(base) and Path(base).resolve().is_relative_to(source.resolve()):
                raise FlowError(_t("Источник и назначение совпадают; выберите другую папку"))
            mkdir(base)
            paths = self.upload_tree(source, base, mkdir)
        else:
            paths = [source] if is_file else sorted(p for p in source.rglob("*") if transfer_file(p))
        from .variant_jobs import split_family
        from .variants import VIDEO_SUFFIXES, selection
        plan = selection(self.options)
        plain_copy = not plan or plan == {"original": ["destination"]}
        sizes = [p.stat().st_size for p in paths] if preserve and plain_copy else []
        self.transfer_batch_total, self.transfer_batch_offset = sum(sizes), 0
        for i, p in enumerate(paths):
            self.guard()
            require_volume(str(source), self.options.get("source_volume"))
            s = p.stat()
            snapshot = (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
            rel = p.name if is_file else str(p.relative_to(source))
            final = join(base, safe_relative(rel))
            if not preserve:
                final = self.movie_target(final, {"title": p.name})
            elif p.parent == source:
                from .movie_folders import grouped_target

                final = grouped_target(final, self.options, {"title": p.name})
            meta = {**self.job["meta"], "id": str(p), "title": p.name, "webpage_url": str(p)}
            hs = self.deliver(p, final, meta)
            deferred_move = split_family(self.options) and p.suffix.lower() in VIDEO_SUFFIXES
            if self.options.get("delete_original") and not deferred_move:
                self.guard()
                if hs is None:
                    raise FlowError(_t("Для удаления локального оригинала выберите отправку оригинала в назначение. Подготовленные версии сохранены."))
                verify(p, final, hs)
                self.guard()
                remove_original(p, hs, snapshot)
            if sizes:
                self.transfer_batch_offset += sizes[i]
            else:
                self.progress((i + 1) / max(1, len(paths)))
        delivered = self.db.get(self.job["id"])["meta"]
        self.db.update(self.job["id"], output=delivered.get("variant_primary_output", "" if delivered.get("original_download_only") else base))

    def upload_tree(self, source, dest, mkdir):
        paths = []

        def unavailable(error):
            raise error

        for directory, children, files in os.walk(source, onerror=unavailable):
            self.guard()
            folder = Path(directory)
            children[:] = sorted(name for name in children if not (folder / name).is_symlink())
            regular = [path for name in sorted(files) if transfer_file(path := folder / name)]
            paths.extend(regular)
            if folder != source and not children and not regular:
                mkdir(join(dest, safe_relative(str(folder.relative_to(source)))))
        return paths

    def torrent(self):
        from .torrent import Transmission
        from .torrent_stats import snapshot

        tr = Transmission()
        tr.ensure()
        tid = self.job["meta"].get("torrent_id")
        # Cleanup of torrent payload is an explicit per-job choice made in review.
        directory = self.stage / "torrent" if remote(self.job["dest"]) else Path(self.job["dest"])
        self.guard()  # The volume can disappear while the daemon is starting.
        directory.mkdir(parents=True, exist_ok=True)
        if not tid:
            from .torrent import inspect

            tid, _ = inspect(self.job["source"], cancel=lambda: self.guard() or False)
            meta = {**self.job["meta"], "torrent_id": tid}
            self.db.update(self.job["id"], meta=meta)
            self.job["meta"] = meta
        info = tr.info(tid)
        self.guard()
        previous = Path(info.get("downloadDir", str(directory))).absolute()
        preview = previous.name.startswith("metadata-") and previous.parent in (self.root, HOME / "staging")
        owned = self.job["meta"].get("torrent_directory") == str(directory)
        if not owned and previous != directory.absolute() and not preview:
            raise FlowError(
                _t("Этот торрент уже открыт в другой папке Flow. Используйте его готовые файлы или остановите прежнее задание.")
            )
        if not owned:
            new_folders = set()
            for f in info.get("files", []):
                rel = safe_relative(f["name"])
                target = directory / rel
                parent = target.parent
                while parent != directory and parent not in new_folders and not parent.exists():
                    new_folders.add(parent)
                    parent = parent.parent
                part = target.with_name(target.name + ".part")
                if (not target.resolve().is_relative_to(directory.resolve()) or target.exists()
                        or target.is_symlink() or part.exists() or part.is_symlink()):
                    raise FlowError(
                        _t("В папке назначения уже есть файлы этого торрента. Выберите другую или пустую папку; существующие файлы сохранены.")
                    )
            meta = {**self.job["meta"], "torrent_directory": str(directory), "torrent_exclusive": True,
                    "torrent_new_folders": sorted(str(p.relative_to(directory)) for p in new_folders)}
            self.db.update(self.job["id"], meta=meta)
            self.job["meta"] = meta
        tr.pause(tid)
        self.guard()
        tr.call("torrent-set-location", {"ids": [tid], "location": str(directory), "move": preview})
        if preview and previous != directory.absolute() and previous.is_dir() and not previous.is_symlink():
            # Transmission may move asynchronously. Never remove payload still being moved.
            try:
                previous.rmdir()
            except OSError:
                pass
        detached = False
        try:
            info = tr.info(tid)
            if info.get("metadataPercentComplete", 0) < 1:
                raise FlowError(_t("Список файлов торрента ещё не получен. Повторите подготовку источника."))
            chosen = self.options.get("torrent_files")
            if chosen is not None:
                tr.select(tid, chosen)
                chosen = set(chosen)
            info = tr.info(tid)
            recorded = self.job["bytes_done"] or 0
            if (owned and (self.job["meta"].get("incomplete_torrent_inventory")
                           or self.job["meta"].get("torrent_recheck_pending"))
                    and recorded > 0 and info["percentDone"] < 1
                    and recorded > sum(f.get("bytesCompleted", 0) for i, f in enumerate(info["files"])
                                       if chosen is None or i in chosen)):
                # A crashed daemon can leave valid pieces without a recent
                # resume file. Verify them before reserving space or starting
                # network traffic. A normal pause already saved its inventory.
                self.guard()
                self.state("verifying")
                self.db.update_meta(self.job["id"], torrent_recheck_pending=True)
                tr.recheck(tid, self.guard)
                info = tr.info(tid)
            wanted = [f for i, f in enumerate(info["files"]) if chosen is None or i in chosen]
            total_size = sum(f["length"] for f in wanted)
            meta = {**self.db.get(self.job["id"])["meta"], "torrent_total_bytes": total_size,
                    "torrent_downloaded_bytes": sum(f.get("bytesCompleted", 0) for f in wanted)}
            meta.pop("torrent_recheck_pending", None)
            self.db.update(self.job["id"], meta=meta)
            expected = sum(f["length"] - f.get("bytesCompleted", 0) for f in wanted)
            if remote(self.job["dest"]):
                limit = float(self.cfg["temp_limit_gib"])
                growth = None
                if limit and owned and info.get("downloadDir") == str(directory):
                    growth = torrent_workspace_growth(directory, wanted)
                space_guard(self.root, self.cfg["min_free_gib"], limit, expected, logical_growth=growth)
            elif shutil.disk_usage(directory).free < expected + self.cfg["min_free_gib"] * GIB:
                raise WaitSpace(_t("Торрент не помещается с учётом резерва; выберите другой накопитель"))
            self.state("downloading", progress=info["percentDone"], bytes_done=total_size - expected,
                       bytes_total=total_size)
            self.writing_stage = remote(self.job["dest"]) and info["percentDone"] < 1
            if info["percentDone"] < 1:
                self.guard()
                self.db.update_meta(self.job["id"], incomplete_torrent_inventory=True)
                tr.start(tid, guard=self.guard)
            stats = meta.get("torrent_stats", {})
            while True:
                info = poll_download(tr, tid, self.guard)
                stats = snapshot(info, stats)
                if info["percentDone"] >= 1:
                    tr.pause(tid)
                    stop_deadline = time.monotonic() + 5
                    while True:
                        info = tr.info(tid)
                        if info["status"] == 0:
                            break
                        if time.monotonic() >= stop_deadline:
                            break
                        self.guard()
                        time.sleep(0.1)
                    if info["status"] != 0:
                        raise FlowError(_t("Transmission не подтвердил остановку. Файлы сохранены."))
                    stats = snapshot(info, stats)
                if info["percentDone"] >= 1:
                    done = total_size
                elif info.get("sizeWhenDone") == total_size and "leftUntilDone" in info:
                    done = max(0, min(total_size, total_size - info["leftUntilDone"]))
                else:
                    done = round(total_size * info["percentDone"])
                self.progress(
                    info["percentDone"], info.get("rateDownload", 0), info.get("eta", 0),
                    downloaded=done, total=total_size, torrent_stats=stats,
                )
                if info["percentDone"] >= 1:
                    break
                handoff.checkpoint()
                if info.get("status") == 0:
                    self.guard()  # An explicit pause/cancel always takes precedence.
                    raise TorrentRetry(_t("Transmission остановил торрент. Скачанные части сохранены."))
                time.sleep(1)
            self.writing_stage = False
            meta = {
                **self.db.get(self.job["id"])["meta"],
                "torrent_downloaded_bytes": total_size,
                "torrent_uploaded_bytes": stats.get("uploaded"),
            }
            self.db.update(self.job["id"], meta=meta)
            if remote(self.job["dest"]):
                self.writing_stage = False
                self.transfer_batch_total = total_size
                self.transfer_batch_offset = 0
                for f in wanted:
                    rel = safe_relative(f["name"])
                    self.deliver(directory / rel, self.movie_target(join(self.job["dest"], rel), {"title": rel}), {"id": tid + ":" + rel, "title": rel})
                    self.transfer_batch_offset += f["length"]
            elif self.options.get("video_variants"):
                for f in wanted:
                    rel = safe_relative(f["name"])
                    self.deliver(directory / rel, self.movie_target(join(self.job["dest"], rel), {"title": rel}), {"id": tid + ":" + rel, "title": rel})
            delivered = self.db.get(self.job["id"])["meta"]
            fallback = self.job["dest"] if remote(self.job["dest"]) else str(directory)
            self.db.update(self.job["id"], output=delivered.get("variant_primary_output", "" if delivered.get("original_download_only") else fallback))
            tr.call("torrent-remove", {"ids": [tid], "delete-local-data": False})
            detached = True
            if not remote(self.job["dest"]):
                for f in wanted:
                    self.outputs.add(str(directory / f["name"]))
            self.db.update_meta(self.job["id"], incomplete_torrent_inventory=False)
        finally:
            if not detached:
                # Also inventory on errors. Delete may come much later, after pause or retry.
                from .removal import torrent_parts
                try:
                    tr.pause(tid)
                    torrent_parts(self, tr, tid, directory)
                except (FlowError, OSError, ValueError, KeyError):
                    self.db.update_meta(self.job["id"], incomplete_torrent_inventory=True)

    def completed_notice(self):
        if not self.options.get("notifications", True):
            return
        pending = [j for j in self.db.jobs() if j["state"] not in ("done", "cancelled", "paused", "error")]
        group = self.job.get("group_id")
        if group:
            siblings = [j for j in self.db.jobs() if j.get("group_id") == group]
            if all(j["state"] == "done" for j in siblings):
                notify(_t("Flow · подборка готова"), _t('Завершено файлов: {}').format(len(siblings)), key=group)
        elif not pending:
            notify(_t("Flow · очередь готова"), _t("Все задания успешно завершены"), key="queue", cooldown=10)


def transient_network_error(error, text):
    if isinstance(error, httpx.HTTPStatusError):
        code = error.response.status_code
        return code in (408, 425, 429) or 500 <= code < 600
    if isinstance(error, (httpx.TransportError, TimeoutError, ConnectionError)):
        return True
    return any(pattern in text for pattern in (
        "timeout", "timed out", "network is unreachable", "network is down", "connection reset",
        "connection refused", "connection aborted", "connection closed", "temporary failure",
        "no such host", "name resolution", "server misbehaving", "unexpected eof", "broken pipe",
        "tls handshake timeout", "quota exceeded", "ratelimit", "rate_limit", "too many requests",
        "429 too many", "http error 429", "http error 5", "502 bad gateway", "503 service unavailable",
        "504 gateway timeout", "incompleteread(", "remote end closed connection without response",
        "eof occurred in violation of protocol",
    ))


def detached_volume(job):
    """Recheck an external drive lost between a guard and a failed read/write."""
    options = job["options"]
    targets = [(job["dest"], options.get("volume"))]
    if job["kind"] in ("upload", "variant") and options.get("source_volume"):
        targets.append((job["source"], options["source_volume"]))
    if options.get("variants_local_volume") and options.get("variants_local_dir"):
        targets.append((options["variants_local_dir"], options["variants_local_volume"]))
    for path, identity in targets:
        if identity or path.startswith("/Volumes/"):
            try:
                require_volume(path, identity)
            except WaitDisk as reason:
                return reason
            except OSError:
                # An unrelated I/O or permission failure is not proof of detachment.
                continue
    return None


def perform(job):
    db = Database()
    try:
        with active_transfer():
            Executor(job).execute()
    except Interrupted as exc:
        db.interrupted(job["id"], updating=isinstance(exc, handoff.Checkpoint))
    except Exception as e:
        from .safety import redacted

        message = redacted(str(e))
        technical = message
        current = db.get(job["id"])
        if not current or current['state'] not in ACTIVE:
            # A cleanup/notification failure cannot undo a committed transfer.
            logging.warning("job=%s after transfer: %s", job["id"], technical)
            return
        meta = current['meta']
        retry = dict(meta.get('network_retry', {})) if current['attempts'] > 1 else {}
        completed = meta.get('cloud_completed', 0)
        if completed > retry.get('completed', 0):
            retry = {'completed': completed}
        if isinstance(e, TorrentRetry) and current["state"] == "downloading":
            # Independent dropouts after new pieces arrived are not a failing
            # restart loop. No progress means the configured retry limit applies.
            if current["bytes_done"] > retry.get("torrent_bytes", 0):
                retry = {"torrent_bytes": current["bytes_done"]}
        attempts = retry.get('failures', 0)
        limit = int(job["options"].get("retries", config()["retries"]))
        code = getattr(e, 'errno', None)
        disk = e if isinstance(e, WaitDisk) else None
        if not disk and isinstance(e, (OSError, FlowError)) and not isinstance(e, WaitSpace):
            disk = detached_volume(current)
        if disk or code in (errno.ENXIO, errno.ENODEV, errno.ESTALE):
            state = "waiting_disk"
            message = redacted(str(disk)) if disk else _t("Накопитель недоступен. Проверьте подключение.")
        elif (isinstance(e, WaitSpace) or code in (errno.ENOSPC, errno.EDQUOT)
              or (isinstance(e, FlowError) and any(text in technical.lower() for text in
                  ("no space left on device", "disk quota exceeded", "[errno 28]")))):
            state = "waiting_space"
            if not isinstance(e, WaitSpace):
                message = _t("Не хватает места для записи. Освободите место на накопителе.")
        elif any(s in message.lower() for s in ("storagequotaexceeded", "storage quota has been exceeded")):
            state = "waiting_space"
        elif transient_network_error(e, message.lower()):
            video_retry = job["kind"] == "video" and current["state"] == "downloading"
            # A resumed component can report its old byte count on every
            # attempt. Only actual forward progress earns a fresh retry budget.
            if video_retry and current["bytes_done"] > retry.get("video_bytes", 0):
                retry["video_bytes"] = current["bytes_done"]
                attempts = 0
            attempts += 1
            retry['failures'] = attempts
            state = "waiting_network" if attempts <= limit else "error"
            if isinstance(e, DownloadInterrupted):
                message += " " + (_t("Flow повторит попытку автоматически.") if state == "waiting_network"
                                  else _t("Нажмите «Продолжить», чтобы повторить загрузку."))
            elif isinstance(e, TorrentRetry):
                message += " " + (_t("Flow повторит попытку автоматически.") if state == "waiting_network"
                                  else _t("Проверьте Transmission в диагностике и нажмите «Продолжить»."))
            elif job['kind'] == 'cloud':
                message = (_t("Прервалась связь с Google Диском. Проверенные данные сохранены. ")
                           + (_t("Flow продолжит автоматически.") if state == 'waiting_network'
                              else _t("Попытки закончились. Проверьте сеть и нажмите «Продолжить».")))
        else:
            state = "error"
        if state != 'waiting_space' and any(x in technical.lower() for x in ("quota exceeded", "ratelimit", "rate_limit")):
            action = (
                _t("Flow повторит попытку автоматически.")
                if state == "waiting_network"
                else _t("Нажмите «Возобновить / повторить».")
            )
            message = _t("Google Drive ограничил запросы OAuth-проекта rclone. Файлы сохранены. ") + action
        elif any(
            x in message.lower()
            for x in ("invalid_grant", "invalid credentials", "unauthorized", "token has been expired")
        ):
            message = _t("Облаку нужна повторная авторизация rclone. Оригиналы сохранены; откройте диагностику.")
        elif "requested format is not available" in message.lower():
            message = _t("Источник не предлагает выбранное качество или формат. Выберите «Лучшее» или другой формат. Временные файлы сохранены.")
        elif any(s in message.lower() for s in ("clip was deleted", "video has been removed", "video is unavailable")):
            message = _t("Источник сообщает, что видео удалено или недоступно. Проверьте ссылку и доступ к нему на сайте.")
        delay = 60
        if state == 'waiting_network':
            limited = any(s in technical.lower() for s in ('429', 'quota', 'ratelimit', 'rate_limit', 'rate limit', 'ограничил'))
            base = 1 if isinstance(e, TorrentRetry) else 2 if video_retry else 15
            if limited:
                base = 60
            delay = min(900, base * 2 ** min(attempts - 1, 6))
        if not db.fail_attempt(job['id'], state, message, time.time() + delay, retry,
                               workspace_limit=e.limit if isinstance(e, WorkspaceLimit) else None):
            return
        if state != 'waiting_network' and job["options"].get("notifications", True):
            notify(_t("Flow · требуется внимание"), message[:180], key=state, cooldown=300)
        logging.warning("job=%s state=%s %s detail=%s", job["id"], state, message, technical)


def worker():
    import sqlite3
    from . import recovery, snapshots
    from .config import init_paths
    init_paths()
    try:
        with Lock(HOME / "worker.lock"):
            recovery.inspect(HOME)
            _worker()
    except sqlite3.DatabaseError as error:
        if not (snapshots.damaged(error) or isinstance(error, snapshots.InterruptedRestore)):
            raise
        # Successful exit prevents launchd spinning on a broken database.
        # The next foreground launch will present recovery choices.
        print(recovery.explain(error))


def _worker():
    from . import chrome_access
    from .torrent_supervisor import poll_daemon_request, worker_owns_daemon

    STOP.clear()
    db = Database()
    from .snapshots import schedule
    schedule(HOME)
    log = logging.getLogger()
    handler = logging.handlers.RotatingFileHandler(HOME / "logs/flow.log", maxBytes=2 * 1024**2, backupCount=3)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    # httpx INFO includes full request URLs (including signed query strings).
    logging.getLogger("httpx").setLevel(logging.WARNING)
    log.setLevel(logging.INFO)

    def stop(*_):
        STOP.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with handoff.QueueLease(HOME, STOP) as lease, worker_owns_daemon():
        if not lease.ready():
            return
        from .menubar import MenuSupervisor
        menu = MenuSupervisor()
        menu.poll()
        from .variant_jobs import split_family, finish_cleanup
        for j in db.jobs():
            clean_torrent = (
                j["kind"] == "torrent" and remote(j["dest"]) and j["options"].get("torrent_policy") == "cleanup"
            )
            if j["state"] == "done" and not split_family(j["options"]) and (
                clean_torrent or (j["kind"] != "torrent" and j["options"].get("auto_cleanup", True))
            ):
                stage = safe_staging(Path(config()["temp_dir"]).expanduser()) / j["id"]
                if stage.is_dir() and not stage.is_symlink():
                    shutil.rmtree(stage)
            if j["state"] in ACTIVE:
                # Only a crash leaves an active row. An orderly stop has
                # already parked torrents. Re-read controls under the DB lock
                # so pause, cancel and removal always win during startup.
                db.interrupted(j["id"], recovering=True)
        for j in db.jobs():
            if split_family(j["options"]) and j["state"] in ("done", "seeding"):
                finish_cleanup(db, j)
        with (QueueSizes(db, STOP) as sizes, concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool,
              StripWorker(STOP) as strips, concurrent.futures.ThreadPoolExecutor(max_workers=1) as diagnostics):
            futures = {}
            checking = None
            while not STOP.is_set():
                futures = {f: job for f, job in futures.items() if not f.done()}
                if not lease.ready(bool(futures) or strips.running):
                    strips.pause()
                    STOP.wait(.1)
                    continue
                menu.poll()
                schedule(HOME)
                poll_daemon_request(db)
                from .removal import drain
                drain(db, {j["id"] for j in futures.values()})
                cfg = config()
                if (cfg.get("youtube_chrome_flow") and (checking is None or checking.done())
                        and chrome_access.check_pending()):
                    checking = diagnostics.submit(chrome_access.answer_checks)
                limit = max(1, min(4, int(cfg["parallelism"])))
                if len(futures) < limit:
                    automatic_serial = any(not job.get("run_requested") and
                                           job["options"].get("mode", "safe") != "fast"
                                           for job in futures.values())
                    job = db.claim_next(limit, allow_serial=not automatic_serial)
                    if job:
                        strips.pause()
                        i18n.LANGUAGE = i18n.saved_language()
                        futures[pool.submit(perform, job)] = job
                        continue
                # Let the transfer claim its own row before starting speculative probes.
                sizes.poll()
                if futures or sizes.pending:
                    strips.pause()
                else:
                    strips.poll(cfg)
                STOP.wait(0.5)
