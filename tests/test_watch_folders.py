import asyncio
import json
import socket
import threading

import pytest
from textual.widgets import DataTable, TabbedContent, Checkbox

from flow.config import config, save_config
from flow.db import Database
from flow.movie_folders import movie_name, grouped_target
from flow.watch import watch_positions
from flow.watch_catalog import cached, file_label, remember, relocate


async def wait_for_dialog(pilot, app, expected, selector):
    # The next modal may be posted from Finder's worker after the previous one closes.
    for _ in range(60):
        await pilot.pause(.05)
        if isinstance(app.screen, expected) and app.screen.is_mounted:
            if any(control.region.area for control in app.screen.query(selector)):
                return
    pytest.fail(f"{expected.__name__} did not display {selector}")


def test_cloud_grouping_keeps_original_and_versions_together_and_episodes_intact():
    options = {'movie_folders': True}
    name = 'Movie.Title.2024.2160p.HDR.mkv'
    assert movie_name(name) == 'Movie Title (2024)'
    assert movie_name('[Full HD · компактное · 1920x800] ' + name) == 'Movie Title (2024)'
    target = grouped_target('cloud:Films/' + name, options)
    assert target == 'cloud:Films/Movie Title (2024)/' + name
    assert grouped_target(target, options) == target
    assert grouped_target('cloud:Films/' + name, {'movie_folders': False}) == 'cloud:Films/' + name
    assert grouped_target('/tmp/' + name, options) == '/tmp/' + name
    episode = 'Show - S02E03.mkv'
    assert grouped_target('cloud:Show/Season 2/' + episode, options) == 'cloud:Show/Season 2/' + episode
    assert grouped_target('cloud:Season/one.mkv', options, {'series': 'Show', 'season_number': 2}) == 'cloud:Season/one.mkv'


def test_compare_and_delivery_use_same_movie_folder(monkeypatch):
    from flow.catalog import planned_destinations
    from flow.worker import Executor
    item = {'title': 'Own movie', 'id': 'video-id'}
    opts = {**config(), 'movie_folders': True}
    dest = planned_destinations([item], 'cloud:Films', opts)[0]
    assert dest == 'cloud:Films/Own movie'
    jid = Database().add('video', 'https://example.test/own', item['title'], dest, opts, item)
    ex = Executor(Database().get(jid))
    assert ex.movie_target(dest + '/Own movie [video-id].mkv', item) == dest + '/Own movie [video-id].mkv'
    old = Database().add('video', 'https://example.test/old', 'Old', 'cloud:Films', {}, {})
    assert Executor(Database().get(old)).movie_target('cloud:Films/Old.mkv', {}) == 'cloud:Films/Old.mkv'


def test_metadata_labels_and_resume_survive_verified_relocation():
    before, after = 'cloud:Films/Own.mkv', 'cloud:Films/Own/Own.mkv'
    remember(before, 1234, {'duration': 7200, 'width': 3840, 'height': 1600, 'codec': 'hevc'})
    assert cached(before, 1235) == {}
    watch_positions('cloud:', 'Films/Own.mkv', 120)
    watch_positions('other:', 'Films/Own.mkv', 45)
    db = Database()
    db.record({'title': 'Own'}, before, 1234, {'md5': 'owned'})
    jid = db.add('upload', '/tmp/own.mkv', 'Own', 'cloud:Films', {}, {'variant_sources': [{'dest': before}]})
    db.update(jid, output=before)
    relocate(before, after)
    assert watch_positions('cloud:') == {'Films/Own/Own.mkv': 120}
    assert watch_positions('other:') == {'Films/Own.mkv': 45}
    assert db.get(jid)['output'] == after
    assert db.get(jid)['meta']['variant_sources'][0]['dest'] == after
    assert db.media()[0]['dest'] == after
    assert cached(after, 1234)['width'] == 3840
    entry = {'Name': 'Own.mkv', 'Size': 1234, 'IsDir': False}
    label = file_label(entry, cached(after, 1234), 120)
    assert all(t in label for t in ('4K', '3840×1600', 'MKV', 'Просмотрено', '2 ч'))
    assert 'Просмотрено' not in file_label(entry, cached(after, 1234), 120, False)


