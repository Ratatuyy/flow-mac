import asyncio
import threading
import time

from flow.folder_totals import FolderTotals, folder_size


def wait_ready(totals, path):
    for _ in range(200):
        value = totals.get(path)
        if value['state'] != 'loading':
            return value
        time.sleep(.01)
    raise AssertionError('Folder sizing did not finish')


def test_nested_sizes_root_show_season_and_no_symlink_double_count(tmp_path):
    season = tmp_path / 'Show' / 'Season 1'
    season.mkdir(parents=True)
    (season / 'one.mp4').write_bytes(b'x' * 31)
    (season / 'two.mp4').write_bytes(b'x' * 43)
    other = tmp_path / 'Show' / 'Season 2'
    other.mkdir()
    (other / 'three.mp4').write_bytes(b'x' * 97)
    (tmp_path / 'film.mp4').write_bytes(b'x' * 19)
    (season / 'link.mp4').symlink_to(season / 'one.mp4')
    assert folder_size(str(season)) == {'bytes': 74, 'count': 2, 'unknown': 0}
    assert folder_size(str(tmp_path / 'Show')) == {'bytes': 171, 'count': 3, 'unknown': 0}
    assert folder_size(str(tmp_path)) == {'bytes': 190, 'count': 4, 'unknown': 0}


def test_cloud_sizing_uses_metadata_not_hash_or_media(monkeypatch):
    calls = []
    monkeypatch.setattr('flow.folder_totals.tool', lambda name: name)
    monkeypatch.setattr('flow.folder_totals.json_run', lambda args, **kw: calls.append(args) or {
        'bytes': 60000000000, 'count': 161, 'sizeless': 2})
    assert folder_size('cloud:Show')['unknown'] == 2
    assert calls[0][:4] == ['rclone', 'size', 'cloud:Show', '--json']
    assert '--fast-list' in calls[0] and '--hash' not in calls[0] and '--max-depth' not in calls[0]


def test_background_sizing_deduplicates_caches_and_keeps_errors_unknown(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []
    def size(path, **kw):
        calls.append(path)
        entered.set()
        assert release.wait(3)
        if path == 'cloud:broken':
            raise RuntimeError('private error must not appear')
        return {'bytes': 100, 'count': 2, 'unknown': 0}
    monkeypatch.setattr('flow.folder_totals.folder_size', size)
    totals = FolderTotals()
    try:
        assert totals.get('cloud:Show')['state'] == 'loading'
        assert entered.wait(1)
        for _ in range(10):
            assert totals.get('cloud:Show', refresh=True)['state'] == 'loading'
        assert calls == ['cloud:Show']
        release.set()
        assert wait_ready(totals, 'cloud:Show')['bytes'] == 100
        assert totals.get('cloud:Show')['bytes'] == 100
        assert calls == ['cloud:Show']
        totals.get('cloud:Show', refresh=True)
        wait_ready(totals, 'cloud:Show')
        assert len(calls) == 2
        totals.get('cloud:broken')
        value = wait_ready(totals, 'cloud:broken')
        assert value['state'] == 'error' and 'bytes' not in value
        assert 'private' not in value['error']
    finally:
        release.set()
        totals.close()


def test_folder_size_api_is_authenticated_scoped_and_refreshable(monkeypatch):
    import httpx
    from flow.config import save_config
    from flow.watch import WatchServer, token
    save_config({'watch_root': 'cloud:Library'})
    calls = []
    monkeypatch.setattr('flow.folder_totals.folder_size', lambda path, **kw: calls.append(path) or {
        'bytes': 123000000000, 'count': 200, 'unknown': 0})
    server = WatchServer(('127.0.0.1', 0))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    endpoint = f'http://127.0.0.1:{server.server_port}/api/folder-size'
    try:
        assert httpx.get(endpoint, trust_env=False).status_code == 403
        params = {'token': token(), 'path': 'Show/Season 1'}
        for _ in range(30):
            response = httpx.get(endpoint, params=params, trust_env=False)
            if response.json()['state'] == 'ready':
                break
            time.sleep(.02)
        data = response.json()
        assert data['root'] == 'cloud:Library' and data['path'] == 'Show/Season 1'
        assert data['bytes'] == 123000000000
        assert calls == ['cloud:Library/Show/Season 1']
        assert httpx.get(endpoint, params={**params, 'path': '../outside'}, trust_env=False).status_code == 502
        assert len(calls) == 1
        httpx.get(endpoint, params={**params, 'refresh': '1'}, trust_env=False)
        assert wait_ready(server.folder_totals, 'cloud:Library/Show/Season 1')['bytes'] == 123000000000
        assert len(calls) == 2
    finally:
        server.shutdown()
        server.server_close()


async def test_watch_total_is_recursive_search_independent_and_ignores_stale_results(monkeypatch):
    from flow.ui import FlowApp
    from flow.watch_view import WatchBrowser
    from textual.widgets import Input, Static, TabbedContent
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    monkeypatch.setattr('flow.watch.start', lambda **kw: None)
    def request(self, route, **kw):
        if route == '/api/folder-size':
            return {'root': 'cloud:', 'path': '', 'state': 'ready', 'bytes': 60000000000,
                    'count': 100, 'unknown': 0}
        return {'root': 'cloud:', 'path': '', 'positions': {}, 'entries': [
            {'Name': 'Show', 'Path': 'Show', 'IsDir': True, 'Size': -1},
            {'Name': 'film.mp4', 'Path': 'film.mp4', 'IsDir': False, 'Size': 1000000000,
             'Info': {'duration': 100}}]}
    monkeypatch.setattr(WatchBrowser, 'request', request)
    app = FlowApp()
    async with app.run_test(size=(110, 40)) as pilot:
        app.query_one('#tabs', TabbedContent).active = 'library'
        browser = app.query_one(WatchBrowser)
        async with asyncio.timeout(8):
            while browser.totals is None:
                await pilot.pause(.05)
        assert 'вся папка: 60.0 ГБ' in str(browser.query_one('#watch-status', Static).content)
        browser.query_one('#watch-search', Input).value = 'film'
        await pilot.pause()
        assert 'вся папка: 60.0 ГБ' in str(browser.query_one('#watch-status', Static).content)
        browser.show_totals({'state': 'ready', 'bytes': 1}, browser.generation - 1)
        browser.show_totals({'state': 'ready', 'bytes': 1, 'path': 'another'}, browser.generation)
        assert browser.totals['bytes'] == 60000000000
        browser.show_totals({'state': 'error'}, browser.generation)
        assert 'размер недоступен' in browser.folder_summary()
        assert '0 Б' not in browser.folder_summary()
