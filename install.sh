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
ask() {
  local reply
  [[ -t 0 ]] || return 1
  read -r -p "$1 [y/N] " reply || return 1
  [[ "$reply" =~ ^([Yy]|[Дд]|yes|да)$ ]]
}
if ! python="$(find_python)"; then
  echo "Для запуска Flow нужен Python 3.11, 3.12 или 3.13."
  if ! command -v brew >/dev/null; then
    site=https://brew.sh/
    if [[ "$(uname -m)" == arm64 ]]; then
      site=https://github.com/Homebrew/brew/releases/latest
      echo "На странице Homebrew выберите файл .pkg и откройте его."
    fi
    echo "Homebrew не найден. Установите его с $site или установите Python 3.13 с https://www.python.org/downloads/macos/."
    if ask "Открыть страницу Homebrew?"; then
      open "$site" || echo "Откройте ссылку в браузере."
      read -r -p "После установки нажмите Enter для повторной проверки. " _
      hash -r
    fi
  fi
  if ! python="$(find_python)"; then
    if command -v brew >/dev/null && { (( with_tools )) || ask "Установить Python 3.13 через Homebrew?"; }; then
      brew install python@3.13 || echo "Проверьте сеть и доступное место на Mac." >&2
    fi
    python="$(find_python)" || { echo "Python не найден. После установки повторите bash install.sh --open" >&2; exit 1; }
  fi
fi
missing=()
if (( with_tools )); then
  command -v yt-dlp >/dev/null || missing+=(yt-dlp)
  command -v deno >/dev/null || missing+=(deno)
  if ! command -v ffmpeg >/dev/null || ! command -v ffprobe >/dev/null; then missing+=(ffmpeg); fi
  command -v rclone >/dev/null || missing+=(rclone)
  command -v transmission-daemon >/dev/null || missing+=(transmission-cli)
fi
if (( ${#missing[@]} )); then
  if command -v brew >/dev/null; then
    echo "Устанавливаем через Homebrew: ${missing[*]}"
    brew install "${missing[@]}" || echo "Часть программ не установлена. Повторите проверку в мастере Flow." >&2
  else
    echo "Homebrew не найден. Откройте быструю настройку в Flow, чтобы добавить программы."
  fi
fi
"$python" -I install.py
if [[ ":${original_path:-}:" != *":$HOME/.local/bin:"* ]]; then
  echo 'Если команда flow не найдена, используйте ~/.local/bin/flow'
fi
if (( open )); then exec "$HOME/.local/bin/flow"; fi