@pytest.mark.parametrize('position', [float('nan'), float('inf'), -1, 10000001])
def test_resume_rejects_invalid_numbers(position):
    from flow.safety import FlowError
    with pytest.raises(FlowError):
        watch_positions('cloud:', 'own.mp4', position)


def test_player_sync_only_records_its_own_file(tmp_path):
    from flow.player_sync import PlayerSync
    server, client = socket.socketpair()
    def player():
        reader = server.makefile('rb')
        for _ in range(3):
            data = json.loads(reader.readline())
            prop = data['command'][-1]
            value = {'path': 'owned-url', 'time-pos': 45.5, 'duration': 600}[prop]
            server.sendall((json.dumps({'request_id': data['request_id'], 'error': 'success', 'data': value}) + '\n').encode())
        reader.close();server.close()
    thread = threading.Thread(target=player);thread.start()
    manager = PlayerSync()
    manager.sock, manager.reader = client, client.makefile('rb')
    manager.current = ('cloud:', 'owned.mkv', 'owned-url')
    manager.sample()
    assert watch_positions('cloud:')['owned.mkv'] == 45.5
    manager.disconnect();thread.join()
    manager.current = ('cloud:', 'other.mkv', 'expected-url')
    manager.request = lambda cmd: 'another-file'
    manager.sample()
    assert 'other.mkv' not in watch_positions('cloud:')


async def test_embedded_folder_browser_and_metadata_updates(monkeypatch):
    from flow.ui import FlowApp
    from flow.watch_view import WatchBrowser, WatchActions
    save_config({'watch_root': 'cloud:'})
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    monkeypatch.setattr('flow.watch.start', lambda **kw: None)
    monkeypatch.setattr(FlowApp, 'start_worker', lambda self: None)
    calls = []
    def request(self, route, **kw):
        calls.append((route, kw))
        if route == '/api/info':
            return {'info': {'duration': 3600, 'width': 1920, 'height': 1080}}
        path = kw.get('path', '')
        entries = [{'Name': 'Films', 'Path': 'Films', 'Size': 0, 'IsDir': True}] if not path else [
            {'Name': 'Own.mkv', 'Path': 'Own.mkv', 'Size': 1000, 'IsDir': False}]
        return {'root': 'cloud:', 'path': path, 'entries': entries, 'positions': {'Films/Own.mkv': 60}}
    monkeypatch.setattr(WatchBrowser, 'request', request)
    app = FlowApp()
    async with app.run_test(size=(110, 44)) as pilot:
        assert app.query_one('#movie-folders', Checkbox).value
        app.query_one('#tabs', TabbedContent).active = 'library'
        view = app.query_one(WatchBrowser)
        async with asyncio.timeout(8):
            while not view.loaded:
                await pilot.pause(.05)
        assert view.folder == '' and view.entries[0]['IsDir']
        view.choose()
        async with asyncio.timeout(8):
            while not view.entries or 'Info' not in view.entries[0]:
                await pilot.pause(.05)
        assert view.folder == 'Films'
        assert view.entries[0]['Info']['width'] == 1920
        assert view.query_one('#watch-files', DataTable).row_count == 1
        view.choose();await pilot.pause(.2)
        assert isinstance(app.screen, WatchActions)
        await pilot.press('escape')
        assert not isinstance(app.screen, WatchActions)
        await view.load_folder('').wait()
        assert view.folder == ''


