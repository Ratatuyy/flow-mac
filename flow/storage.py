from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from .config import tool
from .process import json_run, run, monitored
from .safety import FlowError, destination, hashes, remote, require_volume, synced
from .i18n import translate as _t


class VerificationError(FlowError):
    """Confirmed mismatch, distinct from an unavailable verification service."""


class DestinationOccupied(FlowError):
    """The requested name was already taken before publication."""


def publish_exclusive_copy(partial, target, guard, identity=None, *, expected=None, progress=None,
                           on_verify=None, verify_progress=None):
    """exFAT may reject RENAME_EXCL and hardlinks. O_EXCL still prevents replacement."""
    expected = expected or hashes(partial, guard=guard)
    size = partial.stat().st_size
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise DestinationOccupied(_t("Файл назначения появился во время передачи; он не перезаписан")) from None
    owned = os.fstat(fd)
    try:
        copied, started = 0, time.monotonic()
        with os.fdopen(fd, "wb") as out, partial.open("rb") as source:
            try:
                for block in iter(lambda: source.read(1024**2), b""):
                    guard()
                    require_volume(str(target), identity)
                    out.write(block)
                    copied += len(block)
                    if progress:
                        progress(copy_stats(copied, size, copied / max(.001, time.monotonic() - started)))
                out.flush()
                os.fsync(out.fileno())
            finally:
                # macOS exFAT assigns a different inode once the new file has data.
                # Capture the updated identity from the handle we opened exclusively.
                try:
                    owned = os.fstat(out.fileno())
                except OSError:
                    pass
        guard()
        if on_verify:
            on_verify()
        current = target.lstat()
        if ((current.st_dev, current.st_ino, current.st_size) != (owned.st_dev, owned.st_ino, size)
                or hashes(target, guard=guard, algorithms=expected, progress=verify_progress) != expected):
            raise VerificationError(_t("Проверка записи на внешний диск не пройдена. Исходные данные сохранены."))
    except BaseException:
        try:
            current = target.lstat()
            if (current.st_dev, current.st_ino) == (owned.st_dev, owned.st_ino):
                target.unlink()
        except OSError:
            pass
        raise
    partial.unlink()


def copy_stats(done, size, speed=0):
    return json.dumps({"stats": {"bytes": done, "totalBytes": size, "speed": speed}})


def remotes() -> list[str]:
    return [r.strip() for r in run([tool("rclone"), "listremotes"]).splitlines() if r.strip()]


def entry_order(entry):
    """Show folders first and sort episode numbers naturally without changing paths."""
    parts = re.split(r'([0-9]+)', entry['Name'].casefold())
    return not entry['IsDir'], tuple(int(s) if i % 2 else s for i, s in enumerate(parts))


def listing(path: str, recursive=False, *, cancel=None) -> list[dict]:
    from . import drive_links
    path = destination(path)
    if drive_links.is_shared(path):
        if recursive:
            raise FlowError(_t("Выберите файл"))
        return drive_links.list_folder(path)
    if remote(path):
        args = [tool("rclone"), "lsjson", path, "--hash", "--retries", "1", "--low-level-retries", "2"]
        if recursive:
            args.append("--recursive")
        if cancel is not None:
            args += ["--contimeout", "10s", "--timeout", "20s", "--max-duration", "60s"]
        try:
            return json_run(args, timeout=60 if cancel else 180, cancel=cancel)
        except FlowError as e:
            if "directory not found" in str(e).lower():
                return []  # A user-selected new folder has no existing duplicates.
            raise
    require_volume(path)
    p = Path(path)
    if not p.exists():
        return []
    entries = p.rglob("*") if recursive else p.iterdir()
    result = []
    for f in entries:
        if cancel and cancel():
            from .safety import Interrupted

            raise Interrupted(_t("Подготовка отменена"))
        if f.is_symlink():
            continue
        try:
            s = f.stat()
        except FileNotFoundError:
            continue
        result.append(
            {"Path": str(f.relative_to(p)), "Name": f.name, "IsDir": f.is_dir(), "Size": s.st_size, "Hashes": {}}
        )
    return result


