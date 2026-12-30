"""Compact cloud folder browser inside the terminal app."""
from dataclasses import dataclass, field
from pathlib import Path
import secrets
import time
import subprocess
from urllib.parse import urlencode
import webbrowser

import httpx
from rich.text import Text
from textual import on, work
from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Static, ProgressBar

from .config import config, pretty_bytes, set_strip_folder, valid_strip_folder
from .safety import FlowError, NetworkInterruption, join, remote
from .storage import entry_order
from .watch_catalog import file_label
from . import drive_links
from .watch_library import (FolderCache, download_root, last_location, local_entries, local_info,
                            local_item, media_kind, restricted, save_location, share_params)
from .playback_stats import number
from .playback_view import PlaybackGraph, presentation
from .viewing_trace import ViewingTrace
from .i18n import translate as _t


@dataclass
class Viewing:
    """One native viewing session. Its identity never follows folder navigation."""
    root: str
    entry: dict
    local: bool
    web: bool
    key: str = field(default_factory=lambda: secrets.token_hex(8))
    data: dict | None = None
    trace: ViewingTrace = field(default_factory=ViewingTrace)
    started: float = field(default_factory=time.monotonic)
    seen: float = 0
    reading: bool = False

    def update(self, data):
        now = time.monotonic()
        player = (data or {}).get('player', {})
        if player.get('ended') or player.get('state') == 'inactive':
            return not self.seen and now - self.started < 4
        if not player.get('fresh'):
            return now - self.seen < 4 if self.seen else now - self.started < 30
        self.data, self.seen = data, now
        self.trace.observe(player, data.get('transfer', {}), now)
        return True


class WatchLink(ModalScreen):
    BINDINGS = [('escape', 'dismiss', _t('Отмена'))]

    def compose(self):
        with VerticalScroll(id='dialog'):
            yield Static(_t('Ссылка Google Диска'), classes='section')
            yield Input(placeholder='https://drive.google.com/…', id='watch-link', max_length=8192)
            yield Static(_t('Вставьте ссылку на файл или папку. Flow проверит доступ через подключённый аккаунт.'), id='watch-link-tip', classes='muted')
            yield Static('', id='watch-link-error')
            with Horizontal(classes='buttons'):
                yield Button(_t('Открыть'), id='watch-link-open', variant='primary')
                yield Button(_t('Отмена'), id='watch-link-cancel')

    def on_mount(self):
        self.query_one('#watch-link-error').display = False
        self.query_one(Input).focus()

    @on(Input.Submitted)
    @on(Button.Pressed)
    def submitted(self, event):
        event.stop()
        if event.control.id == 'watch-link-cancel':
            self.dismiss()
        else:
            self.submit(self.query_one(Input).value)

    def submit(self, url):
        button = self.query_one('#watch-link-open', Button)
        if button.disabled:
            return
        button.disabled = True
        button.label = _t('Открываем…')
        self.query_one('#watch-link-error').display = False
        self.resolve_link(url)

    @work(thread=True, exclusive=True)
    def resolve_link(self, url):
        try:
            root = drive_links.open_link(url, config()['watch_root'].partition(':')[0] + ':')
        except Exception as error:
            message = str(error) if isinstance(error, FlowError) else _t('Не удалось получить данные Google Диска. Повторите позже.')
            self.app.call_from_thread(self.finish, None, message)
        else:
            self.app.call_from_thread(self.finish, root, '')

    def finish(self, root, message):
        if not self.is_mounted or self.app.screen is not self:
            return
        if root:
            self.dismiss(root)
            return
        error = self.query_one('#watch-link-error', Static)
        error.update(Text(message))
        error.display = True
        button = self.query_one('#watch-link-open', Button)
        button.disabled = False
        button.label = _t('Открыть')
        self.query_one(Input).focus()


