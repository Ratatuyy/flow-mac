"""Read-only file previews. No queue actions, staging, playback or cloud media downloads."""
from __future__ import annotations

import os
import re
import threading
from pathlib import Path

import httpx
from rich.text import Text
from textual import on, work
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from .config import pretty_bytes, tool
from .folder_totals import folder_size
from .process import json_run
from .safety import FlowError, Interrupted, transfer_file, url
from .sizes import positive, resolution_label
from .variants import VIDEO_SUFFIXES, video_stream
from .watch_catalog import cached, clock
from .i18n import translate as _t


def http_info(source, cancel):
    """Ask for size, then request only the first byte if HEAD was unsupported."""
    headers = {"Accept-Encoding": "identity"}
    with httpx.Client(follow_redirects=True, max_redirects=5, timeout=8) as client:
        response = client.head(url(source), headers=headers)
        if response.status_code == 200 and response.headers.get("content-length", "").isdigit():
            size = int(response.headers["content-length"])
        elif response.status_code in (200, 403, 405, 501) and not cancel():
            # Servers ignoring Range can return the full file. Never consume that body.
            with client.stream("GET", source, headers={**headers, "Range": "bytes=0-0"}) as response:
                match = re.fullmatch(r"bytes 0-0/(\d+)", response.headers.get("content-range", ""), re.I)
                if response.status_code == 206 and match:
                    size = int(match[1])
                elif response.status_code == 200 and response.headers.get("content-length", "").isdigit():
                    size = int(response.headers["content-length"])
                else:
                    size = None
        else:
            size = None
        return {"bytes": size or 0, "known": size is not None, "approximate": False,
                "type": response.headers.get("content-type", "").split(";")[0] if response.is_success else ""}


def local_info(path, cancel):
    path = Path(path).expanduser().absolute()
    if path.is_symlink() or not path.exists():
        raise FlowError(_t("Выберите существующую папку или файл без символической ссылки."))
    if path.is_dir():
        size = count = 0

        def fail(error):
            raise error

        for base, dirs, names in os.walk(path, onerror=fail):
            if cancel():
                raise Interrupted(_t("Отменено"))
            dirs[:] = [d for d in dirs if not (Path(base) / d).is_symlink()]
            for name in names:
                if cancel():
                    raise Interrupted(_t("Отменено"))
                file = Path(base) / name
                if transfer_file(file):
                    size += file.stat().st_size
                    count += 1
        return {"bytes": size, "known": True, "count": count}
    if not transfer_file(path):
        raise FlowError(_t("Выберите обычный файл."))
    result = {"bytes": path.stat().st_size, "known": True}
    if path.suffix.lower() in VIDEO_SUFFIXES | {".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav"}:
        try:
            info = json_run([tool("ffprobe"), "-v", "error", "-protocol_whitelist", "file",
                             "-show_entries", "format=duration:stream=codec_type,codec_name,width,height:stream_disposition=attached_pic",
                             "-of", "json", str(path)], timeout=12, cancel=cancel)
            stream = video_stream(info) or {}
            result.update(duration=info.get("format", {}).get("duration"), width=stream.get("width"),
                          height=stream.get("height"), codec=stream.get("codec_name"),
                          audio=sum(s.get("codec_type") == "audio" for s in info.get("streams", [])))
        except (RuntimeError, ValueError, OSError, FlowError):
            result["note"] = _t("Не удалось прочитать дорожки. Проверьте FFmpeg в быстрой настройке.")
    return result


def cloud_info(source, entry, cancel):
    if entry.get("IsDir"):
        return folder_size(source, cancel=cancel)
    size = entry.get("Size")
    if not isinstance(size, int) or size < 0:
        return {"note": _t("Диск не сообщил размер. Для документа Google может потребоваться экспорт.")}
    return {**cached(source, size), "bytes": size, "known": True}


def attributes(name, info):
    unknown = info.get("unknown", 0)
    lines = []
    if "count" in info:
        lines.append(_t('Файлов    {} · включая вложенные папки').format(info['count']))
        if unknown:
            lines.append(_t('Без размера    {}').format(unknown))
    elif suffix := Path(name).suffix.lstrip(".").upper():
        lines.append(_t("Формат    ") + suffix)
    if duration := positive(info.get("duration")):
        lines.append(_t("Время     ") + (clock(duration) if duration >= 60 else _t('{} с').format(duration)))
    if info.get("width") and info.get("height"):
        lines.append(_t("Видео     ") + resolution_label((info["width"], info["height"])))
    if info.get("codec"):
        lines.append(_t("Кодек     ") + info["codec"].upper())
    if "audio" in info:
        lines.append(_t('Звуковых дорожек    {}').format(info['audio']))
    if info.get("note"):
        lines.append(info["note"])
    return lines


def describe(name, info):
    size = info.get("bytes")
    measured = size is not None and (size > 0 or info.get("known") or "count" in info)
    value = ("≥ " if info.get("unknown") else "") + pretty_bytes(size) if measured else _t("Не сообщён источником")
    return "\n".join([_t("Размер    ") + value, *attributes(name, info)])


class FilePreview(ModalScreen):
    BINDINGS = [("escape", "close", _t("Закрыть"))]

    def __init__(self, source, entry):
        super().__init__()
        self.source, self.entry = source, entry
        self.title_text = entry["Name"]
        self.cancelled = threading.Event()

    def compose(self):
        with Vertical(id="preview-panel"):
            yield Static(_t("Сведения об источнике"), classes="section")
            with VerticalScroll():
                yield Static(Text(self.title_text), id="preview-title")
                yield Static(_t("Считаем размер…"), id="preview-info")
                yield Static(_t("Указан исходный размер, без сжатых копий. Очередь не изменится."), classes="muted")
            yield Button(_t("Закрыть"), id="preview-close", variant="primary")

    def on_mount(self):
        self.call_after_refresh(self.measure)

    @work(thread=True)
    def measure(self):
        try:
            cancel = self.cancelled.is_set
            info = cloud_info(self.source, self.entry, cancel)
            label = describe(self.title_text, info)
        except Exception:
            label = _t("Не удалось получить сведения. Проверьте доступ к Google Диску.")
        if not self.cancelled.is_set() and self.is_mounted:
            self.app.call_from_thread(self.show_info, label)

    def show_info(self, label):
        if self.is_mounted:
            self.query_one("#preview-info", Static).update(Text(label))

    @on(Button.Pressed, "#preview-close")
    def action_close(self):
        self.cancelled.set()
        self.dismiss()

    def on_unmount(self):
        self.cancelled.set()
