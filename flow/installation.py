"""Build an independent release before switching the user's launcher."""
from __future__ import annotations

import contextlib
import fcntl
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
from . import __version__, handoff, snapshots
from .i18n import translate as _t


class InstallError(Exception):
    pass


def location():
    base = Path.home().resolve() / "Library/Application Support/Flow"
    if Path(os.environ.get("FLOW_HOME", base)) != base:
        raise InstallError(_t("Для установки используйте основной профиль Flow."))
    return base, Path.home().resolve() / ".local/bin/flow"


def current_target(base, launcher):
    if launcher.is_symlink():
        target = launcher.resolve()
        from .desktop import recognized
        if recognized(target) or target == base / "venv/bin/flow" or (
            target.parent.parent.parent == base / "versions" and target.parts[-2:] == ("bin", "flow")
        ):
            return target
    if launcher.exists() or launcher.is_symlink():
        raise InstallError(_t("Команда flow занята другой программой. Её файл не изменён."))
    return None


@contextlib.contextmanager
def idle_queue(base, *, switching=False):
    """Lock the final check. Only a drained worker may carry pending jobs."""
    database = base / "flow.sqlite3"
    if not database.exists():
        yield
        return
    with snapshots.access(base), contextlib.closing(sqlite3.connect(database, timeout=5)) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.Error:
            raise InstallError(_t("Очередь занята. Повторите установку позже.")) from None
        allowed = ("done", "cancelled", "error", "paused")
        if switching:
            allowed += ("queued", "waiting_network", "waiting_disk", "waiting_space")
        slots = ",".join("?" for _ in allowed)
        if conn.execute(f"SELECT 1 FROM jobs WHERE state NOT IN ({slots}) LIMIT 1", allowed).fetchone():
            raise InstallError(_t("Дождитесь завершения очереди или приостановите загрузки. Затем повторите обновление."))
        yield


def switch_link(launcher, target):
    launcher.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=launcher.parent, prefix=".flow-") as directory:
        link = Path(directory) / "flow"
        link.symlink_to(target)
        os.replace(link, launcher)


def activate(target):
    """Runs under the new environment, including for the very first installation."""
    base, launcher = location()
    with handoff.activation(base, __version__) as switching:
        _activate(base, launcher, target, switching)


