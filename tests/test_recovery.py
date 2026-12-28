"""Synthetic profiles only. Never touch the logged-in user's queue or shell."""
import os
import shutil
import sqlite3
import subprocess
import sys

import pytest

from flow import config, db, recovery, snapshots as store


@pytest.fixture
def profile(monkeypatch, tmp_path):
    base = tmp_path / 'Profile #1'
    monkeypatch.setattr(config, 'HOME', base)
    monkeypatch.setattr(db, 'HOME', base)
    queue = db.Database()
    queue.set_setting('config', {'theme': 'flow-dark'})
    return base


def corrupt(base):
    path = base / store.DB
    with path.open("r+b") as stream:
        stream.seek(100)
        stream.write(b'\0')
    return path.read_bytes()


def test_restore_committed_wal_and_pause_all_side_effects(profile, monkeypatch):
    q = db.Database()
    jid = q.add("upload", "own", "job", "/tmp", {"delete_original": True})
    q.update(jid, state="uploading", control="cancel", run_requested=1, speed=25)
    with q.connect() as conn:
        conn.execute("INSERT INTO removals VALUES(?)", (jid,))
        conn.execute("INSERT INTO job_parts VALUES(?, ?, ?)", (jid, "test", "x"))
        conn.commit()
        q.set_setting("language", "en")
        assert (profile / 'flow.sqlite3-wal').stat().st_size
        backup = store.snapshot(profile)
        assert backup.stat().st_mode & 0o777 == 0o600
        assert store.verified(backup)
        assert not store.snapshot(profile)
    q.set_setting('language', 'ru')
    bad = corrupt(profile)
    with pytest.raises(sqlite3.Error):
        recovery.inspect(profile)
    answers = []
    def choose(*args, **kwargs):
        answers.append(args)
        return 0
    monkeypatch.setattr(recovery, 'ask', choose)
    assert recovery.startup(gui=True)
    assert len(answers) == 1 and "Восстановить" in answers[0][2][0]
    assert next(profile.glob("Flow-Rescue-*/flow.sqlite3")).read_bytes() == bad
    assert q.setting('language') == 'en'
    row = q.get(jid)
    assert row['state'] == 'paused' and not row['speed'] and not row['control'] and not row['run_requested']
    assert not row['options']['delete_original'] and not row['options']['auto_cleanup']
    assert q.claim() is None
    with q.connect() as c:
        for table in ('removals','job_parts'):
            assert c.execute('SELECT count(*) FROM '+table).fetchone()[0] == 0


def test_healthy_index_rebuild_needs_no_rollback(profile, monkeypatch):
    queue = db.Database()
    job = queue.add("direct", "url", "item", "/tmp", {})
    with queue.connect() as c:
        page = c.execute("SELECT rootpage FROM sqlite_master WHERE name='job_queue'").fetchone()[0]
        size = c.execute("PRAGMA page_size").fetchone()[0]
    with (profile / store.DB).open("r+b") as f:
        f.seek((page - 1) * size + 3)
        f.write(b"\0\0")  # Empty index despite a live row.
    with pytest.raises(store.Damaged):
        recovery.inspect(profile)
    monkeypatch.setattr(recovery, 'choose', lambda *args: pytest.fail('Automatic repair expected'))
    monkeypatch.setattr(recovery, 'ask', lambda *args, **kw: 0)
    assert recovery.startup(gui=False)
    recovery.inspect(profile)
    assert queue.get(job)['title'] == 'item'


def test_cancel_reset_and_interrupted_recovery(profile, monkeypatch):
    original = corrupt(profile)
    choices = iter([0, 1, 0, 0])
    monkeypatch.setattr(recovery, "ask", lambda *a, **k: next(choices))
    assert not recovery.startup(gui=True)
    assert (profile / store.DB).read_bytes() == original
    with monkeypatch.context() as m:
        m.setattr(recovery, 'finish', lambda _: (_ for _ in ()).throw(OSError()))
        with pytest.raises(OSError):
            recovery.recover(profile, True)
    with pytest.raises(store.InterruptedRestore):
        db.Database().setting('config')
    assert recovery.startup(gui=True)
    assert db.Database().setting("config") is None
    assert not (profile / store.PENDING).exists()
    assert next(profile.glob("Flow-Rescue-*/flow.sqlite3")).read_bytes() == original


