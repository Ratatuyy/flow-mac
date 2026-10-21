"""Destination progress and wall-time throughput for a whole playlist."""

import time
from statistics import median
from .sizes import positive
from .safety import remote


def job_complete(job):
    return job["state"] in ("done", "seeding") or (
        job.get("kind") == "torrent" and job["meta"].get("torrent_download_complete", False))


def job_size(job):
    if job.get("kind") == "torrent":
        meta = job["meta"]
        return (positive(meta.get("torrent_total_bytes")) or positive(job["options"].get("expected_bytes"))
                or positive(meta.get("_size", {}).get("bytes")) or positive(job.get("bytes_total")))
    return (positive(job.get("bytes_total")) or positive(job["meta"].get("_size", {}).get("bytes"))
            or positive(job["options"].get("expected_bytes")))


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
        return [j for j in jobs if j.get("kind") == "torrent" and j["state"] != "cancelled"
                and (j["id"] in ids or j["group_id"] in groups)]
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


def group_totals(jobs, events, now=None):
    if not jobs:
        return None
    now = time.time() if now is None else now
    received = total = unknown = ready = 0
    approximate = False
    for job in jobs:
        size = job_size(job)
        total += size
        unknown += not bool(size)
        approximate |= bool(job.get("bytes_approx") or job["meta"].get("_size", {}).get("approximate"))
        complete = job_complete(job)
        ready += complete
        if complete:
            received += size
        elif job["state"] in ("uploading", "verifying"):
            received += min(size, positive(job.get("bytes_done"))) if size else positive(job.get("bytes_done"))
    elapsed = work_elapsed(jobs, events, now)
    average = received / elapsed if received and elapsed is not None and elapsed > 0 else None
    fraction = min(received / total, 0.999 if ready < len(jobs) else 1) if total and not unknown else None
    # The displayed all-time mean remains honest; the forecast adapts to the
    # latest completed files and fresh live speed, separately for each phase.
    eta = remaining_time(jobs, events, now) if not unknown else None
    if ready == len(jobs) and not unknown:
        fraction, eta = 1, 0
    result = dict(received=received, total=total, unknown=unknown, ready=ready, count=len(jobs),
                  approximate=approximate and ready < len(jobs), average=average, fraction=fraction, eta=eta, elapsed=elapsed)
    if all(job.get("kind") == "torrent" for job in jobs):
        downloaded = cloud_total = delivered = cloud_unknown = 0
        for job in jobs:
            size = job_size(job)
            timeline = events.get(job["id"], [])
            phase = next((e["state"] for e in reversed(timeline)
                          if e["state"] in ("downloading", "processing", "uploading", "verifying")), job["state"])
            complete = job_complete(job)
            staged = phase in ("uploading", "verifying") or complete
            amount = size if staged else max(positive(job["meta"].get("torrent_downloaded_bytes")),
                                            positive(job.get("bytes_done")))
            downloaded += min(size, amount) if size else amount
            if remote(job["dest"]):
                cloud_total += size
                cloud_unknown += not bool(size)
                delivered += size if complete else (min(size, positive(job.get("bytes_done"))) if staged else 0)
        download_elapsed = work_elapsed(jobs, events, now, phases=("downloading",))
        download_rate = forecast_rate(jobs, events, "downloading", now)
        scope = "До Диска" if cloud_total else "Осталось"
        if eta is None and not unknown and downloaded < total and download_rate:
            blocked = any(j["state"] in ("paused", "error", "waiting_network", "waiting_disk", "waiting_space") for j in jobs if not job_complete(j))
            if not blocked:
                eta, scope = (total - downloaded) / download_rate, "Скачать"
        result.update(torrent=True, received=downloaded,
                      fraction=downloaded / total if total and not unknown else None,
                      average=downloaded / download_elapsed if download_elapsed and downloaded else None,
                      cloud_total=cloud_total, cloud_unknown=cloud_unknown, delivered=delivered, eta=eta, eta_scope=scope)
    return result
