from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from flow import video_tools as tools
from flow.source_issues import explain


def test_version_check_and_daily_cache(monkeypatch):
    calls = []
    monkeypatch.setattr(tools, "tool", lambda name: "/opt/homebrew/Cellar/" + name + "/bin/" + name)
    monkeypatch.setattr(tools, "local_version", lambda name, path: "2.9.3")
    monkeypatch.setattr(tools, "release", lambda name: (calls.append(name) or "2.10.0", {}))
    assert all(p.can_upgrade for p in tools.inspect())
    tools.inspect()
    assert sorted(calls) == sorted(tools.NAMES)
    tools.inspect(refresh=True)
    assert len(calls) == 6
    assert not tools.Program("deno", "2.10", "2.9", True).outdated
    assert not tools.Program("ffmpeg", "2.9", "3.0", False).can_upgrade


def test_broken_version_service_does_not_block_setup(monkeypatch):
    monkeypatch.setattr(tools, "tool", lambda name: name)
    monkeypatch.setattr(tools, "local_version", lambda *args: "3.0")
    monkeypatch.setattr(tools.httpx, "get", lambda *a, **kw: SimpleNamespace(raise_for_status=lambda: None, json=lambda: {}))
    assert not any(p.can_upgrade for p in tools.inspect(refresh=True))


def test_wrong_digest_never_runs_or_replaces_binary(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "HOME", tmp_path)
    folder = tmp_path / "tools"
    folder.mkdir()
    (folder / "yt-dlp").write_bytes(b"original")
    url = "https://github.com/yt-dlp/yt-dlp/releases/download/2026.01.01/yt-dlp_macos"
    asset = dict(name="yt-dlp_macos", size=4, digest="sha256:bad", browser_download_url=url)
    monkeypatch.setattr(tools, "release", lambda name: ("2026.01.01", dict(assets=[asset])))
    monkeypatch.setattr(tools, "local_version", lambda *a: pytest.fail("ran unverified binary"))

    @contextmanager
    def stream(*a, **kw):
        yield SimpleNamespace(raise_for_status=lambda: None, iter_bytes=lambda: [b"data"])

    monkeypatch.setattr(tools.httpx, "stream", stream)
    with pytest.raises(ValueError, match="digest"):
        tools.install_loader("2026.01.01")
    assert (folder / "yt-dlp").read_bytes() == b"original"


def test_upgrade_limits_packages_and_skips_busy_queue(tmp_path, monkeypatch):
    commands = []
    item = tools.Program("deno", "2.9", "2.10", True)
    monkeypatch.setattr(tools, "HOME", tmp_path)
    monkeypatch.setattr(tools, "check_one", lambda *a: item)
    monkeypatch.setattr(tools, "tool", lambda name: name)
    monkeypatch.setattr(tools.subprocess, "run", lambda cmd, **kw: commands.append(cmd))
    tools.upgrade([item, tools.Program("other", "1.0", "2.0", True)])
    assert commands == [["brew", "upgrade", "--formula", "deno"]]

    def busy(home):
        raise tools.InstallError("busy")

    monkeypatch.setattr(tools, "idle_queue", busy)
    with pytest.raises(tools.InstallError):
        tools.upgrade([item])
    assert len(commands) == 1


def test_solver_error_and_authentication_are_different():
    assert explain("n challenge solving failed")["action"] == "updates"
    assert explain("n challenge solving failed. Sign in to confirm you're not a bot")["action"] == "tools"
