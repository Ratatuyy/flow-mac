import asyncio
import subprocess
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest
from textual.widgets import Button, Checkbox, Static

from flow import chrome_access, setup_view, youtube_profile
from flow.config import config, save_config
from flow.menu_ui import Workspace
from flow.safety import FlowError
from flow.ui import FlowApp
from flow.youtube_profile import check_access


@pytest.fixture
def access(monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(setup_view, "mounted_volumes", lambda: [])
    monkeypatch.setattr(setup_view, "drive_names", lambda: [])
    monkeypatch.setattr(setup_view, "check_tools", lambda: dict.fromkeys(["brew", *setup_view.PACKAGES], "ok"))
    calls = Mock()
    monkeypatch.setattr(youtube_profile, "chrome", lambda: "Chrome.app")
    monkeypatch.setattr(youtube_profile, "open_signin", calls.open)
    monkeypatch.setattr(youtube_profile, "check_access", calls.check)
    monkeypatch.setattr(chrome_access, "offered", lambda: True)
    monkeypatch.setattr(chrome_access, "request", calls.folder)
    return calls


async def setup_screen(app, pilot):
    app.open_setup()
    async with asyncio.timeout(6):
        while (not isinstance(app.screen, setup_view.QuickSetup) or
               not app.screen.tools or app.screen.checking):
            await pilot.pause(.03)
    return app.screen


async def press(setup, pilot, action):
    button = setup.query_one("#setup-youtube-" + action, Button)
    assert button.display and not button.disabled
    setup.click_action(Button.Pressed(button))
    async with asyncio.timeout(5):
        while setup.youtube_busy:
            await pilot.pause(.03)
    return str(setup.query_one("#setup-youtube-result", Static).render())


async def test_welcome_save_and_check_requires_separate_consent(access):
    save_config({"youtube_safari": True})
    app = FlowApp()
    async with app.run_test(size=(100, 38)) as pilot:
        setup = await setup_screen(app, pilot)
        check = setup.query_one("#setup-youtube-check", Button)
        assert not check.display and not access.mock_calls
        await press(setup, pilot, "login")
        access.open.assert_called_once_with()
        setup.start_youtube_check(False)
        assert not check.display and config()["youtube_safari"]
        setup.query_one("#setup-youtube-use", Checkbox).value = True
        await pilot.pause()
        assert "Сохранить" in str(check.label) and config()["youtube_safari"]
        access.check.assert_not_called()
        setup.tools["yt-dlp"] = "missing"
        assert "yt-dlp" in await press(setup, pilot, "check")
        assert config()["youtube_safari"]
        access.check.assert_not_called()
        setup.tools["yt-dlp"] = "ok"
        access.check.return_value = "Тестовый ролик доступен без входа."
        result = await press(setup, pilot, "check")
        assert "без входа" in result and "повторите проверку" in result and "✓" not in result
        access.check.assert_called_once_with(expected="chrome", progress=ANY)
        assert setup.query_one("#setup-youtube-result").check_state == "unconfirmed"
        assert config()["youtube_chrome_flow"] and config()["youtube_chrome_first"] and not config()["youtube_safari"]
        assert "Сохранить" not in str(check.label)
        assert not setup.query_one("#setup-youtube-folder").display
        access.folder.assert_not_called()
        setup.action_skip()
        await pilot.pause()
        assert app.screen.query_one("#setting-youtube_chrome_flow").value
        assert not app.screen.query_one("#setting-youtube_safari").value


async def test_welcome_folder_picker_only_after_denial_and_user_action(access):
    save_config({"youtube_chrome_flow": True, "youtube_chrome_first": False, "check_updates": False})
    app = Workspace()
    async with app.run_test(size=(100, 38)) as pilot:
        def fields():
            return {f["key"]: f for f in app.view()["fields"]}

        setup = await setup_screen(app, pilot)
        setup.query_one("#setup-youtube").collapsed = False
        await pilot.pause()
        folder = setup.query_one("#setup-youtube-folder")
        assert not folder.display
        setup.start_youtube_check(True)
        access.folder.assert_not_called()
        access.check.side_effect = FlowError(chrome_access.blocked_message())
        result = await press(setup, pilot, "check")
        assert "Flow YouTube-" in result and "Полный доступ" not in result and folder.display
        assert fields()["setup-youtube-result"]["text"] == result
        assert not fields()["setup-youtube-folder"]["disabled"]
        access.folder.assert_not_called()
        access.folder.return_value = "Выбор отменён. Доступ не изменён."
        assert "отменён" in await press(setup, pilot, "folder")
        access.folder.assert_called_once_with()
        access.check.assert_called_once_with(expected="chrome", progress=ANY)
        assert folder.display
        access.folder.return_value = "Flow видит папку Chrome. Нажмите «Проверить доступ к YouTube» или повторите загрузку."
        assert "Проверить доступ" in await press(setup, pilot, "folder")
        assert "setup-youtube-folder" not in fields()
        assert not fields()["setup-youtube-check"]["disabled"]
        access.check.assert_called_once_with(expected="chrome", progress=ANY)
        access.check.side_effect = None
        access.check.return_value = "Данные входа из Chrome найдены. YouTube вернул сведения о ролике."
        assert "из Chrome найдены" in await press(setup, pilot, "check")
        assert setup.query_one("#setup-youtube-result").check_state == "success"
        assert not folder.display and not config()["youtube_chrome_first"]
        access.open.assert_not_called()


async def test_welcome_worker_denial_and_concurrent_browser_change(access, monkeypatch, tmp_path):
    save_config({"youtube_chrome_flow": True, "check_updates": False})
    access.check.side_effect = check_access
    blocked = Mock(side_effect=FlowError(chrome_access.blocked_message()))
    run = Mock(side_effect=AssertionError("no request before permission"))
    monkeypatch.setattr(chrome_access, "verify_background", blocked)
    monkeypatch.setattr(youtube_profile, "profile", lambda: tmp_path)
    monkeypatch.setattr(youtube_profile, "tool", lambda name: name)
    monkeypatch.setattr(youtube_profile, "subprocess", SimpleNamespace(
        run=run, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError))
    app = FlowApp()
    async with app.run_test(size=(100, 38)) as pilot:
        setup = await setup_screen(app, pilot)
        setup.query_one("#setup-youtube").collapsed = False
        await pilot.pause()
        assert "Flow YouTube-" in await press(setup, pilot, "check")
        assert setup.query_one("#setup-youtube-folder").display
        save_config({"youtube_chrome_flow": False, "youtube_safari": True})
        await press(setup, pilot, "check")
        assert not setup.query_one("#setup-youtube-folder").display
        assert config()["youtube_safari"]
        blocked.assert_called_once_with()
        run.assert_not_called()
        access.folder.assert_not_called()
