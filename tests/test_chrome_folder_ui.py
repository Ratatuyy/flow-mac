"""A profile folder grant is a separate, deliberate action in Diagnostics."""
import asyncio
import threading

import pytest

from flow import chrome_access, youtube_profile
from flow.config import config, save_config
from flow.menu_ui import Workspace
from flow.safety import FlowError
from flow.settings_view import Preferences


@pytest.fixture
def app(monkeypatch):
    save_config({"check_updates": False})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.capacity.mounted_volumes", lambda: [])
    monkeypatch.setattr(youtube_profile, "open_signin", lambda **kw: pytest.fail("unexpected sign-in"))
    monkeypatch.setattr(chrome_access, "offered", lambda: True)
    return Workspace()


def fields(app):
    return {item["key"]: item for item in app.view()["fields"]}


async def diagnostics(app, pilot):
    assert app.apply(dict(op="tab", value="settings", id="tools"))
    async with asyncio.timeout(6):
        while "youtube-login" not in fields(app):
            await pilot.pause(.03)
    return app.query_one(Preferences)


@pytest.mark.asyncio
async def test_chrome_folder_needs_saved_selection_and_explicit_press(app, monkeypatch):
    calls = []
    entered, release = threading.Event(), threading.Event()

    def request():
        calls.append(threading.get_ident())
        entered.set()
        release.wait(8)
        return "Cancelled"

    monkeypatch.setattr(chrome_access, "request", request)
    async with app.run_test(size=(140, 45)) as pilot:
        prefs = await diagnostics(app, pilot)
        assert "youtube-folder" not in fields(app)
        prefs.query_one("#setting-youtube_chrome_flow").value = True
        await pilot.pause()
        assert "youtube-folder" not in fields(app)
        app.save_settings()
        await pilot.pause()
        assert "Flow YouTube-" in fields(app)["youtube-folder-note"]["text"]
        assert not calls and not fields(app)["youtube-folder"]["disabled"]
        before = config()
        try:
            prefs.query_one("#youtube-folder").press()
            assert await asyncio.to_thread(entered.wait, 4)
            assert fields(app)["youtube-folder"]["disabled"] and fields(app)["youtube-check"]["disabled"]
            prefs.query_one("#youtube-folder").press()
            assert calls[0] != threading.get_ident()
            prefs.query_one("#setting-youtube_safari").value = True
            await pilot.pause()
            assert "youtube-folder" not in fields(app)
        finally:
            release.set()
        async with asyncio.timeout(5):
            while prefs.chrome_folder_busy:
                await pilot.pause(.03)
        assert len(calls) == 1 and "Cancelled" not in str(fields(app))
        assert config() == before


@pytest.mark.asyncio
async def test_chrome_folder_rechecks_binding_and_reports_only_safe_result(app, monkeypatch):
    save_config({"youtube_chrome_flow": True})
    attempts = []

    def request():
        attempts.append(True)
        if len(attempts) == 1:
            raise OSError("private path")
        raise FlowError("Cancelled")

    monkeypatch.setattr(chrome_access, "request", request)
    async with app.run_test(size=(140, 45)) as pilot:
        prefs = await diagnostics(app, pilot)
        button = prefs.query_one("#youtube-folder")
        monkeypatch.setattr(chrome_access, "offered", lambda: False)
        button.press()
        await pilot.pause()
        assert not attempts and "youtube-folder" not in fields(app)
        monkeypatch.setattr(chrome_access, "offered", lambda: True)
        prefs.go("tools")
        for expected in ["Не удалось открыть доступ", "Cancelled"]:
            button.press()
            async with asyncio.timeout(6):
                while expected not in fields(app).get("youtube-session-note", {}).get("text", ""):
                    await pilot.pause(.04)
            assert "private path" not in str(fields(app))
            assert not button.disabled and not fields(app)["youtube-check"]["disabled"]
        assert len(attempts) == 2
