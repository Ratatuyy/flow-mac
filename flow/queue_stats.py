"""Destination progress and wall-time throughput for a whole playlist."""

import time
from pathlib import PurePosixPath
from statistics import median
from .sizes import positive
from .safety import remote
from .i18n import translate as _t


def job_complete(job):
    return job["state"] in ("done", "seeding") or (
        job.get("kind") == "torrent" and job["meta"].get("torrent_download_complete", False))


def job_size(job):
    if positive(job.get("meta", {}).get("variants_total_bytes")):
        return positive(job["meta"]["variants_total_bytes"])
    if job.get("kind") == "torrent":
        meta = job["meta"]
        return (positive(meta.get("torrent_total_bytes")) or positive(job["options"].get("expected_bytes"))
                or positive(meta.get("_size", {}).get("bytes")) or positive(job.get("bytes_total")))
    return (positive(job.get("bytes_total")) or positive(job["meta"].get("_size", {}).get("bytes"))
            or positive(job["options"].get("expected_bytes")))


def transfer_eta(job, now=None):
    """Current transfer only; heartbeat messages may omit the engine's ETA."""
    now = time.time() if now is None else now
    local_copy = job['state'] == 'processing' and job.get('meta', {}).get('local_copy_step') in ('copying', 'final_copy')
    cloud_check = job.get('kind') == 'cloud' and job['state'] == 'verifying'
    if not (job['state'] in ('uploading', 'downloading') or local_copy or cloud_check) or not 0 <= now - job.get('progress_at', 0) < 8:
        return None
    known = positive(job.get('eta'))
    if known:
        return known
    speed, total = positive(job.get('speed')), positive(job.get('bytes_total'))
    if speed and total:
        return max(0, total - positive(job.get('bytes_done'))) / speed
    return None


def phase_duration(timeline, phase):
    """Last attempt only: an interrupted attempt must not poison the forecast."""
    indices = [i for i, event in enumerate(timeline) if event["state"] == phase]
    if not indices or indices[-1] + 1 >= len(timeline):
        return None
    index = indices[-1]
    return max(0, timeline[index + 1]["at"] - timeline[index]["at"])


def recent_phase_rate(jobs, events, phase):
    samples = []
    for job in jobs:
        available = ("done", "seeding", "processing", "uploading", "verifying") if phase == "downloading" else ("done", "seeding", "verifying")
        if job["state"] not in available:
            continue
        timeline = events.get(job["id"], [])
        duration = phase_duration(timeline, phase)
        size = job_size(job)
        # Torrent uploads contain one phase per file. The last file's duration
        # cannot be used as the transfer time of the entire torrent.
        if phase == "uploading" and job.get("kind") == "torrent":
            continue
        # A resumed ready file or an already-existing cloud copy can pass
        # through a phase in milliseconds without actually transferring bytes.
        if duration is not None and duration >= 1 and size:
            samples.append((timeline[-1]["at"], size, duration))
    samples = sorted(samples, reverse=True)[:3]
    return sum(s[1] for s in samples) / sum(s[2] for s in samples) if samples else None


def forecast_rate(jobs, events, phase, now):
    historical = recent_phase_rate(jobs, events, phase)
    live, ages = [], []
    for job in jobs:
        if job["state"] != phase or now - job.get("progress_at", 0) > 8 or not job.get("speed"):
            continue
        starts = [e["at"] for e in events.get(job["id"], []) if e["state"] == phase]
        age = now - starts[-1] if starts else 0
        if age >= 5 and job.get("bytes_done", 0) > 0:
            live.append(job["speed"])
            ages.append(age)
    if not live:
        return historical
    current = sum(live) / len(live)
    if historical is None:
        return current
    weight = min(0.7, min(ages) / 60 * 0.7)
    return historical * (1 - weight) + current * weight


