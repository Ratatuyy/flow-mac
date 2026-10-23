"""Compact cloud folder browser inside the terminal app."""
from pathlib import PurePosixPath
from urllib.parse import urlencode
import webbrowser

import httpx
from rich.text import Text
from textual import on, work
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Static

from .config import config, pretty_bytes
from .safety import FlowError, join
from .watch_catalog import file_label


class WatchActions(ModalScreen):
    BINDINGS = [('escape', 'dismiss', 'Закрыть')]

    def __init__(self, browser, entry):
        super().__init__()
        self.browser, self.entry = browser, entry

    def compose(self):
        rel = self.entry['rel']
        with Vertical(id='dialog'):
            yield Static(Text(self.entry['Name'], style='bold'))
            yield Static(Text(file_label(self.entry, self.entry.get('Info'),
                                        self.browser.positions.get(rel, 0), config()['watch_show_progress'])))
            yield Static('Продолжить с сохранённого места. Выбранный файл открывается в своём качестве.', classes='muted')
            with Horizontal(classes='buttons'):
                yield Button('В IINA', id='play-iina', variant='primary')
                yield Button('В браузере', id='play-web')
            with Horizontal(classes='buttons'):
                yield Button('Сначала в IINA', id='start-iina')
                yield Button('Сначала в браузере', id='start-web')
                yield Button('Закрыть', id='watch-dismiss')

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        action = event.button.id
        self.dismiss()
        if action != 'watch-dismiss':
            self.browser.open_video(self.entry['rel'], web=action.endswith('web'),
                                    from_start=action.startswith('start'))


