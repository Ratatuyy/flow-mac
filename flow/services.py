from __future__ import annotations

import os
import plistlib
import re
import subprocess
import sys
import time
from pathlib import Path
from .config import HOME, config, init_paths, tool
from .db import Database
from .process import run
from .safety import FlowError
from .i18n import translate as _t

LABELS = {
    "worker": "com.flow.manager.worker",
    "watch": "com.flow.manager.watch",
    "torrent": "com.flow.manager.transmission",
}


def service_file(name):
    return Path.home() / "Library/LaunchAgents" / (LABELS[name] + ".plist")


def owns_services():
    """launchd labels are shared by every Flow profile of the same macOS user."""
    import pwd

    user_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    return Path.home() == user_home and HOME == user_home / "Library/Application Support/Flow"


def service_info(name):
    if not owns_services():
        return ""
    result = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{LABELS[name]}"],
                            capture_output=True, text=True, timeout=8)
    return result.stdout if result.returncode == 0 else ""


def wait_for_worker(attempts=100):
    """launchctl can report success while the new process is still starting."""
    previous = None
    for _ in range(attempts):
        info = service_info("worker")
        match = re.search(r"(?m)^\s*pid = (\d+)\s*$", info)
        pid = match[1] if match and "state = running" in info else None
        try:
            owner = (HOME / "worker.lock").read_text().strip()
        except OSError:
            owner = None
        if pid and pid == owner == previous:
            return
        previous = pid if pid == owner else None
        time.sleep(.1)
    raise FlowError(_t("Очередь не подтвердила запуск. Повторите запуск из настроек Flow."))


def torrent_command():
    cfg = config()
    try:
        binary = tool("transmission-daemon")
    except RuntimeError:
        raise FlowError(_t("Не найден transmission-daemon. Установите Transmission в быстрой настройке Flow.")) from None
    return [
        binary,
        "--foreground",
        "--paused",
        "--config-dir",
        str(HOME / "transmission"),
        "--port",
        str(cfg["torrent_port"]),
        "--rpc-bind-address",
        "127.0.0.1",
        "--no-auth",
        "--allowed",
        "127.0.0.1",
        "--portmap" if cfg.get("torrent_port_mapping") is True else "--no-portmap",
    ]


def install_service(name, enabled=None):
    if name != "torrent" and not owns_services():
        raise FlowError(_t("В отдельном профиле запуск служб macOS отключён. Для своей очереди выполните flow worker."))
    if enabled is None:
        enabled = config().get("autostart", True) if name == "worker" else False
    init_paths()
    if name == "torrent":
        args = torrent_command()
        from .torrent_supervisor import start_daemon

        start_daemon(args, HOME / "logs" / "torrent.log")
        return
    from . import mac_agent
    try:
        bundle = mac_agent.installed_bundle(strict=True) if name == "worker" else None
        if bundle:
            mac_agent.verify(bundle)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise FlowError(_t("Не удалось проверить Flow.app. Повторите установку Flow.")) from None
    if bundle:
        args = [str(bundle / mac_agent.MAIN), "--worker"]
    else:
        args = [sys.executable, "-m", "flow", "worker" if name == "worker" else "watch-server"]
    p = service_file(name)
    p.parent.mkdir(exist_ok=True)
    data = {
        "Label": LABELS[name],
        "ProgramArguments": args,
        "RunAtLoad": enabled,
        "KeepAlive": {"SuccessfulExit": False} if enabled else False,
        "WorkingDirectory": str(HOME),
        "EnvironmentVariables": {"PATH": os.environ.get("PATH", "")},
        "StandardOutPath": str(HOME / "logs" / (name + ".log")),
        "StandardErrorPath": str(HOME / "logs" / (name + ".log")),
        "ThrottleInterval": 10,
        # Transfers are requested by the user; Background throttles their I/O.
        "ProcessType": "Interactive",
    }
    if bundle:
        data["AssociatedBundleIdentifiers"] = [mac_agent.IDENTIFIER]
    # Own Flow service files only; no existing third-party service is edited.
    p.write_bytes(plistlib.dumps(data))
    p.chmod(0o600)
    domain = f"gui/{os.getuid()}"
    if not service_info(name):
        result = subprocess.run(["launchctl", "bootstrap", domain, str(p)], capture_output=True, timeout=12)
        if result.returncode and not service_info(name):
            raise FlowError(_t("macOS не зарегистрировала службу Flow. Проверьте фоновые процессы в настройках macOS."))
    status = subprocess.run(
        ["launchctl", "kickstart", f"gui/{os.getuid()}/{LABELS[name]}"], capture_output=True, text=True
    )
    if status.returncode:
        raise FlowError(_t("Не удалось запустить службу Flow: ") + status.stderr[-300:])
    if name == "worker":
        wait_for_worker()