def remaining_time(jobs, events, now):
    pending = [j for j in jobs if not job_complete(j)]
    if not pending:
        return 0
    # Future encoding time and final compressed sizes are not known yet.
    if any(j.get("meta", {}).get("variants_total_bytes") or j.get("kind") == "variant" for j in pending):
        return None
    if any(j["state"] in ("paused", "error", "waiting_network", "waiting_disk", "waiting_space") for j in pending):
        return None
    download = forecast_rate(jobs, events, "downloading", now)
    upload = forecast_rate(jobs, events, "uploading", now)
    overheads = {}
    completed = sorted((j for j in jobs if j["state"] in ("done", "seeding")),
                       key=lambda j: j.get("finished") or j["created"], reverse=True)[:3]
    for phase, fallback in (("processing", 3), ("verifying", 2)):
        durations = [phase_duration(events.get(j["id"], []), phase) for j in completed]
        overheads[phase] = median([v for v in durations if v is not None]) if any(v is not None for v in durations) else fallback
    seconds = 0
    for job in pending:
        size = job_size(job)
        if not size:
            return None
        phase = job["state"]
        timeline = events.get(job["id"], [])
        prepared = any(e["state"] == "uploading" for e in timeline)
        needs_download = job.get("kind", "video") != "upload" and phase in ("queued", "analyzing", "downloading") and not prepared
        if needs_download:
            if not download:
                return None
            remaining = max(0, size - positive(job.get("bytes_done"))) if phase == "downloading" else size
            seconds += remaining / download
        unfinished_torrent = job.get("kind") == "torrent" and positive(job.get("bytes_done")) < size
        if remote(job["dest"]) and (phase != "verifying" or unfinished_torrent):
            if not upload:
                return None
            remaining = max(0, size - positive(job.get("bytes_done"))) if phase in ("uploading", "verifying") else size
            seconds += remaining / upload
        for step in ("processing", "verifying"):
            if step == "processing" and phase in ("uploading", "verifying"):
                continue
            budget = overheads[step]
            starts = [e["at"] for e in timeline if e["state"] == step]
            if phase == step and starts:
                budget = max(0, budget - (now - starts[-1]))
            seconds += budget
    if all(j["options"].get("mode") == "fast" for j in pending):
        seconds /= min(len(pending), max(1, int(pending[0]["options"].get("parallelism", 2))))
    return seconds


def display_group(jobs):
    pending = [j for j in jobs if j["state"] != "cancelled" and not job_complete(j)]
    focus = pending[0] if pending else max((j for j in jobs if j["state"] != "cancelled"),
                                          key=lambda j: j["created"], default=None)
    if not focus:
        return []
    if focus.get("kind") == "torrent":
        torrents = [j for j in pending if j.get("kind") == "torrent"]
        groups = {j["group_id"] for j in torrents if j["group_id"]}
        ids = {j["id"] for j in torrents} | {focus["id"]}
        if focus["group_id"]:
            groups.add(focus["group_id"])
        torrent_ids = {j["id"] for j in jobs if j.get("kind") == "torrent"
                       and (j["id"] in ids or j["group_id"] in groups)}
        return [j for j in jobs if j["state"] != "cancelled" and (
            j["id"] in torrent_ids or j["options"].get("variant_parent") in torrent_ids)]
    if focus["group_id"]:
        return [j for j in jobs if j["group_id"] == focus["group_id"] and j["state"] != "cancelled"]
    return pending or [focus]


def work_elapsed(jobs, events, now=None, *, phases=None):
    """Active wall time, retained across phases/restarts; parallel work counts once."""
    now = time.time() if now is None else now
    intervals = []
    started = False
    active = set(phases) if phases is not None else {"analyzing", "downloading", "processing", "uploading", "verifying"}
    for job in jobs:
        timeline = events.get(job["id"], [])
        for index, event in enumerate(timeline):
            if event["state"] not in active:
                continue
            started = True
            end = timeline[index + 1]["at"] if index + 1 < len(timeline) else job.get("finished") or now
            start, end = event["at"], min(now, end)
            if end > start:
                intervals.append((start, end))
    if not started:
        return None
    elapsed, edge = 0, None
    for start, end in sorted(intervals):
        start = max(start, edge) if edge is not None else start
        elapsed += max(0, end - start)
        edge = max(end, edge) if edge is not None else end
    return elapsed


def transfer_phase(job, events):
    """Keep the last byte-producing phase visible during pauses and retries."""
    phases = ("downloading", "processing", "uploading", "verifying")
    if job["state"] in phases:
        return job["state"]
    return next((e["state"] for e in reversed(events.get(job["id"], []))
                 if e["state"] in phases), job["state"])


def writes_directly(job):
    if remote(job["dest"]):
        return False
    plan = job["options"].get("video_variants")
    return job.get("kind") == "torrent" or (
        job.get("kind") == "cloud" and (not plan or "destination" in plan.get("original", []))
    )


def local_target(jobs):
    mounts = {PurePosixPath(j["dest"]).parts[2] if j["dest"].startswith("/Volumes/") and
              len(PurePosixPath(j["dest"]).parts) >= 3 else "" for j in jobs}
    if len(mounts) != 1:
        return _t("Разные диски")
    name = mounts.pop()
    return (name[:15] + "…" if len(name) > 16 else name) or _t("На MacBook")