def stat_file(path: str, *, cancel=None) -> dict | None:
    from . import drive_links
    if drive_links.is_shared(path):
        return drive_links.stat_file(path)
    if remote(path):
        try:
            return json_run(
                [
                    tool("rclone"),
                    "lsjson",
                    path,
                    "--stat",
                    "--hash",
                    "--retries",
                    "1",
                    "--low-level-retries",
                    "1",
                    "--max-duration",
                    "45s",
                    "--timeout",
                    "20s",
                ], cancel=cancel,
            )
        except FlowError as e:
            if any(
                t in str(e).lower() for t in ("not found", "doesn't exist", "directory not found", "object not found")
            ):
                return None
            raise
    p = Path(path)
    if not p.exists():
        return None
    if p.is_symlink():
        raise FlowError(_t("Символические ссылки не используются как целевые файлы"))
    return {"Size": p.stat().st_size, "IsDir": p.is_dir(), "Hashes": {} if p.is_dir() else hashes(p)}


def mkdir(path: str):
    path = destination(path)
    if remote(path):
        run([tool("rclone"), "mkdir", path])
    else:
        require_volume(path)
        Path(path).mkdir(parents=True, exist_ok=True)


def verify(path: Path, dest: str, known_hashes=None) -> dict:
    expected = known_hashes or hashes(path)
    actual = stat_file(dest)
    if not actual or actual["IsDir"] or actual["Size"] != path.stat().st_size:
        raise VerificationError(_t("Проверка передачи: размер или наличие файла не подтверждены; оригинал сохранён"))
    common = [n for n in ("sha256", "sha1", "md5") if expected.get(n) and actual.get("Hashes", {}).get(n)]
    if common:
        n = common[0]
        if expected[n].lower() != actual["Hashes"][n].lower():
            raise VerificationError(_t("Контрольные суммы различаются; оригинал сохранён"))
    elif remote(dest):
        # A provider without hashes must support a bytewise read-back before any cleanup.
        import subprocess, hashlib

        p = subprocess.Popen([tool("rclone"), "cat", dest], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        h = hashlib.sha256()
        for chunk in iter(lambda: p.stdout.read(1024**2), b""):
            h.update(chunk)
        p.stdout.close()
        if p.wait() != 0 or h.hexdigest() != expected["sha256"]:
            raise FlowError(_t("Побайтовая проверка облачного файла не пройдена"))
    else:
        raise FlowError(_t("Не удалось проверить контрольную сумму"))
    return expected


def clone_local(source, target):
    """An independent copy-on-write APFS file, never a shared mutable hard link."""
    import sys
    if sys.platform != 'darwin' or target.exists():
        return False
    import ctypes
    try:
        function = ctypes.CDLL(None, use_errno=True).clonefile
    except AttributeError:
        return False
    function.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    function.restype = ctypes.c_int
    return function(os.fsencode(source), os.fsencode(target), 0) == 0


def transfer(path: Path, dest: str, guard, progress=None, rate="", identity=None, *, on_verify=None,
             on_local_step=None, owner=None):
    if remote(dest):
        import hashlib
        from .config import HOME
        from .safety import Lock
        folder = HOME / "transfer-locks"
        folder.mkdir(mode=0o700, exist_ok=True)
        key = hashlib.sha256(dest.encode()).hexdigest()
        with Lock(folder / key, _t("Другой файл уже отправляется в это назначение; выберите другое имя или дождитесь завершения")):
            return _transfer(path, dest, guard, progress, rate, identity, on_verify=on_verify, owner=owner)
    return _transfer(path, dest, guard, progress, rate, identity, on_verify=on_verify, on_local_step=on_local_step, owner=owner)


def _transfer(path: Path, dest: str, guard, progress=None, rate="", identity=None, *, on_verify=None,
              on_local_step=None, owner=None):
    if on_local_step:
        on_local_step("checking_source")
    expected = hashes(path, guard=guard)
    guard()
    existing = stat_file(dest)
    if existing:
        if existing.get("IsDir"):
            raise FlowError(_t("Вместо файла назначения существует папка"))
        try:
            if on_verify:
                on_verify()
            verify(path, dest, expected)
            if remote(dest):
                from .drive_upload import forget, session_key
                forget(session_key(path, dest, expected))
            return expected
        except VerificationError:
            raise DestinationOccupied(_t("В назначении уже есть другой файл. Измените имя; перезапись запрещена.")) from None
    if remote(dest):
        from .drive_upload import remote_config, upload, forget
        settings = remote_config(dest) if not rate else None
        if settings:
            key = upload(path, dest, expected, settings, guard, progress, owner=owner)
            guard()
            if on_verify:
                on_verify()
            verify(path, dest, expected)
            forget(key)
            return expected
        if progress:
            progress(json.dumps({"upload_resume_supported": False}))
        args = [
            tool("rclone"),
            "copyto",
            str(path),
            dest,
            "--immutable",
            "--retries",
            "1",
            "--low-level-retries",
            "2",
            "--contimeout",
            "15s",
            "--timeout",
            "60s",
            "--drive-chunk-size",
            "64M",
            "--stats",
            "1s",
            "--stats-log-level",
            "NOTICE",
            "--use-json-log",
        ]
        if rate:
            args += ["--bwlimit", rate]
        monitored(args, guard, progress)
    else:
        require_volume(dest, identity)
        target = Path(dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        import hashlib

        digest = hashlib.sha256(str(path).encode()).hexdigest()[:12]
        # Two jobs may copy the same source into the same directory. A pause
        # or removal must only touch the current job's still-unpublished bytes.
        if owner:
            from .db import Database
            from .removal import remember
            partial = target.with_name(f".flow-{owner}-{digest}.part")
        else:
            partial = target.with_name(f".{target.name}.flow-{digest}.part")
        if partial.is_symlink():
            raise FlowError(_t("Небезопасный временный файл назначения"))
        try:
            cloned = clone_local(path, partial)
            offset = path.stat().st_size if cloned else 0
            if on_local_step:
                on_local_step("copying")
            if partial.exists() and not cloned:
                if not partial.is_file():
                    raise FlowError(_t("Небезопасный временный файл назначения"))
                if partial.stat().st_size <= path.stat().st_size:
                    with path.open("rb") as src, partial.open("rb") as prior:
                        while block := prior.read(1024**2):
                            guard()
                            if src.read(len(block)) != block:
                                offset = 0
                                break
                            offset += len(block)
            copied, started = offset, time.monotonic()
            size = path.stat().st_size
            if progress:
                progress(copy_stats(copied, size))
            with path.open("rb") as src, partial.open("ab" if offset else "wb") as out:
                src.seek(offset)
                for block in iter(lambda: src.read(1024**2), b""):
                    guard()
                    require_volume(dest, identity)
                    out.write(block)
                    copied += len(block)
                    if progress:
                        progress(copy_stats(copied, size, (copied - offset) / max(.001, time.monotonic() - started)))
                out.flush()
                os.fsync(out.fileno())
            if not cloned:
                if on_local_step:
                    on_local_step("checking_partial")
                if hashes(partial, guard=guard) != expected:
                    raise FlowError(_t("Проверка локального временного файла не пройдена"))
            def final_copy():
                if on_local_step:
                    on_local_step("final_copy")
            if publish_local(partial, target, guard, identity, expected=expected, progress=progress,
                             on_copy=final_copy, on_verify=on_verify):
                return expected  # The exclusive fallback already verified its final file.
        finally:
            if owner and partial.exists():
                remember(Database(), owner, [partial])

    guard()
    if on_verify:
        on_verify()
    verify(path, dest, expected)
    return expected


def publish_local(partial, target, guard, identity=None, *, expected=None, progress=None,
                  on_copy=None, on_verify=None, verify_progress=None):
    """Publish without replacing an existing file. Return whether the result was verified here."""
    guard()
    require_volume(str(target), identity)
    import sys

    if sys.platform == "darwin":
        import ctypes, errno

        libc = ctypes.CDLL(None, use_errno=True)
        rename_exclusive = libc.renamex_np
        rename_exclusive.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        rename_exclusive.restype = ctypes.c_int
        # RENAME_EXCL: publish atomically and refuse replacement, including on supported external filesystems.
        if rename_exclusive(os.fsencode(partial), os.fsencode(target), 4) != 0:
            code = ctypes.get_errno()
            if code == errno.EEXIST:
                raise DestinationOccupied(_t("Файл назначения появился во время передачи; он не перезаписан"))
            if code in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL, errno.ENOSYS):
                if on_copy:
                    on_copy()
                publish_exclusive_copy(partial, target, guard, identity, expected=expected,
                                       progress=progress, on_verify=on_verify, verify_progress=verify_progress)
                return True
            else:
                raise OSError(code, os.strerror(code), str(target))
    else:
        try:
            os.link(partial, target)
        except FileExistsError:
            raise DestinationOccupied(_t('Файл назначения появился во время передачи; он не перезаписан')) from None
        partial.unlink()
    return False


def remove_original(path: Path, expected: dict, original_stat: tuple):
    if synced(path) or path.is_symlink():
        raise FlowError(_t("Автоматическое удаление из синхронизируемой папки запрещено; локальный оригинал сохранён"))
    s = path.stat()
    if (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns) != original_stat or hashes(path) != expected:
        raise FlowError(_t("Оригинал изменился во время передачи и сохранён"))
    path.unlink()
