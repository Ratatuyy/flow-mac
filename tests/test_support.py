import json
import sys
from pathlib import Path

import pytest

from flow import cli, services
from flow.config import DEFAULTS, config, save_config
from flow.db import Database
from flow.safety import redacted


def test_fresh_install_is_local_and_existing_destinations_are_preserved(tmp_path):
    assert DEFAULTS['destination'] == str(Path.home() / 'Downloads')
    assert DEFAULTS['watch_root'] == 'gdrive:'
    save_config({'destination': str(tmp_path), 'watch_root': 'drive:Chosen'})
    assert config()['destination'] == str(tmp_path)
    assert config()['watch_root'] == 'drive:Chosen'


def test_share_only_prints_allowlisted_fields(monkeypatch, capsys):
    private = 'private-test-value'
    def doctor(cloud):
        assert not cloud
        return [('rclone', True, private), (private, True, private)]

    monkeypatch.setattr(services, 'doctor', doctor)
    monkeypatch.setattr(services, 'running', lambda name: False)
    db = Database()
    jid = db.add('direct', 'https://example.test/?token=' + private, private, private, config())
    db.update(jid, state='waiting_network', error=private)
    db.add('upload', private, private, private, config())
    db.update(db.add('upload', private, private, private, config()), state=private)
    monkeypatch.setattr(sys, 'argv', ['flow', 'doctor', '--share'])
    cli.main()
    output = capsys.readouterr()
    assert private not in output.out + output.err
    report = json.loads(output.out)
    assert report['tools']['rclone'] and not report['worker_running']
    assert report['queue'] == {'waiting_network': 1, 'queued': 1}
    assert set(report) == {'flow', 'macOS', 'python', 'tools', 'worker_running', 'space_above_reserve', 'queue'}


def test_share_does_not_fall_back_to_full_status(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['flow', 'status', '--json', '--share'])
    with pytest.raises(SystemExit):
        cli.main()
    assert not capsys.readouterr().out


@pytest.mark.parametrize('sample', [
    'Authorization: Bearer private-test-value', 'Bearer private-test-value', 'COOKIE: first=one; token=private-test-value',
    'magnet:?xt=urn:btih:private-test-value', 'HTTPS://example.test/?t=private-test-value',
    'token=private-test-value', '{"client_secret": "private-test-value"}',
])
def test_secrets_are_not_in_worker_error_messages(sample):
    assert 'private-test-value' not in redacted(sample)


@pytest.mark.parametrize("other_home", [False, True])
def test_isolated_profile_cannot_manage_primary_launchd_services(tmp_path, monkeypatch, other_home):
    import importlib.util
    import os
    import pwd
    from flow.safety import FlowError

    # Load the unmocked implementations, but never talk to the host's launchd.
    spec = importlib.util.spec_from_file_location("flow.isolated_services", services.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    user_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setattr(module, "HOME", user_home / "Library/Application Support/Flow")
    assert module.owns_services()
    if other_home:
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setattr(module, "HOME", tmp_path / "Library/Application Support/Flow")
    else:
        monkeypatch.setattr(module, "HOME", tmp_path / "separate")
    monkeypatch.setattr(module.subprocess, "run", lambda *a, **kw: pytest.fail("Real launchctl invoked"))
    monkeypatch.setattr(module, "service_file", lambda *a: pytest.fail("Real launch agent accessed"))
    assert not module.owns_services()
    module.configure_autostart(False)
    for name in ("worker", "watch"):
        assert not module.running(name)
        assert module.stop_service(name) is False
        with pytest.raises(FlowError, match="отдельном профиле"):
            module.install_service(name)
    with pytest.raises(FlowError, match="отдельном профиле"):
        module.ensure_worker()
