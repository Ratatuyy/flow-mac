"""The Chrome invitation is a visible, optional, one-time upgrade step."""
import asyncio
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest
from textual.widgets import Button, Checkbox, Static

from flow import chrome_access, desktop, installation, mac_agent, menubar, services, setup_view, youtube_profile
from flow.config import config, save_config
from flow.db import Database
from flow.menu_ui import Workspace
from flow.safety import FlowError
from flow.ui import FlowApp


@pytest.fixture
def access(monkeypatch):
    save_config({"check_updates": False, "youtube_safari": True})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr(menubar, "start_if_enabled", lambda: None)
    monkeypatch.setattr(setup_view, "mounted_volumes", lambda: [])
    monkeypatch.setattr(setup_view, "drive_names", lambda: [])
    monkeypatch.setattr(setup_view, "check_tools", lambda: dict.fromkeys(["brew", *setup_view.PACKAGES], "ok"))
    monkeypatch.setattr(setup_view, "tool", lambda name: name)
    calls = Mock()
    monkeypatch.setattr(youtube_profile, "chrome", lambda: "Chrome.app")
    monkeypatch.setattr(youtube_profile, "open_signin", calls.open)
    monkeypatch.setattr(youtube_profile, "check_access", calls.check)
    monkeypatch.setattr(chrome_access, "offered", lambda: True)
    monkeypatch.setattr(chrome_access, "request", calls.folder)
    return calls


def test_replacing_dmg_requests_once_and_cannot_fail_the_update(tmp_path, monkeypatch, access):
    # As in the previous release's swap, the old marker remains until the
    # newly launched version successfully registers the same application path.
    app, launcher, marker = tmp_path / "Flow.app", tmp_path / "flow", tmp_path / "desktop-version"
    marker.write_text("1.37.0\n")
    launcher.symlink_to(app / mac_agent.MAIN)
    monkeypatch.setattr(desktop, "application", lambda: app)
    monkeypatch.setattr(desktop, "recognized", lambda path: path == app / mac_agent.MAIN)
    monkeypatch.setattr("flow.recovery.startup", lambda **kwargs: True)
    monkeypatch.setattr(installation, "location", lambda: (tmp_path, launcher))
    monkeypatch.setattr(installation, "sys", SimpleNamespace(platform="darwin", prefix=str(tmp_path)))
    monkeypatch.setattr(services, "running", lambda name: False)
    monkeypatch.setattr(services, "service_info", lambda name: None)
    for call in ("flow.shell.enable", "flow.skip_install.offer", "flow.mac_agent.verify",
                 "flow.mac_agent.prepare", "flow.mac_agent.link_application", "flow.menubar.allow_launch"):
        monkeypatch.setattr(call, lambda *args: None)
    monkeypatch.setattr(mac_agent, "installed_bundle", lambda **kwargs: app)
    monkeypatch.setattr(menubar, "HOME", tmp_path)
    monkeypatch.setattr(menubar, "enabled", lambda: True)
    monkeypatch.setattr(menubar, "should_run", lambda: True)
    monkeypatch.setattr(menubar, "running", lambda **kwargs: True)
    shown = []

    def present():
        directory = tmp_path / "menu-actions"
        request = directory / "setup"
        shown.append(request.is_file())
        request.unlink(missing_ok=True)
        (directory / "present").unlink()

    monkeypatch.setattr(menubar, "start_if_enabled", present)
    desktop.profile_install()
    assert shown == [True] and setup_view.youtube_welcome_pending()
    assert setup_view.claim_youtube_welcome() and not setup_view.claim_youtube_welcome()
    marker.write_text("1.37.0\n")
    desktop.profile_install()
    assert shown == [True, False] and not setup_view.youtube_welcome_pending()
    monkeypatch.setattr(setup_view, "register_youtube_welcome", Mock(side_effect=RuntimeError("unavailable")))
    marker.write_text("1.37.0\n")
    desktop.profile_install()
    assert marker.read_text().strip() == installation.__version__ and launcher.resolve() == app / mac_agent.MAIN
    assert not access.mock_calls


@pytest.mark.parametrize("updating", [True, False])
def test_clean_profile_only_sees_standard_setup_even_after_later_updates(updating):
    db = Database()
    with db.connect() as conn:
        conn.execute("DELETE FROM settings")
    setup_view.register_youtube_welcome(updating=updating)
    assert setup_view.first_run()
    db.set_setting("setup_done", True)
    setup_view.register_youtube_welcome(updating=True)
    assert not setup_view.first_run() and not setup_view.claim_youtube_welcome()


