"""A separate, user-controlled Chrome profile. Never discover personal profiles."""
from contextlib import ExitStack, contextmanager
import fcntl
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import tempfile

from .config import HOME, tool
from .i18n import translate as _t
from .safety import FlowError

INSTALL_URL = "https://www.google.com/chrome/"
SIGNIN_URL = "https://www.youtube.com/signin"
_ACTIVE = "youtube-chrome-profile"
_PREVIOUS = "youtube-chrome-previous"
CHECK_ID = "jNQXAC9IVRw"


def chrome():
    for root in (Path("/Applications"), Path.home() / "Applications"):
        app = root / "Google Chrome.app"
        if (app / "Contents/MacOS/Google Chrome").is_file():
            return app
    return None


def _chrome_root():
    return Path.home() / "Library/Application Support/Google/Chrome"


def _unavailable():
    return FlowError(_t("Не удалось открыть отдельный профиль Chrome для Flow."))


def _binding(create):
    return _read_marker(_ACTIVE, create)


def _read_marker(key, create=False):
    """Only use a fresh Flow-specific directory name, never a personal Chrome profile."""
    marker = HOME.resolve() / key
    root = _chrome_root()
    try:
        if create and not os.path.lexists(marker):
            marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            name = "Flow YouTube-" + secrets.token_hex(16)
            if os.path.lexists(root / name):
                raise _unavailable()
            try:
                fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, "w", encoding="ascii") as f:
                    f.write(name)
        if not os.path.lexists(marker):
            return None
        if (marker.is_symlink() or not marker.is_file() or marker.stat().st_uid != os.getuid()
                or marker.stat().st_size > 64 or root.resolve() != root):
            raise _unavailable()
        name = marker.read_text(encoding="ascii")
        if not re.fullmatch(r"Flow YouTube-[0-9a-f]{32}", name):
            raise _unavailable()
        return root / name
    except (OSError, RuntimeError, UnicodeError):
        raise _unavailable() from None


def profile(*, create=False):
    # macOS Chrome uses a different storage format for a custom --user-data-dir.
    # Let Chrome manage an isolated profile under its standard root instead.
    # Previously enrolled users keep their old profile until they open sign-in.
    directory = HOME.resolve() / "youtube-browser"
    user = _binding(create)
    if user is None:
        if create:
            # A missing or concurrently removed binding must never result in
            # launching Chrome with --profile-directory=Default.
            raise _unavailable()
        user = directory / "Default"
    return _checked(user, create=create)


def _checked(user, *, create=False):
    stores = (user / "Cookies", user / "Network/Cookies")
    if "::" in str(user) or any(p.is_symlink() for p in (user.parent, user, user / "Network", *stores)):
        raise _unavailable()
    if not create and (not user.is_dir() or not any(p.is_file() for p in stores)):
        raise FlowError(_t("Сначала войдите в YouTube в отдельном окне Chrome для Flow."))
    return user


@contextmanager
def read_profile():
    """Hold access for validation and yt-dlp, including after a worker restart."""
    from . import chrome_access

    with ExitStack() as access:
        try:
            # Before opening the bookmark only inspect Flow's own binding and
            # the folder itself. Its contents can be invisible until then.
            selected = _binding(False)
            user = selected if selected is not None else profile()
            if selected is not None and (user.is_symlink() or user.resolve() != user):
                raise _unavailable()
            access.enter_context(chrome_access.read_access(user))
            # Revalidate the binding and all nested paths with access active.
            if _binding(False) != selected or (selected is not None and profile() != selected):
                raise _unavailable()
        except PermissionError:
            raise FlowError(chrome_access.blocked_message()) from None
        except (OSError, RuntimeError):
            raise _unavailable() from None
        yield user


def previous_available():
    """Never enumerate Chrome profiles or expose a profile identifier to the UI."""
    try:
        old = _read_marker(_PREVIOUS)
        return bool(old and old != _binding(False) and old.is_dir() and not old.is_symlink())
    except (OSError, FlowError):
        return False


@contextmanager
def _switch_lock():
    home = HOME.resolve()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(home / "youtube-chrome.lock", flags, 0o600), "wb") as fp:
        fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _activate(current, target):
    from .youtube_history import new_login
    # Chrome owns the directories. Only swap private, validated names. A failed
    # launch leaves the active binding and the previous sign-in untouched.
    home = HOME.resolve()
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        def stage(key, folder):
            path = Path(tmp) / key
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as fp:
                fp.write(folder.name.encode("ascii"))
            return path

        active = stage(_ACTIVE, target)
        previous = stage(_PREVIOUS, current) if current else None
        if _binding(False) != current:
            raise _unavailable()
        new_login()
        if previous:
            previous.replace(home / _PREVIOUS)
        active.replace(home / _ACTIVE)


