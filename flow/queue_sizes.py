"""Resolve queue sizes independently of the terminal and transfer queue."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time
from .catalog import size_details
from .config import config
from .sizes import positive
from .source_issues import youtube_video_id


class QueueSizes:
    def __init__(self, db, stop):
        self.db, self.stop = db, stop
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="flow-sizes")
        self.pending = {}
        self.last_poll = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.stop.set()
        self.pool.shutdown(wait=True, cancel_futures=True)

    def resolve(self, job):
        try:
            if job["kind"] == "upload":
                from .safety import transfer_file, tree_size

                path = Path(job["source"]).expanduser()
                if path.is_file():
                    size = path.stat().st_size if transfer_file(path) else 0
                else:
                    size = tree_size(path, cancel=self.stop.is_set, include=transfer_file)
                return {"bytes": size, "approximate": False}
            options = {**config(), **job["options"]}
            if youtube_video_id(job["source"]):
                # Background estimates must never open a browser store or use
                # a cookie file, even after an explicit sign-in in the menu.
                return size_details({"webpage_url": job["source"]}, options,
                                    cancel=self.stop.is_set, public_only=True)
            return size_details({"webpage_url": job["source"]}, options, cancel=self.stop.is_set)
        except Exception:
            return {"bytes": 0, "approximate": True}

    def poll(self):
        if self.stop.is_set():
            return
        for future, jid in list(self.pending.items()):
            if future.done():
                del self.pending[future]
                self.db.size_estimate(jid, future.result())
        if len(self.pending) >= 2 or time.monotonic() - self.last_poll < 1:
            return
        self.last_poll = time.monotonic()
        busy = set(self.pending.values())
        for job in self.db.jobs():
            if len(self.pending) >= 2:
                break
            if (job["kind"] not in ("video", "upload") or job["state"] in ("done", "cancelled", "seeding")
                    or (job["kind"] == "video" and youtube_video_id(job["source"]) and job["state"] != "queued")
                    or job["id"] in busy or positive(job["meta"].get("_size", {}).get("bytes"))
                    or time.time() - job["meta"].get("_size_checked", 0) < 300):
                continue
            self.pending[self.pool.submit(self.resolve, job)] = job["id"]
