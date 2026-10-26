"""Read-only, bounded Drive ranges; OAuth stays on the local server."""
import threading
import json
import time
from urllib.parse import quote

import httpx

from .drive_upload import API, Drive, remote_config
from .safety import FlowError

WINDOW = 64 * 1024**2

class DriveRanges:
    def __init__(self, path, info, settings):
        self.drive = Drive(path, settings)
        self.url = API + '/drive/v3/files/' + quote(info['ID'], safe='')
        self.size = info['Size']
        self.refresh_lock = threading.Lock()
        self.on_bytes = None

    def close(self):
        self.drive.close()

    def read(self, start, length, stop):
        return b''.join(self.iter_range(start, length, stop))

    def iter_range(self, start, length, stop):
        if start < 0 or length <= 0 or start + length > self.size:
            raise FlowError('Неверный диапазон просмотра')
        end = start + length - 1
        offset = start
        retry_offset = start
        attempt = 0
        deadline = time.monotonic() + 90
        while offset <= end and attempt < 8:
            if stop.is_set():
                raise FlowError('Просмотр завершён')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            request_end = min(end, offset + WINDOW - 1)
            used_token = self.drive.token
            try:
                with self.drive.client.stream('GET', self.url, params={'alt': 'media'},
                        headers={'Authorization': 'Bearer ' + used_token, 'Range': f'bytes={offset}-{request_end}',
                                 'Accept-Encoding': 'identity'}, timeout=min(15, remaining)) as response:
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
                            raise FlowError('Google Drive отказал в чтении файла. Проверьте доступ и квоту скачивания.')
                        expected = f'bytes {offset}-{request_end}/{self.size}'
                        if response.status_code != 206 or response.headers.get('Content-Range') != expected:
                            raise FlowError('Google Drive вернул неверный диапазон файла; просмотр остановлен.')
                        for block in response.iter_bytes(64 * 1024):
                            if stop.is_set():
                                raise FlowError('Просмотр завершён')
                            if offset + len(block) > request_end + 1:
                                raise FlowError('Google Drive вернул лишние байты диапазона.')
                            offset += len(block)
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
                        if offset == end + 1:
                            return
                        if offset == request_end + 1:
                            continue
            except httpx.HTTPError:
                pass  # Keep verified partial bytes; never expose URLs or Authorization.
            attempt += 1
            if attempt < 8 and stop.wait(min(.25 * 2 ** attempt, 2, max(0, deadline - time.monotonic()))):
                raise FlowError('Просмотр завершён')
        raise FlowError('Google Drive не отвечает на повторные запросы фрагмента. Проверьте соединение и повторите просмотр.')


def drive_ranges(path, info):
    if not info.get('ID'):
        return None
    settings = remote_config(path)
    return DriveRanges(path, info, settings) if settings else None
