"""Bounded, serial, metadata-only folder sizing outside the playback/listing path."""
from __future__ import annotations

import threading
import time

from .config import tool
from .process import json_run
from .safety import FlowError, destination, remote
from .storage import listing
from .i18n import translate as _t


def folder_size(path, *, cancel=None):
    path = destination(path)
    if remote(path):
        data = json_run([tool("rclone"), "size", path, "--json", "--fast-list",
                         "--retries", "1", "--low-level-retries", "2", "--contimeout", "10s",
                         "--timeout", "20s", "--max-duration", "180s"], timeout=185, cancel=cancel)
        if not isinstance(data, dict) or any(not isinstance(data.get(k), int) or data[k] < 0
                                             for k in ("bytes", "count")):
            raise FlowError(_t("Хранилище не сообщило размер папки"))
        return {"bytes": data["bytes"], "count": data["count"], "unknown": max(0, data.get("sizeless", 0))}
    files = [f for f in listing(path, recursive=True, cancel=cancel) if not f["IsDir"]]
    return {"bytes": sum(max(0, f.get("Size", -1)) for f in files), "count": len(files),
            "unknown": sum(f.get("Size", -1) < 0 for f in files)}


class FolderTotals:
    def __init__(self):
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.values = {}
        self.running = False

    def get(self, path, *, refresh=False):
        with self.lock:
            old = self.values.get(path)
            ttl = 30 if old and old["state"] == "error" else 300
            if old and (old["state"] == "loading" or (not refresh and time.monotonic() - old["at"] < ttl)):
                return dict(old)
            if self.closed.is_set():
                return {"state": "error", "error": _t("Служба просмотра завершает работу")}
            if len(self.values) >= 64 and path not in self.values:
                victim = next((p for p, v in self.values.items() if v["state"] != "loading"), None)
                if victim is None:
                    return {"state": "loading"}
                self.values.pop(victim)
            self.values[path] = {"state": "loading", "at": time.monotonic()}
            if not self.running:
                self.running = True
                threading.Thread(target=self._drain, daemon=True, name="flow-folder-size").start()
            return dict(self.values[path])

    def _drain(self):
        while not self.closed.is_set():
            with self.lock:
                path = next((p for p, v in self.values.items() if v["state"] == "loading"), None)
                if path is None:
                    self.running = False
                    return
            try:
                value = {"state": "ready", **folder_size(path, cancel=self.closed.is_set)}
            except Exception:
                # Do not expose command output, access URLs or account details in the footer.
                value = {"state": "error", "error": _t("Размер недоступен · нажмите «Обновить», чтобы повторить")}
            with self.lock:
                self.values[path] = {**value, "at": time.monotonic()}
        with self.lock:
            self.running = False

    def close(self):
        self.closed.set()
