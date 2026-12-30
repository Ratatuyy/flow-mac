"""A small, optional macOS companion. No HTTP listener, credentials or task URLs."""
from __future__ import annotations

import fcntl
import json
import math
import os
from pathlib import Path
import platform
import select
import sqlite3
import subprocess
import sys
import tempfile
import time

from . import i18n, desktop
from .appearance import PALETTES
from .config import HOME, DEFAULTS, config, pretty_bytes, save_config
from .db import ACTIVE, Database, STATES
from .history import pause_times
from .i18n import translate as _t
from .queue_stats import transfer_eta
from .safety import FlowError
from .sizes import byte_progress
from .variant_jobs import ordered, title

LOCK = HOME / "menubar.lock"
CLOSED = HOME / "menubar.closed"
BINARY = (desktop.application() / "Contents/MacOS/FlowMenu" if desktop.frozen() else Path(sys.prefix) / "bin/FlowMenu")
LAUNCHER = Path.home() / ".local/bin/flow"
LIMIT = 6


def installed():
    from .services import owns_services
    return (sys.platform == "darwin" and owns_services()
            and LAUNCHER.resolve() == BINARY.with_name("Flow" if desktop.frozen() else "flow") and LAUNCHER.is_file()
            and (not desktop.frozen() or _current_build()))


def _current_build():
    from . import __version__
    try:
        return (HOME / "desktop-version").read_text().strip() == __version__
    except OSError:
        return False


def enabled(db=None):
    if not installed():
        return False
    values = db.setting("config", {}) if db else config()
    return values.get("menu_bar", DEFAULTS["menu_bar"]) is True


def should_run(db=None):
    # A normal quit must survive a supervisor poll, but never disable Finder.
    return not CLOSED.exists() and enabled(db)


def allow_launch():
    """An explicit launch wins over Quit, including a quick double-click in Finder."""
    if not CLOSED.exists():
        return
    # Do not let the outgoing AppKit helper consume the new presentation request.
    for _ in range(50):
        if not running(include_starting=True):
            CLOSED.unlink(missing_ok=True)
            return
        time.sleep(.1)
    raise FlowError(_t("Flow ещё закрывается. Откройте приложение через несколько секунд."))


def menu_identity():
    # DMG updates swap apps at the same path. The retiring process still
    # holds the lock until its AppKit helper has actually closed.
    from . import __version__
    return f"{BINARY}@{__version__}" if desktop.frozen() else str(BINARY)


def running(*, include_starting=False):
    try:
        with LOCK.open("r") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                # Compilation also owns this lock. Only the launcher should
                # treat that as a reason not to start another controller.
                return include_starting or (f.read().strip() == menu_identity() and BINARY.is_file())
    except OSError:
        pass
    return False


def menu_command():
    from .mac_agent import installed_bundle, MAIN

    bundle = installed_bundle()
    if bundle:
        return [str(bundle / MAIN), "--menu"]
    return [sys.executable, "-I", "-m", "flow.menubar"]


def start_if_enabled():
    # Never block the queue on the optional UI, including the initial Swift build.
    try:
        if should_run() and not running(include_starting=True):
            return subprocess.Popen(menu_command(), cwd=HOME,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, start_new_session=True)
    except (OSError, sqlite3.Error, ValueError):
        pass


class MenuSupervisor:
    """The worker checks its optional companion without waiting for it."""

    def __init__(self):
        self.child = None
        self.next_check = 0
        self.delay = 15

    def poll(self):
        now = time.monotonic()
        if now < self.next_check:
            return
        self.next_check = now + 15
        if self.child is None or self.child.poll() is not None:
            self.child = start_if_enabled()
            if self.child is not None:
                self.next_check = now + self.delay
                self.delay = min(120, self.delay * 2)
                return
        self.delay = 15


def reopen_after_update():
    """Wait for the outgoing menu to release its lock before sending show."""
    started = None
    for _ in range(900):
        if not should_run():
            return
        if running():
            return request_panel()
        if started is None:
            started = start_if_enabled()
        elif started.poll() is not None and not running(include_starting=True):
            break
        time.sleep(.1)
    raise FlowError(_t("Строка меню выключена."))


