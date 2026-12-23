"""A separate, user-controlled Chrome profile. Never discover personal profiles."""
from pathlib import Path
import subprocess

from .config import HOME
from .i18n import translate as _t
from .safety import FlowError

INSTALL_URL = "https://www.google.com/chrome/"


def chrome():
    for root in (Path("/Applications"), Path.home() / "Applications"):
        app = root / "Google Chrome.app"
        if (app / "Contents/MacOS/Google Chrome").is_file():
            return app
    return None


def profile(*, create=False):
    directory = HOME.resolve() / "youtube-browser"
    user = directory / "Default"
    if directory.is_symlink() or user.is_symlink() or "::" in str(user):
        raise FlowError(_t("Не удалось открыть отдельный профиль Chrome для Flow."))
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    elif not user.is_dir() or not any(p.is_file() and not p.is_symlink() and not p.parent.is_symlink()
                                      for p in (user / "Cookies", user / "Network/Cookies")):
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
