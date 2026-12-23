"""Move only Flow's managed application files to the user's Trash."""
from __future__ import annotations

import fcntl
import os
from pathlib import Path
import plistlib
import sys
import tempfile

from . import services
from .installation import current_target, idle_queue, location
from .safety import FlowError
from .i18n import translate as _t


def managed_environment(folder):
    if folder.is_symlink() or not (folder / "pyvenv.cfg").is_file():
        return False
    command = folder / "bin/flow"
    return (command.is_file() and not command.is_symlink()
            and next(folder.glob("lib/python*/site-packages/flow_mac-*.dist-info/METADATA"), None) is not None)


def plan(base, launcher):
    current = current_target(base, launcher)
    if not current or base.is_symlink() or (base / "versions").is_symlink():
        raise FlowError(_t("Установленная копия Flow не найдена. Проверьте путь к команде."))
    folders = [p for p in (base / "versions").glob("*") if managed_environment(p)]
    legacy = base / "venv"
    if managed_environment(legacy):
        folders.append(legacy)
    from .desktop import recognized
    if recognized(current):
        # The .app may be shared across accounts. Detach only this user's
        # launcher and agents, retaining any earlier source installations.
        folders = []
    elif current.parent.parent not in folders:
        raise FlowError(_t("Не удалось подтвердить принадлежность установки Flow. Файлы сохранены."))
    agents = {}
    if services.owns_services():
        for name, label in services.LABELS.items():
            path = services.service_file(name)
            if not path.exists() and not path.is_symlink():
                if services.service_info(name):
                    raise FlowError(_t("Найдена незнакомая регистрация службы. Удаление отменено."))
                continue
            if path.is_symlink() or not path.is_file():
                raise FlowError(_t("Нестандартный файл службы. Удаление отменено."))
            data = plistlib.loads(path.read_bytes())
            if data.get("Label") != label or data.get("WorkingDirectory") != str(base):
                raise FlowError(_t("Служба не принадлежит этой установке. Удаление отменено."))
            agents[name] = path
    return folders, agents


def uninstall(*, preview=False, confirmed=False):
    from .mac_agent import shortcut
    base, launcher = location()
    folders, agents = plan(base, launcher)
    link = shortcut()
    links = [link] if (not link.parent.is_symlink() and link.is_symlink()
                       and link.readlink() in {folder / "Flow.app" for folder in folders}) else []
    if folders:
        print(_t("В Корзину попадут команда flow, установки Flow и файлы его фоновых служб."))
    else:
        print(_t("Будут удалены только команда и службы. Саму Flow.app можно убрать из «Программ» вручную."))
    print(_t("Установок:"), len(folders), _t(" ·  служб:"), len(agents))
    print(_t("Загрузки, история, настройки и незавершённые файлы останутся на Mac."))
    print(_t("Homebrew, внешние программы и подключения rclone сохранятся."))
    if preview:
        for path in [launcher, *links, *agents.values(), *folders]:
            print("  ", path)
        return
    if not confirmed and (not sys.stdin.isatty() or input(_t("Переместить Flow в Корзину? [y/N] ")).lower().strip()
                          not in {"y", "yes", "д", "да"}):
        print(_t("Удаление отменено."))
        return
    trash = Path.home() / ".Trash"
    if trash.is_symlink():
        raise FlowError(_t("Проверьте доступ к Корзине macOS."))
    trash.mkdir(mode=0o700, exist_ok=True)
    with (base / "install.lock").open("a") as lock, idle_queue(base):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if plan(base, launcher) != (folders, agents):
            raise FlowError(_t("Состав установки изменился. Повторите проверку."))
        target = Path(tempfile.mkdtemp(prefix="Flow-", dir=trash))
        moved = []
        restart = []
        try:
            for name in agents:
                if services.service_info(name):
                    services.stop_service(name)
                    restart.append(name)
            for path in [*links, *folders, *agents.values(), launcher]:
                if path == link and (link.parent.is_symlink() or not link.is_symlink()
                                     or link.readlink() not in {folder / "Flow.app" for folder in folders}):
                    raise FlowError(_t("Состав установки изменился. Повторите проверку."))
                dest = target / path.name
                if os.path.lexists(dest):
                    raise FlowError(_t("Конфликт имён при удалении Flow."))
                path.rename(dest)
                moved.append((dest, path))
        except BaseException:
            for dest, path in reversed(moved):
                dest.rename(path)
            for name in restart:
                if name in ("worker", "watch"):
                    services.install_service(name)
            raise
    if folders:
        print(_t("Flow перемещён в Корзину. Данные профиля сохранены."))