class WatchBrowser(Vertical):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.folder = ''
        self.root = None
        self.entries = []
        self.positions = {}
        self.generation = 0
        self.loaded = False
        self.layout_key = None

    def compose(self):
        with Horizontal(classes='buttons'):
            yield Button('Главная', id='watch-home')
            yield Button('← Назад', id='watch-up')
            yield Button('Обновить', id='watch-refresh')
            yield Input(placeholder='Найти в папке', id='watch-search')
        yield DataTable(id='watch-files', cursor_type='row', show_header=False)
        with Horizontal(classes='buttons'):
            yield Button('Открыть', id='watch-open', variant='primary')
            yield Button('В IINA', id='watch-iina')
            yield Button('В браузере', id='watch-web')
        yield Static('Откройте папку, затем выберите видео.', id='watch-status', classes='muted')

    def on_mount(self):
        self.query_one('#watch-files', DataTable).add_column('Файл', key='file')
        self.set_interval(2, self.refresh_positions)

    def activate(self):
        root = config()['watch_root']
        if not self.loaded or self.root != root:
            self.load_folder('')
        else:
            self.refresh_positions()

    def request(self, route, *, body=None, **params):
        from .watch import address, token
        base = address().split('/?', 1)[0]
        response = httpx.request('POST' if body is not None else 'GET', base + route,
                                 params={'token': token(), **params}, json=body,
                                 timeout=65, trust_env=False)
        data = response.json()
        if not response.is_success:
            raise FlowError(data.get('error', 'Не удалось открыть Google Drive'))
        return data

    @work(thread=True, group='watch-folders', exclusive=True)
    def load_folder(self, path='', refresh=False):
        self.generation += 1
        generation = self.generation
        self.app.call_from_thread(self.query_one('#watch-status', Static).update, 'Открываем папку…')
        try:
            from .watch import start
            start(open_browser=False)
            data = self.request('/api/list', path=path, refresh='1' if refresh else '0')
            self.app.call_from_thread(self.show_folder, data, generation)
            for entry in data['entries']:
                if generation != self.generation or not self.is_mounted:
                    return
                if entry['IsDir'] or entry.get('Info') or PurePosixPath(entry['Name']).suffix.lower() not in {
                        '.mp4', '.mkv', '.webm', '.mov', '.m4v', '.avi', '.ts', '.mpeg', '.mpg', '.m2ts'}:
                    continue
                rel = join(path, entry['Path']) if path else entry['Path']
                try:
                    info = self.request('/api/info', path=rel).get('info', {})
                    self.app.call_from_thread(self.update_info, rel, info, generation)
                except (FlowError, httpx.HTTPError, ValueError):
                    pass  # A slow metadata request must not prevent playing a file.
        except Exception as error:
            if generation == self.generation and self.is_mounted:
                self.app.call_from_thread(self.query_one('#watch-status', Static).update,
                                          Text('Не удалось открыть папку: ' + str(error)))

    def show_folder(self, data, generation):
        if generation != self.generation:
            return
        self.root, self.folder = data['root'], data['path']
        self.positions = data['positions']
        self.entries = [{**f, 'rel': join(self.folder, f['Path']) if self.folder else f['Path']}
                        for f in data['entries']]
        self.entries.sort(key=lambda f: (not f['IsDir'], f['Name'].casefold()))
        self.loaded = True
        self.query_one('#watch-search', Input).value = ''
        self.update_path()
        self.query_one('#watch-up', Button).disabled = not bool(self.folder)
        self.render_files(new_folder=True)

    def update_path(self):
        from .ui import destination_label
        root = self.root or config()['watch_root']
        label = destination_label(root).replace('/', ' › ')
        self.app.query_one('#library-summary', Static).update(Text(label + (' › ' + self.folder.replace('/', ' › ') if self.folder else '')))

    def folder_summary(self, entries=None):
        entries = self.entries if entries is None else entries
        files = [e for e in entries if not e['IsDir']]
        folders = len(entries) - len(files)
        total = sum(max(0, e.get('Size', 0)) for e in files)
        return f'Объектов: {len(entries)} · папок: {folders} · файлов: {len(files)} · размер файлов: {pretty_bytes(total)}'

    def update_info(self, rel, info, generation):
        if generation != self.generation:
            return
        for entry in self.entries:
            if entry['rel'] == rel:
                entry['Info'] = info
        self.render_files()

    def render_files(self, new_folder=False):
        table = self.query_one('#watch-files', DataTable)
        cfg = config()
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
            table.add_column('Файл', key='file', width=max(20, table.size.width - 4))
            self.layout_key = layout
        for index, entry in enumerate(self.shown):
            label = Text(('▱  ' if entry['IsDir'] else '▷  ') + entry['Name'] + '\n', style='bold')
            label.append('   ' + file_label(entry, entry.get('Info'), self.positions.get(entry['rel'], 0),
                                          cfg['watch_show_progress']), style='dim')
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
            summary = f'Показано {len(self.shown)} из {len(self.entries)} · ' + summary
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
        playable = item and not item['IsDir'] and PurePosixPath(item['Name']).suffix.lower() in {
            '.mp4', '.mkv', '.webm', '.mov', '.m4v', '.avi', '.ts', '.mpeg', '.mpg', '.m2ts', '.mp3', '.m4a', '.flac', '.opus'}
        for name in ('watch-iina', 'watch-web'):
            self.query_one('#' + name, Button).disabled = not playable
        self.query_one('#watch-open', Button).disabled = not (item and (item['IsDir'] or playable))

    @on(DataTable.RowHighlighted, '#watch-files')
    def highlighted(self):
        self.update_buttons()

    @on(DataTable.RowSelected, '#watch-files')
    def chosen(self, event):
        event.stop()
        self.choose()

    def choose(self):
        entry = self.selected()
        if not entry:
            return
        if entry['IsDir']:
            self.load_folder(entry['rel'])
        elif not self.query_one('#watch-iina', Button).disabled:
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
            self.load_folder(self.folder, True)
        elif action == 'watch-open':
            self.choose()
        elif action in ('watch-iina', 'watch-web'):
            entry = self.selected()
            if entry and not entry['IsDir']:
                self.open_video(entry['rel'], web=action.endswith('web'))

    @work(thread=True)
    def open_video(self, rel, web=False, from_start=False):
        try:
            from .watch import address, start, token
            start(open_browser=False)
            if web:
                url = address().split('/?', 1)[0] + '/player?' + urlencode({
                    'token': token(), 'path': rel, 'from_start': '1' if from_start else '0'})
                webbrowser.open(url, new=1)
            else:
                self.request('/api/open-player', body={'path': rel, 'from_start': from_start})
            self.app.call_from_thread(self.app.notify,
                                      'Открыто в браузере' if web else 'Открыто в IINA · позиция сохраняется')
        except Exception as error:
            self.app.call_from_thread(self.app.notify, str(error), severity='error')

    def refresh_positions(self):
        if not self.loaded or not self.is_mounted:
            return
        from .watch import watch_positions
        positions = watch_positions(self.root)
        cfg = config()
        key = (positions, cfg['watch_show_progress'], cfg['watch_table_background'])
        if key != getattr(self, 'last_progress', None):
            self.last_progress = key
            self.positions = positions
            self.render_files()
