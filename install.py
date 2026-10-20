#!/usr/bin/env python3
"""Install/update only Flow's isolated environment and launcher."""

from pathlib import Path
import os
import shutil
import subprocess
import sys

source = Path(__file__).resolve().parent
base = Path.home() / "Library/Application Support/Flow"
base.mkdir(parents=True, exist_ok=True, mode=0o700)
python = shutil.which("python3.13") or shutil.which("python3.12") or shutil.which("python3.11")
if not python:
    raise SystemExit("Установите Python 3.11+ через Homebrew: brew install python@3.13")
venv = base / "venv"
if not (venv / "bin/python").exists():
    subprocess.run([python, "-m", "venv", str(venv)], check=True)
subprocess.run([str(venv / "bin/python"), "-m", "pip", "install", "--upgrade", "--constraint", str(source / "requirements.lock"), str(source)], check=True)
launcher = Path.home() / ".local/bin/flow"
launcher.parent.mkdir(parents=True, exist_ok=True)
target = venv / "bin/flow"
if launcher.is_symlink() and launcher.resolve() == target.resolve():
    pass
elif launcher.exists() or launcher.is_symlink():
    raise SystemExit("Команда flow уже занята другой программой. Её файл не изменён.")
else:
    launcher.symlink_to(target)
subprocess.run(
    [
        str(venv / "bin/python"),
        "-c",
        'from flow.db import Database; import sys; Database().set_setting("source_path",sys.argv[1])',
        str(source),
    ],
    check=True,
)
print("Flow установлен. Запуск: flow")
print("Данные и журналы:", base)