def test_new_watch_api_metadata_auth_resume_and_direct_4k(monkeypatch):
    import httpx
    from flow.watch import WatchServer, token
    info = {'duration': 600, 'width': 3840, 'height': 2160, 'codec': 'hevc', 'direct': True, 'audio_only': False}
    monkeypatch.setattr('flow.browser_stream.probe', lambda url: info)
    monkeypatch.setattr('flow.watch.stat_file', lambda path: {'Size': 123, 'IsDir': False})
    save_config({'watch_root': 'cloud:owned'})
    server = WatchServer(('127.0.0.1', 0))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    params = {'token': token()}
    opens = []
    monkeypatch.setattr('flow.watch.external_player', lambda: 'IINA')
    seeks = []
    monkeypatch.setattr(server.player_sync, 'open', lambda *args, **kw: (opens.append(args), seeks.append(kw)))
    try:
        with httpx.Client(base_url=base, trust_env=False) as client:
            assert client.get('/player').status_code == 403
            assert client.get('/watch.js').status_code == 403
            assert client.get('/player', params=params).status_code == 200
            script = client.get('/watch.js', params=params)
            assert script.status_code == 200 and 'async function initialize' in script.text
            response = client.get('/api/info', params={**params, 'path': 'own.mp4'})
            assert response.json()['info']['width'] == 3840
            monkeypatch.setattr('flow.browser_stream.probe', lambda url: pytest.fail('Metadata should be cached'))
            assert client.get('/api/info', params={**params, 'path': 'own.mp4'}).json()['info']['duration'] == 600
            assert client.post('/api/position', params=params, json={'path': 'own.mp4', 'position': 123}).status_code == 200
            assert client.get('/api/positions', params=params).json()['positions']['own.mp4'] == 123
            assert client.post('/api/position', params=params, content='{"path":"own.mp4","position":NaN}').status_code == 400
            response = client.post('/api/browser-start', params=params, json={'path': 'own.mp4', 'quality': 'original'})
            assert response.json()['mode'] == 'direct' and response.json()['width'] == 3840
            assert client.post('/api/open-player', params=params, json={'path': 'own.mp4'}).json()['opened'] == 'IINA'
            assert opens[-1][0:2] == ('cloud:owned', 'own.mp4') and opens[-1][-1] == 123
            client.post('/api/open-player', params=params, json={'path': 'own.mp4', 'from_start': True})
            assert opens[-1][-1] == 0 and not seeks[-1]
            for at in (0, 151):
                response = client.post('/api/open-player', params=params, json={'path': 'own.mp4', 'start': at})
                assert response.status_code == 200 and opens[-1][-1] == at and seeks[-1] == {'seek': True}
            for invalid in (-1, True, '12', 10**8):
                response = client.post('/api/open-player', params=params, json={'path': 'own.mp4', 'start': invalid})
                assert response.status_code == 400
            response = client.post('/api/browser-resume', params=params, json={'path': 'own.mp4'})
            assert response.status_code == 200 and response.json()['positions']['own.mp4'] == 123
            assert client.post('/api/browser-resume', json={'path': 'own.mp4'}).status_code == 403
    finally:
        server.shutdown();server.server_close()


def test_cloud_variant_family_keeps_one_movie_folder(tmp_path, monkeypatch):
    from test_variant_jobs import family
    from flow.worker import Executor, perform
    from flow.variant_jobs import children
    db, pid, source = family(tmp_path, monkeypatch)
    job = db.get(pid)
    db.update(pid, options={**job['options'], 'movie_folders': True})
    calls = []
    def publish(self, path, dest, meta, **kw):
        calls.append(dest)
        return {'md5': 'fixture'}
    monkeypatch.setattr(Executor, 'publish', publish)
    executor = Executor(db.get(pid))
    target = executor.movie_target('cloud:Films/movie.mkv', {'title': 'movie.mkv'})
    executor.deliver(source, target, {'title': 'movie.mkv'})
    db.update(pid, state='done')
    for child in children(db, pid):
        perform(db.get(child['id']))
        assert db.get(child['id'])['state'] == 'done', db.get(child['id'])['error']
    cloud = [p for p in calls if p.startswith('cloud:')]
    assert len(cloud) == 3 and all(p.rsplit('/', 1)[0] == 'cloud:Films/movie' for p in cloud)


