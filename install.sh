#!/bin/bash
# Install from the checked-out release. Never run a downloaded script through a pipe.
set -euo pipefail
cd "$(dirname "$0")"
original_path=$PATH
export PATH="$HOME/.local/bin:$PATH:/opt/homebrew/bin:/usr/local/bin"
with_tools=0
open=0
for arg in "$@"; do
  case "$arg" in
    --with-tools) with_tools=1 ;;
    --open) open=1 ;;
    *) echo "Допустимые параметры: --with-tools и --open" >&2; exit 2 ;;
  esac
done
if [[ "$(uname -s)" != Darwin ]]; then
  echo "Для установки Flow нужна macOS." >&2
  exit 1
fi
find_python() {
  local path
  for path in python3.13 python3.12 python3.11 python3; do
    if command -v "$path" >/dev/null && "$path" -I -c 'import sys; sys.exit(not ((3,11) <= sys.version_info[:2] <= (3,13)))' 2>/dev/null; then
      command -v "$path"
      return 0
    fi
  done
  return 1
}
missing=()
python="$(find_python)" || missing+=(python@3.13)
if (( with_tools )); then
  command -v yt-dlp >/dev/null || missing+=(yt-dlp)
  if ! command -v ffmpeg >/dev/null || ! command -v ffprobe >/dev/null; then missing+=(ffmpeg); fi
  command -v rclone >/dev/null || missing+=(rclone)
  command -v transmission-daemon >/dev/null || missing+=(transmission-cli)
fi
if (( ${#missing[@]} )); then
  if (( ! with_tools )) || ! command -v brew >/dev/null; then
    echo "Нужны программы: ${missing[*]}. Установите их и повторите команду." >&2
    echo "С Homebrew (https://brew.sh): brew install ${missing[*]}" >&2
    exit 1
  fi
  echo "Устанавливаем через Homebrew: ${missing[*]}"
  brew install "${missing[@]}" || { echo "Homebrew не завершил установку. Для базовой версии запустите bash install.sh." >&2; exit 1; }
  python="$(find_python)" || { echo "Python 3.11–3.13 не найден. Проверьте PATH." >&2; exit 1; }
fi
"$python" -I install.py
if [[ ":${original_path:-}:" != *":$HOME/.local/bin:"* ]]; then
  echo 'Если команда flow не найдена, используйте ~/.local/bin/flow'
fi
if (( open )); then exec "$HOME/.local/bin/flow"; fi