def group_totals(jobs, events, now=None):
    if not jobs:
        return None
    now = time.time() if now is None else now
    all_work_jobs = jobs
    source_only = [j for j in jobs if j["options"].get("split_variants") and not
                   j["options"].get("video_variants", {}).get("original")]
    deliveries = [j for j in jobs if j not in source_only]
    if source_only and deliveries and any(job_size(j) for j in deliveries):
        jobs = deliveries
    total = sum(job_size(j) for j in jobs)
    unknown = sum(not bool(job_size(j)) for j in jobs)
    ready = sum(job_complete(j) for j in jobs)
    approximate = any(j.get("bytes_approx") or j["meta"].get("_size", {}).get("approximate") or j["meta"].get("variants_size_approximate") for j in jobs)
    downloaded = delivered = cloud_total = cloud_unknown = cloud_delivered = 0
    destination_started = False
    for job in jobs:
        size = job_size(job)
        complete = job_complete(job)
        phase = transfer_phase(job, events)
        is_cloud = bool(remote(job["dest"]))
        # Processing is local publication, but cloud processing may only be
        # merging audio/video. A download never counts as cloud delivery.
        publishing = phase in (("uploading", "verifying") if is_cloud else ("processing", "uploading", "verifying"))
        if phase == "downloading" and writes_directly(job):
            publishing = True
        started = complete or publishing or any(
            e["state"] == "uploading" for e in events.get(job["id"], []))
        destination_started |= started
        amount = positive(job.get("bytes_done"))
        staged = phase in ("processing", "uploading", "verifying") or complete
        local = size if staged else max(amount, positive(job["meta"].get("torrent_downloaded_bytes")))
        downloaded += min(size, local) if size else local
        arrived = size if complete else (amount if publishing else 0)
        if job["meta"].get("variants_total_bytes") and not complete:
            receipts = job["meta"].get("variant_receipts", {})
            arrived = sum(r["size"] for r in receipts.values())
            active_target = job["meta"].get("variant_active_target")
            if publishing and active_target and active_target not in receipts:
                if phase == "verifying":
                    arrived += positive(job["meta"].get("upload_confirmed_bytes")) if job["meta"].get("upload_dest") == active_target else 0
                else:
                    arrived += amount
            started = bool(receipts) or publishing
            destination_started |= started
        arrived = min(size, arrived) if size else arrived
        delivered += arrived
        if is_cloud:
            cloud_total += size
            cloud_unknown += not bool(size)
            cloud_delivered += arrived
    # Before publication starts, show useful staging progress. Once it starts,
    # every byte and percent in the footer refers to the final destination.
    received = delivered if destination_started else downloaded
    elapsed = work_elapsed(all_work_jobs, events, now)
    average = received / elapsed if received and elapsed is not None and elapsed > 0 else None
    fraction = min(received / total, 0.999 if ready < len(jobs) else 1) if total and not unknown else None
    eta = remaining_time(jobs, events, now) if not unknown else None
    scope = _t("До Диска") if cloud_total else _t("Осталось")
    if eta is None and not unknown and not destination_started and downloaded < total:
        download_rate = forecast_rate(jobs, events, "downloading", now)
        blocked = any(j["state"] in ("paused", "error", "waiting_network", "waiting_disk", "waiting_space")
                      for j in jobs if not job_complete(j))
        if download_rate and not blocked:
            eta, scope = (total - downloaded) / download_rate, _t("Скачать")
    if eta is None and any(j.get('kind') == 'variant' for j in jobs):
        uploads = [j for j in jobs if j['state'] == 'uploading']
        if len(uploads) == 1 and transfer_eta(uploads[0], now) is not None:
            # Future encoding cannot be forecast from network speed. Name the
            # current transfer explicitly, rather than presenting it as total ETA.
            eta, scope = transfer_eta(uploads[0], now), _t('Отправка')
    if ready == len(jobs) and not unknown:
        fraction, eta = 1, 0
    cloud_only = all(remote(j["dest"]) for j in jobs)
    target = _t("В облако") if cloud_only else _t("В назначение")
    if not any(remote(j["dest"]) for j in jobs):
        target = local_target(jobs)
    if cloud_only and all(j["dest"].split(":", 1)[0].startswith("gdrive") for j in jobs):
        target = _t("Google Диск")
    if any(j["meta"].get("variants_total_bytes") or j.get("kind") == "variant" for j in jobs):
        target = _t("Версии видео")
    if not destination_started and not all(writes_directly(j) for j in jobs):
        target = _t("Временно на Mac") if not cloud_only else _t("На MacBook")
    return dict(received=received, total=total, unknown=unknown, ready=ready, count=len(jobs),
                approximate=bool(approximate and ready < len(jobs)), average=average, fraction=fraction,
                eta=eta, elapsed=elapsed, eta_scope=scope, target=target,
                staging=not destination_started, torrent=all(j.get("kind") == "torrent" for j in jobs),
                cloud_total=cloud_total, cloud_unknown=cloud_unknown, delivered=cloud_delivered)
