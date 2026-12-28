"""Foreground-only recovery. Never replay transfers or deletions from a snapshot."""
from contextlib import closing, suppress
from datetime import datetime
import errno
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

from . import snapshots as store
from .i18n import translate as _t


def inspect(base):
    with store.access(base):
        store.check_presence(base)
        path = base / store.DB
        if not path.exists() or not path.stat().st_size:
            return
        with store.readonly(path) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > 5:
                raise RuntimeError(_t("База создана более новой версией Flow. Обновите приложение."))
            if version == 5:
                store.validate(conn)
            elif conn.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                raise store.Damaged()


def pause_restored(conn):
    # This copy may predate the user cancelling or finishing a transfer.
    # A stale completion must not trigger cleanup on the next worker start.
    conn.execute("DELETE FROM removals")
    conn.execute("DELETE FROM job_parts")
    conn.execute("""UPDATE jobs SET control='', run_requested=0, speed=0, eta=0, next_try=0,
                    state=CASE WHEN state IN ('done','cancelled','error') THEN state ELSE 'paused' END,
                    options=json_set(options,'$.delete_original',json('false'),'$.auto_cleanup',json('false'),
                        '$.torrent_policy','keep'),
                    meta=json_set(meta,'$.variant_cleanup_done',json('true'))""")
    conn.execute("DELETE FROM settings WHERE key IN ('available_release','last_release_check',"
                 "'release_verified_at','release_retry_after')")


def archive(base):
    """Preserve a coherent set, including journals, before publishing anything."""
    folder = Path(tempfile.mkdtemp(prefix="Flow-Rescue-", dir=base))
    for suffix in ("", "-wal", "-shm", "-journal"):
        path = base / (store.DB + suffix)
        if not os.path.lexists(path):
            continue
        if not store.regular(path):
            raise PermissionError("Unexpected database path")
        target = folder / path.name
        shutil.copyfile(path, target)
        target.chmod(0o600)
        store.sync(target)
        if store.digest(path) != store.digest(target):
            raise OSError("Backup changed during recovery")
    return folder


def finish(base):
    # An interruption between retiring sidecars and replacing the main file
    # leaves a complete, already authorised replacement for the next launch.
    pending = base / store.PENDING
    receipt = base / "restore.sha256"
    if (not store.regular(pending) or not pending.stat().st_size or not store.regular(receipt)
            or receipt.read_bytes() != store.digest(pending).encode("ascii")):
        raise PermissionError("Invalid pending file")
    with store.readonly(pending, immutable=True) as conn:
        if conn.execute("PRAGMA user_version").fetchone()[0]:
            store.validate(conn)
        elif (conn.execute("PRAGMA integrity_check").fetchone() != ("ok",)
              or conn.execute("SELECT 1 FROM sqlite_master").fetchone()):
            raise store.Damaged()
    for suffix in ("-wal", "-shm", "-journal"):
        (base / (store.DB + suffix)).unlink(missing_ok=True)
    pending.replace(base / store.DB)
    with suppress(OSError):
        receipt.unlink()
    from .db import Database
    Database._schemas.discard(base / store.DB)


def prepare(base, target, action, backup):
    if action == "reset":
        with closing(sqlite3.connect(target)) as conn:
            conn.execute("PRAGMA user_version=0")
    elif action == "repair":
        store.copy_database(base / store.DB, target)
        with closing(sqlite3.connect(target)) as conn:
            conn.execute("REINDEX")
    elif action == "restore" and backup and backup in store.copies(base):
        if not store.verified(backup):
            raise store.Damaged()
        shutil.copyfile(backup, target)
        if store.digest(target) != store.digest(backup):
            raise store.Damaged()
    else:
        raise ValueError("Unexpected recovery choice")
    target.chmod(0o600)
    if action != "reset":
        with closing(sqlite3.connect(target)) as conn:
            store.validate(conn)
            if action == "restore":
                with conn:
                    pause_restored(conn)
                store.validate(conn)
    store.sync(target)


def replace(base, action, backup=None):
    with store.lock(base / "database.lock", exclusive=True), store.lock(base / "worker.lock", exclusive=True):
        pending = base / store.PENDING
        if not os.path.lexists(pending):
            with tempfile.TemporaryDirectory(dir=base) as directory:
                target = Path(directory) / store.DB
                prepare(base, target, action, backup)
                archive(base)
                receipt = target.with_name("restore.sha256")
                receipt.write_bytes(store.digest(target).encode("ascii"))
                store.sync(receipt)
                receipt.replace(base / receipt.name)
                target.rename(pending)
        finish(base)


