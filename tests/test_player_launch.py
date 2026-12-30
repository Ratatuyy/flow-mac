"""Closed IINA windows must reopen as real windows, not invisible mpv loads."""
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from flow import player_sync as p
from flow.db import Database


@pytest.mark.parametrize("state", ["empty", "arriving", "queued", "unknown", "busy", "stuck"])
def test_youtube_private_start_waits_for_queued_media_and_loads_empty_core_once(monkeypatch, state):
    player = p.PlayerSync(streaming=True)
    clock = [0.]
    sent = []
    options = {"start": "42", "pause": "yes"}
    monkeypatch.setattr(p, "time", SimpleNamespace(monotonic=lambda: clock[0],
                                                   sleep=lambda amount: clock.__setitem__(0, clock[0] + amount)))

    def exchange(commands):
        assert [c[1] for c in commands] == ["path", "idle-active", "playlist-count"]
        path, idle, count = None, True, 0
        if state == "busy":
            path, idle, count = "unrelated", False, 1
        elif state == "unknown":
            idle = count = None
        elif state == "arriving" and clock[0] >= .1:
            path = "ours"
        elif state == "queued":
            idle, count = False, 1
            if clock[0] >= 3:
                path = "ours"
        if sent and state != "stuck" and clock[0] - sent[0][0] >= .1:
            path = "ours"
        return [{"data": v} if v is not None else {"error": "property unavailable"} for v in (path, idle, count)]

    monkeypatch.setattr(player, "exchange", exchange)
    monkeypatch.setattr(player, "request", lambda command: sent.append((clock[0], command)))
    if state in ("busy", "stuck"):
        with pytest.raises(p.FlowError):
            player._start_private_stream("ours", options)
    else:
        player._start_private_stream("ours", options)
    if state in ("arriving", "queued", "busy"):
        assert not sent
    else:
        assert len(sent) == 1 and sent[0][1] == ["loadfile", "ours", "replace", -1, options]
        assert clock[0] >= sent[0][0] + .1
        if state == "unknown":
            assert sent[0][0] >= 2
        else:
            assert .25 <= sent[0][0] <= .35


def test_private_stream_uses_short_socket_for_long_home_and_cleans_up(monkeypatch, tmp_path):
    monkeypatch.setattr(p, "HOME", tmp_path / ("Д" * 60))
    player = p.PlayerSync(streaming=True)
    player.socket_path = path = player._launch_socket()
    try:
        assert len(p.os.fsencode(path)) <= 103
        assert path.parent.stat().st_mode & 0o777 == 0o700
        path.touch()
    finally:
        player.stop_stream("ours")
    assert not path.parent.exists()


def test_iina_loopback_proxy_exemption_is_process_local(monkeypatch):
    monkeypatch.setenv("no_proxy", "example.org")
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    env = p._loopback_environment()
    assert env["no_proxy"] == "127.0.0.1,example.org"
    assert env["NO_PROXY"] == "localhost,127.0.0.1"
    assert p.os.environ["no_proxy"] == "example.org"


@pytest.mark.parametrize('idle', [True, False])
def test_idle_core_relaunches_with_private_socket_and_active_core_reuses(monkeypatch, tmp_path, idle):
    monkeypatch.setattr(p, 'HOME', tmp_path)
    monkeypatch.setattr(p, 'iina_cli', lambda: Path('/Applications/IINA.app/Contents/MacOS/iina-cli'))
    calls, commands, focused = [], [], []
    monkeypatch.setattr(p, "activate_player", lambda pid: focused.append(pid) or True)
    monkeypatch.setattr(p.subprocess, 'run', lambda args, **kw: calls.append(args) or subprocess.CompletedProcess([], 0))
    manager = p.PlayerSync()
    manager.sock = object()
    manager.thread = object()  # No real polling thread/player in tests.
    manager.sample = lambda: None
    def request(cmd):
        commands.append(cmd)
        if cmd == ['get_property', 'pid']:
            return 12345
        return idle if cmd == ['get_property', 'idle-active'] else None
    manager.request = request
    manager.disconnect = lambda: setattr(manager, 'sock', None)
    manager.connect = lambda: setattr(manager, 'sock', object())
    manager.open('cloud:', 'own.mp4', 'http://127.0.0.1/owned', 410)
    if idle:
        assert ['quit'] in commands
        assert next(c for c in commands if c[0] == 'loadfile')[-1]['start'] == '410'
        assert len(calls) == 1 and calls[0][0].endswith('iina-cli')
        assert '--mpv-cache-pause-initial=yes' in calls[0]
        assert '--mpv-start=410' in calls[0]
        assert manager.socket_path.name != 'iina.sock'
        assert Database().setting('watch_player_socket') == manager.socket_path.name
        assert p.PlayerSync().socket_path == manager.socket_path
    else:
        assert not any(c[0] == 'quit' for c in commands)
        load = next(c for c in commands if c[0] == 'loadfile')
        assert load[-1]['start'] == '410' and load[-1]['cache-pause-initial'] == 'yes'
        assert all('iina-cli' not in str(c) for c in calls)
    assert focused == [12345]
    assert manager.current == ('cloud:', 'own.mp4', 'http://127.0.0.1/owned')


