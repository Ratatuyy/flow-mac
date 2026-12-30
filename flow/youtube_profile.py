"""A separate, user-controlled Chrome profile. Never discover personal profiles."""
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import re
import secrets
import subprocess
from urllib.parse import urlencode

from .config import HOME, tool
from .i18n import translate as _t
from .safety import FlowError

INSTALL_URL = "https://www.google.com/chrome/"
SIGNIN_URL = "https://www.youtube.com/signin"
# YouTube's desktop return handler, reached via Google's explicit chooser.
# Neither the destination nor an account hint comes from a pasted URL.
ACCOUNT_URL = "https://accounts.google.com/AccountChooser?" + urlencode({
    "service": "youtube",
    "continue": SIGNIN_URL + "?" + urlencode({"action_handle_signin": "true", "app": "desktop", "next": "/"}),
})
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
    """Only use a fresh Flow-specific directory name, never a personal Chrome profile."""
    marker = HOME.resolve() / "youtube-chrome-profile"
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


def open_signin(*, change_account=False, video_id="", second=0):
    """Use only a known YouTube destination in the profile bound to this installation."""
    if video_id and (change_account or not re.fullmatch(r"[a-zA-Z0-9_-]{11}", video_id)):
        raise _unavailable()
    app = chrome()
    if app is None:
        args = [INSTALL_URL]
    else:
        url = ACCOUNT_URL if change_account else SIGNIN_URL
        if video_id:
            from .youtube_history import link
            url = link(video_id, second)
        args = ["-n", "-a", str(app), "--args", f"--profile-directory={profile(create=True).name}",
                "--new-window", "--no-default-browser-check", url]
    try:
        subprocess.run(["/usr/bin/open", *args], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=True, timeout=10)
    except subprocess.SubprocessError:
        raise FlowError(_t("Не удалось открыть отдельный профиль Chrome для Flow.")) from None
    if app and not video_id:
        from .youtube_history import new_login
        new_login()


def account_message(name):
    return _t("Данные входа из {} найдены. YouTube вернул сведения о ролике.").format(name)


def check_access(*, expected=None, progress=None):
    """Explicit diagnostic only. A successful public lookup does not prove a login."""
    from .chrome_access import QueueUnavailable, verify_background
    from .process import PUBLIC_YOUTUBE, cookie_options, yt_dlp_env
    from .source_issues import explain

    source = "https://www.youtube.com/watch?v=" + CHECK_ID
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
        if str(error) == _t("Способ входа в YouTube изменился. Повторите попытку."):
            raise
        info = explain(error, source)
        if info["action"]:
            raise FlowError(info["title"] + ". " + info["steps"]) from None
        raise FlowError(info["title"]) from None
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