def test_native_playback_ready_without_webkit_buffered_ranges():
    import subprocess
    from pathlib import Path
    source = (Path(__file__).parents[1] / 'flow/watch.js').read_text()
    # Execute the real buffer UI with a synthetic native video; no browser or cloud.
    functions = source[source.index('function bufferedSeconds()'):source.index('async function originalSource')]
    script = '''const nodes={video:{buffered:{length:0},currentTime:0,duration:600,hidden:false,
        readyState:4,paused:true,videoWidth:3840,videoHeight:2160,controls:false},
        'play-browser':{},'play-status':{}};
        const $=id=>nodes[id];
        let positionReady=true,playing='owned.mp4',originalPlayback=false,browserSession='';
        let serverReadySeconds=0,originalDuration=0,originalStart=0,browserSuspended=false,resumeWhenReady=false;
        ''' + functions + '''
        showBuffer();
        if(nodes['play-browser'].disabled || !nodes.video.controls) throw Error('Native player was blocked');
        if(!nodes['play-status'].textContent.includes('3840×2160')) throw Error('Resolution missing');
        if(nodes['play-status'].textContent.includes('0 с')) throw Error('False empty buffer');
        nodes.video.readyState=1;showBuffer();
        if(!nodes['play-browser'].disabled) throw Error('Not-yet-ready player enabled');
        '''
    subprocess.run(['node', '-e', script], check=True)


def test_iina_position_monitor_waits_for_initial_buffering(monkeypatch):
    from flow.player_sync import PlayerSync
    from flow.safety import FlowError
    manager = PlayerSync()
    manager.sock = object()
    manager.current = ('cloud:', 'owned.mkv', 'expected-url')
    def unavailable(command):
        raise FlowError('property unavailable')
    manager.request = unavailable
    manager.sample()  # A healthy connection survives the loading period.
    assert manager.sock is not None
    assert 'owned.mkv' not in watch_positions('cloud:')
    manager.request = lambda cmd: {'path': 'expected-url', 'time-pos': 143.25, 'duration': 600}[cmd[-1]]
    manager.sample()
    assert watch_positions('cloud:')['owned.mkv'] == 143.25


