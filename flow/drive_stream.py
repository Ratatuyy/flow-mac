"""Read-only, bounded Drive ranges; OAuth stays on the local server."""
import threading
import json
import time
from urllib.parse import quote

import httpx

from .drive_upload import API, Drive, remote_config
from .safety import FlowError, NetworkInterruption
from .i18n import translate as _t

WINDOW = 64 * 1024**2
SLOW_AFTER = 4
SLOW_RATE = 256 * 1024
SLOW_RESTARTS = 2

class DriveRanges:
    def __init__(self, path, info, settings):
        self.drive = Drive(path, settings)
        self.url = API + '/drive/v3/files/' + quote(info['ID'], safe='')
        self.size = info['Size']
        self.refresh_lock = threading.Lock()
        self.on_bytes = None
        self.preview_client = None

    def close(self):
        self.drive.close()

    def read(self, start, length, stop):
        return b''.join(self.iter_range(start, length, stop))

    def iter_range(self, start, length, stop):
        if start < 0 or length <= 0 or start + length > self.size:
            raise FlowError(_t('Неверный диапазон просмотра'))
        end = start + length - 1
        offset = start
        retry_offset = start
        attempt = 0
        slow_restarts = 0
        deadline = time.monotonic() + 90
        while offset <= end and attempt < 8:
            if stop.is_set():
                raise FlowError(_t('Просмотр завершён'))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            request_end = min(end, offset + WINDOW - 1)
            used_token = self.drive.token
            try:
                with (self.preview_client or self.drive.client).stream('GET', self.url, params={'alt': 'media'},
                        headers={'Authorization': 'Bearer ' + used_token, 'Range': f'bytes={offset}-{request_end}',
                                 # Long media transfers retire slow connections after each range.
                                 # Tiny previews use a dedicated, bounded keep-alive pool.
                                 'Connection': 'keep-alive' if self.preview_client else 'close',
                                 'Accept-Encoding': 'identity'},
                        timeout=min(5 if self.preview_client else 15, remaining)) as response:
                    if response.status_code == 401:
                        with self.refresh_lock:
                            if self.drive.token == used_token:
                                self.drive.refresh()
                        attempt += 1
                        continue
                    retry = response.status_code == 429 or response.status_code >= 500
                    if response.status_code == 403:
                        try:
                            reasons = {e.get('reason') for e in json.loads(next(response.iter_bytes(16384), b'')).get('error', {}).get('errors', [])}
                        except (ValueError, TypeError, AttributeError):
                            reasons = set()
                        retry = bool(reasons & {'rateLimitExceeded', 'userRateLimitExceeded', 'backendError'})
                    if not retry:
                        if response.status_code in (403, 404):
                            raise FlowError(_t('Google Drive отказал в чтении файла. Проверьте доступ и квоту скачивания.'))
                        expected = f'bytes {offset}-{request_end}/{self.size}'
                        if response.status_code != 206 or response.headers.get('Content-Range') != expected:
                            raise FlowError(_t('Google Drive вернул неверный диапазон файла; просмотр остановлен.'))
                        read_at = time.monotonic()
                        read_time, read_bytes = 0, 0
                        reconnect = False
                        for block in response.iter_bytes(64 * 1024):
                            read_time += max(0, time.monotonic() - read_at)
                            read_bytes += len(block)
                            if stop.is_set():
                                raise FlowError(_t('Просмотр завершён'))
                            if offset + len(block) > request_end + 1:
                                raise FlowError(_t('Google Drive вернул лишние байты диапазона.'))
                            offset += len(block)
                            # One trickling range holds back every later range in
                            # source order. Try a new connection at its exact next
                            # byte, but never loop forever on a genuinely slow link.
                            reconnect = (slow_restarts < SLOW_RESTARTS and read_time >= SLOW_AFTER
                                         and read_bytes / read_time < SLOW_RATE
                                         and request_end + 1 - offset >= 256 * 1024)
                            if self.on_bytes is not None:
                                try:
                                    self.on_bytes(len(block))
                                except Exception:
                                    pass  # Optional visual counters must never break media delivery.
                            yield block
                            deadline = time.monotonic() + 90  # Consumer backpressure is not a network outage.
                            if offset - retry_offset >= 4 * 1024**2:
                                attempt = 0
                                retry_offset = offset
                            if reconnect:
                                slow_restarts += 1
                                break
                            # Time spent yielding to a slow consumer is not cloud
                            # read time and must not trigger a reconnect.
                            read_at = time.monotonic()
                        if offset == end + 1:
                            return
                        if offset == request_end + 1:
                            continue
                        if reconnect:
                            continue  # Context exit closes this response before resuming.
            except httpx.HTTPError:
                pass  # Keep verified partial bytes; never expose URLs or Authorization.
            attempt += 1
            if attempt < 8 and stop.wait(min(.25 * 2 ** attempt, 2, max(0, deadline - time.monotonic()))):
                raise FlowError(_t('Просмотр завершён'))
        raise NetworkInterruption(_t('Google Drive временно не отвечает на запросы фрагмента файла.'))


def require_shared_file(info):
    if (not info or info.get('IsDir') or not info.get('ID') or info.get('CanDownload') is not True
            or info.get('Unavailable')):
        raise FlowError((info or {}).get('Unavailable') or
                        _t('Google Drive отказал в чтении файла. Проверьте доступ и квоту скачивания.'))
    return info


def shared_ranges(info, access):
    remote, settings, headers = access
    source = DriveRanges(remote, require_shared_file(info), settings)
    # Dedicated non-redirecting client. Covers both checksum and byte-range
    # requests without exposing resource keys in URLs, jobs or cache files.
    source.drive.client.headers.update(headers)
    source.drive.client.params = {'supportsAllDrives': 'true'}
    return source


def drive_ranges(path, info):
    from . import drive_links
    if drive_links.is_shared(path):
        return shared_ranges(info, drive_links.media_access(path, info))
    if not info.get('ID'):
        return None
    settings = remote_config(path)
    return DriveRanges(path, info, settings) if settings else None
