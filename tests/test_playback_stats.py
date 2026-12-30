import threading

from flow.playback_stats import PlaybackStats
from flow.playback_view import presentation
from flow.player_sync import PlayerSync


def test_actual_bytes_window_zero_when_idle_and_bounded_history():
    now = [0.0]
    stats = PlaybackStats(lambda: now[0])
    stats.source('cloud:own', 'cloud', 10000)
    for second in range(1, 6):
        now[0] = second
        stats.received('cloud:own', 1000)
        value = stats.snapshot('cloud:own')
        assert value['speed'] == 1000
    assert value['received'] == 5000 and value['peak'] == 1000
    for second in range(6, 12):
        now[0] = second
        value = stats.snapshot('cloud:own')
    assert value['speed'] == 0  # Empty network activity is real; no fake nonzero floor.
    assert value['received'] == 5000
    assert value['peak'] == 1000
    now[0] = 30
    assert len(stats.snapshot('cloud:own')['samples']) == 1  # No line over an unobserved gap.
    for n in range(12):
        stats.source(str(n), 'local', 100)
    assert len(stats.files) == 8
    stats.source('current', 'cloud', 100)
    for n in range(12):
        stats.snapshot('current')
        stats.source('probe-' + str(n), 'cloud', 100)
    assert 'current' in stats.files and len(stats.files) == 8


