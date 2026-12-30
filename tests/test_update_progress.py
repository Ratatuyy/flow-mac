"""Exercise the update bar with a synthetic checkout and the real menu protocol."""
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from flow import __version__, handoff, installation, menubar
from flow.config import save_config
from flow.menu_ui import Workspace
from flow.update_view import InstallDialog


@pytest.mark.parametrize("menu", [False, True])
def test_verified_source_progress_matches_completed_work(tmp_path, monkeypatch, menu):
    base = tmp_path / "support"
    monkeypatch.setattr(installation, "location", lambda: (base, tmp_path / "flow"))
    monkeypatch.setattr(installation, "sys", SimpleNamespace(platform="darwin", executable=sys.executable))
    monkeypatch.setattr(menubar, "running", lambda **kw: menu)
    calls, samples = [], []

    def run(args, **kwargs):
        if "venv" in args:
            launcher = Path(args[-1]) / "bin/flow"
            assert launcher.is_relative_to(base)
            launcher.parent.mkdir()
            launcher.touch()
        calls.append(args)

    monkeypatch.setattr(installation, "subprocess", SimpleNamespace(
        run=run, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError))
    report = handoff.Progress(lambda *_: pytest.fail("unexpected wait"), threading.Event(),
                              measured=lambda text, fraction: samples.append((len(calls), fraction, text)))
    installation.install(Path.cwd(), expected=__version__, report=report)
    expected = [(0, .2), (1, .4)]
    if menu:
        expected.append((2, .6))
    expected.extend([(2 + int(menu), .8), (5 + int(menu), 1)])
    assert [(count, fraction) for count, fraction, _ in samples] == expected
    assert all("%" not in text for _, _, text in samples)


async def test_update_keeps_measured_fill_through_verification_and_restart(monkeypatch):
    save_config({"check_updates": False})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.capacity.mounted_volumes", lambda: [])
    monkeypatch.setattr(InstallDialog, "execute", lambda self: None)
    app = Workspace()
    async with app.run_test(size=(140, 45)):
        dialog = InstallDialog("v9.0.0", start=True)
        await app.push_screen(dialog)

        def step():
            return next(f for f in app.view()["fields"] if f["key"] == "install-progress")

        assert step()["progress"] == -1
        dialog.show_progress("Flow 9.0.0 · 0%", False)
        assert step()["progress"] == 0
        dialog.show_progress("Flow 9.0.0 · 47%", False)
        assert step()["progress"] == .47 and step()["facts"]["stage"] == "download"
        # The whole download can finish between two polls of the menu.
        dialog.show_progress("Flow 9.0.0 · 100%", False)
        dialog.show_progress("Checking the app…", False)
        assert step()["progress"] == 1 and step()["text"] == "Checking the app…"
        assert not step().get("facts")
        dialog.show_progress("Finishing a transfer…", True)
        assert "progress" not in step()
        dialog.show_progress("Restarting Flow…", False, 1)
        assert step()["progress"] == 1 and not step().get("facts")
        dialog.dismiss()
        second = InstallDialog("v10.0.0", start=True)
        await app.push_screen(second)
        assert step()["progress"] == -1
        second.show_progress("Installing dependencies…", False, .4)
        assert step()["progress"] == .4 and not step().get("facts")