async def test_watch_updates_keep_scroll_cursor_search_and_folder_totals(monkeypatch):
    from flow.ui import FlowApp, WatchTools, Browser
    from flow.watch_view import WatchBrowser
    from textual.widgets import Input, Static, Button, Collapsible
    save_config({'watch_root': 'cloud:'})
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    monkeypatch.setattr('flow.watch.start', lambda **kw: None)
    monkeypatch.setattr(FlowApp, 'start_worker', lambda self: None)
    entries = [{'Name': f'Episode {i:02}.mp4', 'Path': f'Episode {i:02}.mp4',
                'Size': 1000000000, 'IsDir': False, 'Info': {'duration': 1200}} for i in range(30)]
    def request(self, route, **kw):
        if route == '/api/folder-size':
            return {'root': 'cloud:', 'path': 'Show/Season 1', 'state': 'ready',
                    'bytes': 30000000000, 'count': 30, 'unknown': 0}
        return {'root': 'cloud:', 'path': 'Show/Season 1', 'entries': entries,
                'positions': {}}
    monkeypatch.setattr(WatchBrowser, 'request', request)
    monkeypatch.setattr('flow.ui.audit', lambda: {'cloud:own.mp4': 'present'})
    monkeypatch.setattr('flow.ui.import_library', lambda path: (3, 1))
    app = FlowApp()
    async with app.run_test(size=(110, 40)) as pilot:
        app.query_one('#tabs', TabbedContent).active = 'library'
        view = app.query_one(WatchBrowser)
        async with asyncio.timeout(8):
            while not view.loaded or view.totals is None:
                await pilot.pause(.05)
        await pilot.pause()
        table = view.query_one('#watch-files', DataTable)
        assert str(app.query_one('#library-summary', Static).content) == 'cloud › Мой диск › Show › Season 1'
        assert str(view.query_one('#watch-up', Button).label) == '← Назад'
        assert '30.0 ГБ' in str(view.query_one('#watch-status', Static).content)
        assert view.query_one('#watch-status').region.y > view.query_one('#watch-open').region.bottom
        table.move_cursor(row=2, scroll=False)
        table.scroll_to(y=24, animate=False, immediate=True, force=True)
        await pilot.pause(.2)
        y = table.scroll_y
        row = table.rows[next(iter(table.rows))]
        view.update_info('Show/Season 1/Episode 00.mp4', {'duration': 1300}, view.generation)
        watch_positions('cloud:', 'Show/Season 1/Episode 02.mp4', 60)
        view.refresh_positions()
        await pilot.pause(.2)
        assert table.scroll_y == y and table.cursor_row == 2
        assert table.rows[next(iter(table.rows))] is row  # No rebuild during metadata/progress updates.
        view.query_one('#watch-search', Input).value = 'Episode 02'
        await pilot.pause(.2)
        view.update_info('Show/Season 1/Episode 02.mp4', {'duration': 1400}, view.generation)
        assert view.query_one('#watch-search', Input).value == 'Episode 02'
        assert table.row_count == 1
        assert 'Показано 1 из 30' in str(view.query_one('#watch-status', Static).content)
        assert '30.0 ГБ' in str(view.query_one('#watch-status', Static).content)
        save_config({'watch_table_background': False})
        view.refresh_positions()
        await pilot.pause(.2)
        assert table.has_class('plain-list')
        assert table.styles.background == app.screen.styles.background
        await pilot.click('#watch-tools')
        assert isinstance(app.screen, WatchTools)
        tools = app.screen
        tools.query_one(Collapsible).collapsed = False
        await tools.check_files('tools-audit').wait()
        assert tools.query_one('#tools-results', DataTable).row_count == 1
        assert 'Проверено файлов: 1' in str(tools.query_one('#tools-status', Static).content)
        await tools.check_files('tools-import').wait()
        assert 'Распознано ID: 3' in str(tools.query_one('#tools-status', Static).content)
        tools.query_one('#tools-folder', Button).press()
        await pilot.pause(.2)
        assert isinstance(app.screen, Browser)
        await pilot.click('#browser-cancel')
        assert not isinstance(app.screen, WatchTools)


@pytest.mark.parametrize('size', [(80, 24), (64, 22)])
async def test_watch_footer_and_menu_fit_compact_terminal(monkeypatch, size):
    from flow.ui import FlowApp, WatchTools
    from flow.watch_view import WatchBrowser
    from textual.widgets import Button
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    monkeypatch.setattr('flow.watch.start', lambda **kw: None)
    monkeypatch.setattr(FlowApp, 'start_worker', lambda self: None)
    monkeypatch.setattr(WatchBrowser, 'request', lambda *args, **kw: {
        'root': 'cloud:', 'path': '', 'positions': {}, 'entries': []})
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        app.query_one('#tabs', TabbedContent).active = 'library'
        await pilot.pause(.3)
        assert app.query_one('#watch-status').region.bottom < size[1]
        assert app.query_one('#watch-open').region.bottom < app.query_one('#watch-status').region.y
        app.query_one('#watch-tools', Button).press()
        await wait_for_dialog(pilot, app, WatchTools, '#tools-close')
        assert isinstance(app.screen, WatchTools)
        assert app.screen.query_one('#tools-close').region.bottom < size[1]


