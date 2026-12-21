#!/usr/bin/env python3
"""Bootstrap only from a local, user-selected checkout, even with python -I."""
import os
import shutil
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
if not (3, 11) <= sys.version_info[:2] <= (3, 13):
    for name in ("python3.13", "python3.12", "python3.11"):
        if executable := shutil.which(name):
            os.execv(executable, [executable, "-I", str(root / "install.py")])
    sys.exit("Нужен Python 3.11–3.13. Запустите bash install.sh --with-tools")
sys.path.insert(0, str(root))

from flow.installation import install, InstallError

try:
    version = install(root, report=print)
except (InstallError, OSError) as exc:
    sys.exit("Установка Flow не завершена. " + str(exc))
print(f"Flow {version} установлен. Запуск: ~/.local/bin/flow")
if not shutil.which("flow"):
    print('Для короткой команды в этом окне выполните export PATH="$HOME/.local/bin:$PATH"')
