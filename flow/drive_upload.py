"""Durable Google Drive resumable sessions. Capability URLs stay in private state."""
from __future__ import annotations

import configparser
import hashlib
import json
import logging
import mimetypes
import os
import re
import tempfile
from time import monotonic
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from .config import HOME, tool
from .process import run
from .safety import FlowError
from .i18n import translate as _t


class _PrivateDriveRequests(logging.Filter):
    def filter(self, record):
        # httpx INFO otherwise logs the full capability URL in the worker log.
        return "googleapis.com" not in record.getMessage()


logging.getLogger("httpx").addFilter(_PrivateDriveRequests())

API = "https://www.googleapis.com"
CHUNK = 8 * 1024**2  # Google requires multiples of 256 KiB.


class _UploadSpeed:
    """Payload handed to HTTP per measured interval, including response waits.

    Keep one clock across chunks; neither restored offsets nor acknowledgements
    are newly transmitted bytes. Sub-half-second notifications reuse the last
    measured rate rather than switching to a session average.
    """
    def __init__(self):
        self.at = monotonic()
        self.pending = 0
        self.speed = 0

    def read(self):
        now = monotonic()
        elapsed = now - self.at
        if elapsed >= .5:
            self.speed = self.pending / elapsed
            self.pending = 0
            self.at = now
        return self.speed


def remote_config(dest):
    name = dest.split(":", 1)[0]
    try:
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(run([tool("rclone"), "config", "show", name], timeout=20))
        data = dict(parser[name])
        token = json.loads(data.get("token", "{}"))
    except (FlowError, RuntimeError, KeyError, ValueError, configparser.Error):
        return None
    if data.get("type") != "drive" or not token.get("access_token") or data.get("team_drive"):
        return None
    return data


def session_key(path, dest, expected):
    s = path.stat()
    identity = [str(path.resolve()), dest, s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, expected["sha256"]]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def session_file(key):
    if not re.fullmatch(r"[a-f0-9]{64}", key):
        raise FlowError(_t("Неверный идентификатор сохранённой передачи"))
    folder = HOME / "credentials" / "uploads"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    return folder / (key + ".json")


def forget(key):
    session_file(key).unlink(missing_ok=True)


