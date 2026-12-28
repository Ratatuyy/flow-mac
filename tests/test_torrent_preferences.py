"""Torrent settings do not contact a router or check service during tests."""
import sys

import pytest
from textual.widgets import Select, TabbedContent

from flow import cli, torrent
from flow.config import config, save_config
from flow.settings_view import Preferences
from flow.ui import FlowApp
from flow.ui_torrent import TorrentPicker


def test_cli_peer_port_actions_require_explicit_consent(monkeypatch, capsys):
    applied = []
    monkeypatch.setattr(torrent, "apply_peer_mapping", applied.append)
    monkeypatch.setattr(torrent, "check_peer_port", lambda: applied.append("check") or "reachable")

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["flow", *args])
        cli.main()

    enable = ["config", "torrent_port_mapping", "true"]
    for command in [enable, ["torrent-port"], ["torrent-port", "--offline", "--yes"]]:
        with pytest.raises(SystemExit, match="1"):
            run(*command)
        assert "--yes" in capsys.readouterr().err
        assert not config()["torrent_port_mapping"] and not applied
    run(*enable, "--yes")
    run("torrent-port", "--yes")
    run("config", "torrent_port_mapping", "false")
    assert "reachable" in capsys.readouterr().out
    assert applied == [True, "check", False] and not config()["torrent_port_mapping"]


async def test_torrent_limit_custom_and_disclosure(monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    save_config({"torrent_upload_kbps": 73})
    app = FlowApp()
    async with app.run_test(size=(110, 38)) as pilot:
        app.query_one("#tabs", TabbedContent).active = "settings"
        await pilot.pause()
        prefs = app.query_one(Preferences)
        prefs.go("torrents")
        limit = prefs.query_one("#setting-torrent_upload_kbps", Select)
        assert limit.value == "73" and not prefs.values()
        for value, expected in [("73", "до 73 КБ/с"), ("0", "без ограничения скорости")]:
            limit.value = value
            app.save_settings()
            assert config()["torrent_upload_kbps"] == int(value)
            info = {"name": "Sample", "files": [{"name": "sample.bin", "length": 256}]}
            app.push_screen(TorrentPicker(info, "/tmp", launch=True))
            await pilot.pause()
            notice = str(app.screen.query_one("#tp-policy-help").content)
            assert expected in notice and "раздача остановится" in notice
            app.screen.dismiss(None)
            await pilot.pause()
