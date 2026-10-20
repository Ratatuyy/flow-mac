"""Read-only local volume and cloud quota snapshots for the header."""

import re
import shutil
import subprocess
from pathlib import Path
from .config import tool, GIB
from .process import json_run
from .safety import remote


def capacity_snapshot(destination, watch_root=""):
    result = {"mac": shutil.disk_usage(Path.home()).free, "storage": None,
              "storage_state": "disconnected", "cloud": None, "cloud_state": "none"}
    try:
        mounts = subprocess.run(["/sbin/mount"], capture_output=True, text=True, timeout=5, check=True).stdout
        for line in mounts.splitlines():
            match = re.search(r" on (.+) \(([^,)]+)", line)
            if not match:
                continue
            mount, filesystem = match.groups()
            # The requested NAS only. diskutil's "external" list can include
            # CoreSimulator disk images and misses SMB shares entirely.
            if Path(mount).name != "Storage" or filesystem not in ("smbfs", "nfs", "afpfs"):
                continue
            result["storage_state"] = "unavailable"
            usage = subprocess.run(["/bin/df", "-kP", mount], capture_output=True, text=True, timeout=5, check=True)
            result.update(storage=int(usage.stdout.splitlines()[-1].split()[3]) * 1024, storage_state="ready")
            break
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
        return f"{value / 10**9:.0f} ГБ"

    items = ["Свободно: MacBook " + (free(snapshot["mac"]) if snapshot.get("mac") is not None else "…")]
    storage_state = snapshot.get("storage_state", "loading")
    storage = free(snapshot["storage"]) if storage_state == "ready" else {
        "loading": "…", "disconnected": "не подключён", "unavailable": "недоступно"}.get(storage_state, "…")
    items.append("Storage " + storage)
    state = snapshot.get("cloud_state", "loading")
    cloud = free(snapshot["cloud"]) if state == "ready" else "…" if state == "loading" else "недоступно"
    if state != "none":
        label = "Google Диск" if snapshot.get("cloud_remote", "gdrive:").startswith("gdrive") else "Облако"
        items.append(label + " " + cloud)
    items += [f"Очередь {active}", f"Резерв {reserve * GIB / 10**9:.0f} ГБ"]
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
