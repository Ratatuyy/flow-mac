from __future__ import annotations

import fcntl
import hashlib
import os
import re
import shutil
import sys
import unicodedata
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from .i18n import translate as _t


class FlowError(Exception):
    pass


class NetworkInterruption(FlowError, ConnectionError):
    """A temporary outage, also suitable for Flow's user-facing errors."""


class WaitDisk(FlowError):
    pass


class WaitSpace(FlowError):
    pass


class Interrupted(FlowError):
    pass


def remote(path: str) -> bool:
    return bool(re.match(r"^[A-Za-z0-9_][\w .-]*:", path))


def safe_relative(value: str) -> str:
    if "\x00" in value or "\\" in value or value.startswith("/") or any(p in ("..", ".") for p in value.split("/")):
        raise FlowError(_t("Недопустимый путь"))
    return value.strip("/")


def destination(value: str) -> str:
    value = value.strip()
    if not value or value.startswith("-"):
        raise FlowError(_t("Выберите папку назначения"))
    if remote(value):
        name, path = value.split(":", 1)
        return name + ":" + safe_relative(path)
    return str(Path(value).expanduser().absolute())


def join(base: str, child: str) -> str:
    child = safe_relative(child)
    return base.rstrip("/") + ("" if base.endswith(":") else "/") + child


def filename(value: str) -> str:
    value = unicodedata.normalize("NFC", str(value))
    value = re.sub(r'[\x00-\x1f/\\:*?"<>|]', "_", value).strip(" .")
    return value[:160] or "Файл"


def synced(path: Path) -> bool:
    p = path.expanduser().resolve()
    return any(part in ("CloudStorage", "Mobile Documents") for part in p.parts)


def safe_staging(path: Path) -> Path:
    from .config import HOME

    p = path.expanduser().absolute()
    if synced(p) or p == Path("/") or p == Path.home() or p == HOME or not p.is_relative_to(HOME):
        raise FlowError(_t("Рабочая папка должна находиться внутри данных Flow, вне облачной синхронизации"))
    return p


@lru_cache(maxsize=1)
def _getattrlist():
    # Cache the function only. A disk can change between two calls to guard().
    import ctypes

    fn = getattr(ctypes.CDLL(None), "getattrlist", None)
    if fn:
        fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint]
        fn.restype = ctypes.c_int
    return fn


def _volume_uuid(mount: Path) -> str | None:
    if sys.platform != "darwin" or not (read := _getattrlist()):
        return None
    import ctypes
    import struct

    # Darwin sys/attr.h: five bitmaps, ATTR_VOL_INFO | ATTR_VOL_UUID.
    # The result starts with its packed length followed by a 16-byte uuid_t.
    request = struct.pack("=HH5I", 5, 0, 0, 0x80000000 | 0x00040000, 0, 0, 0)
    reply = ctypes.create_string_buffer(20)
    if read(os.fsencode(mount), request, reply, len(reply), 0) != 0:
        return None
    length, value = struct.unpack("=I16s", reply.raw)
    if length != len(reply) or not any(value):
        return None  # Some network filesystems don't report a volume identifier.
    return value.hex()


def volume_identity(path: str) -> dict:
    if remote(path):
        return {}
    p = Path(path).expanduser().absolute()
    if str(p).startswith("/Volumes/"):
        mount = Path(*p.parts[:3])
        if not os.path.ismount(mount):
            raise WaitDisk(_t("Подключите выбранный внешний накопитель"))
        if not p.resolve().is_relative_to(mount.resolve()):
            raise WaitDisk(_t("Путь на внешнем накопителе ведёт за его пределы"))
        identity = {"mount": str(mount), "device": os.stat(mount).st_dev}
        if uuid := _volume_uuid(mount):
            identity["uuid"] = uuid
        return identity
    return {}


def require_volume(path: str, identity: dict | None = None) -> None:
    if remote(path):
        return
    actual = volume_identity(path)
    if not identity:
        return
    # Device numbers may be recycled for a different disk and change on remount.
    # Keep the previous check for older jobs and volumes without a UUID.
    key = "uuid" if identity.get("uuid") else "device"
    if (actual.get("mount") != identity.get("mount")
            or (identity.get(key) is not None and actual.get(key) != identity.get(key))):
        raise WaitDisk(_t("Накопитель отключён или заменён; выберите его заново"))


