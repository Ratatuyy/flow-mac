"""Map a Finder choice to a verified rclone folder, never a synced local destination."""

from pathlib import Path
import subprocess
import unicodedata

from .safety import FlowError, join
from .storage import listing
from .i18n import translate as _t


def item_id(path):
    try:
        result = subprocess.run(
            ["/usr/bin/xattr", "-p", "com.google.drivefs.item-id#S", str(path)],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except subprocess.TimeoutExpired:
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def finder_root(remote):
    root = remote.split(":", 1)[0] + ":"
    ids = {f.get("ID") for f in listing(root) if f.get("ID")}
    candidates = []
    for drive in (Path.home() / "Library/CloudStorage").glob("GoogleDrive-*"):
        for folder in drive.iterdir():
            if folder.name.startswith(".") or not folder.is_dir():
                continue
            try:
                if any(item_id(child) in ids for child in folder.iterdir() if not child.name.startswith(".")):
                    candidates.append(folder)
            except OSError:
                continue
    if len(candidates) != 1:
        raise FlowError(
            _t("Не удалось однозначно сопоставить Google Drive в Finder с выбранным подключением. "
            "Проверьте, что Google Drive для компьютера запущен, или выберите «Облачный список папок».")
        )
    return candidates[0]


def cloud_choice(remote, root, selected):
    return verified_choice(remote, root, selected, directory=True)[0]


def verified_choice(remote, root, selected, *, directory):
    base, path = Path(root).resolve(), Path(selected).resolve()
    if not path.is_relative_to(base) or not (path.is_dir() if directory else path.is_file()):
        raise FlowError(_t("Выберите файл или папку внутри открытого Google Drive."))
    parts = path.relative_to(base).parts
    target = remote.split(":", 1)[0] + ":"
    if not parts:
        return target, {"Name": base.name, "IsDir": True}
    actual = None
    for index, component in enumerate(parts):
        required_dir = directory or index < len(parts) - 1
        matches = [
            item for item in listing(target)
            if item.get("IsDir") == required_dir
            and unicodedata.normalize("NFC", item["Name"]) == unicodedata.normalize("NFC", component)
        ]
        if len(matches) != 1:
            raise FlowError(_t("Имя на Google Диске неоднозначно или элемент ещё не синхронизирован."))
        actual = matches[0]
        target = join(target, actual["Name"])
    identity = item_id(path)
    if not identity or actual.get("ID") != identity:
        raise FlowError(_t("Не удалось подтвердить выбранный элемент Google Диска. Используйте облачный список."))
    return target, actual
