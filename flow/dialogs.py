"""Стандартные диалоги macOS; пользовательские пути передаются только аргументами."""

from pathlib import Path
import subprocess

from .safety import FlowError, volume_identity
from .i18n import translate as _t


# Set only in the menu controller process. Run the picker in the owning NSPanel.
panel_picker = None

FOLDER_SCRIPT = """
on run argv
    activate
    try
        set startFolder to POSIX file (item 1 of argv) as alias
        set pickedFolder to choose folder with prompt "FLOW_PROMPT" default location startFolder
        return POSIX path of pickedFolder
    on error messageText number errorNumber
        if errorNumber is -128 then return ""
        error messageText number errorNumber
    end try
end run
"""


def choose_folder(initial: str, *, source=False) -> str | None:
    start = Path(initial).expanduser()
    if not start.is_dir():
        start = Path.home()
    if panel_picker is not None:
        path = panel_picker("folder", str(start))
    else:
        path = _folder_dialog(start, source)
    if not path:
        return None
    folder = Path(path)
    if not folder.is_absolute() or not folder.is_dir():
        raise FlowError(_t("Выбранная папка недоступна. Проверьте подключение накопителя."))
    volume_identity(str(folder))
    return str(folder)


def _folder_dialog(start, source):
    result = subprocess.run(
        [
            "/usr/bin/osascript",
            "-e",
            FOLDER_SCRIPT.replace("FLOW_PROMPT", _t("Какую папку отправить через Flow?") if source
                                  else _t("Куда сохранять загрузки Flow?")),
            str(start),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise FlowError(_t("Не удалось открыть выбор папки macOS. Попробуйте ещё раз или введите путь вручную."))
    # Удаляем только перевод строки osascript, сохраняя пробелы в именах папок.
    return result.stdout.removesuffix("\n")


def _file_dialog(torrent, initial):
    prompt = _t("Выберите .torrent-файл для загрузки") if torrent else _t("Выберите файл для передачи через Flow")
    script = """on run argv
activate
try
if (count of argv) > 1 then
    set startFolder to POSIX file (item 2 of argv) as alias
    return POSIX path of (choose file with prompt (item 1 of argv) default location startFolder)
end if
return POSIX path of (choose file with prompt (item 1 of argv))
on error messageText number errorNumber
if errorNumber is -128 then return ""
error messageText number errorNumber
end try
end run"""
    result = subprocess.run(["/usr/bin/osascript", "-e", script, prompt], capture_output=True, text=True)
    if result.returncode:
        raise FlowError(_t("Не удалось открыть выбор файла macOS. Можно вставить полный путь в поле источника."))
    return result.stdout.removesuffix("\n")


def choose_file(*, torrent=False, initial=None) -> str | None:
    if panel_picker is not None:
        path = panel_picker("torrent" if torrent else "file", str(initial or ""))
    else:
        path = _file_dialog(torrent, initial)
    if not path:
        return None
    if not Path(path).is_file():
        raise FlowError(_t("Выбранный файл недоступен"))
    if torrent and Path(path).suffix.lower() != ".torrent":
        raise FlowError(_t("Для этого действия выберите файл с расширением .torrent"))
    return path
