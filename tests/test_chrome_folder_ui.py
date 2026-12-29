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


async def test_only_current_folder_error_can_offer_the_picker_in_queue(app, tmp_path, monkeypatch):
    from flow.db import Database

    save_config({"youtube_chrome_flow": True})
    db = Database()
    job = db.add("video", "https://youtu.be/example_123", "Test", str(tmp_path), {})
    db.update(job, state="error", error=chrome_access.blocked_message())
    calls = []
    monkeypatch.setattr(chrome_access, "request", lambda: calls.append(True) or "Cancelled")
    async with app.run_test(size=(140, 45)) as pilot:
        assert app.apply(dict(op="tab", value="queue"))
        await pilot.pause()
        app.refresh_queue()
        view = app.view()
        req = dict(op="tab", value="settings", id="youtube-folder:example_123",
                   revision=view["revision"], screen=view["screen"])
        assert not app.apply(req | {"id": "youtube-folder:untrusted01"})
        assert not app.apply(req | {"id": "youtube-login:example_123"})
        assert not app.apply(req | {"revision": "old"})
        assert not calls and app.apply(req)
        async with asyncio.timeout(6):
            while fields(app).get("youtube-session-note", {}).get("text") != "Cancelled":
                await pilot.pause(.04)
        assert calls == [True] and db.get(job)["state"] == "error"


async def test_terminal_youtube_folder_action_does_not_open_signin(app, monkeypatch):
    from flow.source_issues import explain
    from flow.ui import FlowApp
    from flow.youtube_view import YouTubeView

    save_config({"youtube_chrome_flow": True})
    terminal = FlowApp()
    calls = []
    monkeypatch.setattr(chrome_access, "request", lambda: calls.append(True) or "Cancelled")
    async with terminal.run_test(size=(140, 45)) as pilot:
        terminal.query_one("#tabs").active = "youtube"
        await pilot.pause()
        view = terminal.query_one(YouTubeView)
        problem = explain(chrome_access.blocked_message(), "https://youtu.be/example_123")
        view.set_note(problem["title"], problem)
        action = view.query_one("#yt-youtube-login")
        view.refresh_controls()
        assert action.display and "Разрешить" in str(action.label)
        view.set_note()
        assert not action.display and not calls
        view.set_note(problem["title"], problem)
        action.press()
        async with asyncio.timeout(6):
            while not calls:
                await pilot.pause(.04)
        assert terminal.query_one("#tabs").active == "settings" and calls == [True]
