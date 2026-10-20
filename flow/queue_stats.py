"""Destination progress and wall-time throughput for a whole playlist."""

import time
from statistics import median
from .sizes import positive
from .safety import remote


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
        size = positive(job.get("bytes_total"))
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
    pending = [j for j in jobs if j["state"] not in ("done", "seeding")]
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
        size = positive(job.get("bytes_total")) or positive(job["meta"].get("_size", {}).get("bytes"))
        size = size or positive(job["options"].get("expected_bytes"))
        if not size or job.get("kind") == "torrent":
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
        if remote(job["dest"]) and phase != "verifying":
            if not upload:
                return None
            remaining = max(0, size - positive(job.get("bytes_done"))) if phase == "uploading" else size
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
    pending = [j for j in jobs if j["state"] not in ("done", "cancelled", "seeding")]
    focus = pending[0] if pending else max((j for j in jobs if j["state"] != "cancelled"),
                                          key=lambda j: j["created"], default=None)
    if not focus:
        return []
    if focus["group_id"]:
        return [j for j in jobs if j["group_id"] == focus["group_id"] and j["state"] != "cancelled"]
    return pending or [focus]


def work_elapsed(jobs, events, now=None):
    """Active wall time, retained across phases/restarts; parallel work counts once."""
    now = time.time() if now is None else now
    intervals = []
    started = False
    active = {"analyzing", "downloading", "processing", "uploading", "verifying"}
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
        size = positive(job.get("bytes_total")) or positive(job["meta"].get("_size", {}).get("bytes"))
        size = size or positive(job["options"].get("expected_bytes"))
        total += size
        unknown += not bool(size)
        approximate |= bool(job.get("bytes_approx") or job["meta"].get("_size", {}).get("approximate"))
        complete = job["state"] in ("done", "seeding")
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
    return dict(received=received, total=total, unknown=unknown, ready=ready, count=len(jobs),
                approximate=approximate and ready < len(jobs), average=average, fraction=fraction, eta=eta, elapsed=elapsed)