async def ready_dialog(app, pilot, kind=setup_view.YouTubeSetup):
    # Textual pops the previous screen before scheduling the next one.
    # A single idle frame between the two is not a completed transition.
    async with asyncio.timeout(10):
        while not isinstance(app.screen, kind) or not app.screen.is_mounted:
            await pilot.pause(.05)
        dialog = app.screen
        if isinstance(dialog, setup_view.QuickSetup):
            while dialog.checking or not dialog.tools:
                await pilot.pause(.05)
    return dialog


async def test_prewarm_and_dismiss_never_change_profile_or_repeat(access):
    setup_view.register_youtube_welcome(updating=True)
    app = Workspace()
    app.prewarmed, app.visible_panel = True, False
    async with app.run_test(size=(100, 38)) as pilot:
        assert not app.view()["modal"] and setup_view.youtube_welcome_pending()
        app.apply({"op": "visible", "value": True})
        await ready_dialog(app, pilot)
        assert app.view()["modal"] == "YouTubeSetup" and not setup_view.youtube_welcome_pending()
        assert app.apply({"op": "tab", "value": "new"})
        assert not access.mock_calls
        view = app.view()
        fields = {item["key"]: item for item in view["fields"]}
        assert {"setup-youtube-help", "setup-youtube-login", "close"} <= fields.keys()
        assert fields["close"]["style"] == "default"
        assert "setup-youtube-check" not in fields and "setup-youtube-folder" not in fields
        assert app.apply({"op": "press", "id": fields["close"]["id"],
                          "screen": view["screen"], "revision": view["revision"]})
        await pilot.pause()
        assert not app.view()["modal"]
        app.apply({"op": "visible", "value": False})
        app.apply({"op": "visible", "value": True})
        await pilot.pause()
        assert not app.view()["modal"]
    setup_view.register_youtube_welcome(updating=True)
    terminal = FlowApp()
    async with terminal.run_test(size=(100, 38)) as pilot:
        await pilot.pause()
        assert len(terminal.screen_stack) == 1 and config()["youtube_safari"]
    assert not access.mock_calls


async def press(screen, pilot, key):
    button = screen.query_one("#setup-youtube-" + key, Button)
    assert button.display and not button.disabled
    button.press()
    await pilot.pause()
    async with asyncio.timeout(5):
        while screen.youtube_busy:
            await pilot.pause(.03)
    return str(screen.query_one("#setup-youtube-result", Static).render())


async def test_terminal_install_sign_in_save_and_check_with_explicit_consent(access, monkeypatch):
    setup_view.register_youtube_welcome(updating=True)
    monkeypatch.setattr(youtube_profile, "chrome", lambda: None)
    app = FlowApp()
    async with app.run_test(size=(100, 38)) as pilot:
        setup = await ready_dialog(app, pilot)
        use = setup.query_one("#setup-youtube-use", Checkbox)
        assert "Скачать" in str(setup.query_one("#setup-youtube-login", Button).label)
        assert "Установите Chrome" in await press(setup, pilot, "login")
        assert not use.display and not config()["youtube_chrome_flow"]
        monkeypatch.setattr(youtube_profile, "chrome", lambda: "Chrome.app")
        await press(setup, pilot, "login")
        assert use.display and not use.value and not setup.query_one("#setup-youtube-check").display
        use.value = True
        await pilot.pause()
        assert config()["youtube_safari"] and not access.check.called
        access.check.return_value = "Ролик доступен, но вход в аккаунт не подтверждён."
        assert "повторите проверку" in await press(setup, pilot, "check")
        access.check.assert_called_once_with(expected="chrome", progress=ANY)
        assert setup.query_one("#setup-youtube-result").check_state == "unconfirmed"
        assert config()["youtube_chrome_flow"] and config()["youtube_chrome_first"]
        assert not config()["youtube_safari"]
        assert not setup.query_one("#setup-youtube-folder").display
        await press(setup, pilot, "account")
        access.open.assert_called_with(change_account=True)
        assert not setup.query_one("#setup-youtube-result").check_state
        assert "Выберите аккаунт Google" in str(setup.query_one("#setup-youtube-intro").render())
        await pilot.press("escape")
        await pilot.pause()
        assert len(app.screen_stack) == 1 and app.query_one("#setting-youtube_chrome_first").value