class WatchActions(ModalScreen):
    BINDINGS = [('escape', 'dismiss', _t('Закрыть'))]

    def __init__(self, browser, entry, *, monitoring=False, session=None):
        super().__init__()
        self.browser, self.entry = browser, entry
        self.session = session
        self.other_root = session is not None and browser.root != session.root
        self.monitoring = monitoring or session is not None
        self.web = bool(session and session.web)
        self.playback = None
        self.player_generation = 0
        self.playable = media_kind(entry) in ('video', 'audio')

    def compose(self):
        rel = self.entry['rel']
        with Vertical(id='dialog'):
            with VerticalScroll(id='watch-actions-body'):
                yield Static(Text(self.entry['Name'], style='bold'), id='watch-item')
                yield Static(Text(file_label(self.entry, self.entry.get('Info'),
                                        0 if self.other_root else self.browser.positions.get(rel, 0), config()['watch_show_progress'])))
                if self.playable and not self.entry.get("youtube"):
                    yield Static(_t('Продолжить с сохранённого места. Выбранный файл открывается в своём качестве.'), id='watch-resume-hint', classes='muted')
                    with Horizontal(classes='buttons'):
                        yield Button(_t('В IINA'), id='play-iina')
                        if not self.browser.local:
                            yield Button(_t('В браузере'), id='play-web')
                if restricted(self.entry):
                    yield Static(Text(self.entry.get('Unavailable') or _t('Владелец запретил скачивание. Откройте файл на Google Диске.')), id='watch-restriction')
                with Horizontal(classes='buttons', id='watch-file-actions'):
                    if self.entry.get("youtube"):
                        yield Button(_t("Скачать"), id="yt-monitor-save")
                    elif restricted(self.entry):
                        yield Button(_t('Открыть на Google Диске'), id='watch-drive-open')
                    elif self.browser.local:
                        yield Button('Finder', id='show-in-finder')
                    else:
                        if self.playable:
                            yield Button(_t('Подготовить без остановок'), id='prepare-video')
                        yield Button(_t('Скачать…'), id='download-video', tooltip=_t('Выбрать папку и сохранить файл'))
                with Vertical(id='watch-playback'):
                    yield Static(_t('Подключаем статистику IINA…'), id='playback-status')
                    yield Static(_t('Получение видео'), id='playback-rate')
                    yield PlaybackGraph(id='playback-graph')
                    with Grid(id='playback-facts'):
                        yield Static('', id='playback-left')
                        yield Static('', id='playback-right')
                    yield Static('', id='playback-detail', classes='muted')
                    yield Static('', id='playback-note', classes='muted')
                    yield Static(_t('Запас и данные IINA приблизительные. Чтение из облака усреднено за последние ≈3 с; ноль при полном буфере — нормальная пауза подгрузки. Закрытие окна не останавливает фильм.'), classes='muted')
            yield Button(_t('Закрыть'), id='watch-dismiss')

    def on_mount(self):
        if self.other_root:
            for widget in self.query('.buttons'):
                widget.display = False
        self.show_monitor(self.monitoring)
        # A player can close between push_screen and Mount, or during the
        # synchronous playback sample in show_monitor. The callback cannot
        # touch widgets until they exist. Reconcile before the first frame.
        self.reconcile_viewing()
        if self.session is None and self.browser.local and self.playable and not self.entry.get('Info'):
            self.call_after_refresh(self.read_local_info, self.browser.generation)
        if self.playable and not getattr(self.app, 'companion', False):
            self.set_interval(1, self.refresh_playback)

    def on_screen_resume(self):
        if self.is_mounted:
            self.reconcile_viewing()

    def reconcile_viewing(self):
        if self.session is None or self.browser.viewing is self.session or self.app.screen is not self:
            return
        if self.other_root or self.entry.get('youtube'):
            self.dismiss()
        else:
            self.session = None
            self.show_monitor(False)

    @work(thread=True)
    def read_local_info(self, generation):
        try:
            info = local_info(self.browser.root, self.entry)
        except (OSError, FlowError, RuntimeError, ValueError, subprocess.SubprocessError):
            return  # Missing metadata never blocks a local launch.
        if info and self.is_mounted:
            self.app.call_from_thread(self.browser.update_info, self.entry['rel'], info, generation)

    def show_monitor(self, active=True):
        was_active = self.monitoring and self.query_one('#watch-playback').display
        self.monitoring = active
        self.query_one('#dialog').set_class(active, 'monitoring')
        self.query_one('#watch-playback').display = active
        if active:
            if self.session and self.session.data:
                self.show_playback(self.session.data)
            self.refresh_playback()
            if not was_active and self.app.size.height < 35:
                self.call_after_refresh(self.query_one('#watch-playback').scroll_visible, animate=False, top=True)

    def refresh_playback(self):
        if self.session:
            self.browser.sample_viewing()
        else:
            self.refresh_terminal()

    @work(thread=True, group='playback-statistics', exclusive=True)
    def refresh_terminal(self):
        if (not self.monitoring or not self.is_mounted or self.app.screen is not self
                or not getattr(self.app, "visible_panel", True)):
            return
        serial = self.player_generation
        try:
            params = {"player": "browser"} if self.web else {}
            if self.browser.local:
                sync = self.browser.local_player
                player = sync.playback_snapshot(self.browser.root, self.entry['rel']) if sync else {}
                data = dict(player=player, transfer=dict(source='local', size=self.entry['Size']))
            else:
                data = self.browser.request('/api/playback-status', path=self.entry['rel'], **share_params(self.browser.root), **params)
        except Exception:
            data = None
        if self.is_mounted:
            self.app.call_from_thread(self.show_playback, data, serial)

    def show_playback(self, data, serial=None):
        # on_mount restores a live session before is_mounted flips. Only
        # asynchronous terminal callbacks need the late-result guard.
        if serial is not None and (not self.is_mounted or serial != self.player_generation):
            return
        self.playback = data
        if self.session is not None and (not self.is_mounted or getattr(self.app, "companion", False)):
            # Native playback uses session.trace. A sample may arrive while the
            # dialog is being rebuilt or dismissed, without any terminal widgets.
            return
        if not data:
            self.query_one('#playback-status', Static).update(
                _t('Статистика пока недоступна. Само воспроизведение работает независимо от этого окна.'))
            return
        if getattr(self.app, 'companion', False):
            # The native panel draws its own graph and text. Avoid rendering
            # a second, invisible terminal graph every time a sample arrives.
            self.query_one(PlaybackGraph).points = data.get('transfer', {}).get('samples', [])
            return
        view = presentation(data, self.entry)
        for key, widget in (('state', 'status'), ('heading', 'rate'), ('left', 'left'),
                            ('right', 'right'), ('detail', 'detail'), ('note', 'note')):
            self.query_one('#playback-' + widget, Static).update(Text(view[key]))
        self.query_one('#playback-graph', PlaybackGraph).show(data, view['local'])

    def launch(self, web, start_at=None, *, restart=False):
        if self.other_root or self.browser.opening or not self.playable or (web and self.browser.local):
            return
        if start_at is not None and not self.browser.local and self.browser.legacy_server and not restart:
            # Upgrading the app does not end an existing stream. Ask only on
            # the first operation that the running Watch server cannot handle.
            from .ui import Confirm
            message = _t('Чтобы начать с выбранной секунды, нужно перезапустить службу просмотра. Текущий поток и подготовка видео прервутся. Очередь загрузок продолжит работу. Перезапустить?')
            self.app.push_screen(Confirm(message), lambda yes: self.launch(web, start_at, restart=True) if yes else None)
            return
        self.player_generation += 1
        self.playback = None
        self.web = web
        if getattr(self.app, 'companion', False):
            self.session = self.browser.viewing = Viewing(self.browser.root, self.entry, self.browser.local, web)
            self.app.viewing_changed(self.browser)
        self.query_one('#playback-graph', PlaybackGraph).local.clear()
        self.show_monitor()
        self.browser.open_video(self.entry['rel'], web=web, monitor=False, start_at=start_at, restart=restart)

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        action = event.button.id
        if action == "yt-monitor-save":
            self.browser.save_active()
            return
        if action == 'watch-drive-open':
            url = drive_links.web_url(join(self.browser.root, self.entry['rel']))
            if url:
                webbrowser.open(url, new=1)
            else:
                self.app.notify(_t('Общая папка недоступна. Откройте ссылку заново.'), severity='error')
            return
        if action == 'play-iina' or (action == 'play-web' and getattr(self.app, 'companion', False)):
            self.launch(action == 'play-web')
            return
        self.dismiss()
        if action == 'show-in-finder':
            self.browser.reveal_local(self.entry['rel'])
        elif action == 'prepare-video':
            self.browser.app.push_screen(WatchPreparation(self.browser, self.entry))
        elif action == 'download-video':
            self.browser.download_video(self.entry)
        elif action == 'play-web':
            self.browser.open_video(self.entry['rel'], web=True)