@pytest.mark.parametrize("fault", ["empty", "absent", "not_database"])
def test_missing_or_invalid_main_never_silently_resets(profile, monkeypatch, fault):
    backup = store.snapshot(profile)
    path = profile / store.DB
    if fault == "absent":
        path.unlink()
    else:
        path.write_bytes(b'' if fault == "empty" else b'wrong database'*120)
    monkeypatch.setattr(recovery, 'choose', lambda copy, gui: "restore" if copy == backup else "cancel")
    assert recovery.startup(gui=False)
    assert db.Database().setting('config')['theme'] == 'flow-dark'


def test_busy_full_permissions_and_healthy_do_not_prompt_for_reset(profile, monkeypatch):
    monkeypatch.setattr(recovery, 'choose', lambda *a: pytest.fail('Reset unsafe'))
    backup = store.snapshot(profile)
    with db.Database().connect(), pytest.raises(BlockingIOError):
        recovery.replace(profile, 'reset')
    with store.lock(profile / 'worker.lock', exclusive=True), pytest.raises(BlockingIOError):
        recovery.replace(profile, 'restore', backup)
    with store.lock(profile / 'database.lock', exclusive=True), pytest.raises(BlockingIOError):
        recovery.recover(profile, True)
    assert recovery.recover(profile, False)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: type("Disk", (), {"free": 1}))
    assert store.best_effort(profile, 0) is None
    assert store.newest(profile) == backup
    target = profile / "user"
    target.write_bytes(b"never change")
    (profile / store.DB).unlink()
    (profile / store.DB).symlink_to(target)
    with pytest.raises(PermissionError):
        recovery.recover(profile, True)
    assert target.read_bytes() == b"never change"


def test_rotation_validation_and_last_good_copy(profile):
    copies = [store.snapshot(profile, interval=0) for _ in range(5)]
    assert store.copies(profile) == copies[-1:-4:-1]
    copies[-1].write_bytes(b"broken")
    assert store.newest(profile) == copies[-2]
    before = store.copies(profile)
    with db.Database().connect() as conn:
        conn.execute("UPDATE settings SET value='{' WHERE key='config'")
    assert store.best_effort(profile, 0) is None and store.copies(profile) == before
    assert store.newest(profile) == copies[-2]


def test_foreign_command_does_not_restore_and_never_prints_traceback(profile):
    original = corrupt(profile)
    for args in (["status"], []):
        result = subprocess.run([sys.executable, "-m", "flow", *args], env=dict(os.environ, FLOW_HOME=str(profile)),
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
        assert result.returncode and "Traceback" not in result.stderr and "Flow" in result.stderr
        assert (profile / store.DB).read_bytes() == original


def test_invalid_pending_file_never_replaces_healthy_data(profile, monkeypatch):
    original = (profile / store.DB).read_bytes()
    (profile / store.PENDING).touch()
    monkeypatch.setattr(recovery, 'ask', lambda *args, **kwargs: -1)
    assert not recovery.startup(gui=True)
    assert (profile / store.DB).read_bytes() == original


def test_background_corruption_does_not_reset_or_loop(profile, monkeypatch, capsys):
    from flow import worker
    original = corrupt(profile)
    monkeypatch.setattr(worker, 'HOME', profile)
    monkeypatch.setattr(worker, '_worker', lambda: pytest.fail('Queue dispatch'))
    monkeypatch.setattr(recovery, 'ask', lambda *a, **k: pytest.fail('Unattended recovery'))
    worker.worker()
    assert 'Flow' in capsys.readouterr().out
    assert (profile / store.DB).read_bytes() == original
    assert not list(profile.glob('Flow-Rescue-*'))
