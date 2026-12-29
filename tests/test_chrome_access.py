"""Private macOS folder consent. Never drive an actual system picker."""
from contextlib import contextmanager
import stat
import sys

import pytest

from flow import chrome_access as access, config, mac_agent, youtube_profile
from flow.safety import FlowError


@pytest.fixture
def bound(monkeypatch, tmp_path):
    folder = tmp_path.resolve() / "Synthetic profile"
    folder.mkdir()
    grant = tmp_path / "test.bookmark"
    monkeypatch.setattr(access, "_GRANT", grant)
    monkeypatch.setattr(access, "_bound", lambda: folder)
    monkeypatch.setattr(mac_agent, "installed_bundle", lambda: tmp_path)
    return folder


def test_only_exact_explicit_selection_can_change_private_grant(bound, monkeypatch):
    access._save(b"old")
    for choice, rc in ((None, 2), ((bound.parent, b"other"), 3), ((bound, b""), 3)):
        monkeypatch.setattr(access, "_choose", lambda _, selection=choice: selection)
        assert access.helper(choose=True) == rc
        assert access._load() == b"old"

    @contextmanager
    def accept(folder, data):
        assert (folder, data) == (bound, b"new")
        yield
    monkeypatch.setattr(access, "_resolve", accept)
    monkeypatch.setattr(access, "_choose", lambda _: (bound, b"new"))
    assert access.helper(choose=True) == 0
    assert access._load() == b"new"
    assert stat.S_IMODE(access._GRANT.stat().st_mode) == 0o600
    config.save_config({"youtube_chrome_flow": False})
    assert not access._GRANT.exists()


def test_nested_scopes_hold_independent_access_and_close_on_failure(bound, monkeypatch):
    monkeypatch.setattr(access.sys, "platform", "darwin")
    access._save(b"test")
    refs = []

    @contextmanager
    def scope(folder, data):
        assert data == b"test"
        refs.append(folder)
        try:
            yield
        finally:
            refs.pop()

    monkeypatch.setattr(access, "_resolve", scope)
    monkeypatch.setattr(access, "_readable", lambda p: p in refs)
    with access.read_access(bound):
        with pytest.raises(OSError, match="stream"):
            with access.read_access(bound):
                assert refs == [bound, bound]
                raise OSError("stream")
        assert refs == [bound]
    assert not refs


def test_missing_moved_and_insecure_bookmarks_do_not_authorize_other_folders(bound, monkeypatch):
    monkeypatch.setattr(access.sys, "platform", "darwin")
    monkeypatch.setattr(access, "_readable", lambda p: False)
    monkeypatch.setattr(access, "_resolve", lambda *_: pytest.fail("invalid grant"))
    for file_type in ("missing", "symlink", "world-readable", "oversize"):
        if file_type == "symlink":
            access._GRANT.symlink_to(bound)
        elif file_type == "world-readable":
            access._save(b"invalid")
            access._GRANT.chmod(0o644)
        elif file_type == "oversize":
            access._GRANT.write_bytes(b"x" * (access._LIMIT + 1))
            access._GRANT.chmod(0o600)
        with pytest.raises(FlowError) as exc, access.read_access(bound):
            pytest.fail("must refuse")
        assert str(exc.value) == access.blocked_message()
    access._save(b"valid")
    with pytest.raises(FlowError), access.read_access(bound.parent):
        pytest.fail("wrong profile")


def test_broken_binding_keeps_diagnostics_available(monkeypatch):
    monkeypatch.setattr(access.sys, "platform", "darwin")
    config.save_config({"youtube_chrome_flow": True})
    def bad_binding(create):
        raise FlowError("bad binding")
    monkeypatch.setattr(youtube_profile, "_binding", bad_binding)
    assert not access.offered()


def test_picker_rechecks_access_in_fresh_process_only_on_success(bound, monkeypatch):
    monkeypatch.setattr(mac_agent, "verify", lambda folder: None)
    calls = []
    code = 2

    def invoke(command, **kw):
        from types import SimpleNamespace
        assert len(command) == 2 and command[0] == str(bound.parent / mac_agent.MAIN)
        calls.append(command[-1])
        return SimpleNamespace(returncode=code)

    monkeypatch.setattr(access.subprocess, "run", invoke)
    assert access.request()
    assert calls == ["--choose-chrome-folder"]
    code = 0
    assert access.request()
    assert calls[-2:] == ["--choose-chrome-folder", "--check-chrome-folder"]


@pytest.mark.skipif(sys.platform != "darwin", reason="Foundation on macOS only")
def test_mac_bookmark_round_trip_on_synthetic_folder(bound):
    import ctypes as c
    import os
    bound = bound / "Тестовый профиль"
    bound.mkdir()
    with access._foundation() as send:
        name = c.c_void_p(send("NSString", "stringWithUTF8String:", c.c_char_p(os.fsencode(bound))))
        url = send("NSURL", "fileURLWithPath:isDirectory:", name, c.c_bool(True))
        data = access._bookmark(send, url)
    with access._resolve(bound, data):
        assert access._readable(bound)
    with pytest.raises(ValueError), access._resolve(bound.parent, data):
        pytest.fail("bookmark granted a different folder")


def test_similarly_named_folders_and_aliases_are_rejected(bound):
    other = bound.with_name(bound.name + " 2")
    other.mkdir()
    alias = bound.with_name("alias")
    alias.symlink_to(bound, target_is_directory=True)
    assert access._same_folder(bound, bound)
    assert not access._same_folder(other, bound)
    assert not access._same_folder(alias, bound)