def test_private_socket_record_cannot_escape_home(monkeypatch, tmp_path):
    monkeypatch.setattr(p, 'HOME', tmp_path)
    Database().set_setting('watch_player_socket', '/tmp/other-user.sock')
    assert p.PlayerSync().socket_path == tmp_path / 'iina.sock'


def test_repeated_open_focuses_existing_buffer_without_reloading_but_start_over_is_explicit(monkeypatch, tmp_path):
    monkeypatch.setattr(p, 'HOME', tmp_path)
    monkeypatch.setattr(p, 'iina_cli', lambda: Path('/Applications/IINA.app/Contents/MacOS/iina-cli'))
    monkeypatch.setattr(p, 'activate_player', lambda pid: True)
    manager = p.PlayerSync()
    manager.sock, manager.thread = object(), object()
    manager.current = ('cloud:', 'own.mp4', 'owned-url')
    manager.sample = lambda: None
    commands = []
    def request(cmd):
        commands.append(cmd)
        if cmd[0] == 'get_property':
            return {'idle-active': False, 'path': 'owned-url', 'time-pos': 430, 'pid': 12345}[cmd[-1]]
    manager.request = request
    manager.open('cloud:', 'own.mp4', 'owned-url', 430)
    for at in (173, 0):
        manager.open('cloud:', 'own.mp4', 'owned-url', at, seek=True)
        assert ['seek', at, 'absolute+exact'] in commands
    assert not any(cmd[0] == 'loadfile' for cmd in commands)
    manager.open('cloud:', 'own.mp4', 'owned-url', 0)
    assert next(cmd for cmd in commands if cmd[0] == 'loadfile')[-1]['start'] == '0'


def test_focus_helper_is_bounded_and_does_not_load_cocoa_in_server(monkeypatch):
    calls = []
    monkeypatch.setattr(p.subprocess, 'run', lambda args, **kw:
                        calls.append((args, kw)) or subprocess.CompletedProcess(args, 0))
    assert p.activate_player(12345)
    assert calls[0][0][-2] == str(Path(p.__file__).with_name('player_focus.py'))
    assert calls[0][0][-1] == '12345'
    assert calls[0][1]['timeout'] == 5
    assert not p.activate_player(-1)
    assert len(calls) == 1
    def timeout(*a, **kw):
        raise subprocess.TimeoutExpired('focus', 5)
    monkeypatch.setattr(p.subprocess, 'run', timeout)
    assert not p.activate_player(12345)


def test_local_movie_uses_direct_iina_defaults(monkeypatch, tmp_path):
    monkeypatch.setattr(p, 'HOME', tmp_path)
    monkeypatch.setattr(p, 'iina_cli', lambda: Path('test-iina'))
    movie = str(tmp_path / 'Own.mp4')
    calls = []
    monkeypatch.setattr(p.subprocess, 'run', lambda args, **kw: calls.append(args) or subprocess.CompletedProcess([], 0))
    manager = p.PlayerSync(local=True)
    manager.thread = object()
    manager.focus = lambda: None
    manager.connect = lambda: None
    manager.request = lambda cmd: movie
    manager.open(str(tmp_path), 'Own.mp4', movie, 7)
    assert calls[0][-1] == movie
    assert '--mpv-start=7' in calls[0]
    assert '--mpv-resume-playback=no' in calls[0]
    assert not any(arg.startswith(('--mpv-cache', '--mpv-network-', '--mpv-demuxer-')) for arg in calls[0])
