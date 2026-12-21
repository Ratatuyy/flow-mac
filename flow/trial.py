"""Run the actual setup wizard with a fresh database and a separate rclone file."""
from __future__ import annotations

import os
import sys
import tempfile


def environment(base):
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    root = tempfile.mkdtemp(prefix="setup-test-", dir=base)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RCLONE_")}
    env.update(FLOW_HOME=root, RCLONE_CONFIG=os.path.join(root, "rclone.conf"))
    return env


def launch():
    from .config import HOME

    flags = ["-I"] if os.path.basename(sys.argv[0]) == "flow" else []
    os.execve(sys.executable, [sys.executable, *flags, "-m", "flow.trial"], environment(HOME))


def run():
    from .config import HOME
    from .i18n import translate as _t
    from .services import owns_services

    if owns_services() or not HOME.name.startswith("setup-test-") or os.getenv("RCLONE_CONFIG") != str(HOME / "rclone.conf"):
        raise SystemExit("Use flow setup-test")

    from textual.app import App
    from textual.widgets import Static
    from .appearance import PALETTES, text_theme, wordmark
    from .setup_view import QuickSetup

    class Trial(App):
        CSS_PATH = "ui.tcss"
        TITLE = _t("Flow · Пробная настройка")

        def compose(self):
            yield Static(wordmark(PALETTES["flow-dark"]).append(self.TITLE.removeprefix("Flow")), id="brand")

        def on_mount(self):
            self.register_theme(text_theme("flow-dark"))
            self.theme = "flow-dark"
            wizard = QuickSetup()
            wizard.titles = (*wizard.titles[:2], _t("Google Диск · отдельный вход"), wizard.titles[3])
            self.push_screen(wizard, lambda value: self.exit("saved" if value is not None else "cancel"))

    result = Trial().run()
    if result == "language-setup":
        flags = ["-I"] if sys.flags.isolated else []
        os.execv(sys.executable, [sys.executable, *flags, "-m", "flow.trial"])
    print(_t("Пробная настройка закрыта. Основной профиль не изменился."))
    print(_t("Папка пробного профиля"), HOME)


if __name__ == "__main__":
    run()
