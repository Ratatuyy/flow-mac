"""A separate, user-controlled Chrome profile. Never discover personal profiles."""
from pathlib import Path
import subprocess

from .config import HOME, tool
from .i18n import translate as _t
from .safety import FlowError

INSTALL_URL = "https://www.google.com/chrome/"
CHECK_ID = "jNQXAC9IVRw"


def chrome():
    for root in (Path("/Applications"), Path.home() / "Applications"):
        app = root / "Google Chrome.app"
        if (app / "Contents/MacOS/Google Chrome").is_file():
            return app
    return None


def profile(*, create=False):
    directory = HOME.resolve() / "youtube-browser"
    user = directory / "Default"
    stores = (user / "Cookies", user / "Network/Cookies")
    if "::" in str(user) or any(p.is_symlink() for p in (directory, user, user / "Network", *stores)):
        raise FlowError(_t("Не удалось открыть отдельный профиль Chrome для Flow."))
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    elif not user.is_dir() or not any(p.is_file() for p in stores):
        raise FlowError(_t("Сначала войдите в YouTube в отдельном окне Chrome для Flow."))
    return user


def open_signin():
    app = chrome()
    if app is None:
        args = [INSTALL_URL]
    else:
        args = ["-n", "-a", str(app), "--args", f"--user-data-dir={profile(create=True).parent}",
                "--profile-directory=Default", "--no-first-run", "--no-default-browser-check",
                "--disable-sync", "https://www.youtube.com/"]
    try:
        subprocess.run(["/usr/bin/open", *args], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=True, timeout=10)
    except subprocess.SubprocessError:
        raise FlowError(_t("Не удалось открыть отдельный профиль Chrome для Flow.")) from None


def check_access():
    """Explicit diagnostic only. A successful public lookup does not prove a login."""
    from .process import PUBLIC_YOUTUBE, cookie_options
    from .source_issues import explain

    source = "https://www.youtube.com/watch?v=" + CHECK_ID
    try:
        binary = tool("yt-dlp")
    except RuntimeError:
        raise FlowError(_t("Установите yt-dlp в быстрой настройке Flow.")) from None

    try:
        with cookie_options(source=source) as args:
            # Do not call video_request here: that would allow a successful
            # guest request to mask a broken browser or a denied permission.
            command = [binary, "--ignore-config", "--no-cache-dir", "--no-playlist",
                       "--simulate", "--skip-download", "--no-colors", "--verbose",
                       "--socket-timeout", "10", "--retries", "0", "--extractor-retries", "0",
                       "--print", "%(id)s", *(args or PUBLIC_YOUTUBE), "--", source]
            result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=40)
            # Verbose output is private. Neither persist nor display it.
            if result.returncode:
                errors = [s for s in result.stderr.splitlines() if s.startswith(b"ERROR:")]
                raise FlowError(errors[-1].decode(errors="replace") if errors else "")
    except (OSError, subprocess.SubprocessError):
        raise FlowError(_t("Не удалось проверить доступ к YouTube. Попробуйте позже.")) from None
    except FlowError as error:
        info = explain(error, source)
        if info["action"]:
            raise FlowError(info["title"] + ". " + info["steps"]) from None
        raise FlowError(info["title"]) from None
    if result.stdout.strip() != CHECK_ID.encode():
        raise FlowError(_t("Не удалось проверить доступ к YouTube. Попробуйте позже."))
    if not args:
        return _t("Тестовый ролик доступен без входа.")
    if b"[debug] [youtube] Found YouTube account cookies" not in result.stderr:
        return _t("Ролик доступен, но вход в аккаунт не подтверждён.")
    name = "Safari" if "safari" in args else "Chrome"
    return _t("Данные входа из {} найдены. YouTube вернул сведения о ролике.").format(name)
