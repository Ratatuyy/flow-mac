"""Read-only local volume and cloud quota snapshots for the header."""

import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from .config import tool, GIB
from .process import json_run
from .safety import remote


def capacity_snapshot(destination, watch_root=""):
    result = {"mac": shutil.disk_usage(Path.home()).free, "external": [], "cloud": None, "cloud_state": "none"}
    if sys.platform == "darwin":
        try:
            raw = subprocess.run(["/usr/sbin/diskutil", "list", "-plist", "external"],
                                 capture_output=True, timeout=5, check=True)
            disks = plistlib.loads(raw.stdout).get("AllDisksAndPartitions", [])
            for disk in disks:
                # APFS volumes may be nested below containers. Only mounted
                # external storage is inspected; disk images/internal volumes
                # are not mistaken for a second MacBook disk.
                pending = [disk]
                while pending:
                    entry = pending.pop()
                    pending.extend(entry.get("Partitions", []))
                    pending.extend(entry.get("APFSVolumes", []))
                    mount = entry.get("MountPoint")
                    if mount and Path(mount).is_dir():
                        result["external"].append((entry.get("VolumeName") or Path(mount).name,
                                                   shutil.disk_usage(mount).free))
        except (OSError, ValueError, subprocess.SubprocessError):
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
        return f"{value / GIB:.0f} ГиБ"

    items = ["Свободно: MacBook " + (free(snapshot["mac"]) if snapshot.get("mac") is not None else "…")]
    for name, value in snapshot.get("external", []):
        name = name[:16] + "…" if len(name) > 17 else name
        items.append(f"Внешний {name}: {free(value)}")
    state = snapshot.get("cloud_state", "loading")
    cloud = free(snapshot["cloud"]) if state == "ready" else "…" if state == "loading" else "недоступно"
    if state != "none":
        label = "Google Диск" if snapshot.get("cloud_remote", "gdrive:").startswith("gdrive") else "Облако"
        items.append(label + " " + cloud)
    items += [f"Очередь {active}", f"Резерв {reserve:g} ГиБ"]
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