def test_concurrent_counters_local_delivery_and_no_disk_or_network():
    stats = PlaybackStats()
    stats.source('own', 'local', 500)
    def count():
        for _ in range(1000):
            stats.received('own', 64)
            stats.delivered('own', 32)
    threads = [threading.Thread(target=count) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(2)
        assert not thread.is_alive()
    value = stats.snapshot('own')
    assert value['received'] == 8 * 1000 * 64 and value['delivered'] == 8 * 1000 * 32
    assert len(stats.files['own']['points']) <= 24
    stats.clock = lambda: (_ for _ in ()).throw(RuntimeError('Observer failed'))
    stats.received('own', 1)
    stats.delivered('own', 1)
    stats.source('own', 'cloud', 1)


def manager_with_properties():
    manager = PlayerSync()
    manager.sock = object()
    manager.current = ('cloud:', 'own.mp4', 'owned-url')
    values = {'path': 'owned-url', 'time-pos': 120, 'duration': 600,
              'demuxer-cache-state': {'cache-duration': 90, 'fw-bytes': 1000000,
                                      'raw-input-rate': 5000000, 'idle': False, 'eof-cached': False},
              'frame-drop-count': 3, 'decoder-frame-drop-count': 1,
              'video-params': {'w': 3840, 'h': 2160}, 'pause': False, 'paused-for-cache': False}
    calls = []
    def exchange(commands):
        calls.extend(commands)
        return [dict(error='success', data=values[name]) if name in values else dict(error='missing')
                for _, name in commands]
    manager.exchange = exchange
    return manager, values, calls


def test_seekable_ranges_are_observed_not_interpolated_over_gaps():
    player, props, _ = manager_with_properties()
    player.playback_snapshot('cloud:', 'own.mp4')
    props['demuxer-cache-state']['seekable-ranges'] = [
        {'start': 50, 'end': 100}, {'start': -.02, 'end': 2}, {'start': 54, 'end': 112},
        {'start': 590, 'end': 604}, {}, {'start': 125, 'end': 118}, {'start': 114, 'end': float('nan')},
    ]
    player.sample()
    snapshot = player.playback_snapshot('cloud:', 'own.mp4')
    assert snapshot['ranges'] == [[0, 2], [50, 112], [590, 600]]
    assert not snapshot['remaining_cached']
    props['demuxer-cache-state'].pop('seekable-ranges')
    player.sample()
    assert not player.playback_snapshot('cloud:', 'own.mp4')['ranges']


def test_player_sampling_is_opt_in_read_only_and_snapshot_never_polls():
    manager, props, calls = manager_with_properties()
    manager.sample()
    assert calls == [['get_property', name] for name in ('path', 'time-pos', 'duration')]
    calls.clear()
    assert manager.playback_snapshot('cloud:', 'own.mp4')['state'] == 'waiting'
    assert not calls  # The HTTP path never performs IPC or opens media.
    manager.sample()
    assert all(command[0] == 'get_property' for command in calls)
    calls.clear()
    value = manager.playback_snapshot('cloud:', 'own.mp4')
    assert value['reserve'] == 90 and value['input_speed'] == 5000000
    assert value['dropped'] == 3 and value['decoder_dropped'] == 1
    assert value['width'] == 3840 and value['fresh'] and value['stalls'] == 0
    assert not calls
    props['time-pos'] = 121
    manager.sample()
    props['paused-for-cache'] = True
    manager.sample()
    assert manager.playback_snapshot('cloud:', 'own.mp4')['stalls'] == 1
    manager.sample()
    assert manager.playback_snapshot('cloud:', 'own.mp4')['stalls'] == 1
    props['paused-for-cache'] = False
    manager.sample()
    props['demuxer-cache-state']['cache-duration'] = 12
    manager.sample()
    assert manager.playback_snapshot('cloud:', 'own.mp4')['reserve_peak'] == 90
    props['demuxer-cache-state'].update({'eof-cached': True, 'seekable-ranges': [{'start': 590, 'end': 600}]})
    manager.sample()
    assert not manager.playback_snapshot('cloud:', 'own.mp4')['remaining_cached']
    props['demuxer-cache-state']['seekable-ranges'] = [{'start': 100, 'end': 600}]
    manager.sample()
    assert manager.playback_snapshot('cloud:', 'own.mp4')['remaining_cached']
    assert manager.playback_snapshot('cloud:', 'different.mp4')['state'] == 'waiting'
    manager.metrics_until = 0
    calls.clear()
    manager.sample()
    assert calls == [['get_property', name] for name in ('path', 'time-pos', 'duration')]


def test_missing_optional_properties_preserve_connection_and_unknowns():
    manager, props, calls = manager_with_properties()
    manager.playback_snapshot('cloud:', 'own.mp4')
    for name in list(props):
        if name not in ('path', 'time-pos', 'duration'):
            del props[name]
    manager.sample()
    value = manager.playback_snapshot('cloud:', 'own.mp4')
    assert manager.sock is not None and value['reserve'] is None and value['input_speed'] is None
    assert value['buffering'] is None


def test_playback_facts_distinguish_cached_file_estimates_and_full_buffer():
    entry = {'Name': 'Own 4K.mp4', 'Size': 6000000000, 'Info': {'duration': 600, 'width': 3840, 'height': 2160}}
    player = {'state': 'playing', 'fresh': True, 'reserve': 120, 'reserve_peak': 150,
              'buffer_bytes': 100000000, 'input_speed': 0, 'idle': True, 'position': 10}
    data = {'player': player, 'transfer': {'source': 'cloud', 'speed': 0, 'peak': 5000000}}
    view = presentation(data, entry)
    assert 'Запас набран' in view['state'] and 'медленнее' not in view['state']
    assert '3840×2160' in view['detail'] and '10.0 МБ/с' in view['note']
    assert 'не гарантированный минимум' in view['note']
    data['transfer']['source'] = 'local'
    view = presentation(data, entry)
    assert 'на Mac' in view['state'] and 'Mac' in view['heading']
    assert 'не требуется' in view['right'] and 'подготовлено заранее' in view['right']
    player['fresh'] = False
    view = presentation(data, entry)
    assert 'Нет свежего' in view['state'] and 'Запас вперёд: —' in view['left']


def test_status_api_uses_only_cached_local_values_and_is_authenticated(monkeypatch):
    import httpx
    from flow.watch import WatchServer, token
    from flow.config import save_config
    save_config({'watch_root': 'cloud:Library'})
    def unexpected(*args, **kwargs):
        raise AssertionError('Telemetry must not stat, probe or read Drive')
    monkeypatch.setattr('flow.watch.stat_file', unexpected)
    monkeypatch.setattr('flow.watch.listing', unexpected)
    server = WatchServer(('127.0.0.1', 0))
    server.player_sync.request = unexpected
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}/api/playback-status'
    try:
        assert httpx.get(base, trust_env=False).status_code == 403
        response = httpx.get(base, params={'token': token(), 'path': 'own.mp4'}, trust_env=False)
        assert response.status_code == 200
        assert response.json()['player']['state'] == 'waiting'
        assert response.json()['transfer']['received'] == 0
        sample = base.replace("playback-status", "browser-sample")
        data = {"path": "own.mp4", "position": 12, "duration": 52, "reserve": 26, "paused": True}
        with httpx.Client(trust_env=False) as api:
            assert api.post(sample, json=data).status_code == 403
            auth = {"token": token()}
            assert api.post(sample, json=data, params=auth, headers={"Origin": "https://example.invalid"}).status_code == 403
            assert api.post(sample, json=data, params=auth).status_code == 200
            params = dict(auth, path="own.mp4", player="browser")
            player = api.get(base, params=params).json()["player"]
            assert player["fresh"] and player["paused"] and player["reserve"] == 26
            assert not api.get(base, params=dict(params, player="iina")).json()["player"]["fresh"]
            assert not api.get(base, params=dict(params, path="new.mp4")).json()["player"]["fresh"]
        assert httpx.get(base, params={'token': token(), 'path': '../outside'}, trust_env=False).status_code == 502
    finally:
        server.shutdown()
        server.server_close()