async def test_repeated_iina_click_does_not_launch_a_second_open(monkeypatch):
    from flow.ui import FlowApp
    from flow.watch_view import WatchBrowser
    from textual.widgets import Button
    save_config({'watch_root': 'cloud:'})
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    monkeypatch.setattr('flow.watch.start', lambda **kw: None)
    monkeypatch.setattr(FlowApp, 'start_worker', lambda self: None)
    entered, release = threading.Event(), threading.Event()
    opens = []
    def request(self, route, **kw):
        if route == '/api/open-player':
            opens.append(kw['body']['path'])
            entered.set()
            assert release.wait(5)
            return {'opened': 'IINA'}
        return {'root': 'cloud:', 'path': '', 'positions': {}, 'entries': [
            {'Name': 'Own.mp4', 'Path': 'Own.mp4', 'Size': 100, 'IsDir': False, 'Info': {'duration': 100}}]}
    monkeypatch.setattr(WatchBrowser, 'request', request)
    app = FlowApp()
    try:
        async with app.run_test(size=(100, 36)) as pilot:
            app.query_one('#tabs', TabbedContent).active = 'library'
            await pilot.pause(.3)
            view = app.query_one(WatchBrowser)
            view.open_video('Own.mp4')
            await pilot.pause(.2)
            assert entered.is_set()
            view.open_video('Own.mp4')
            await pilot.pause(.2)
            assert opens == ['Own.mp4']
            assert view.query_one('#watch-iina', Button).disabled
            release.set()
            await pilot.pause(.2)
            assert not view.opening and not view.query_one('#watch-iina', Button).disabled
    finally:
        release.set()


@pytest.mark.parametrize('size', [(100, 36), (64, 24)])
async def test_preparation_dialog_tracks_real_status_and_keeps_quality_choice(monkeypatch, size):
    from flow.ui import FlowApp
    from flow.watch_view import WatchBrowser, WatchActions, WatchPreparation
    from textual.widgets import Button, Static, ProgressBar
    save_config({'watch_root': 'cloud:'})
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    monkeypatch.setattr('flow.watch.start', lambda **kw: None)
    monkeypatch.setattr(FlowApp, 'start_worker', lambda self: None)
    entry = {'Name': '[4K] Own.mp4', 'Path': '[4K] Own.mp4', 'Size': 100,
             'IsDir': False, 'Info': {'duration': 100}, 'rel': '[4K] Own.mp4'}
    status = {'state': 'preparing', 'received': 50, 'total': 100, 'speed': 10, 'eta': 5}
    commands = []
    def request(self, route, **kw):
        if route == '/api/prepare':
            commands.append(kw['body'])
            return status
        if route == '/api/prepare-status':
            return dict(status)
        return {'root': 'cloud:', 'path': '', 'positions': {}, 'entries': [entry]}
    monkeypatch.setattr(WatchBrowser, 'request', request)
    opened = []
    monkeypatch.setattr(WatchBrowser, 'open_video', lambda self, rel, **kw: opened.append(rel))
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        async def wait_until(predicate):
            for _ in range(60):
                await pilot.pause(.05)
                if predicate():
                    return
            pytest.fail("Timed out waiting for the preparation dialog to process the action")

        app.query_one('#tabs', TabbedContent).active = 'library'
        await pilot.pause(.2)
        view = app.query_one(WatchBrowser)
        await app.push_screen(WatchActions(view, entry))
        await wait_for_dialog(pilot, app, WatchActions, '#prepare-video')
        app.screen.query_one('#prepare-video', Button).press()
        await wait_for_dialog(pilot, app, WatchPreparation, '#prepare-progress')
        assert isinstance(app.screen, WatchPreparation)
        modal = app.screen
        await wait_until(lambda: modal.query_one('#prepare-progress', ProgressBar).progress == 50)
        assert commands == [{'path': entry['rel'], 'cancel': False}]
        assert modal.query_one('#prepare-progress', ProgressBar).progress == 50
        assert modal.query_one('#prepared-open', Button).disabled
        assert 'осталось' in str(modal.query_one('#prepare-status', Static).content)
        modal.query_one('#prepare-toggle', Button).press()
        await wait_until(lambda: len(commands) >= 2)
        assert commands[-1]['cancel'] is True
        status.update(state='ready', received=100)
        modal.refresh_status()
        await wait_until(lambda: not modal.query_one('#prepared-open', Button).disabled)
        assert not modal.query_one('#prepared-open', Button).disabled
        assert 'проверка пройдена' in str(modal.query_one('#prepare-status', Static).content)
        assert modal.query_one('#prepare-hide', Button).region.bottom <= modal.query_one('#dialog').region.bottom
        modal.query_one('#prepared-open', Button).press()
        await wait_until(lambda: opened)
        assert opened == [entry['rel']]