class WatchDownload(ModalScreen):
    BINDINGS = [('escape', 'dismiss', _t('Отмена'))]

    def __init__(self, browser, entry, source, folder, volume):
        super().__init__()
        self.browser, self.entry, self.source = browser, entry, source
        self.folder, self.volume = folder, volume

    def compose(self):
        from .cloud_download import download_name
        with VerticalScroll(id='dialog'):
            yield Static(_t('Скачать файл'), classes='section')
            yield Static(Text(self.entry['Name'], style='bold'))
            yield Static(Text(file_label(self.entry, self.entry.get('Info'))))
            yield Static(Text(str(Path(self.folder) / download_name(self.entry['Name']))), id='watch-download-path')
            yield Static(_t('Выбранный файл сохранится без сжатия и изменения качества. Оригинал на Google Drive останется. Прогресс и управление будут в «Очереди».'), classes='muted')
            with Horizontal(classes='buttons'):
                yield Button(_t('Скачать'), id='download-confirm', variant='primary')
                yield Button(_t('Отмена'), id='download-dismiss')

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        if event.button.id != 'download-confirm':
            self.dismiss()
            return
        from .db import Database
        from .cloud_download import enqueue
        from .safety import require_volume
        try:
            require_volume(self.folder, self.volume)
            db = Database()
            jid, created = enqueue(db, self.source, self.entry, self.folder)
            db.set_setting('watch_download_folder', self.folder)
            self.dismiss()
            self.app.start_worker()
            self.app.show_queue(jid)
            self.app.notify(_t('Скачивание добавлено в очередь') if created else _t('Файл уже в очереди'))
        except Exception as error:
            self.app.notify(str(error), severity='error')


class WatchPreparation(ModalScreen):
    BINDINGS = [('escape', 'dismiss', _t('В фоне'))]

    def __init__(self, browser, entry):
        super().__init__()
        self.browser, self.entry = browser, entry
        self.scope = share_params(browser.root)
        self.started = False

    def compose(self):
        with VerticalScroll(id='dialog'):
            yield Static(Text(self.entry['Name'], style='bold'))
            yield Static(_t('Сначала файл целиком скачивается в служебный кэш на Mac и проверяется. Затем его можно смотреть без зависимости от сети, в выбранном качестве.'), classes='muted')
            yield ProgressBar(total=100, show_eta=False, id='prepare-progress')
            yield Static(_t('Начинаем подготовку…'), id='prepare-status')
            yield Static(_t('Кэш ограничен 30 ГБ, старые копии удаляются автоматически. Закрытие этого окна оставляет подготовку в фоне.'), classes='muted')
            with Horizontal(classes='buttons'):
                yield Button(_t('В IINA'), id='prepared-open', variant='primary', disabled=True)
                yield Button(_t('Приостановить'), id='prepare-toggle')
                yield Button(_t('В фоне'), id='prepare-hide')

    def on_mount(self):
        self.begin()
        self.set_interval(2, self.refresh_status)

    @work(thread=True, group='prepare-command', exclusive=True)
    def begin(self, cancel=False):
        try:
            self.browser.request('/api/prepare', body={'path': self.entry['rel'], 'cancel': cancel}, **self.scope)
            self.started = True
            data = self.browser.request('/api/prepare-status', path=self.entry['rel'], **self.scope)
            self.app.call_from_thread(self.show_status, data)
        except Exception as error:
            self.app.call_from_thread(self.show_error, str(error))

    def show_error(self, error):
        if self.is_mounted:
            self.query_one('#prepare-status', Static).update(Text(error))
            self.query_one('#prepare-toggle', Button).label = _t('Повторить')

    @work(thread=True, group='prepare-status', exclusive=True)
    def refresh_status(self):
        if not self.started or not self.is_mounted:
            return
        try:
            data = self.browser.request('/api/prepare-status', path=self.entry['rel'], **self.scope)
            self.app.call_from_thread(self.show_status, data)
        except Exception as error:
            self.app.call_from_thread(self.show_error, str(error))

    def show_status(self, data):
        if not self.is_mounted:
            return
        from .queue_view import remaining_label
        state = data['state']
        received, total = data['received'], data['total']
        self.query_one('#prepare-progress', ProgressBar).update(progress=100 * received / max(1, total))
        summary = pretty_bytes(received) + ' / ' + pretty_bytes(total)
        if state == 'ready':
            summary = _t('Готово · проверка пройдена · качество исходного файла сохранено')
        elif state == 'verifying':
            summary += _t(' · проверяем контрольную сумму')
        elif state == 'preparing':
            summary += ' · ' + pretty_bytes(data.get('speed', 0)) + _t('/с')
            if data.get('eta') is not None:
                summary += _t(' · осталось ≈ ') + remaining_label(data['eta'])
        else:
            summary += ' · ' + data.get('error', _t('Приостановлено. Можно продолжить.'))
        self.query_one('#prepare-status', Static).update(Text(summary))
        self.query_one('#prepared-open', Button).disabled = state != 'ready'
        button = self.query_one('#prepare-toggle', Button)
        button.disabled = state == 'ready'
        button.label = _t('Приостановить') if state in ('preparing', 'verifying') else _t('Продолжить')

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        if event.button.id == 'prepared-open':
            self.dismiss()
            self.browser.open_video(self.entry['rel'])
        elif event.button.id == 'prepare-toggle':
            self.begin(cancel=str(event.button.label) == _t('Приостановить'))
        else:
            self.dismiss()


