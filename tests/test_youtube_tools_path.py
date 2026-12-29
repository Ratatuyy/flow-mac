"""Test real child environments locally, without a browser or network."""
import os
from types import SimpleNamespace

import pytest

from flow import process


@pytest.mark.parametrize("mode", ["probe", "cancellable", "download"])
def test_finder_child_gets_homebrew_tools_only_for_yt_dlp(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(process, "sys", SimpleNamespace(platform="darwin"))
    original = "/usr/bin:/bin:/usr/sbin:/sbin"
    monkeypatch.setenv("PATH", original)
    monkeypatch.setenv("FLOW_TEST_FLAG", "kept")
    folder = tmp_path / "Tool folder"
    folder.mkdir()
    for name in ("yt-dlp", "rclone"):
        binary = folder / name
        binary.write_text('#!/bin/sh\nprintf "%s\\n" "$PATH" "$FLOW_TEST_FLAG" "$@"\n')
        binary.chmod(0o700)
        args = [str(binary), "--", "one argument"]
        if mode == "download":
            output = process.monitored(args, lambda: None)
        else:
            output = process.run(args, cancel=(lambda: False) if mode == "cancellable" else None)
        expected = original + ":/opt/homebrew/bin:/usr/local/bin" if name == "yt-dlp" else original
        assert output.splitlines() == [expected, "kept", "--", "one argument"]
        assert os.environ["PATH"] == original


def test_preserve_tool_precedence_and_platform(monkeypatch):
    monkeypatch.setattr(process, "sys", SimpleNamespace(platform="darwin"))
    path = "/custom tools:/usr/local/bin:/bin"
    monkeypatch.setenv("PATH", path)
    assert process.yt_dlp_env(["yt-dlp"])["PATH"] == path + ":/opt/homebrew/bin"
    monkeypatch.setenv("PATH", path + ":/opt/homebrew/bin")
    assert process.yt_dlp_env(["yt-dlp"])["PATH"] == os.environ["PATH"]
    monkeypatch.delenv("PATH")
    assert process.yt_dlp_env(["yt-dlp"])["PATH"].startswith(os.defpath)
    assert "PATH" not in os.environ
    monkeypatch.setattr(process, "sys", SimpleNamespace(platform="linux"))
    assert process.yt_dlp_env(["yt-dlp"]) is None