@pytest.mark.parametrize('size', [(110, 40), (80, 24), (64, 22)])
async def test_watch_download_dialog_queues_local_copy_and_overflow_is_only_three_dots(monkeypatch, tmp_path, size):
    from flow.ui import FlowApp
    from flow.watch_view import WatchBrowser, WatchActions, WatchDownload
    from textual.widgets import Button
    from flow.queue_view import QueueTable
    import time
    save_config({'watch_root': 'cloud:Library'})
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    monkeypatch.setattr('flow.watch.start', lambda **kw: None)
    starts=[]
    monkeypatch.setattr(FlowApp, 'start_worker', lambda self: starts.append(True))
    entry={'Name':'Own episode.mp4','Path':'Own episode.mp4','rel':'Season/Own episode.mp4',
           'Size':1000,'IsDir':False,'ID':'owned','ModTime':'same','Info':{'duration':100}}
    monkeypatch.setattr(WatchBrowser,'request',lambda *a,**kw:{
        'root':'cloud:Library','path':'Season','positions':{},'entries':[entry]})
    choices=[]
    monkeypatch.setattr('flow.dialogs.choose_folder',lambda initial: choices.append(initial) or str(tmp_path))
    app=FlowApp()
    async with app.run_test(size=size) as pilot:
        app.query_one('#tabs',TabbedContent).active='library'
        await pilot.pause(.2)
        menu=app.query_one('#watch-tools',Button)
        assert menu.region.height==1 and menu.region.width==3
        assert not menu.styles.border_top[0] and str(menu.label)=='⋯'
        view=app.query_one(WatchBrowser)
        await app.push_screen(WatchActions(view,entry))
        await wait_for_dialog(pilot, app, WatchActions, '#download-video')
        assert not app.screen.query('#start-iina') and not app.screen.query('#start-web')
        assert app.screen.query_one('#play-iina',Button).variant==app.screen.query_one('#play-web',Button).variant
        app.screen.query_one('#download-video',Button).press()
        await wait_for_dialog(pilot, app, WatchDownload, '#download-confirm')
        assert isinstance(app.screen,WatchDownload) and choices
        app.screen.query_one('#download-confirm',Button).press();await pilot.pause(.3)
        jobs=Database().jobs();assert len(jobs)==1
        job=jobs[0]
        assert job['kind']=='cloud' and job['source']=='cloud:Library/Season/Own episode.mp4'
        assert job['dest']==str(tmp_path) and job['bytes_total']==1000
        assert job['options']['video_variants'] is None and not job['options']['delete_original']
        assert app.query_one('#tabs',TabbedContent).active=='queue'
        Database().update(job['id'],state='downloading',bytes_done=100,bytes_total=1000,
                          speed=50,progress=.1,progress_at=time.time())
        app.refresh_queue();await pilot.pause(.1)
        assert app.query_one('#jobs',QueueTable).inline_graphs.get(job['id'])
        # A second request for the same file/destination must not duplicate the queue.
        app.push_screen(WatchDownload(view,entry,job['source'],str(tmp_path),{}));await pilot.pause(.1)
        app.screen.query_one('#download-confirm',Button).press();await pilot.pause(.1)
        assert len(Database().jobs())==1


async def test_watch_download_cancelled_folder_picker_adds_nothing(monkeypatch):
    from flow.ui import FlowApp
    from flow.watch_view import WatchBrowser, WatchDownload
    monkeypatch.setattr('flow.ui.remotes',lambda:[])
    monkeypatch.setattr(FlowApp,'start_worker',lambda self:None)
    monkeypatch.setattr('flow.dialogs.choose_folder',lambda initial:None)
    app=FlowApp()
    async with app.run_test(size=(100,36)) as pilot:
        view=app.query_one(WatchBrowser)
        view.download_video({'Name':'own.mp4','rel':'own.mp4','Size':100})
        await pilot.pause(.2)
        assert not isinstance(app.screen,WatchDownload) and not Database().jobs()


