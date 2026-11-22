"""Стандартные диалоги macOS; пользовательские пути передаются только аргументами."""

from pathlib import Path
import subprocess

from .safety import FlowError, volume_identity


FOLDER_SCRIPT = """
on run argv
    activate
    try
        set startFolder to POSIX file (item 1 of argv) as alias
        set pickedFolder to choose folder with prompt "Куда сохранять загрузки Flow?" default location startFolder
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
    result = subprocess.run(
        [
            "/usr/bin/osascript",
            "-e",
            FOLDER_SCRIPT.replace("Куда сохранять загрузки Flow?", "Какую папку отправить через Flow?")
            if source
            else FOLDER_SCRIPT,
            str(start),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise FlowError("Не удалось открыть выбор папки macOS. Попробуйте ещё раз или введите путь вручную.")
    # Удаляем только перевод строки osascript, сохраняя пробелы в именах папок.
    path = result.stdout.removesuffix("\n")
    if not path:
        return None
    folder = Path(path)
    if not folder.is_absolute() or not folder.is_dir():
        raise FlowError("Выбранная папка недоступна. Проверьте подключение накопителя.")
    volume_identity(str(folder))
    return str(folder)


def choose_file(*, torrent=False, initial=None) -> str | None:
    prompt = "Выберите .torrent-файл для загрузки" if torrent else "Выберите файл для передачи через Flow"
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
        raise FlowError("Не удалось открыть выбор файла macOS. Можно вставить полный путь в поле источника.")
    path = result.stdout.removesuffix("\n")
    if not path:
        return None
    if not Path(path).is_file():
        raise FlowError("Выбранный файл недоступен")
    if torrent and Path(path).suffix.lower() != ".torrent":
        raise FlowError("Для этого действия выберите файл с расширением .torrent")
    return path
