from __future__ import annotations

import fcntl
import hashlib
import os
import re
import shutil
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit


class FlowError(Exception):
    pass


P2P_BLOCKED = (
    "BitTorrent временно отключён: для загрузки и получения метаданных magnet нужен "
    "проверенный и разрешённый сетевой маршрут."
)


def reject_p2p():
    raise FlowError(P2P_BLOCKED)


def is_torrent_source(source):
    return str(source).strip().lower().startswith("magnet:") or urlsplit(str(source).strip()).path.lower().endswith(".torrent")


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
        raise FlowError("Недопустимый путь")
    return value.strip("/")


def destination(value: str) -> str:
    value = value.strip()
    if not value or value.startswith("-"):
        raise FlowError("Выберите папку назначения")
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
        raise FlowError("Рабочая папка должна находиться внутри данных Flow, вне облачной синхронизации")
    return p


def volume_identity(path: str) -> dict:
    if remote(path):
        return {}
    p = Path(path).expanduser().absolute()
    if str(p).startswith("/Volumes/"):
        mount = Path(*p.parts[:3])
        if not os.path.ismount(mount):
            raise WaitDisk("Подключите выбранный внешний накопитель")
        if not p.resolve().is_relative_to(mount.resolve()):
            raise WaitDisk("Путь на внешнем накопителе ведёт за его пределы")
        return {"mount": str(mount), "device": os.stat(mount).st_dev}
    return {}


def require_volume(path: str, identity: dict | None = None) -> None:
    if remote(path):
        return
    actual = volume_identity(path)
    if identity and (
        actual.get("mount") != identity.get("mount")
        or (identity.get("device") is not None and actual.get("device") != identity.get("device"))
    ):
        raise WaitDisk("Накопитель отключён или заменён; выберите его заново")


def tree_size(path: Path, *, cancel=None) -> int:
    size = 0
    if not path.exists():
        return 0
    for b, ds, ns in os.walk(path, followlinks=False):
        if cancel and cancel():
            raise Interrupted("Определение размера отменено")
        ds[:] = [d for d in ds if not (Path(b) / d).is_symlink()]
        for n in ns:
            if cancel and cancel():
                raise Interrupted("Определение размера отменено")
            try:
                size += (Path(b) / n).lstat().st_size
            except FileNotFoundError:
                continue
    return size


def space_guard(stage: Path, reserve: float, limit: float, expected=0) -> None:
    from .config import GIB

    safe_staging(stage)
    stage.mkdir(parents=True, exist_ok=True, mode=0o700)
    free = shutil.disk_usage(stage).free
    if free < reserve * GIB + expected:
        raise WaitSpace("Недостаточно свободного места с учётом защитного резерва")
    if tree_size(stage) + expected > limit * GIB:
        raise WaitSpace("Достигнут лимит временной рабочей области Flow")


def hashes(path: Path) -> dict:
    result = {n: hashlib.new(n) for n in ("md5", "sha1", "sha256")}
    with path.open("rb") as f:
        for block in iter(lambda: f.read(4 * 1024**2), b""):
            for h in result.values():
                h.update(block)
    return {n: h.hexdigest() for n, h in result.items()}


def url(value: str) -> str:
    u = urlsplit(value)
    if u.scheme not in ("http", "https") or not u.netloc or u.username or u.password:
        raise FlowError("Нужна ссылка http/https без встроенного пароля")
    return value


def redacted(message: str) -> str:
    message = re.sub(r"https?://[^\s]+", "[адрес скрыт]", message)
    message = re.sub(
        r"(?i)(access_token|refresh_token|client_secret|authorization|password)[\s\"=:]+[^\s,\"]+",
        r"\1=[скрыто]",
        message,
    )
    return message[-2500:]


class Lock:
    def __init__(self, path, message="Обработчик Flow уже запущен"):
        self.message = message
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
