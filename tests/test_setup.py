import json
import subprocess

import pytest
from textual.widgets import Select, Static, Checkbox

from flow import setup_view, capacity
from flow.config import config, save_config
from flow.db import Database
from flow.safety import FlowError
from flow.ui import FlowApp


def test_choose_named_volume_with_spaces_and_skip_disconnected(monkeypatch):
    calls = []
    def run(args, **kw):
        calls.append(args)
        if args[0] == "/sbin/mount":
            out = ("//host/M on /Volumes/Film SSD (smbfs, nodev)\n"
                   "/dev/disk on /Library/Developer/CoreSimulator/Volumes/Test (apfs)\n")
        else:
            out = "//host/Film SSD 1000 500 500 50% /Volumes/Film SSD\n"
        return subprocess.CompletedProcess(args, 0, out)
    monkeypatch.setattr(capacity.subprocess, "run", run)
    assert capacity.mounted_volumes() == ["/Volumes/Film SSD"]
    item = capacity.capacity_snapshot("", "", "/Volumes/Film SSD")
    assert item["storage"] == 500 * 1024
    assert "Film SSD" in capacity.capacity_label(item, 1, 15, 100)
    assert "Storage" not in capacity.capacity_label(capacity.capacity_snapshot("", "", ""), 1, 15, 100)
    assert not capacity.capacity_snapshot("", "", "/Volumes/Other")["storage"]
    assert len([a for a in calls if a[0] == "/bin/df"]) == 1
    with pytest.raises(ValueError):
        save_config({"header_volume": "/Volumes/../private"})


def test_drive_creation_uses_new_name_and_verifies_read(monkeypatch):
    calls = []
    def command(*args, **kwargs):
        calls.append(args)
        if args == ("listremotes",):
            return "work:\n"
        if args[0] == "listremotes":
            return json.dumps([{"name": calls[1][2], "type": "drive"}, {"name": "other", "type": "s3"}])
        return ""
    monkeypatch.setattr(setup_view, "drive_command", command)
    selected = setup_view.connect_drive("")
    assert selected.startswith("flow-")
    assert calls[1][:3] == ("config", "create", selected[:-1]) and "--no-output" in calls[1]
    assert calls[-1][:2] == ("lsf", selected)
    with pytest.raises(FlowError):
        setup_view.connect_drive("other:")


def test_setup_does_not_echo_oauth_output(monkeypatch):
    def fail(*a, **kw):
        assert kw["stderr"] == subprocess.DEVNULL
        raise subprocess.CalledProcessError(1, "rclone", output="secret")
    monkeypatch.setattr(setup_view, "tool", lambda name: name)
    monkeypatch.setattr(setup_view.subprocess, "run", fail)
    with pytest.raises(FlowError) as error:
        setup_view.drive_names()
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("size", [(64, 22), (108, 39)])
async def test_first_run_local_then_reopen_and_connect(monkeypatch, tmp_path, size):
    db = Database()
    with db.connect() as conn:
        conn.execute("DELETE FROM settings")
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(FlowApp, "start_worker", lambda self: None)
    monkeypatch.setattr(setup_view, "drive_names", lambda: ["personal:"])
    monkeypatch.setattr(setup_view, "connect_drive", lambda name: name)
    monkeypatch.setattr(setup_view, "mounted_volumes", lambda: ["/Volumes/Portable"])
    monkeypatch.setattr(setup_view, "choose_folder", lambda start: str(tmp_path))
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        await pilot.pause(.25)
        setup = app.screen
        assert isinstance(setup, setup_view.QuickSetup)
        assert setup.query_one("#setup-next").region.bottom <= size[1]
        setup.query_one("#setup-folder").press()
        await pilot.pause(.2)
        setup.query_one("#setup-volume", Select).value = "/Volumes/Portable"
        for _ in range(3):
            assert await pilot.click("#setup-next")
            await pilot.pause(.15)
        assert config()["destination"] == str(tmp_path)
        assert config()["header_volume"] == "/Volumes/Portable"
        assert not setup_view.first_run()
        app.query_one("#setup-open").press()
        await pilot.pause(.2)
        await pilot.click("#setup-next")
        await pilot.pause(.15)
        app.screen.query_one("#setup-verify").press()
        await pilot.pause(.2)
        assert app.screen.drive == "personal:"
        await pilot.click("#setup-next")
        await pilot.pause(.15)
        await pilot.click("#setup-next")
        await pilot.pause()
        assert config()["watch_root"] == "personal:"
        assert config()["destination"] == str(tmp_path)


async def test_new_user_can_skip_without_changing_existing_choices(monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(setup_view, "drive_names", lambda: [])
    save_config({"watch_root": "own:Films"})
    assert not setup_view.first_run()
    app = FlowApp()
    async with app.run_test(size=(100, 40)) as pilot:
        assert app.check_action("add", ())
        app.open_setup()
        await pilot.pause(.2)
        assert not app.check_action("add", ())
        await pilot.press("escape")
        await pilot.pause()
        assert config()["watch_root"] == "own:Films"
        for source in ("torrent", "upload", "cloud", "link"):
            app.query_one("#source-kind", Select).value = source
            await pilot.pause()
            assert app.variant_options()["video_variants"] is None
            assert "сжатие выключено" in str(app.query_one("#version-plan", Static).content)
            assert app.query_one("#variant-dest-original", Checkbox).value
