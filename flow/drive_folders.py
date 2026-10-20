"""Map a Finder choice to a verified rclone folder, never a synced local destination."""

from pathlib import Path
import subprocess
import unicodedata

from .safety import FlowError, join
from .storage import listing


def item_id(path):
    result = subprocess.run(
        ["/usr/bin/xattr", "-p", "com.google.drivefs.item-id#S", str(path)],
        capture_output=True,
        text=True,
        timeout=5,
    )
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
            "Не удалось однозначно сопоставить Google Drive в Finder с выбранным подключением. "
            "Проверьте, что Google Drive для компьютера запущен, или выберите «Облачный список папок»."
        )
    return candidates[0]


def cloud_choice(remote, root, selected):
    base, folder = Path(root).resolve(), Path(selected).resolve()
    if not folder.is_dir() or not folder.is_relative_to(base):
        raise FlowError("Выберите папку внутри открытого Google Drive. Локальное назначение не подставлено.")
    relative = folder.relative_to(base).as_posix()
    target = remote.split(":", 1)[0] + ":"
    if relative != ".":
        identity = item_id(folder)
        actual = None
        for component in folder.relative_to(base).parts:
            matches = [
                f
                for f in listing(target)
                if f.get("IsDir") and unicodedata.normalize("NFC", f["Name"]) == unicodedata.normalize("NFC", component)
            ]
            if len(matches) != 1:
                raise FlowError("Имя папки Google Drive неоднозначно или ещё не синхронизировано.")
            actual = matches[0]
            target = join(target, actual["Name"])
        if not identity or not actual or actual.get("ID") != identity:
            raise FlowError(
                "Папка ещё не подтверждена Google Drive или её имя неоднозначно. "
                "Дождитесь синхронизации и повторите выбор либо используйте облачный список."
            )
    return target