# Native macOS dialog independent of the queue, Textual and the menu controller.
# Labels are arguments, never interpolated into executable code.
_DIALOG = """
ObjC.import('AppKit')
function run(argv) {
    const app = $.NSApplication.sharedApplication
    app.setActivationPolicy($.NSApplicationActivationPolicyAccessory)
    const alert = $.NSAlert.alloc.init
    alert.messageText = argv[0]
    alert.informativeText = argv[1]
    if (argv[2]) alert.icon = $.NSWorkspace.sharedWorkspace.iconForFile(argv[2])
    for (let i=4; i<argv.length; ++i) alert.addButtonWithTitle(argv[i])
    if (argv[3] === 'confirm') {
        alert.buttons.firstObject.hasDestructiveAction = true
        alert.buttons.firstObject.keyEquivalent = ''
    }
    if (argv.length > 5) alert.buttons.lastObject.keyEquivalent = '\\x1b'
    app.activateIgnoringOtherApps(true)
    return String(alert.runModal - 1000)
}
"""


def ask(title, message, options, *, gui, destructive=False):
    if gui:
        from . import desktop
        icon = str(desktop.application()) if desktop.frozen() else ""
        try:
            result = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", _DIALOG,
                                     title, message, icon, "confirm" if destructive else "normal", *options],
                                    capture_output=True, text=True, check=True)
            return int(result.stdout.strip())
        except (OSError, subprocess.SubprocessError, ValueError):
            return -1
    print(title, message, sep="\n", file=sys.stderr)
    if len(options) > 1 and sys.stdin and sys.stdin.isatty():
        for i, label in enumerate(options, 1):
            print(f"{i}. {label}", file=sys.stderr)
        with suppress(ValueError, EOFError):
            return int(input("> ")) - 1
    return -1


def choose(backup, gui):
    cancel = _t("Закрыть")
    reset = _t("Начать заново…")
    text = _t("Очередь, история и настройки не читаются. Flow сохранит исходную базу. Скачанные файлы останутся на месте.")
    options = [reset, cancel]
    if backup:
        when = datetime.fromtimestamp(backup.stat().st_mtime).strftime("%d.%m.%Y %H:%M")
        text += "\n\n" + _t("Проверенная копия от {}. Более поздние изменения не попадут в неё. Задания останутся на паузе.").format(when)
        options.insert(0, _t("Восстановить копию"))
    else:
        text += "\n\n" + _t("Исправной копии нет. Можно закрыть Flow и воспользоваться Time Machine.")
    answer = ask(_t("Flow не может открыть базу"), text, options, gui=gui)
    if backup and answer == 0:
        return "restore"
    if answer == options.index(reset):
        if ask(_t("Начать с пустой очередью?"),
               _t("История и настройки будут пустыми. Старая база сохранится в отдельной папке Flow-Rescue."),
               [_t("Начать заново"), _t("Отмена")], gui=gui, destructive=True) == 0:
            return "reset"
    return "cancel"


def recover(base, gui):
    # Serialize the decision too. A second launch must never apply a stale
    # decision after another copy has already restored and opened the profile.
    with store.lock(base / "recovery.lock", exclusive=True):
        try:
            inspect(base)
            return True
        except store.InterruptedRestore:
            replace(base, "finish")
            return True
        except sqlite3.DatabaseError as error:
            if not store.damaged(error):
                raise
        if (base / store.DB).is_file() and (base / store.DB).stat().st_size:
            # Rebuild indexes on a disposable copy only. No rollback to older
            # user data without an explicit choice, even during unattended boot.
            try:
                replace(base, "repair")
            except sqlite3.DatabaseError as error:
                if not (store.damaged(error) or isinstance(error, sqlite3.IntegrityError)):
                    raise
            else:
                ask("Flow", _t("Индексы восстановлены автоматически. Исходная база сохранена."),
                    [_t("Продолжить")], gui=gui)
                return True
        backup = store.newest(base)
        action = choose(backup, gui)
        if action == "cancel":
            return False
        replace(base, action, backup)
        return True


def explain(error):
    code = getattr(error, "sqlite_errorcode", 0) & 255
    if isinstance(error, BlockingIOError) or code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return _t("База занята. Закройте другие окна Flow и дождитесь остановки очереди. Затем откройте Flow снова.")
    if code == sqlite3.SQLITE_FULL or getattr(error, "errno", None) == errno.ENOSPC:
        return _t("На диске недостаточно места. Освободите место и снова откройте Flow.")
    if store.damaged(error) or isinstance(error, store.InterruptedRestore):
        return _t("Не удалось проверить базу. Откройте Flow из «Программ» или запустите flow в Терминале для восстановления.")
    return _t("Не удалось открыть базу Flow. Проверьте место и доступ к папке пользователя. Не удаляйте базу.")


def startup(*, gui):
    from .config import HOME, init_paths
    from .db import Database
    try:
        init_paths()
        if not recover(HOME, gui):
            return False
        Database()
        store.schedule(HOME)
        return True
    except (OSError, sqlite3.Error, RuntimeError) as error:
        ask("Flow", str(error) if isinstance(error, RuntimeError) else explain(error),
            [_t("Закрыть")], gui=gui)
        return False
