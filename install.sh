#!/bin/bash
# Install from the checked-out release. Never run a downloaded script through a pipe.
set -euo pipefail
cd "$(dirname "$0")"
original_path=$PATH
export PATH="$HOME/.local/bin:$PATH:/opt/homebrew/bin:/usr/local/bin"
with_tools=0
open=0
english=0
message() {
  if (( english )); then printf '%s\n' "$2"; else printf '%s\n' "$1"; fi
}
for arg in "$@"; do
  case "$arg" in
    --english) english=1 ;;
    --with-tools) with_tools=1 ;;
    --open) open=1 ;;
    *) message "Параметры — --with-tools, --open, --english" "Options are --with-tools, --open, --english" >&2; exit 2 ;;
  esac
done
if [[ "$(uname -s)" != Darwin ]]; then
  message "Для установки Flow нужна macOS." "Flow requires macOS." >&2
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
  message "Для запуска Flow нужен Python 3.11, 3.12 или 3.13." "Flow requires Python 3.11, 3.12 or 3.13."
  if ! command -v brew >/dev/null; then
    site=https://brew.sh/
    if [[ "$(uname -m)" == arm64 ]]; then
      site=https://github.com/Homebrew/brew/releases/latest
      message "На странице Homebrew выберите файл .pkg и откройте его." "Download and open the .pkg file on the Homebrew page."
    fi
    message "Homebrew не найден. Установите его с $site или установите Python 3.13 с https://www.python.org/downloads/macos/." "Install Homebrew from $site or get Python 3.13 at https://www.python.org/downloads/macos/."
    if ask "$(message "Открыть страницу Homebrew?" "Open the Homebrew page?")"; then
      open "$site" || message "Откройте ссылку в браузере." "Open the link in your browser."
      read -r -p "$(message "После установки нажмите Enter для повторной проверки. " "Press Enter after installation to check again. ")" _
      hash -r
    fi
  fi
  if ! python="$(find_python)"; then
    if command -v brew >/dev/null && { (( with_tools )) || ask "$(message "Установить Python 3.13 через Homebrew?" "Install Python 3.13 with Homebrew?")"; }; then
      brew install python@3.13 || message "Проверьте сеть и доступное место на Mac." "Check your network connection and available disk space." >&2
    fi
    python="$(find_python)" || { message "Python не найден. После установки повторите bash install.sh --open" "Python not found. After installation run bash install.sh --english --open" >&2; exit 1; }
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
    message "Устанавливаем через Homebrew: ${missing[*]}" "Installing with Homebrew — ${missing[*]}"
    brew install "${missing[@]}" || message "Часть программ не установлена. Повторите проверку в мастере Flow." "Some apps were not installed. Check again in Quick setup." >&2
  else
    message "Homebrew не найден. Откройте быструю настройку в Flow, чтобы добавить программы." "Homebrew not found. Open Quick setup in Flow to add apps."
  fi
fi
if (( english )); then
  FLOW_INSTALL_LANG=en "$python" -I install.py
  "$HOME/.local/bin/flow" language en
else
  "$python" -I install.py
fi
if [[ ":${original_path:-}:" != *":$HOME/.local/bin:"* ]]; then
  message 'В новом окне Терминала введите flow. В текущем окне работает ~/.local/bin/flow' "Type flow in a new Terminal window. In this window use ~/.local/bin/flow"
fi
if (( open )); then exec "$HOME/.local/bin/flow"; fi