def save(key, state):
    target = session_file(key)
    fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=".upload-")
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(state, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def valid_uri(uri):
    p = urlsplit(uri)
    return (p.scheme == "https" and p.hostname in ("www.googleapis.com", "content.googleapis.com")
            and p.port in (None, 443) and not p.username and not p.password
            and p.path.startswith("/upload/drive/v3/files"))


class Drive:
    def __init__(self, dest, settings, *, http2=False):
        self.remote = dest.split(":", 1)[0] + ":"
        self.settings = settings
        token = json.loads(settings["token"])
        self.token = token["access_token"]
        # Bind saved sessions to the account without persisting its credentials.
        self.account = hashlib.sha256((token.get("refresh_token", "") + settings.get("client_id", "")
                                      + settings.get("root_folder_id", "")).encode()).hexdigest()
        self.client = httpx.Client(trust_env=False, follow_redirects=False, http2=http2,
                                   timeout=httpx.Timeout(60, connect=15, write=30, pool=15))

    def close(self):
        self.client.close()

    def refresh(self):
        # rclone owns OAuth refresh, including encrypted/obscured client secrets.
        # Read only this remote's refreshed token; never log its configuration.
        run([tool("rclone"), "about", self.remote, "--json", "--retries", "1", "--max-duration", "40s"], timeout=45)
        settings = remote_config(self.remote)
        if settings is None:
            raise FlowError(_t("Не удалось обновить подключение Google Drive"))
        self.token = json.loads(settings["token"])["access_token"]

    def request(self, method, url, *, body=None, **kwargs):
        for attempt in range(2):
            headers = {**kwargs.pop("headers", {}), "Authorization": "Bearer " + self.token}
            try:
                response = self.client.request(method, url, headers=headers,
                                               content=body() if body else None, **kwargs)
            except httpx.HTTPError:
                # HTTP exception strings can contain the secret resumable URL.
                raise ConnectionError(_t("Соединение с Google прервано. Сессия передачи сохранена.")) from None
            if response.status_code == 401 and attempt == 0:
                self.refresh()
                kwargs["headers"] = {k: v for k, v in headers.items() if k != "Authorization"}
                continue
            if response.status_code >= 500 or response.status_code == 429:
                raise ConnectionError(_t("Google временно недоступен или ограничил запросы. Сессия сохранена."))
            if response.status_code == 403:
                try:
                    reasons = {e.get("reason") for e in response.json().get("error", {}).get("errors", [])}
                except (ValueError, AttributeError):
                    reasons = set()
                if reasons & {"rateLimitExceeded", "userRateLimitExceeded", "dailyLimitExceeded"}:
                    raise ConnectionError(_t("Google Drive временно ограничил запросы. Сессия сохранена."))
            if response.status_code not in (200, 201, 204, 308, 404, 410):
                raise FlowError(_t('Google Drive отклонил передачу ({}). Исходник сохранён.').format(response.status_code))
            return response
        raise FlowError(_t("Google Drive требует повторной авторизации"))

    def metadata(self, fid):
        r = self.request("GET", API + "/drive/v3/files/" + quote(fid, safe=""),
                         params={"fields": "id,size,md5Checksum,trashed"})
        return r.json() if r.status_code == 200 else None


def acknowledged(response, size):
    value = response.headers.get("Range", "")
    match = re.fullmatch(r"bytes=0-(\d+)", value)
    if not value:
        return 0
    if not match or not 0 <= int(match[1]) < size:
        raise FlowError(_t("Google вернул некорректную границу принятого блока; исходник сохранён"))
    return int(match[1]) + 1


def upload(path: Path, dest, expected, settings, guard, progress=None, *, owner=None):
    from .storage import mkdir, stat_file, listing

    key = session_key(path, dest, expected)
    size = path.stat().st_size
    # Negotiate HTTP/2 for resumable uploads; HTTPX keeps HTTP/1.1 available.
    # Range readers use the default HTTP/1.1 pool and their own connection policy.
    drive = Drive(dest, settings, http2=True)
    meter = _UploadSpeed()
    state = None

    def emit(done, **event):
        if progress:
            rate = meter.read()
            progress(json.dumps({**event, "upload_confirmed_bytes": done, "upload_dest": dest, "stats": {"bytes": done, "totalBytes": size, "speed": rate,
                                                     "eta": (size - done) / rate if rate else 0}}))

    def needs_restart(message):
        if progress:
            progress(json.dumps({"upload_restart_key": key, "upload_resume_supported": True}))
        raise FlowError(message + _t(" Исходник сохранён. Нажмите «Продолжить» для подтверждения отправки заново."))

    def matches(info, fid):
        return (info and info.get("id") == fid and not info.get("trashed")
                and int(info.get("size", -1)) == size and info.get("md5Checksum", "").lower() == expected["md5"].lower())

    try:
        guard()
        saved = session_file(key)
        state = json.loads(saved.read_text()) if saved.exists() else None
        if state and state.get("account") != drive.account:
            needs_restart(_t("Подключение Google Drive изменилось."))
        if state is None:
            parent, name = dest.rsplit("/", 1) if "/" in dest.split(":", 1)[1] else (drive.remote, dest.split(":", 1)[1])
            if parent == drive.remote:
                parent_id = settings.get("root_folder_id") or "root"
            else:
                folder = stat_file(parent)
                if folder is None:
                    mkdir(parent)
                    folder = stat_file(parent)
                if not folder or not folder.get("IsDir"):
                    raise FlowError(_t("Не удалось подтвердить папку Google Drive"))
                relative = parent.split(":", 1)[1]
                container, leaf = parent.rsplit("/", 1) if "/" in relative else (drive.remote, relative)
                folders = [item for item in listing(container) if item.get("IsDir") and item.get("Name") == leaf]
                if len(folders) != 1 or not folders[0].get("ID"):
                    raise FlowError(_t("Не удалось однозначно подтвердить ID папки Google Drive"))
                parent_id = folders[0]["ID"]
            guard()
            mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
            ids = drive.request("GET", API + "/drive/v3/files/generateIds", params={"count": 1, "space": "drive"}).json()
            fid = ids["ids"][0]
            r = drive.request("POST", API + "/upload/drive/v3/files",
                              params={"uploadType": "resumable", "fields": "id,size,md5Checksum"},
                              headers={"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(size)},
                              json={"id": fid, "name": name, "mimeType": mime, "parents": [parent_id]})
            uri = r.headers.get("Location", "")
            if not valid_uri(uri):
                raise FlowError(_t("Google не вернул безопасный адрес продолжения загрузки"))
            state = {"uri": uri, "id": fid, "account": drive.account, "ack": 0}
            if owner:
                state["owner"] = owner
            save(key, state)  # durable before sending the very first byte
        if not valid_uri(state.get("uri", "")):
            raise FlowError(_t("Сохранённый адрес передачи недействителен; исходник сохранён"))
        guard()
        r = drive.request("PUT", state["uri"], headers={"Content-Length": "0", "Content-Range": f"bytes */{size}"})
        if r.status_code in (200, 201):
            if not matches(drive.metadata(state["id"]), state["id"]):
                raise FlowError(_t("Google не подтвердил контрольную сумму завершённой передачи"))
            emit(size, upload_resume_supported=True)
            return key
        if r.status_code in (404, 410):
            if matches(drive.metadata(state["id"]), state["id"]):
                emit(size, upload_resume_supported=True)
                return key  # completion response was lost, not an expired upload
            needs_restart(_t("Сессия загрузки Google Drive истекла."))
        offset = acknowledged(r, size)
        if offset < state.get("ack", 0):
            needs_restart(_t("Google больше не подтверждает ранее принятые байты."))
        meter = _UploadSpeed()  # Account for transmission only after session setup/probe.
        emit(offset, upload_resume_supported=True, upload_resumed_bytes=offset)
        stalled = 0
        # Read ahead on mounted network storage while keeping small HTTP body blocks.
        with path.open("rb", buffering=1024 * 1024) as source:
            while offset < size or size == 0:
                guard()
                length = min(CHUNK, size - offset)

                def body(start_offset=offset, block_length=length):
                    source.seek(start_offset)
                    remaining = block_length
                    while remaining:
                        guard()
                        data = source.read(min(256 * 1024, remaining))
                        if not data:
                            raise FlowError(_t("Исходник изменился во время передачи"))
                        remaining -= len(data)
                        yield data
                        meter.pending += len(data)
                        now = monotonic()
                        if progress and now - meter.at >= .5:
                            # Keep speed/graph fresh while a chunk is in flight,
                            # but count only bytes already acknowledged by Drive.
                            progress(json.dumps({"stats": {"bytes": start_offset, "totalBytes": size,
                                "speed": meter.read()}}))

                content_range = f"bytes {offset}-{offset + length - 1}/{size}" if size else "bytes */0"
                r = drive.request("PUT", state["uri"], body=body,
                                  headers={"Content-Length": str(length), "Content-Range": content_range})
                if r.status_code in (200, 201):
                    state["ack"] = size
                    save(key, state)
                    emit(size)
                    return key
                if r.status_code in (404, 410):
                    needs_restart(_t("Сессия загрузки Google Drive истекла."))
                new_offset = acknowledged(r, size)
                if not offset <= new_offset <= offset + length:
                    raise FlowError(_t("Google вернул неожиданную позицию передачи; исходник сохранён"))
                stalled = stalled + 1 if new_offset == offset else 0
                if stalled >= 3:
                    raise ConnectionError(_t("Google не подтверждает следующий блок. Сессия сохранена для повторной попытки."))
                offset = new_offset
                state["ack"] = offset
                save(key, state)
                emit(offset)
    finally:
        drive.close()
        if owner and isinstance(state, dict) and state.get("owner") == owner:
            # Keep the checkpoint for Pause. Only explicit removal may discard it.
            from .db import Database
            from .removal import remember
            remember(Database(), owner, [session_file(key)])
    return key
