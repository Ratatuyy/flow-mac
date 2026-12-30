"""Consent for using a signed-in Chrome profile on the first request."""
import asyncio
from types import SimpleNamespace

import pytest

from flow import setup_view, youtube_profile
from flow.config import config, save_config
from flow.db import Database
from flow.menu_ui import Workspace
from flow.settings_view import Preferences


def test_existing_profile_stays_guest_first_and_disabling_revokes_priority():
    old = config()
    del old["youtube_chrome_first"]
    old["youtube_chrome_flow"] = True
    Database().set_setting("config", old)
    assert config()["youtube_chrome_first"] is False
    with pytest.raises(ValueError):
        save_config({"youtube_chrome_first": "yes"})
    save_config({"youtube_chrome_first": True})
    save_config({"youtube_chrome_flow": False, "youtube_safari": True})
    assert not config()["youtube_chrome_first"]
    with pytest.raises(ValueError):
        save_config({"youtube_chrome_first": True})
    save_config({"youtube_chrome_flow": True, "youtube_safari": False})
    assert not config()["youtube_chrome_first"]


@pytest.mark.asyncio
async def test_login_priority_is_visible_reversible_and_requires_save(monkeypatch):
    save_config({"check_updates": False, "youtube_safari": True})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.capacity.mounted_volumes", lambda: [])
    monkeypatch.setattr(youtube_profile, "chrome", lambda: "Chrome.app")
    monkeypatch.setattr(youtube_profile, "open_signin", lambda **kw: None)
    app = Workspace()

    def fields():
        return {item["key"]: item for item in app.view()["fields"]}

    async with app.run_test(size=(140, 45)) as pilot:
        assert app.apply(dict(op="tab", value="settings", id="tools"))
        async with asyncio.timeout(5):
            while "youtube-login" not in fields():
                await pilot.pause(.02)
        key = "setting-youtube_chrome_first"
        assert key not in fields()
        prefs = app.query_one(Preferences)
        prefs.open_youtube()
        await pilot.pause()
        assert fields()[key]["on"] and fields()["youtube-check"]["disabled"]
        assert not config()["youtube_chrome_first"]
        app.save_settings()
        await pilot.pause()
        assert config()["youtube_chrome_first"] and not config()["youtube_safari"]
        prefs.query_one("#" + key).value = False
        await pilot.pause()
        app.save_settings()
        await pilot.pause()
        assert config()["youtube_chrome_flow"] and not config()["youtube_chrome_first"]
        prefs.open_youtube(change_account=True)
        await pilot.pause()
        assert not fields()[key]["on"]
        prefs.open_youtube()
        await pilot.pause()
        assert not fields()[key]["on"] and not prefs.youtube_unsaved()
        prefs.query_one("#setting-youtube_safari").value = True
        await pilot.pause()
        assert key not in fields() and not prefs.query_one("#" + key).value


@pytest.mark.parametrize(("visible", "selected"), [(False, True), (True, False), (True, True)])
def test_setup_uses_priority_only_after_visible_consent(visible, selected):
    cfg = config()
    choice = SimpleNamespace(value=selected, display=visible)
    wizard = SimpleNamespace(cfg=cfg, drive="", folder=cfg["destination"], tools={},
                             query_one=lambda *args: choice, dismiss=lambda values: None)
    setup_view.QuickSetup.finish(wizard)
    assert config()["youtube_chrome_first"] is (visible and selected)
    assert config()["youtube_chrome_flow"] is (visible and selected)


@pytest.mark.asyncio
async def test_settings_switch_reopen_and_return_in_dedicated_profiles(monkeypatch, tmp_path):
    from flow import youtube_history

    save_config({"check_updates": False, "youtube_chrome_flow": True, "youtube_chrome_first": True})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.capacity.mounted_volumes", lambda: [])
    monkeypatch.setattr(youtube_profile, "HOME", tmp_path)
    monkeypatch.setattr(youtube_profile, "chrome", lambda: "Chrome.app")
    root = tmp_path.resolve() / "Chrome"
    monkeypatch.setattr(youtube_profile, "_chrome_root", lambda: root)
    launches = []

    def launch(app, folder, url):
        assert folder.parent == root and url == youtube_profile.SIGNIN_URL
        folder.mkdir(exist_ok=True, parents=True)
        (folder / "Cookies").touch()
        launches.append(folder)

    monkeypatch.setattr(youtube_profile, "_launch", launch)
    youtube_profile.open_signin()
    link = youtube_history.link("example_123")
    stamp = youtube_history.binding(link)
    app = Workspace()

    def fields():
        return {item["key"]: item for item in app.view()["fields"]}

    async with app.run_test(size=(140, 45)) as pilot:
        assert app.apply(dict(op="tab", value="settings", id="tools"))
        async with asyncio.timeout(6):
            while "youtube-account" not in fields():
                await pilot.pause(.02)
        assert "youtube-previous" not in fields()
        prefs = app.query_one(Preferences)
        for name in ("youtube-account", "youtube-login", "youtube-previous"):
            prefs.query_one("#" + name).press()
            await pilot.pause()
            assert name != "youtube-account" or "youtube-previous" in fields()
        original, other, reopened, restored = launches
        assert original != other == reopened and original == restored == youtube_profile.profile()
        assert youtube_history.binding(link) != stamp
        assert not prefs.youtube_unsaved()