def configure_autostart(enabled):
    if not owns_services():
        return
    p = service_file("worker")
    if p.exists():
        data = plistlib.loads(p.read_bytes())
        data["RunAtLoad"] = bool(enabled)
        data["KeepAlive"] = {"SuccessfulExit": False} if enabled else False
        p.write_bytes(plistlib.dumps(data))
        p.chmod(0o600)


def stop_service(name):
    if not owns_services():
        return False
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABELS[name]}"], capture_output=True, timeout=12)
    # A process may exit before launchd actually releases its registration.
    for _ in range(100):
        if not service_info(name):
            return True
        time.sleep(.1)
    raise FlowError(_t("Служба Flow ещё останавливается. Повторите позже."))


def running(name):
    return "state = running" in service_info(name)


def ensure_worker():
    if not running("worker"):
        install_service("worker")


def notify(title, message, key="general", cooldown=60):
    if not config().get("notifications"):
        return
    db = Database()
    last = db.setting("notification:" + key, 0)
    if time.time() - last < cooldown:
        return
    db.set_setting("notification:" + key, time.time())
    script = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
    subprocess.run(["/usr/bin/osascript", "-e", script, title, message], capture_output=True, timeout=10)


def doctor(cloud=True):
    import shutil

    result = []
    for name in ("yt-dlp", "ffmpeg", "ffprobe", "rclone", "transmission-daemon"):
        try:
            p = tool(name)
            flag = (
                "--version"
                if name in ("yt-dlp", "transmission-daemon")
                else "version"
                if name == "rclone"
                else "-version"
            )
            out = run([p, flag], timeout=15).splitlines()
            result.append((name, True, out[0] if out else p))
        except Exception as e:
            result.append((name, False, str(e)))
    free = shutil.disk_usage(HOME).free / 1024**3
    result.append((_t("Свободное место"), free >= config()["min_free_gib"], _t('{:.2f} ГБ').format(free * 1024**3 / 10**9)))
    if cloud:
        from .storage import remotes

        try:
            rs = remotes()
            result.append((_t("Облака"), True, ", ".join(rs)))
            selected = {
                str(config()[k]).split(":", 1)[0] + ":"
                for k in ("destination", "watch_root")
                if ":" in str(config()[k]) and not str(config()[k]).startswith("/")
            }
            for r in sorted(selected):
                run([tool("rclone"), "lsf", r, "--max-depth", "1", "--dirs-only", "--retries", "1"], timeout=60)
            result.append(
                (_t("Авторизация выбранных облаков"), True, ", ".join(sorted(selected)) or _t("Выбрано локальное хранение"))
            )
        except Exception as e:
            result.append((_t("Авторизация облаков"), False, str(e)))
    return result


def support_report():
    """Offline allowlist only. Never include tool output, sources or free-form errors."""
    import platform
    from . import __version__
    from .db import STATES

    checks = {name: bool(ok) for name, ok, _ in doctor(cloud=False)}
    names = ("yt-dlp", "ffmpeg", "ffprobe", "rclone", "transmission-daemon")
    with Database().connect() as c:
        counts = {state: count for state, count in c.execute("SELECT state, COUNT(*) FROM jobs GROUP BY state")
                  if state in STATES and state not in ("done", "cancelled")}
    try:
        worker_running = running("worker")
    except OSError:
        worker_running = None
    return {
        "flow": __version__,
        "macOS": platform.mac_ver()[0] or None,
        "python": platform.python_version(),
        "tools": {name: checks.get(name, False) for name in names},
        "worker_running": worker_running,
        "space_above_reserve": checks.get(_t("Свободное место")),
        "queue": counts,
    }