def _launch(app, folder, url):
    args = [INSTALL_URL] if app is None else [
        "-n", "-a", str(app), "--args", f"--profile-directory={folder.name}",
        "--new-window", "--no-default-browser-check", url,
    ]
    subprocess.run(["/usr/bin/open", *args], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, check=True, timeout=10)


def open_signin(*, change_account=False, previous=False, video_id="", second=0):
    """A Google chooser in an existing profile can leave its first account as default."""
    if (previous and change_account) or (video_id and (
            change_account or previous or not re.fullmatch(r"[a-zA-Z0-9_-]{11}", video_id))):
        raise _unavailable()
    app = chrome()
    try:
        if app is None:
            return _launch(None, None, None)
        from .youtube_history import link, new_login
        with _switch_lock():
            if change_account or previous:
                current = _binding(False)
                if previous:
                    target = _read_marker(_PREVIOUS)
                    if not target or target == current or not target.is_dir():
                        raise _unavailable()
                else:
                    target = _chrome_root() / ("Flow YouTube-" + secrets.token_hex(16))
                    if os.path.lexists(target) or target.parent.resolve() != target.parent:
                        raise _unavailable()
                _launch(app, _checked(target, create=True), SIGNIN_URL)
                _activate(current, _checked(target, create=True))
            else:
                _launch(app, profile(create=True), link(video_id, second) if video_id else SIGNIN_URL)
                if not video_id:
                    new_login()
    except (OSError, sqlite3.Error, subprocess.SubprocessError):
        raise _unavailable() from None


def account_message(name):
    return _t("Данные входа из {} найдены. YouTube вернул сведения о ролике.").format(name)


def check_access(*, expected=None, progress=None):
    """Explicit diagnostic only. A successful public lookup does not prove a login."""
    from .chrome_access import QueueUnavailable, verify_background
    from .youtube_history import binding
    from .process import PUBLIC_YOUTUBE, cookie_options, yt_dlp_env
    from .source_issues import explain

    source = "https://www.youtube.com/watch?v=" + CHECK_ID
    login = binding(source)
    if progress:
        progress("profile")
    try:
        binary = tool("yt-dlp")
    except RuntimeError:
        raise FlowError(_t("Установите yt-dlp в быстрой настройке Flow.")) from None

    try:
        with cookie_options(source=source, expected=expected) as args:
            if any(arg.startswith("chrome:") for arg in args):
                if progress:
                    progress("queue")
                verify_background()
            # Do not call video_request here: that would allow a successful
            # guest request to mask a broken browser or a denied permission.
            command = [binary, "--ignore-config", "--no-cache-dir", "--no-playlist",
                       "--simulate", "--skip-download", "--no-colors", "--verbose",
                       "--socket-timeout", "10", "--retries", "0", "--extractor-retries", "0",
                       "--print", "%(id)s", *(args or PUBLIC_YOUTUBE), "--", source]
            if progress:
                progress("video")
            result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=40,
                                    env=yt_dlp_env(command))
            # Verbose output is private. Neither persist nor display it.
            if result.returncode:
                errors = [s for s in result.stderr.splitlines() if s.startswith(b"ERROR:")]
                raise FlowError(errors[-1].decode(errors="replace") if errors else "")
    except QueueUnavailable:
        raise
    except (OSError, subprocess.SubprocessError):
        raise FlowError(_t("Не удалось проверить доступ к YouTube. Попробуйте позже.")) from None
    except FlowError as error:
        if login != binding(source):
            raise FlowError(_t("Способ входа в YouTube изменился. Повторите попытку.")) from None
        if str(error) == _t("Способ входа в YouTube изменился. Повторите попытку."):
            raise
        info = explain(error, source)
        if info["action"]:
            raise FlowError(info["title"] + ". " + info["steps"]) from None
        raise FlowError(info["title"]) from None
    if login != binding(source):
        raise FlowError(_t("Способ входа в YouTube изменился. Повторите попытку."))
    if result.stdout.strip() != CHECK_ID.encode():
        raise FlowError(_t("Не удалось проверить доступ к YouTube. Попробуйте позже."))
    if not args:
        return _t("Тестовый ролик доступен без входа.")
    # The positive marker is local. A later response can invalidate it while
    # the same public video still returns successfully as a guest.
    if (b"[debug] [youtube] Found YouTube account cookies" not in result.stderr.splitlines()
            or b"youtube account cookies are no longer valid" in result.stderr.lower()):
        return _t("Ролик доступен, но вход в аккаунт не подтверждён.")
    name = "Safari" if "safari" in args else "Chrome"
    return account_message(name)