def test_watch_listing_does_not_block_media_or_duplicate_same_request():
    from concurrent.futures import ThreadPoolExecutor
    from flow.watch import MetadataCache
    cache = MetadataCache()
    ready, finish = threading.Event(), threading.Event()

    def listing():
        ready.set()
        assert finish.wait(5)
        return ["Clip"]

    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(cache.get, ("list", "folder"), listing)
        try:
            assert ready.wait(3)
            other = pool.submit(cache.get, ("list", "folder"), lambda: pytest.fail("Repeated listing"))
            cached = pool.submit(cache.get, ("stat", "Clip"), lambda: 100)
            assert cached.result(timeout=2) == 100
        finally:
            finish.set()
        assert first.result() == other.result() == ["Clip"]


def test_watch_cache_expiry_and_local_folder_boundaries(monkeypatch, tmp_path):
    from flow.watch_library import FolderCache, local_entries, local_item, local_info
    from flow.safety import FlowError
    from types import SimpleNamespace

    cache = FolderCache()
    cache.put("cloud:", "", [])
    assert cache.get("cloud:", "") == [] and cache.get("other:", "") is None
    cache.rows["cloud:", ""] = (-300, [])
    assert cache.get("cloud:", "") is None

    root = tmp_path.resolve() / "Library"
    root.mkdir()
    (root / "outside").symlink_to(tmp_path, target_is_directory=True)
    (root / "Clip.mp4").write_bytes(b"test")
    with pytest.raises(FlowError):
        local_item(str(root), "outside/Library")
    with pytest.raises(FlowError):
        local_item(str(root), "../Library")
    item, = local_entries(str(root), "")
    assert not item["Info"]
    monkeypatch.setattr("flow.watch_library.tool", lambda name: name)
    def probe(args, **kwargs):
        assert args[-1] == str(root / "Clip.mp4") and args[args.index("-protocol_whitelist") + 1] == "file"
        return SimpleNamespace(stdout=json.dumps(dict(streams=[], format={"duration": 171})))
    monkeypatch.setattr("flow.watch_library.subprocess.run", probe)
    assert local_info(str(root), dict(item, rel=item["Path"]))["duration"] == 171
    assert local_entries(str(root), "")[0]["Info"]["duration"] == 171
    (root / "Clip.mp4").write_bytes(b"changed")
    assert not local_entries(str(root), "")[0]["Info"]


def test_browser_timeline_overrides_resume_even_at_zero():
    import subprocess
    from pathlib import Path

    source = (Path(__file__).parents[1] / 'flow/watch.js').read_text()
    play = source[source.index("async function play("):source.index("function adjacent(")]
    initialize = source[source.index("async function initialize()"):source.rindex("initialize();")]
    script = """
    const location={origin:'',pathname:'/player'}, document={}, nodes={};
    const $=id=>nodes[id]??={scrollIntoView(){}};
    const video=nodes.video={pause(){},removeAttribute(){},load(){this.currentTime=0;},duration:600,style:{}};
    const endpoint=path=>path, releaseBrowser=()=>{},savePosition=()=>{},showBuffer=()=>{},render=()=>{};
    let playVersion=0,positions={},playlist=[],entries=[],hls=null,originalPlayback=false;
    let fetch=async path=>({ok:true,json:async()=>path==='/api/positions'?{positions:{clip:333}}:{mode:'direct'}});
    """ + play + initialize + """
    (async()=>{
        for (const [query, expected] of [['',333],['&start=0',0],['&start=45',45],['&start=599',599],['&start=-1',333]]) {
            location.search='?path=clip'+query;
            await initialize();
            video.onloadedmetadata();
            if(video.currentTime!==expected) throw Error('Wrong start: '+video.currentTime);
        }
    })().catch(e=>{console.error(e);process.exit(1);});
    """
    subprocess.run(["node", "-e", script], check=True, timeout=10)