def _activate(base, launcher, target, switching):
    from . import services
    previous = current_target(base, launcher)
    from .mac_agent import prepare, link_application
    prepare(target)
    from . import menubar
    reopen = (previous and previous != target and sys.platform == "darwin"
              and target == Path(sys.prefix) / "bin/flow" and menubar.running(include_starting=True))
    worker = services.running("worker") or bool(services.service_info("worker"))
    stopped = False
    switched = False
    try:
        with idle_queue(base, switching=switching):
            if worker:
                stopped = True
                services.stop_service("worker")
            switch_link(launcher, target)
            switched = True
        if worker:
            # launchctl may return before the previous process releases its singleton lock.
            with (base / "worker.lock").open("a") as lock:
                for _ in range(100):
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        time.sleep(.1)
                    else:
                        if not services.running("worker"):
                            break
                        time.sleep(.1)
                else:
                    raise InstallError(_t("Служба ещё работает. Повторите позже."))
            services.install_service("worker")
        link_application(target, previous)
    except BaseException:
        if switched and previous:
            switch_link(launcher, previous)
        if stopped and previous:
            if switched:
                services.stop_service("worker")
            if not services.running("worker"):
                subprocess.run([str(previous), "service", "start"], cwd=base, capture_output=True, timeout=45, check=True)
        raise

    from .shell import enable
    enable()
    # Both the source installer and the DMG execute this new release's
    # activation code. A failed optional welcome must never undo the switch.
    if sys.platform == "darwin":
        with contextlib.suppress(Exception):
            from .setup_view import register_youtube_welcome
            register_youtube_welcome(updating=switching or previous is not None or (base / "desktop-version").is_file())
    if previous and sys.platform == "darwin":
        from .skip_install import offer
        offer()

    if reopen:
        # Switching the launcher retires the original UI, including the
        # process that requested this update. Hand off to the new Python.
        with contextlib.suppress(OSError):
            subprocess.Popen([sys.executable, "-I", "-m", "flow.menubar", "--after-update"],
                             cwd=base, start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def source_version(source):
    try:
        project = tomllib.loads((source / "pyproject.toml").read_text())["project"]
        if (project["name"] == "flow-mac" and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", project["version"])
                and (source / "requirements.lock").is_file()):
            return project["version"]
    except (OSError, KeyError, ValueError, TypeError):
        pass
    raise InstallError(_t("Выберите папку исходников Flow с pyproject.toml и requirements.lock."))


def install(source, *, expected=None, report=lambda message: None):
    version = source_version(source)
    if expected and expected != version:
        raise InstallError(_t("Версия в исходниках не совпадает с выпуском на GitHub."))
    base, launcher = location()
    base.mkdir(parents=True, mode=0o700, exist_ok=True)
    current_target(base, launcher)
    with (base / "install.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise InstallError(_t("Установка Flow уже запущена.")) from None
        if not expected:
            with idle_queue(base):
                pass
        versions = base / "versions"
        versions.mkdir(mode=0o700, exist_ok=True)
        # Virtualenv shebangs contain absolute paths. Never rename a built environment.
        env = Path(tempfile.mkdtemp(prefix=version+"-", dir=versions))
        python = str(env / "bin/python")
        target = env / "bin/flow"

        def run(args, timeout, failure):
            try:
                subprocess.run(args, check=True, cwd=base, timeout=timeout, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError):
                raise InstallError(failure) from None
        try:
            # Source updates have no total byte count. Mark the five real
            # preparation steps as they finish: authenticated checkout,
            # environment, dependencies, optional menu build and validation.
            # The last step is reported by the handoff once switching is safe.
            handoff.milestone(report, _t('Готовим отдельную установку Flow {}…').format(version), 1, 5)
            run([sys.executable, "-I", "-m", "venv", str(env)], 90, _t("Не удалось создать окружение Python."))
            handoff.milestone(report, _t("Устанавливаем зависимости Python…"), 2, 5)
            run([python, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "install",
                 "--no-input", "--constraint", str(source / "requirements.lock"), str(source)], 360,
                _t("Не удалось установить зависимости. Проверьте доступ к PyPI и место на Mac."))
            if expected and sys.platform == "darwin":
                from . import menubar
                if menubar.running(include_starting=True):
                    handoff.milestone(report, _t("Готовим панель Flow…"), 3, 5)
                    run([python, "-I", "-c", "from flow.menubar import compile_menu; compile_menu()"],
                        380, _t("Не удалось собрать панель Flow. Проверьте Command Line Tools."))
            handoff.milestone(report, _t("Проверяем сборку и состояние очереди…"), 4, 5)
            run([python, "-I", "-m", "pip", "check"], 30, _t("Не все зависимости установлены."))
            run([python, "-I", "-c", "import flow.ui,flow.worker,flow.cli,sys; "
                 "sys.exit(flow.__version__ != sys.argv[1])", version], 30, _t("Новая версия не прошла проверку запуска."))
            if not target.is_file():
                raise InstallError(_t("В сборке нет команды flow."))
            if expected and sys.platform == "darwin":
                # Even the native launcher can be compiled while the queue runs.
                run([python, "-I", "-c", "from flow.mac_agent import prepare; "
                     "from pathlib import Path; import sys; prepare(Path(sys.argv[1]))", str(target)], 90,
                    _t("Не удалось собрать панель Flow. Проверьте Command Line Tools."))
            window = handoff.switch_window(base, version, report) if expected else contextlib.nullcontext()
            with window:
                snapshots.best_effort(base, interval=0)
                with idle_queue(base, switching=bool(expected)):
                    pass
                run([python, "-I", "-c", "from flow.installation import activate; "
                     "from pathlib import Path; import sys; activate(Path(sys.argv[1]))", str(target)], 90,
                    _t("Не удалось переключить версию. Проверьте очередь и повторите обновление."))
        except BaseException:
            if launcher.resolve() != target:
                shutil.rmtree(env, ignore_errors=True)
            raise
    return version
