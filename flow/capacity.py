"""Read-only local volume and cloud quota snapshots for the header."""

import re
import shutil
import subprocess
from pathlib import Path
from .config import tool, GIB
from .process import json_run
from .safety import remote
from .i18n import translate as _t


def mounted_volumes():
    """Only Finder volumes, never simulator images or the internal root."""
    try:
        output = subprocess.run(["/sbin/mount"], capture_output=True, text=True, timeout=5, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    volumes = []
    for line in output.splitlines():
        match = re.search(r" on (/Volumes/[^/]+) \(([^,)]+)", line)
        if not match or "nobrowse" in line[match.end():].split(")")[0]:
            continue
        if match[1].isprintable() and not Path(match[1]).name.startswith("."):
            volumes.append(match[1])
    return sorted(set(volumes), key=str.casefold)


def capacity_snapshot(destination, watch_root="", volume="/Volumes/Storage"):
    result = {"mac": shutil.disk_usage(Path.home()).free, "storage": None,
              "storage_state": "disconnected", "cloud": None, "cloud_state": "none"}
    try:
        result["storage_label"] = Path(volume).name if volume else ""
        if volume and volume in mounted_volumes():
            result["storage_state"] = "unavailable"
            usage = subprocess.run(["/bin/df", "-kP", volume], capture_output=True, text=True, timeout=5, check=True)
            row = usage.stdout.splitlines()[-1]
            fields = re.search(r"\s(\d+)\s+\d+%\s+" + re.escape(volume) + r"\s*$", row)
            if fields:
                result.update(storage=int(fields[1]) * 1024, storage_state="ready")
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        pass
    cloud = next((value.split(":", 1)[0] + ":" for value in (destination, watch_root) if remote(value)), None)
    if cloud:
        result.update(cloud_state="unavailable", cloud_remote=cloud)
        try:
            quota = json_run([tool("rclone"), "about", cloud, "--json", "--retries", "1",
                              "--low-level-retries", "1", "--contimeout", "5s", "--timeout", "10s"], timeout=15)
            if quota.get("free") is not None:
                result.update(cloud=int(quota["free"]), cloud_state="ready")
            elif quota.get("total") is not None and quota.get("used") is not None:
                result.update(cloud=max(0, int(quota["total"]) - int(quota["used"])), cloud_state="ready")
        except Exception:
            pass  # A quota failure must never block the interface or queue.
    return result


def capacity_label(snapshot, active, reserve, width):
    def free(value):
        return _t('{:.0f} ГБ').format(value / 10**9)

    items = [_t("Свободно: MacBook ") + (free(snapshot["mac"]) if snapshot.get("mac") is not None else "…")]
    storage_state = snapshot.get("storage_state", "loading")
    storage = free(snapshot["storage"]) if storage_state == "ready" else {
        "loading": "…", "disconnected": _t("не подключён"), "unavailable": _t("недоступно")}.get(storage_state, "…")
    if name := snapshot.get("storage_label", "Storage"):
        items.append(name + " " + storage)
    state = snapshot.get("cloud_state", "loading")
    cloud = free(snapshot["cloud"]) if state == "ready" else "…" if state == "loading" else _t("недоступно")
    if state != "none":
        label = _t("Google Диск") if snapshot.get("cloud_remote", "gdrive:").startswith("gdrive") else _t("Облако")
        items.append(label + " " + cloud)
    items += [_t('Очередь {}').format(active), _t('Резерв {:.0f} ГБ').format(reserve * GIB / 10**9)]
    # Wrap only between indicators. Narrow windows keep all quotas visible.
    lines, current = [], ""
    for item in items:
        candidate = current + (" · " if current else "") + item
        if current and len(candidate) > width:
            lines.append(current)
            current = item
        else:
            current = candidate
    return "\n".join([*lines, current])