def request_panel():
    """A one-shot request in the private profile needs no server or polling in the menu."""
    folder = HOME / "menu-actions"
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink():
        raise OSError("Invalid menu directory")
    request = folder / "present"
    from .setup_view import first_run, youtube_welcome_pending
    if ((desktop.frozen() and first_run()) or youtube_welcome_pending()) and not os.path.lexists(folder / "setup"):
        (folder / "setup").touch(mode=0o600, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        signal = Path(temp) / "present"
        signal.touch(mode=0o600)
        signal.replace(request)
    start_if_enabled()
    for _ in range(450):
        if not request.exists():
            return
        time.sleep(.1)
    raise FlowError(_t("Строка меню выключена."))


def command(args):
    if args not in ([], ["status"], ["on"], ["off"]):
        raise FlowError("flow menubar status | on | off")
    if not installed():
        raise FlowError(_t("Строка меню доступна в установленной версии Flow для macOS."))
    if args == ["off"]:
        save_config({"menu_bar": False})
    if args == ["on"]:
        allow_launch()
        if not enabled():
            save_config({"menu_bar": True})
        start_if_enabled()
        for _ in range(160):
            if running():
                break
            time.sleep(.25)
    if not enabled():
        print(_t("Строка меню выключена."))
    elif CLOSED.exists():
        print(_t("Flow закрыт. Откройте Flow.app или выполните flow menubar on."))
    elif running():
        print(_t("Flow в строке меню работает."))
    else:
        raise FlowError(_t("Панель не запущена. Для сборки нужны macOS 13 и новее и Swift. Проверьте xcode-select --install и повторите flow menubar on."))


def compile_menu():
    if BINARY.is_file():
        return
    if int(platform.mac_ver()[0].split(".")[0]) < 13:
        raise RuntimeError("macOS 13+")
    subprocess.run(["/usr/bin/xcode-select", "-p"], check=True, timeout=5, capture_output=True)
    with tempfile.TemporaryDirectory(dir=BINARY.parent) as folder:
        out = Path(folder) / BINARY.name
        subprocess.run(["/usr/bin/xcrun", "swiftc", "-swift-version", "5", "-O", "-parse-as-library",
                        "-target", platform.machine() + "-apple-macosx13.0",
                        str(Path(__file__).with_name("MenuBar.swift")),
                        str(Path(__file__).with_name("MenuWorkspace.swift")),
                        str(Path(__file__).with_name("TransferEffects.swift")),
                        str(Path(__file__).with_name("GrainProgress.swift")), "-o", str(out)],
                       check=True, timeout=360, capture_output=True)
        out.chmod(0o700)
        out.replace(BINARY)


def action_for(job):
    if job["control"] or job["meta"].get("upload_restart_key") or job["meta"].get("torrent_download_complete"):
        return ""
    if job["state"] == "paused":
        return "resume"
    # Transfers that require confirmation are managed in the full UI.
    if job["state"] == "uploading" and not job["meta"].get("upload_resume_supported"):
        return ""
    if job["state"] in ("uploading", "downloading", "processing"):
        return "pause"
    return ""


def time_text(seconds, en):
    if seconds is None or not math.isfinite(seconds) or seconds <= 0:
        return "—"
    n = math.ceil(seconds)
    units = ("d", "h", "min", "s") if en else ("д", "ч", "мин", "с")
    for i, (step, smaller) in enumerate(((86400, 3600), (3600, 60), (60, 1))):
        if n >= step:
            rest = n % step // smaller
            return f"{n // step} {units[i]}" + (f" {rest} {units[i+1]}" if rest else "")
    return f"{n} {units[3]}"


def points(conn, job_id, phase, now):
    # Keep measured peaks. Break long gaps in the chart instead of interpolating pauses.
    from .encoding_status import rate_label
    rows = conn.execute("""SELECT at,speed FROM transfer_samples
        WHERE job_id=? AND phase=? AND at BETWEEN ? AND ? ORDER BY at""",
                        (job_id, phase, now - 60, now))
    result = []
    for at, speed in rows:
        if not math.isfinite(speed) or speed < 0:
            continue
        rate = rate_label(speed) if phase == "encoding" else pretty_bytes(speed) + _t("/с")
        result.append(dict(at=at, age=now-at, value=speed, clock=time.strftime("%H:%M:%S", time.localtime(at)), rate=rate))
    return result


def item(db, conn, job, now):
    from . import encoding_status as encoding
    state = job["state"]
    current = state in ACTIVE and 0 <= now - job["progress_at"] < 8
    progress = job["progress"]
    if not progress and not job["bytes_total"]:
        progress = None
    rate, peak, graph = "—", "—", []
    phase = state
    eta = transfer_eta(job, now) if current else None
    amount = byte_progress(job)
    label = title(job)
    name = job["title"].strip()
    if "://" in name or "magnet:?" in name:
        name = _t("Файл") if job["kind"] != "torrent" else _t("Торрент")
    if name.startswith("/"):
        name = Path(name).name
    if label:
        name = label + " · " + name
    from .torrent_stats import waiting
    stage = waiting(job, now) or STATES[state]
    if encoding.is_encoding(job):
        phase = "encoding"
        stage = _t("Сжатие")
        info = encoding.status(job, db, now)
        if info:
            progress, amount = info["fraction"], encoding.amount_label(info)
            rate, eta = encoding.rate_label(info["rate"], info["estimated_rate"]), info["eta"]
        graph = points(conn, job["id"], "encoding", now)
        if graph:
            peak = encoding.rate_label(max(p["value"] for p in graph))
    elif state in ("uploading", "downloading", "processing", "verifying"):
        if current:
            rate = pretty_bytes(max(0, job["speed"])) + _t("/с")
        graph = points(conn, job["id"], state, now)
        if graph:
            peak = pretty_bytes(max(p["value"] for p in graph)) + _t("/с")
    elif state == "paused":
        last = conn.execute("SELECT phase, at FROM transfer_samples WHERE job_id=? "
                            "ORDER BY at DESC, phase='encoding' DESC LIMIT 1", (job["id"],)).fetchone()
        if last:
            phase, end = last
            graph = points(conn, job["id"], phase, end)
            if graph:
                peak = max(graph, key=lambda p: p["value"])["rate"]
    if progress is not None:
        progress = min(1.0, max(0.0, progress))
    pauses = []
    if graph:
        end = graph[-1]["at"] if state == "paused" else now
        pauses = [dict(at=at, age=end-at) for at in pause_times(conn, job["id"], phase, end-60, end)]
    return dict(id=job["id"], title=name[:240], stage=stage, state=state, fraction=progress, at=job["progress_at"] or 0,
                amount=amount, rate=rate, eta=time_text(eta, i18n.LANGUAGE == "en"), graph=graph, pauses=pauses,
                peak=peak, action=action_for(job), encoding=encoding.is_encoding(job) or phase == "encoding")


def menu_theme(name):
    # Only known palette colors cross the pipe. Pine keeps the original
    # native glass in both light and dark macOS appearances.
    if not isinstance(name, str) or name not in PALETTES:
        name = DEFAULTS["theme"]
    palette = PALETTES[name]
    return dict(accentHex=palette.primary, foregroundHex=palette.foreground,
                backgroundHex=palette.background, surfaceHex=palette.surface,
                dark=palette.dark, followsSystem=name == "flow-dark")


def snapshot(db, now=None, *, previous=None):
    now = time.time() if now is None else now
    with db.connect() as conn:
        # Read only pending jobs. Completed downloads never reappear in the status item.
        rows = conn.execute("SELECT * FROM jobs WHERE state NOT IN ('done','cancelled','seeding')").fetchall()
        pending = ordered([db.decode(row) for row in rows])
        pending.sort(key=lambda j: 0 if j["state"] in ACTIVE else 2 if j["state"] == "paused" else 1)
        items = [item(db, conn, job, now) for job in pending[:LIMIT]]
        # A row can leave the short list just because priorities changed.
        # Check only missing IDs from the last good snapshot, never scan history.
        finished = []
        if previous and not previous["problem"]:
            visible = {row["id"] for row in items}
            missing = [row["id"] for row in previous["items"] if row["id"] not in visible]
            if missing:
                marks = ",".join("?" for _ in missing)
                complete = {row["id"] for row in conn.execute(
                    f"SELECT id FROM jobs WHERE id IN ({marks}) AND state IN ('done','seeding')", missing)}
                finished = [jid for jid in missing if jid in complete]
    from .components import installation_status
    from .updates import cached_tag, recently_verified
    result = dict(en=i18n.LANGUAGE == "en", count=len(pending), items=items, problem=False,
                  packages=installation_status(db, now), release=cached_tag(db), releaseUnknown=not recently_verified(db, now),
                  theme=menu_theme(db.setting("config", {}).get("theme")))
    if finished:
        result["finishedIDs"] = finished
    return result


def open_terminal(queue):
    # Only two fixed shortcuts. Never paste URLs, paths or a job title into a shell.
    folder = HOME if desktop.frozen() else BINARY.parent
    command = folder / ("Flow Queue.command" if queue else "Flow Add.command")
    prefix = "export FLOW_OPEN_QUEUE=1\n" if queue else ""
    with tempfile.TemporaryDirectory(dir=command.parent) as directory:
        tmp = Path(directory) / command.name
        tmp.write_text('#!/bin/bash\n' + prefix + 'exec "$HOME/.local/bin/flow"\n')
        tmp.chmod(0o700)
        tmp.replace(command)
    subprocess.run(["/usr/bin/open", "-b", "com.apple.Terminal", str(command)], check=True, timeout=8)


def dispatch(db, request, sent):
    if not isinstance(request, dict):
        return False
    action = request.get("action")
    if action == "quit" and enabled(db):
        CLOSED.touch(mode=0o600, exist_ok=False)
        if not config()["background"]:
            from .services import stop_service
            stop_service("worker")
        return True
    if action in ("queue", "add"):
        open_terminal(action == "queue")
        return True
    if action not in ("pause", "resume"):
        return False
    jid, state = request.get("id"), request.get("state")
    if not any(row["id"] == jid and row["state"] == state and row["action"] == action for row in sent["items"]):
        return False

    def eligible(job):
        return job["state"] == state and action_for(job) == action

    if db.control(jid, action, guard=eligible) is False:
        return False
    if action == "resume":
        from .services import ensure_worker
        ensure_worker()
    return True


def check_release(db):
    from . import updates
    try:
        if config()["check_updates"]:
            updates.auto_check(db)
    except (updates.InstallError, sqlite3.Error, OSError):
        pass


def serve(db, helper):
    import threading
    from .updates import POLL_SECONDS
    next_check = 0
    last = None
    problem = False
    buffer = b""
    while helper.poll() is None and should_run(db):
        now = time.time()
        if not 0 < next_check - now <= POLL_SECONDS:
            next_check = now + POLL_SECONDS
            threading.Thread(target=check_release, args=(db,), daemon=True).start()
        if i18n.LANGUAGE != i18n.saved_language():
            # Import-time labels and new requests must use the same language.
            return True
        try:
            payload = snapshot(db, previous=last)
        except (ValueError, OSError, sqlite3.Error, KeyError, TypeError):
            payload = dict(en=i18n.LANGUAGE == "en", count=0, items=[], problem=True)
        payload["problem"] |= problem
        if last != payload:
            helper.stdin.write(json.dumps(payload, allow_nan=False).encode() + b"\n")
            helper.stdin.flush()
            last = payload
        wait = .5 if payload.get("packages") else 1
        if not select.select([helper.stdout], [], [], wait)[0]:
            continue
        chunk = os.read(helper.stdout.fileno(), 4096)
        if not chunk or len(buffer) > 8192:
            break
        buffer += chunk
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            try:
                problem = not dispatch(db, json.loads(line), payload)
            except (ValueError, RuntimeError, OSError, FlowError, subprocess.SubprocessError, sqlite3.Error):
                problem = True
            if CLOSED.exists():
                return False
    return False


def main():
    if not should_run():
        return
    with LOCK.open("a+") as lock:
        for _ in range(45):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if running():
                    return
                time.sleep(.1)
        else:
            return
        lock.truncate(0)
        compile_menu()
        if not should_run():
            return
        with subprocess.Popen([str(BINARY)], cwd=HOME, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as helper:
            lock.write(menu_identity())
            lock.flush()
            try:
                restart = serve(Database(), helper)
            finally:
                helper.stdin.close()
                try:
                    helper.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    helper.terminate()
    if restart:
        command = menu_command()
        os.execv(command[0], command)


if __name__ == "__main__":
    if sys.argv[1:] == ["--after-update"]:
        reopen_after_update()
    else:
        main()
