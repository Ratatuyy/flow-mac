"""Expose the existing per-user launcher in new interactive shells on macOS."""
import fcntl
import os
from pathlib import Path
import stat
import sys

LINE = (b'if [ -x "$HOME/.local/bin/flow" ] && ! command -v flow >/dev/null 2>&1; '
        b'then export PATH="$PATH:$HOME/.local/bin"; fi # Flow CLI\n')


def configure(home, shell):
    """Append one guarded line. Do not replace dotfiles, symlinks or other tools."""
    if shell == "zsh":
        directory = Path(os.environ.get("ZDOTDIR") or home)
        if not directory.is_absolute() or not directory.resolve().is_relative_to(home):
            return False
        rc = directory / ".zshrc"
    elif shell == "bash":
        rc = next((home / name for name in (".bash_profile", ".bash_login", ".profile")
                   if os.path.lexists(home / name)), home / ".bash_profile")
    else:
        return False
    with os.fdopen(os.open(rc, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                           0o600), "a+b") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            return False
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        file.seek(0)
        body = file.read()
        if LINE.strip() not in body.splitlines():
            file.write((b"\n" if body and not body.endswith(b"\n") else b"") + LINE)
    return True


def enable():
    from .services import owns_services
    if sys.platform != "darwin" or not owns_services():
        return
    import pwd
    from .config import HOME
    marker = HOME / "shell-configured"
    try:
        home = Path.home()
        if not marker.exists() and (home / ".local/bin/flow").is_file():
            if configure(home, Path(pwd.getpwuid(os.getuid()).pw_shell).name):
                marker.touch(mode=0o600, exist_ok=False)
    except OSError:
        # The explicit launcher must remain usable with a read-only profile.
        pass
