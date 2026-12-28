#!/usr/bin/env python3
"""Bootstrap only from a local, user-selected checkout, even with python -I."""
import os
import shutil
import sys
from pathlib import Path

english = os.environ.get("FLOW_INSTALL_LANG") == "en"
root = Path(__file__).resolve().parent
if not (3, 11) <= sys.version_info[:2] <= (3, 13):
    for name in ("python3.13", "python3.12", "python3.11"):
        if executable := shutil.which(name):
            os.execv(executable, [executable, "-I", str(root / "install.py")])
    sys.exit("Use Python 3.11–3.13 to install Flow." if english else "Нужен Python 3.11–3.13. Запустите bash install.sh --with-tools")
sys.path.insert(0, str(root))

from flow import i18n
if english:
    i18n.LANGUAGE = "en"
english = i18n.LANGUAGE == "en"
from flow.installation import install, InstallError

try:
    from flow.config import HOME
    if (HOME / "flow.sqlite3").is_file() and sys.stdin.isatty():
        from flow.recovery import startup
        if not startup(gui=False):
            sys.exit(1)
    version = install(root, report=print)
except (InstallError, OSError) as exc:
    sys.exit(("Flow installation failed. " if english else "Установка Flow не завершена. ") + str(exc))
print(f"Flow {version} installed. Run ~/.local/bin/flow" if english else f"Flow {version} установлен. Запуск: ~/.local/bin/flow")
if not shutil.which("flow"):
    print('To use flow in this window run export PATH="$HOME/.local/bin:$PATH"' if english else 'Для короткой команды в этом окне выполните export PATH="$HOME/.local/bin:$PATH"')
