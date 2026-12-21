"""Select a source directly from Google Drive."""
from pathlib import PurePosixPath

from rich.text import Text
from textual import on, work
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Label, ListItem, ListView, Static

from .config import pretty_bytes
from .safety import join
from .storage import listing
from .i18n import translate as _t


class CloudSourcePicker(ModalScreen):
    BINDINGS = [('escape', 'dismiss', _t('Отмена'))]

    def __init__(self, root):
        super().__init__()
        self.root, self.path = root, root
        self.entries = []

    def compose(self):
        with Vertical(id='large-dialog'):
            yield Static(_t('Что скачать с Google Диска?'), classes='section')
            yield Static('', id='cloud-path')
            yield Static('', id='cloud-list-status', classes='muted')
            yield ListView(id='directories')
            with Horizontal(classes='buttons'):
                yield Button(_t('← Назад'), id='cloud-up')
                yield Button(_t('Выбрать эту папку'), id='cloud-select-folder', variant='primary')
                yield Button(_t('Повторить'), id='cloud-retry')
                yield Button(_t('Отмена'), id='cloud-dismiss')

    def on_mount(self):
        self.navigate(self.path)

    def navigate(self, path):
        self.path = path
        self.entries = []
        relative = path.split(':', 1)[1]
        self.query_one('#cloud-path', Static).update(Text(_t('Мой диск / {}').format(relative) if relative else _t('Мой диск')))
        self.query_one('#cloud-list-status', Static).update(_t('Загружаем список…'))
        self.query_one('#directories', ListView).clear()
        self.query_one('#cloud-up', Button).disabled = path == self.root
        self.query_one('#cloud-select-folder', Button).disabled = True
        self.load(path)

    @work(thread=True, exclusive=True)
    def load(self, path):
        try:
            rows = sorted(listing(path), key=lambda row: (not row['IsDir'], row['Name'].casefold()))
        except Exception as error:
            self.app.call_from_thread(self.fill, path, [], str(error))
        else:
            self.app.call_from_thread(self.fill, path, rows, '')

    async def fill(self, path, rows, error):
        if not self.is_mounted or self.path != path:
            return
        self.entries = rows
        self.query_one('#cloud-list-status', Static).update(Text(error or (
            _t('Откройте папку или выберите файл.') if rows else _t('Папка пуста.')
        )))
        self.query_one('#cloud-select-folder', Button).disabled = bool(error) or path == self.root
        view = self.query_one('#directories', ListView)
        await view.extend(
            ListItem(Label(Text(('▱  ' if row['IsDir'] else '    ') + row['Name']
                                + (f"   {pretty_bytes(row['Size'])}" if not row['IsDir'] and row['Size'] >= 0 else ''))))
            for row in rows
        )
        if rows and self.is_mounted and self.path == path:
            view.index = 0
            view.focus()

    @on(ListView.Selected)
    def selected(self, event):
        index = event.list_view.index
        if index is None or index >= len(self.entries):
            return
        entry = self.entries[index]
        path = join(self.path, entry['Name'])
        if entry['IsDir']:
            self.navigate(path)
        else:
            self.dismiss((path, entry))

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        action = event.button.id
        if action == 'cloud-up':
            parent = PurePosixPath(self.path.split(':', 1)[1]).parent
            self.navigate(self.root if str(parent) == '.' else join(self.root, str(parent)))
        elif action == 'cloud-select-folder':
            self.dismiss((self.path, {'Name': self.path.rsplit(':', 1)[-1].rsplit('/', 1)[-1], 'IsDir': True}))
        elif action == 'cloud-retry':
            self.navigate(self.path)
        else:
            self.dismiss()