async def test_already_connected_preserves_preference_and_explicit_folder_recovery(access):
    save_config({"youtube_chrome_flow": True, "youtube_safari": False, "youtube_chrome_first": False})
    setup_view.register_youtube_welcome(updating=True)
    app = Workspace()
    async with app.run_test(size=(100, 38)) as pilot:
        setup = await ready_dialog(app, pilot)
        keys = [field["key"] for field in app.view()["fields"]]
        assert keys.index("setup-youtube-check") < keys.index("setup-youtube-login") < keys.index("setup-youtube-account")
        assert not setup.query_one("#setup-youtube-folder").display
        access.check.side_effect = FlowError(chrome_access.blocked_message())
        assert "Flow YouTube" in await press(setup, pilot, "check")
        assert setup.query_one("#setup-youtube-result").check_state == "error"
        assert not access.folder.called and not config()["youtube_chrome_first"]
        access.folder.return_value = "Выбор отменён. Доступ не изменён."
        await press(setup, pilot, "folder")
        access.folder.assert_called_once_with()
        assert setup.query_one("#setup-youtube-folder").display
        setup.query_one("#setup-youtube-use", Checkbox).value = True
        await pilot.pause()
        assert not config()["youtube_chrome_first"]
        access.check.side_effect = OSError("/private/example")
        assert "private" not in await press(setup, pilot, "check")
        assert config()["youtube_chrome_first"] and not setup.query_one("#setup-youtube-folder").display
        access.open.assert_not_called()


async def test_missing_downloader_opens_standard_quick_setup_without_overwriting_profile(access, monkeypatch):
    setup_view.register_youtube_welcome(updating=True)
    monkeypatch.setattr(setup_view, "tool", Mock(side_effect=RuntimeError()))
    app = Workspace()
    async with app.run_test(size=(100, 38)) as pilot:
        setup = await ready_dialog(app, pilot)
        await press(setup, pilot, "login")
        setup.query_one("#setup-youtube-use", Checkbox).value = True
        await pilot.pause()
        assert "yt-dlp" in await press(setup, pilot, "check")
        assert config()["youtube_safari"] and not access.check.called
        setup.query_one("#setup-youtube-tools", Button).press()
        wizard = await ready_dialog(app, pilot, setup_view.QuickSetup)
        assert wizard.step == 0 and "yt-dlp" in wizard.tools
        assert app.view()["modal"] == "QuickSetup" and not setup_view.youtube_welcome_pending()
        assert config()["youtube_safari"] and not config()["youtube_chrome_flow"]


async def test_clean_install_first_link_after_finishing_and_relaunch(access, monkeypatch, tmp_path):
    """Real setup and request selection. Chrome, Google and storage are fixtures."""
    from flow.process import video_request, video_session

    with Database().connect() as conn:
        conn.execute("DELETE FROM settings")
    monkeypatch.setattr(desktop, "frozen", lambda: True)
    monkeypatch.setattr("flow.skip_install.offer", lambda: None)
    monkeypatch.setattr(youtube_profile, "HOME", tmp_path / "app")
    monkeypatch.setattr(youtube_profile, "_chrome_root", lambda: tmp_path / "browser")
    setup_view.register_youtube_welcome(updating=False)
    assert setup_view.first_run()
    app = Workspace()
    async with app.run_test(size=(128, 46)) as pilot:
        wizard = await ready_dialog(app, pilot, setup_view.QuickSetup)
        await press(wizard, pilot, "login")
        folder = youtube_profile.profile(create=True)
        folder.mkdir(parents=True)
        (folder / "Cookies").touch()
        wizard.query_one("#setup-youtube-use", Checkbox).value = True
        await pilot.pause()
        access.check.return_value = "Данные входа из Chrome найдены. YouTube вернул сведения о ролике."
        assert "Chrome" in await press(wizard, pilot, "check")
        for _ in range(4):
            wizard.query_one("#setup-next", Button).press()
            await pilot.pause()
        assert len(app.screen_stack) == 1 and Database().setting("setup_done")
    setup_view.register_youtube_welcome(updating=True)
    reopened = Workspace()
    async with reopened.run_test(size=(128, 46)) as pilot:
        await pilot.pause()
        assert not reopened.view()["modal"] and not setup_view.youtube_welcome_pending()
        for video in ("example_123", "another_123"):
            with video_session():
                args = video_request("https://youtu.be/" + video, {}, lambda options: options)
                assert "chrome:" + str(folder) in args
        access.check.assert_called_once_with(expected="chrome", progress=ANY)
        access.open.assert_called_once_with()
        access.folder.assert_not_called()


async def test_late_welcome_callback_does_not_steal_focus_or_touch_a_closed_form(access):
    app = Workspace()
    async with app.run_test(size=(110, 44)) as pilot:
        assert app.apply({"op": "tab", "value": "queue"})
        await pilot.pause()
        app.show_welcome = True
        app.setup_finished(None)
        assert not app.show_welcome and app.view()["page"] == "queue"
        assert not app.query_one("#sources").has_focus
        await app.query_one("#sources").remove()
        app.show_welcome = True
        app.setup_finished(None)
    app.setup_finished({})