class WatchBrowser(Vertical):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.folder = ''
        self.root = None
        self.source_mode = 'drive'
        self.shared_title = self.shared_folder = ''
        self.local_player = None
        self.viewing = None
        self.pending_probe = None
        self.legacy_server = False
        self.cache = FolderCache()
        self.entries = []
        self.by_path = {}
        self.shown = []
        self.show_progress = True
        self.positions = {}
        self.generation = 0
        self.loading_folder = False
        self.loaded = False
        self.layout_key = None
        self.opening = False
        self.totals = None
        self.strip_enabled = False

    def compose(self):
        with Horizontal(classes='buttons'):
            yield Button(_t('Главная'), id='watch-home')
            yield Button(_t('← Назад'), id='watch-up')
            yield Button(_t('Обновить'), id='watch-refresh')
            yield Input(placeholder=_t('Найти в папке'), id='watch-search')
        yield DataTable(id='watch-files', cursor_type='row', show_header=False)
        with Horizontal(classes='buttons'):
            yield Button(_t('Открыть'), id='watch-open', variant='primary')
            yield Button(_t('В IINA'), id='watch-iina')
            yield Button(_t('В браузере'), id='watch-web')
            yield Button(_t('Готовить кадры'), id='watch-strip')
        yield Static(_t('Откройте папку, затем выберите видео.'), id='watch-status', classes='muted')

    def on_mount(self):
        self.query_one('#watch-strip').display = False
        self.query_one('#watch-files', DataTable).add_column(_t('Файл'), key='file')
        self.set_interval(2, self.refresh_positions)
        if getattr(self.app, 'companion', False):
            self.set_interval(1, self.sample_viewing)

    def local_sample_ready(self):
        # Posted by the IPC reader after releasing its lock. Do not add a
        # second timer interval to a pause, resume or close notification.
        if self.is_mounted:
            self.call_later(self.update_local)

    def update_local(self):
        if self.viewing and self.viewing.local:
            self.sample_viewing()

    def sample_viewing(self):
        current = self.viewing
        if current is None or current.reading or self.opening:
            return
        if current.local:
            # playback_snapshot only takes the small metrics lock. All IINA
            # IPC, media reads and database work stay off the controller loop.
            player = self.local_player.playback_snapshot(current.root, current.entry['rel']) if self.local_player else {}
            if current.data and player.get('fresh') and current.data['player'] == player:
                return
            self.receive_viewing(current, dict(player=player, transfer=dict(source='local', size=current.entry['Size'])))
        else:
            current.reading = True
            self.read_viewing(current)

    @work(thread=True)
    def read_viewing(self, session):
        # Only cached observations from our own player or authenticated
        # loopback service. Never reopen the file or poll Drive for the pill.
        rel = session.entry['rel']
        try:
            if session.root != config()['watch_root'] and not drive_links.is_shared(session.root):
                data = dict(player=dict(state='inactive'))
            else:
                params = {'player': 'browser'} if session.web else {}
                data = self.request('/api/playback-status', path=rel, **share_params(session.root), **params)
        except Exception:
            data = None
        if self.is_mounted:
            self.app.call_from_thread(self.receive_viewing, session, data)

    def receive_viewing(self, session, data, *, failed=False):
        session.reading = False
        if self.viewing is not session:
            return
        screen = self.app.screen
        here = isinstance(screen, WatchActions) and screen.is_mounted and screen.session is session
        if failed or not session.update(data):
            self.viewing = None
            # IINA may have saved a final seek between the last UI poll and
            # closing its window. Refresh before the time chooser reappears.
            self.refresh_positions(include_picker=True)
            if here:
                screen.reconcile_viewing()
        else:
            if data and data.get('player', {}).get('fresh'):
                self.update_playing_row(session, data['player'])
            if here and self.app.visible_panel:
                screen.show_playback(session.data or data)
        self.app.viewing_changed(self)

    def update_playing_row(self, session, player):
        """Share the current sample with the library even behind a sheet or hidden panel."""
        if self.root != session.root or self.local != session.local:
            return
        rel = session.entry['rel']
        entry = self.by_path.get(rel)
        if not entry or any(entry.get(k) != session.entry.get(k) for k in ('Size', 'mtime')):
            return
        # The metadata probe may still be running or unavailable. Keep this
        # fallback in memory only; a later catalog result replaces it.
        duration = number(player.get('duration'))
        pos = number(player.get('position'))
        info = entry.get('Info') or {}
        changed = False
        if duration and not info.get('duration'):
            entry['Info'] = {**info, 'duration': duration}
            session.entry['Info'] = entry['Info']
            changed = True
        if pos is not None and pos != self.positions.get(rel):
            self.positions[rel] = pos
            changed = True
        if changed:
            self.update_row(entry)

    def return_to_viewing(self, key):
        session = self.viewing
        if not session or session.key != key or not session.seen:
            return False
        self.app.push_screen(WatchActions(self, session.entry, session=session))
        return True

    @property
    def local(self):
        return self.source_mode in ('downloads', 'custom')

    def activate(self):
        if self.loading_folder:
            return
        if not self.loaded:
            mode, root, path = last_location()
            self.load_folder(path, source=mode, start_root=root, restore=True)
        elif self.source_mode == 'drive' and self.root != config()['watch_root']:
            self.load_folder('', source='drive')
        else:
            self.refresh_strip()
            self.refresh_positions()

    def strip_path(self):
        if not self.loaded or self.loading_folder or not self.root:
            return None
        if self.local:
            if not self.root.startswith('/'):
                return None
        elif self.source_mode != 'drive' or not remote(self.root):
            return None
        try:
            path = join(self.root, self.folder) if self.folder else self.root
        except FlowError:
            return None
        return path if valid_strip_folder(path) else None

    def refresh_strip(self):
        button = self.query_one('#watch-strip', Button)
        path = self.strip_path()
        button.display = False
        if path:
            self._strip_folder(self.generation, path)

    def toggle_strip(self):
        from .ui import Confirm

        path = self.strip_path()
        if not path:
            return
        generation = self.generation
        enable = not self.strip_enabled

        def change(yes):
            if yes and self.is_mounted and generation == self.generation and self.strip_path() == path:
                self.query_one('#watch-strip').disabled = True
                self._strip_folder(generation, path, enable)

        if self.strip_enabled:
            change(True)
            return
        message = _t('Готовить миниатюры для видео в этой папке, когда Mac свободен? Вложенные папки не затрагиваются.')
        if not self.local:
            message += ' ' + _t('Flow прочитает фрагменты с Диска, а небольшие ролики может прочитать целиком. Это расходует трафик.')
        self.app.push_screen(Confirm(message), change)

    @work(thread=True, group='strip-folder')
    def _strip_folder(self, generation, path, enable=None):
        try:
            folders = config()['strip_folders'] if enable is None else set_strip_folder(path, enable)
            enabled = path in folders
            if enable:
                # The service can be stopped when the user doesn't keep
                # downloads running after quit. Reuse the queue's owner.
                from .services import ensure_worker
                ensure_worker()
        except Exception:
            enabled = None
        if self.is_mounted:
            self.app.call_from_thread(self._strip_result, generation, path, enabled)

    def _strip_result(self, generation, path, enabled):
        if generation != self.generation or not self.is_mounted or path != self.strip_path():
            return
        button = self.query_one('#watch-strip', Button)
        button.disabled = False
        if enabled is None:
            self.app.notify(_t('Не удалось обновить данные миниатюр. Повторите позже.'), severity='warning')
            return
        self.strip_enabled = enabled
        button.label = _t('Не готовить кадры') if enabled else _t('Готовить кадры')
        button.display = True

    def select_source(self, mode):
        if self.opening:
            return
        if mode == 'shared':
            self.app.push_screen(WatchLink(), lambda root: self.load_folder(
                source='shared', start_root=root) if root else None)
        else:
            self.load_folder(source=mode)

    def request(self, route, *, body=None, **params):
        from .watch import address, token
        base = address().split('/?', 1)[0]
        try:
            response = httpx.request('POST' if body is not None else 'GET', base + route,
                                     params={'token': token(), **params}, json=body,
                                     timeout=2 if route == '/api/playback-status' else 65, trust_env=False)
            data = response.json()
        except (httpx.HTTPError, ValueError):
            raise NetworkInterruption(_t('Не удалось открыть Google Drive')) from None
        if not response.is_success:
            kind = NetworkInterruption if data.get('retry') and not data.get('missing') else FlowError
            raise kind(data.get('error', _t('Не удалось открыть Google Drive')))
        return data

    def load_folder(self, path='', refresh=False, *, source=None, start_root=None, restore=False, restart=False):
        # Capture the generation on the UI thread; slow workers may start out of order.
        self.generation += 1
        mode = source or self.source_mode
        root = config()['watch_root'] if mode == 'drive' else start_root or self.root
        self.loading_folder = True
        self.query_one('#watch-strip').display = False
        self.query_one('#watch-status', Static).update(_t('Открываем папку…'))
        cached = self.cache.get(root, path) if mode == 'drive' and not refresh else None
        return self.fetch_folder(self.generation, mode, root, path, refresh, cached,
                                 source is not None and not restore, restore, restart)

    def confirm_restart(self, generation, root, path, restore):
        if generation != self.generation:
            return
        from .ui import Confirm
        self.folder_failed(generation)
        message = _t('Чтобы открыть ссылку, нужно перезапустить службу просмотра. Текущий поток и подготовка видео прервутся. Очередь загрузок продолжит работу. Перезапустить?')
        self.app.push_screen(Confirm(message), lambda yes: self.load_folder(
            path, source='shared', start_root=root, restore=restore, restart=True) if yes else None)

    def folder_failed(self, generation, error=None):
        if generation != self.generation:
            return
        self.loading_folder = False
        self.refresh_strip()
        self.render_files()
        if error:
            self.query_one('#watch-status', Static).update(Text(_t('Не удалось открыть папку: ') + str(error)))

    @work(thread=True, group='watch-folders', exclusive=True)
    def fetch_folder(self, generation, mode, root, path, refresh, cached, selecting, restore=False, restart=False):
        from .watch import start, watch_positions
        try:
            if mode in ('custom', 'downloads'):
                if selecting:
                    from .dialogs import choose_folder
                    chosen = download_root() if mode == 'downloads' else choose_folder(download_root(), source=True)
                    if not chosen:
                        self.app.call_from_thread(self.folder_failed, generation)
                        return
                    root = str(Path(chosen).resolve(strict=True))
                entries = local_entries(root, path)
                data = dict(root=root, path=path, entries=entries, positions=watch_positions(root))
            elif cached is not None:
                data = dict(root=root, path=path, entries=cached, positions=watch_positions(root))
            else:
                if restart:
                    from .services import stop_service
                    if not stop_service('watch'):
                        raise FlowError(_t('Служба Flow ещё останавливается. Повторите позже.'))
                start(open_browser=False)
                if mode == 'shared':
                    if not share_params(root):
                        raise FlowError(_t('Общая папка недоступна. Откройте ссылку заново.'))
                    if not self.request('/health').get('shared'):
                        if restart:
                            raise FlowError(_t('Служба Flow ещё останавливается. Повторите позже.'))
                        self.app.call_from_thread(self.confirm_restart, generation, root, path, restore)
                        return
                data = self.request('/api/list', path=path, refresh='1' if refresh else '0', **share_params(root))
                if mode == 'shared':
                    if not data.get('shared') or data.get('root') != root or data.get('path') != path:
                        raise FlowError(_t('Общая папка недоступна. Откройте ссылку заново.'))
                    data['show_file'] = selecting and not path and drive_links.is_file(root)
            if generation != self.generation or not self.is_mounted:
                return
            self.app.call_from_thread(self.show_folder, data, generation, mode, cached is None)
            if mode in ('custom', 'downloads'):
                return
            if mode == 'drive':
                self.app.call_from_thread(self.load_totals, path, generation, refresh)
            pending = {join(path, e['Path']) if path else e['Path']: None
                       for e in reversed(data['entries'])
                       if media_kind(e) in ('video', 'audio') and not e.get('Info')}
            while pending:
                if generation != self.generation or not self.is_mounted:
                    return
                # Prioritize the selected movie after the one current probe.
                requested = self.pending_probe
                if requested in pending:
                    rel = requested
                    del pending[requested]
                else:
                    rel, _ = pending.popitem()
                try:
                    info = self.request('/api/info', path=rel, **share_params(root)).get('info', {})
                    if info:
                        self.app.call_from_thread(self.update_info, rel, info, generation)
                except (FlowError, httpx.HTTPError, ValueError):
                    pass  # A slow metadata request must not prevent playing a file.
        except Exception as error:
            if self.is_mounted:
                if (restore and path and isinstance(error, (FileNotFoundError, NotADirectoryError, FlowError))
                        and not isinstance(error, NetworkInterruption)):
                    self.app.call_from_thread(self.restore_root, generation, mode, root)
                else:
                    self.app.call_from_thread(self.folder_failed, generation, error)

    def restore_root(self, generation, mode, root):
        if generation == self.generation and self.loading_folder:
            self.app.notify(_t('Прошлая папка недоступна. Открываем корневую папку.'), severity='warning')
            self.load_folder(source=mode, start_root=root, restore=True)

    @work(thread=True)
    def reveal_local(self, rel):
        try:
            path = local_item(self.root, rel)
            subprocess.run(['/usr/bin/open', '-R', str(path)], check=True, timeout=10)
        except Exception as error:
            self.app.call_from_thread(self.app.notify, str(error), severity='error')

    def on_unmount(self):
        if self.local_player:
            self.local_player.closed.set()

    def show_folder(self, data, generation, mode="drive", remember=True):
        if generation != self.generation:
            return
        self.loading_folder = False
        self.root, self.folder = data['root'], data['path']
        self.source_mode = mode
        self.shared_title, self.shared_folder = data.get('title', ''), data.get('breadcrumb', '')
        self.pending_probe = None
        if not self.local and 'player' in data:
            self.legacy_server = not data.get('timeline')
            if data['player'] != 'IINA':
                self.default_player = 'web'
        self.totals = None
        self.positions = data['positions']
        self.entries = ([{**f, 'rel': join(self.folder, f['Path']) if self.folder else f['Path']}
                         for f in data['entries']] if remember else data['entries'])
        self.entries.sort(key=entry_order)
        self.by_path = {entry['rel']: entry for entry in self.entries}
        if mode != 'drive':
            self.totals = dict(state='ready', bytes=sum(max(0, e['Size']) for e in self.entries if not e['IsDir']))
        elif remember:
            self.cache.put(self.root, self.folder, self.entries)
        self.loaded = True
        self.refresh_strip()
        search = self.query_one('#watch-search', Input)
        search.value = ''
        search.display = not self.folder or len(self.entries) > 10
        self.update_path()
        self.query_one('#watch-up', Button).disabled = not bool(self.folder)
        self.render_files(new_folder=True)
        save_location(mode, self.root, self.folder)
        if data.get('show_file') and len(self.entries) == 1:
            self.call_after_refresh(self.show_linked_file, generation)

    def show_linked_file(self, generation):
        from textual.widgets import TabbedContent
        if (self.generation == generation and len(self.app.screen_stack) == 1
                and self.app.query_one(TabbedContent).active == 'library'):
            self.choose()

    def update_path(self):
        from .ui import destination_label
        root = self.root or config()['watch_root']
        label = ('Mac › ' + (Path(root).name or '/')) if self.local else destination_label(root).replace('/', ' › ')
        folder = self.folder
        if self.source_mode == 'shared':
            label, folder = self.shared_title, self.shared_folder
        self.app.query_one('#library-summary', Static).update(Text(label + (' › ' + folder.replace('/', ' › ') if folder else '')))
        self.app.query_one('#watch-tools').display = self.source_mode == 'drive'

    def folder_summary(self, entries=None):
        entries = self.entries if entries is None else entries
        files = [e for e in entries if not e['IsDir']]
        folders = len(entries) - len(files)
        summary = _t('Объектов: {} · папок: {} · файлов: {}').format(len(entries), folders, len(files))
        totals = self.totals
        if totals and self.source_mode != 'drive':
            return summary + ' · ' + pretty_bytes(totals['bytes'])
        if totals and totals.get('state') == 'ready':
            summary += _t(' · вся папка: {}{}').format('≥ ' if totals.get('unknown') else '', pretty_bytes(totals['bytes']))
            if totals.get('unknown'):
                summary += _t(' · без размера: {}').format(totals['unknown'])
        elif totals and totals.get('state') == 'error':
            summary += _t(' · размер недоступен · «Обновить» для повтора')
        else:
            summary += _t(' · размер всей папки: считаем…')
        return summary

    @work(thread=True, group='watch-folder-size', exclusive=True)
    def load_totals(self, path, generation, refresh=False):
        from textual.worker import get_current_worker
        import time
        worker = get_current_worker()
        try:
            for attempt in range(400):
                if worker.is_cancelled or generation != self.generation or not self.is_mounted:
                    return
                data = self.request('/api/folder-size', path=path, refresh='1' if refresh and attempt == 0 else '0')
                if data.get('state') not in ('ready', 'loading', 'error'):
                    return
                self.app.call_from_thread(self.show_totals, data, generation)
                if data['state'] != 'loading':
                    return
                time.sleep(.5)
            if not worker.is_cancelled and self.is_mounted:
                self.app.call_from_thread(self.show_totals, {'state': 'error'}, generation)
        except Exception:
            if not worker.is_cancelled and self.is_mounted:
                self.app.call_from_thread(self.show_totals, {'state': 'error'}, generation)

    def show_totals(self, data, generation):
        if generation != self.generation or (data.get('root', self.root), data.get('path', self.folder)) != (self.root, self.folder):
            return
        self.totals = data
        self.render_files()

    def update_info(self, rel, info, generation):
        if generation != self.generation or rel not in self.by_path:
            return
        entry = self.by_path[rel]
        entry['Info'] = info
        self.update_row(entry)

    def update_row(self, entry):
        table = self.query_one('#watch-files', DataTable)
        rel = entry['rel']
        if rel in table.rows:
            label = self.row_label(entry)
            if table.get_cell(rel, 'file') != label:
                table.update_cell(rel, 'file', label)

    def row_label(self, entry):
        icon = {'folder': '▱', 'file': '▤', 'audio': '♫'}.get(media_kind(entry), '▷')
        label = Text(icon + '  ' + entry['Name'] + '\n')
        label.append('   ' + file_label(entry, entry.get('Info'), self.positions.get(entry['rel'], 0),
                                        self.show_progress), style='dim')
        return label

    def render_files(self, new_folder=False):
        table = self.query_one('#watch-files', DataTable)
        cfg = config()
        self.show_progress = cfg['watch_show_progress']
        table.set_class(not cfg['watch_table_background'], 'plain-list')
        selected = self.selected()
        key = selected['rel'] if selected else None
        scroll = table.scroll_offset
        search = self.query_one('#watch-search', Input).value.casefold()
        self.shown = [e for e in self.entries if search in e['Name'].casefold()]
        layout = (tuple(e['rel'] for e in self.shown), table.size.width)
        rebuild = new_folder or self.layout_key != layout
        if rebuild:
            table.clear(columns=True)
            table.add_column(_t('Файл'), key='file', width=max(20, table.size.width - 4))
            self.layout_key = layout
        for index, entry in enumerate(self.shown):
            label = self.row_label(entry)
            if rebuild:
                table.add_row(label, key=entry['rel'], height=4 if table.size.width < 75 else 3)
                if not new_folder and entry['rel'] == key:
                    table.move_cursor(row=index, scroll=False)
            elif table.get_cell(entry['rel'], 'file') != label:
                table.update_cell(entry['rel'], 'file', label)
        if rebuild and not new_folder:
            table.scroll_to(scroll.x, scroll.y, animate=False, force=True)
        if new_folder:
            table.move_cursor(row=0, scroll=False)
            table.scroll_to(0, 0, animate=False, force=True)
        summary = self.folder_summary(self.shown)
        if search:
            summary = _t('Показано {} из {} · ').format(len(self.shown), len(self.entries)) + summary
        self.rendered_summary = summary
        self.query_one('#watch-status', Static).update(summary)
        self.update_buttons()

    def on_resize(self):
        if self.is_mounted:
            self.call_after_refresh(self.render_files)

    def selected(self):
        table = self.query_one('#watch-files', DataTable)
        shown = getattr(self, 'shown', [])
        return shown[table.cursor_row] if 0 <= table.cursor_row < len(shown) else None

    def update_buttons(self):
        item = self.selected()
        playable = item and media_kind(item) in ('video', 'audio')
        self.query_one('#watch-iina', Button).disabled = self.opening or not playable
        self.query_one('#watch-web', Button).disabled = self.local or self.opening or not playable
        self.query_one('#watch-open', Button).disabled = self.opening or not item

    @on(DataTable.RowHighlighted, '#watch-files')
    def highlighted(self):
        self.update_buttons()

    @on(DataTable.RowSelected, '#watch-files')
    def chosen(self, event):
        event.stop()
        self.choose()

    def choose(self):
        entry = self.selected()
        if not entry or self.loading_folder or self.opening:
            return
        if entry['IsDir']:
            self.load_folder(entry['rel'])
        elif (self.viewing and self.root == self.viewing.root and self.local == self.viewing.local
              and entry['rel'] == self.viewing.entry['rel'] and self.return_to_viewing(self.viewing.key)):
            return
        else:
            self.pending_probe = entry['rel']
            self.refresh_positions()
            self.app.push_screen(WatchActions(self, entry))

    @on(Input.Changed, '#watch-search')
    def searched(self, event):
        event.stop()
        self.render_files()

    @on(Button.Pressed)
    def pressed(self, event):
        action = event.button.id
        if not action or not action.startswith('watch-'):
            return
        event.stop()
        if action == 'watch-home':
            self.load_folder('')
        elif action == 'watch-up':
            self.load_folder(self.folder.rsplit('/', 1)[0] if '/' in self.folder else '')
        elif action == 'watch-refresh':
            if self.loaded:
                self.load_folder(self.folder, True)
            else:
                self.activate()
        elif action == 'watch-open':
            self.choose()
        elif action == 'watch-strip':
            self.toggle_strip()
        elif action in ('watch-iina', 'watch-web'):
            entry = self.selected()
            if entry and not entry['IsDir']:
                self.open_video(entry['rel'], web=action.endswith('web'))

    @work(thread=True, group='watch-download-folder', exclusive=True)
    def download_video(self, entry):
        if self.local or restricted(entry):
            return
        from .dialogs import choose_folder
        from .db import Database
        from .safety import volume_identity
        root = self.root or config()['watch_root']
        source = join(root, entry['rel'])
        try:
            initial = Database().setting('watch_download_folder', str(Path.home() / 'Downloads'))
            folder = choose_folder(initial)
            if folder:
                volume = volume_identity(folder)
                self.app.call_from_thread(self.app.push_screen,
                    WatchDownload(self, entry, source, folder, volume))
        except Exception as error:
            self.app.call_from_thread(self.app.notify, str(error), severity='error')

    @work(thread=True)
    def open_video(self, rel, web=False, from_start=False, monitor=True, start_at=None, restart=False):
        if rel in self.by_path and restricted(self.by_path[rel]):
            return
        if not self.app.call_from_thread(self.begin_open, web):
            return
        try:
            if not web and monitor:
                self.app.call_from_thread(self.show_player_monitor, rel)
            from .watch import address, start, token
            if self.local:
                from .player_sync import PlayerSync
                from .watch import watch_positions
                path = local_item(self.root, rel)
                if web or not path.is_file() or media_kind({'Name': rel, 'IsDir': False}) not in ('video', 'audio'):
                    raise FlowError(_t('Выберите видео'))
                if self.local_player is None:
                    self.local_player = PlayerSync(local=True)
                    if getattr(self.app, 'companion', False):
                        self.local_player.on_sample = self.local_sample_ready
                at = start_at if start_at is not None else watch_positions(self.root).get(rel, 0)
                from . import youtube_history
                self.local_player.on_position = None
                try:
                    identity = youtube_history.local_video(path, with_binding=True)
                    if identity:
                        target = self.root, rel
                        observation = youtube_history.Observation(*identity[:2], downloaded=identity[2])

                        def record(root, name, position, duration):
                            if (root, name) == target:
                                observation(root, name, position, duration)
                        self.local_player.on_position = record
                except Exception:
                    pass  # Library metadata cannot prevent local playback.
                self.local_player.open(self.root, rel, str(path), 0 if from_start else at, seek=start_at is not None)
                return
            if restart:
                from .services import stop_service
                if not stop_service('watch'):
                    raise FlowError(_t('Служба Flow ещё останавливается. Повторите позже.'))
            start(open_browser=False)
            if restart:
                self.legacy_server = False
            selection = {'start': start_at} if start_at is not None else {}
            if web:
                query = {'token': token(), 'path': rel, 'from_start': '1' if from_start else '0', **share_params(self.root)}
                if getattr(self.app, 'companion', False):
                    query['monitor'] = '1'
                query.update(selection)
                url = address().split('/?', 1)[0] + '/player?' + urlencode(query)
                webbrowser.open(url, new=1)
            else:
                self.request('/api/open-player', body={'path': rel, 'from_start': from_start, **selection}, **share_params(self.root))
            if not getattr(self.app, 'companion', False):
                self.app.call_from_thread(self.app.notify,
                                          _t('Открыто в браузере') if web else _t('Открыто в IINA · позиция сохраняется'))
        except Exception as error:
            if self.viewing:
                self.app.call_from_thread(self.receive_viewing, self.viewing, None, failed=True)
            self.app.call_from_thread(self.app.notify, str(error), severity='error')
        finally:
            self.app.call_from_thread(self.end_open)

    def show_player_monitor(self, rel):
        screen = self.app.screen
        if isinstance(screen, WatchActions) and screen.entry['rel'] == rel:
            if not screen.monitoring:
                screen.show_monitor()
            return
        entry = next((e for e in self.entries if e['rel'] == rel), None)
        if entry:
            self.app.push_screen(WatchActions(self, entry, monitoring=True))

    def begin_open(self, web):
        if self.opening:
            return False
        self.opening = True
        self.update_buttons()
        if not getattr(self.app, 'companion', False):
            self.app.notify(_t('Открываем браузер…') if web else _t('Открываем IINA. Перед просмотром подготавливается запас видео.'), timeout=8)
        return True

    def end_open(self):
        self.opening = False
        self.sample_viewing()
        if self.is_mounted:
            self.update_buttons()

    def refresh_positions(self, *, include_picker=False):
        if self.loading_folder or not self.loaded or not self.is_mounted or not getattr(self.app, "visible_panel", True):
            return
        if getattr(self.app, 'companion', False):
            from textual.widgets import TabbedContent
            screen = self.app.screen
            picker = include_picker and isinstance(screen, WatchActions) and not screen.other_root
            if not picker and (len(self.app.screen_stack) > 1 or self.app.query_one(TabbedContent).active != 'library'):
                return
        from .watch import watch_positions
        positions = watch_positions(self.root)
        cfg = config()
        plain = not cfg['watch_table_background']
        if (positions != self.positions or cfg['watch_show_progress'] != self.show_progress
                or self.query_one('#watch-files').has_class('plain-list') != plain):
            self.positions = positions
            self.render_files()
