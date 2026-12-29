"""Explicit Chrome diagnostics must cover the process that runs downloads."""
import os
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from flow import chrome_access as access, services, youtube_profile
from flow.config import save_config
from flow.safety import FlowError


@pytest.fixture
def probe(monkeypatch, tmp_path):
    folder = tmp_path / "Profile"
    folder.mkdir()
    checks = tmp_path / "checks"
    monkeypatch.setattr(access, "_CHECKS", checks)
    monkeypatch.setattr(access, "_GRANT", tmp_path / "grant")
    monkeypatch.setattr(access, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(access, "_bound", lambda: folder)
    monkeypatch.setattr(services, "owns_services", lambda: True)
    monkeypatch.setattr(services, "running", lambda name: name == "worker")
    monkeypatch.setattr(access, "_choose", lambda *args: pytest.fail("unexpected picker"))
    return checks


@pytest.mark.parametrize("allowed", [True, False])
def test_worker_grant_check_is_private_and_independent_per_request(probe, monkeypatch, allowed):
    monkeypatch.setattr(access, "_readable", lambda folder: allowed)
    assert not access.check_pending()
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = [pool.submit(access.verify_background) for _ in range(2)]
        deadline = time.monotonic() + 4
        while len(list(probe.glob("*.pending"))) < 2 and time.monotonic() < deadline:
            time.sleep(.01)
        assert access.check_pending() and len(list(probe.iterdir())) == 2
        assert all(not p.read_bytes() and not p.stat().st_mode & 0o077 for p in probe.iterdir())
        access.answer_checks()
        for answer in answers:
            if allowed:
                assert answer.result() is None
            else:
                with pytest.raises(FlowError, match="macOS"):
                    answer.result()
    assert not probe.exists()


def test_abandoned_check_never_probes_or_removes_unrelated_files(probe, monkeypatch):
    monkeypatch.setattr(access, "_readable", lambda _: pytest.fail("unexpected access"))
    probe.mkdir()
    stale = probe / ("0" * 24 + ".pending")
    stale.touch()
    os.utime(stale, (1, 1))
    other = probe / "something.pending"
    other.touch()
    alias = probe / ("1" * 24 + ".pending")
    alias.symlink_to(other)
    access.answer_checks()
    assert not stale.exists() and alias.is_symlink() and other.exists()


def test_timeout_does_not_report_a_denied_profile_or_start_a_worker(probe, monkeypatch):
    with pytest.raises(access.QueueUnavailable):
        access.verify_background(timeout=0)
    assert not probe.exists()
    monkeypatch.setattr(services, "running", lambda name: False)
    access.verify_background(timeout=0)
    assert not probe.exists()


def test_explicit_check_cannot_succeed_when_only_the_menu_can_read(monkeypatch, tmp_path):
    save_config({"youtube_chrome_flow": True})
    monkeypatch.setattr(youtube_profile, "tool", lambda _: "yt-dlp")
    monkeypatch.setattr(youtube_profile, "profile", lambda: tmp_path)
    monkeypatch.setattr(youtube_profile, "subprocess", SimpleNamespace(
        run=lambda *a, **kw: pytest.fail("unexpected network request"), DEVNULL=-3, SubprocessError=RuntimeError))
    for error, pattern in ((FlowError(access.blocked_message()), "профилю Chrome"),
                           (access.QueueUnavailable("test timeout"), "test timeout")):
        def fail(exc=error):
            raise exc
        monkeypatch.setattr(access, "verify_background", fail)
        with pytest.raises(FlowError, match=pattern):
            youtube_profile.check_access(expected="chrome")
    save_config({"youtube_chrome_flow": False})
    with pytest.raises(FlowError, match="изменился"):
        youtube_profile.check_access(expected="chrome")
