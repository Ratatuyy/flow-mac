"""Destination progress and wall-time throughput for a whole playlist."""

import time
from .sizes import positive


def display_group(jobs):
    pending = [j for j in jobs if j["state"] not in ("done", "cancelled", "seeding")]
    focus = pending[0] if pending else max((j for j in jobs if j["state"] != "cancelled"),
                                          key=lambda j: j["created"], default=None)
    if not focus:
        return []
    if focus["group_id"]:
        return [j for j in jobs if j["group_id"] == focus["group_id"] and j["state"] != "cancelled"]
    return pending or [focus]


def group_totals(jobs, events, now=None):
    if not jobs:
        return None
    now = time.time() if now is None else now
    received = total = unknown = ready = 0
    approximate = False
    intervals = []
    active = {"analyzing", "downloading", "processing", "uploading", "verifying"}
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
        timeline = events.get(job["id"], [])
        for index, event in enumerate(timeline):
            if event["state"] not in active:
                continue
            end = timeline[index + 1]["at"] if index + 1 < len(timeline) else job.get("finished") or now
            if end > event["at"]:
                intervals.append((event["at"], min(now, end)))
    # Parallel jobs share elapsed wall time; adding their durations would
    # understate throughput. Pauses/retry waits are outside these intervals.
    elapsed = 0
    edge = None
    for start, end in sorted(intervals):
        start = max(start, edge) if edge is not None else start
        elapsed += max(0, end - start)
        edge = max(end, edge) if edge is not None else end
    average = received / elapsed if received and elapsed > 0 else None
    fraction = min(received / total, 0.999 if ready < len(jobs) else 1) if total and not unknown else None
    eta = max(0, total - received) / average if average and not unknown else None
    if ready == len(jobs) and not unknown:
        fraction, eta = 1, 0
    return dict(received=received, total=total, unknown=unknown, ready=ready, count=len(jobs),
                approximate=approximate and ready < len(jobs), average=average, fraction=fraction, eta=eta)