def test_browser_readings_expire_and_local_reads_do_not_inflate_cloud_metrics():
    now = [10]
    stats = PlaybackStats(lambda: now[0])
    path = 'test:local.mp4'
    stats.source(path, "local", 3000)
    stats.browser_report(path, {"position": 7, "reserve": -1})
    assert stats.browser_snapshot(path)["reserve"] is None
    stats.delivered(path, 2048)
    now[0] += 2
    stats.browser_report(path, {"position": 9, "reserve": 25, "width": 1920})
    assert stats.browser_snapshot(path)["input_speed"] == 1024
    assert stats.snapshot(path)["received"] == 0
    assert not stats.browser_snapshot('other:local.mp4')["fresh"]
    now[0] += 9
    assert stats.browser_snapshot(path) == {"fresh": False, "state": "waiting"}
    for i in range(12):
        stats.browser_report(str(i), {"reserve": i})
    assert len(stats.browsers) == 8


def test_readings_accumulate_while_menu_hidden_without_polling():
    now = [0]
    stats = PlaybackStats(lambda: now[0])
    stats.source("file", "cloud", 50000)
    for second in range(1, 10):
        now[0] = second
        stats.received("file", 2500)
    value = stats.snapshot("file")
    assert value["received"] == 22500
    assert value["samples"] == [(i, 2500) for i in range(1, 10)]


def test_paused_position_is_not_rewritten_and_disconnect_expires_readings(monkeypatch):
    manager, values, _ = manager_with_properties()
    saves = []
    monkeypatch.setattr('flow.watch.watch_positions', lambda *args: saves.append(args))
    values['pause'] = True
    manager.playback_snapshot('cloud:', 'own.mp4')
    manager.sample()
    manager.sample()
    assert len(saves) == 1
    assert manager.playback_snapshot('cloud:', 'own.mp4')['paused']
    values['time-pos'] = 61
    manager.sample()
    assert len(saves) == 2
    from types import SimpleNamespace
    manager.sock = SimpleNamespace(close=lambda: None)
    manager.disconnect()
    assert manager.playback_snapshot('cloud:', 'own.mp4')['state'] == 'inactive'


def test_optional_measurements_use_one_packet_and_match_reordered_replies():
    import io
    from types import SimpleNamespace
    manager = PlayerSync(local=True)
    writes = []
    manager.sock = SimpleNamespace(sendall=writes.append)
    manager.reader = io.BytesIO(b'{"event":"pause"}\n{"request_id":2,"data":17}\n{"request_id":1,"data":false}\n')
    pause, drops = manager.exchange([['get_property', 'pause'], ['get_property', 'frame-drop-count']])
    assert len(writes) == 1 and len(writes[0].splitlines()) == 2
    assert pause['data'] is False and drops['data'] == 17
