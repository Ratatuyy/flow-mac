import time
import pytest
from textual.widgets import Button, Static, TabbedContent
from flow.config import save_config
from flow.ui import FlowApp
from flow.watch_view import Viewing, WatchActions, WatchBrowser
from flow.playback_view import PlaybackGraph


async def wait_for_ui(pilot, ready):
    deadline = time.monotonic() + 5
    while not ready() and time.monotonic() < deadline:
        await pilot.pause(.05)
    assert ready()


@pytest.mark.parametrize('size', [(110, 42), (80, 24), (64, 22)])
async def test_actions_layout_and_live_monitor_do_not_close_or_poll_media(monkeypatch, size):
    save_config({'watch_root': 'cloud:'})
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    entry = {'Name': 'Own 4K.mp4', 'Path': 'Own 4K.mp4', 'rel': 'Own 4K.mp4',
             'Size': 6000000000, 'IsDir': False, 'Info': {'duration': 600, 'width': 3840, 'height': 2160}}
    commands, opens = [], []
    def request(self, route, **kwargs):
        commands.append(route)
        at = time.monotonic()
        return {'player': {'state': 'playing', 'fresh': True, 'position': 120, 'duration': 600,
                           'reserve': 85, 'reserve_peak': 110, 'input_speed': 5000000, 'stalls': 0},
                'transfer': {'source': 'cloud', 'speed': 6000000, 'average': 4000000, 'peak': 9000000,
                             'received': 200000000, 'samples': [(at-2, 2000000), (at-1, 6000000), (at, 4000000)]}}
    monkeypatch.setattr(WatchBrowser, 'request', request)
    monkeypatch.setattr(WatchBrowser, 'open_video', lambda self, rel, **kw: opens.append(rel))
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        view = app.query_one(WatchBrowser)
        app.push_screen(WatchActions(view, entry))
        await pilot.pause()
        modal = app.screen
        prepare, download = modal.query_one('#prepare-video'), modal.query_one('#download-video')
        assert str(download.label) == 'Скачать…'
        assert prepare.region.y == download.region.y and download.region.x >= prepare.region.right
        assert modal.query_one('#watch-dismiss').region.y >= prepare.region.bottom
        assert not commands
        modal.query_one('#play-iina', Button).press()
        await wait_for_ui(pilot, lambda: bool(opens) and bool(commands)
                          and '6.0 МБ/с' in str(modal.query_one('#playback-rate', Static).content))
        assert app.screen is modal and opens == [entry['rel']]
        assert commands and set(commands) == {'/api/playback-status'}
        assert '6.0 МБ/с' in str(modal.query_one('#playback-rate', Static).content)
        assert '3840×2160' in str(modal.query_one('#playback-detail', Static).content)
        assert len(modal.query_one(PlaybackGraph).points) == 3
        assert modal.query_one('#watch-dismiss').region.bottom < size[1]
        modal.query_one('#watch-dismiss', Button).press()
        await wait_for_ui(pilot, lambda: app.screen is not modal)
        assert app.screen is not modal
        count = len(commands)
        await pilot.pause(1.2)
        assert len(commands) == count  # No hidden poller after closing.


async def test_toolbar_iina_also_opens_monitor_and_preserves_resume(monkeypatch):
    save_config({'watch_root': 'cloud:'})
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    monkeypatch.setattr('flow.watch.start', lambda **kw: None)
    opened = []
    entry = {'Name': 'Own.mp4', 'Path': 'Own.mp4', 'Size': 100, 'IsDir': False, 'Info': {'duration': 100}}
    def request(self, route, **kw):
        if route == '/api/open-player':
            opened.append(kw['body'])
            return {'opened': 'IINA'}
        if route == '/api/playback-status':
            return {'player': {'state': 'waiting', 'fresh': False}, 'transfer': {}}
        return {'root': 'cloud:', 'path': '', 'positions': {'Own.mp4': 25}, 'entries': [entry]}
    monkeypatch.setattr(WatchBrowser, 'request', request)
    app = FlowApp()
    async with app.run_test(size=(100, 40)) as pilot:
        app.query_one('#tabs', TabbedContent).active = 'library'
        view = app.query_one(WatchBrowser)
        button = app.query_one('#watch-iina', Button)
        await wait_for_ui(pilot, lambda: view.loaded and view.selected() and not button.disabled)
        button.press()
        await wait_for_ui(pilot, lambda: isinstance(app.screen, WatchActions) and app.screen.monitoring and opened)
        assert isinstance(app.screen, WatchActions) and app.screen.monitoring
        assert opened == [{'path': 'Own.mp4', 'from_start': False}]
        await pilot.press('escape')
        assert not isinstance(app.screen, WatchActions)


def test_native_playback_sample_does_not_require_mounted_terminal_graph():
    from types import SimpleNamespace
    entry = dict(Name="Film.mp4", rel="Film.mp4", IsDir=False)
    session = Viewing("test:", entry, local=False, web=False)
    screen = WatchActions(SimpleNamespace(root=session.root), entry, session=session)
    sample = dict(player=dict(fresh=True, position=10), transfer=dict(samples=[[1, 4]]))
    assert session.update(sample)
    screen.show_playback(session.data)
    assert screen.playback == sample
    screen.show_playback(None)
    assert screen.playback is None
