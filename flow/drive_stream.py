"""Read-only, bounded Drive ranges; OAuth stays on the local server."""
import threading
from urllib.parse import quote

import httpx

from .drive_upload import API, Drive, remote_config
from .safety import FlowError


class DriveRanges:
    def __init__(self, path, info, settings):
        self.drive = Drive(path, settings)
        self.url = API + '/drive/v3/files/' + quote(info['ID'], safe='')
        self.size = info['Size']
        self.refresh_lock = threading.Lock()

    def close(self):
        self.drive.close()

    def read(self, start, length, stop):
        end = start + length - 1
        for attempt in range(3):
            if stop.is_set():
                raise FlowError('Просмотр завершён')
            used_token = self.drive.token
            try:
                with self.drive.client.stream('GET', self.url, params={'alt': 'media'},
                        headers={'Authorization': 'Bearer ' + used_token, 'Range': f'bytes={start}-{end}',
                                 'Accept-Encoding': 'identity'}, timeout=20) as response:
                    if response.status_code == 401:
                        with self.refresh_lock:
                            if self.drive.token == used_token:
                                self.drive.refresh()
                        continue
                    if response.status_code == 429 or response.status_code >= 500:
                        if stop.wait(min(2 ** attempt, 4)):
                            raise FlowError('Просмотр завершён')
                        continue
                    if response.status_code in (403, 404):
                        raise FlowError('Google Drive отказал в чтении файла. Проверьте доступ и квоту скачивания.')
                    expected = f'bytes {start}-{end}/{self.size}'
                    if response.status_code != 206 or response.headers.get('Content-Range') != expected:
                        raise FlowError('Google Drive вернул неверный диапазон файла; просмотр остановлен.')
                    data = bytearray()
                    for block in response.iter_bytes(256 * 1024):
                        if stop.is_set():
                            raise FlowError('Просмотр завершён')
                        data.extend(block)
                        if len(data) > length:
                            raise FlowError('Google Drive вернул лишние байты диапазона.')
                    if len(data) == length:
                        return bytes(data)
            except httpx.HTTPError:
                pass  # Never expose a request URL or Authorization in diagnostics.
        raise FlowError('Не удалось получить полный фрагмент Google Drive. Повторите просмотр.')


def drive_ranges(path, info):
    if not info.get('ID'):
        return None
    settings = remote_config(path)
    return DriveRanges(path, info, settings) if settings else None