def transfer_file(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    if path.name.startswith("._"):
        with path.open("rb") as file:
            # Finder gives AppleDouble metadata the original file's extension.
            return file.read(4) != b"\x00\x05\x16\x07"
    return True


def tree_size(path: Path, *, cancel=None, include=None) -> int:
    size = 0
    if not path.exists():
        return 0
    for b, ds, ns in os.walk(path, followlinks=False):
        if cancel and cancel():
            raise Interrupted(_t("Определение размера отменено"))
        ds[:] = [d for d in ds if not (Path(b) / d).is_symlink()]
        for n in ns:
            if cancel and cancel():
                raise Interrupted(_t("Определение размера отменено"))
            try:
                file = Path(b) / n
                if include is None or include(file):
                    size += file.lstat().st_size
            except FileNotFoundError:
                continue
    return size


def space_message(free, reserve, expected=0):
    from .config import pretty_bytes

    missing = max(1, int(reserve + expected - free))
    # Round up so following the advice doesn't immediately hit the same guard.
    amount = pretty_bytes(((missing + 99999999) // 100000000) * 100000000)
    return _t("Освободите ещё {}. Свободно {}, резерв {}.").format(
        amount, pretty_bytes(free), pretty_bytes(reserve))


def space_guard(stage: Path, reserve: float, limit: float, expected=0) -> None:
    from .config import GIB

    safe_staging(stage)
    stage.mkdir(parents=True, exist_ok=True, mode=0o700)
    free = shutil.disk_usage(stage).free
    if free < reserve * GIB + expected:
        raise WaitSpace(space_message(free, reserve * GIB, expected))
    if tree_size(stage) + expected > limit * GIB:
        raise WaitSpace(_t("Достигнут лимит временной рабочей области Flow"))


def hashes(path: Path, *, guard=None, algorithms=("md5", "sha1", "sha256"), progress=None) -> dict:
    result = {name: hashlib.new(name) for name in algorithms}
    checked = 0
    with path.open("rb") as f:
        while True:
            if guard:
                guard()
            block = f.read(4 * 1024**2)
            if not block:
                break
            for h in result.values():
                h.update(block)
            if progress:
                checked += len(block)
                progress(checked)
    return {n: h.hexdigest() for n, h in result.items()}


def url(value: str) -> str:
    u = urlsplit(value)
    if u.scheme not in ("http", "https") or not u.netloc or u.username or u.password:
        raise FlowError(_t("Нужна ссылка http/https без встроенного пароля"))
    return value


def redacted(message: str) -> str:
    message = re.sub(r"(?i)(?:https?://|magnet:\?)[^\s]+", _t("[адрес скрыт]"), message)
    message = re.sub(r"(?im)\b(?:authorization|cookie|set-cookie)\s*:\s*[^\r\n]*", _t("[заголовок скрыт]"), message)
    message = re.sub(r"(?i)\b(?:bearer|basic)\s+[^\s,\"]+", _t("[авторизация скрыта]"), message)
    message = re.sub(
        r"(?i)(access_token|refresh_token|client_secret|authorization|password|token)[\s\"=:]+[^\s,\"]+",
        _t(r"\1=[скрыто]"),
        message,
    )
    return message[-2500:]


class Lock:
    def __init__(self, path, message=None):
        self.message = _t("Обработчик Flow уже запущен") if message is None else message
        self.path = path
        self.file = None

    def __enter__(self):
        self.file = open(self.path, "a+")
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise FlowError(self.message) from None
        self.file.seek(0)
        self.file.truncate()
        self.file.write(str(os.getpid()))
        self.file.flush()
        return self

    def __exit__(self, *args):
        self.file.close()


def planned_volume(path):
    try:
        return volume_identity(path)
    except WaitDisk:
        p = Path(path).expanduser().absolute()
        if str(p).startswith("/Volumes/"):
            return {"mount": str(Path(*p.parts[:3])), "device": None}
        raise
