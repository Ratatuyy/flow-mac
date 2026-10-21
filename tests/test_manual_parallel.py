import concurrent.futures
import threading
import time
from contextlib import nullcontext

import pytest
from textual.widgets import Button, TabbedContent
from flow.config import config
from flow.db import Database
from flow.ui import FlowApp


def add(db, tmp_path, kind="video"):
    return db.add(kind, "https://example.test/owned", "Owned", str(tmp_path), config())


def test_pause_skips_only_that_job_and_default_remains_serial(tmp_path):
    db = Database()
    first, second, third = [add(db, tmp_path) for _ in range(3)]
    db.control(first, "pause")
    assert db.claim_next()["id"] == second
    assert db.claim_next() is None
    db.update(second, state="done")
    assert db.claim_next()["id"] == third
    assert db.get(first)["state"] == "paused"


@pytest.mark.parametrize("kind", ["torrent", "video"])
def test_explicit_start_overlaps_upload_and_keeps_next_automatic_serial(tmp_path, kind):
    db = Database()
    first, second, third = [add(db, tmp_path, kind) for _ in range(3)]
    assert db.claim_next()["id"] == first
    db.update(first, state="uploading")
    assert db.claim_next() is None
    db.control(second, "resume")
    assert db.claim_next(allow_serial=False)["id"] == second
    assert db.claim_next() is None
    db.update(second, state="done")
    assert db.claim_next() is None  # no automatic third while the first is working
    db.control(first, "pause")
    db.update(first, state="paused", control="")
    assert db.claim_next()["id"] == third


def test_manual_start_bypasses_retry_barrier_without_resuming_failed_file(tmp_path):
    db = Database()
    first, second = [add(db, tmp_path) for _ in range(2)]
    db.update(first, state="waiting_network", next_try=time.time() + 900)
    assert db.claim_next() is None
    db.control(second, "resume")
    assert db.claim_next()["id"] == second
    assert db.get(first)["state"] == "waiting_network"


def test_concurrent_claimers_respect_capacity_and_each_job_claimed_once(tmp_path):
    db = Database()
    ids = [add(db, tmp_path) for _ in range(8)]
    for jid in ids:
        db.control(jid, "resume")
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: Database().claim_next(3), range(8)))
    claimed = [r["id"] for r in results if r]
    assert len(claimed) == len(set(claimed)) == 3
    db.control(claimed[0], "pause")
    assert db.claim_next(3) is None  # slot is held until its process really stops
    db.update(claimed[0], state="paused", control="")
    assert db.claim_next(3)["id"] not in claimed


def test_atomic_pause_cannot_turn_a_running_job_into_silent_paused_state(tmp_path):
    db = Database()
    jid = add(db, tmp_path)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        claim = pool.submit(db.claim_next)
        pause = pool.submit(db.control, jid, "pause")
        claim.result(); pause.result()
    j = db.get(jid)
    assert (j["state"] == "paused" and not j["control"]) or (j["state"] == "analyzing" and j["control"] == "pause")


async def test_queued_row_can_be_started_and_both_active_rows_have_graphs(monkeypatch, tmp_path):
    from flow.queue_view import QueueTable
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    db = Database()
    first, second = [add(db, tmp_path) for _ in range(2)]
    db.update(first, state="uploading", progress=.1, speed=100, progress_at=time.time())
    app = FlowApp()
    async with app.run_test(size=(120, 40)) as pilot:
        app.query_one("#tabs", TabbedContent).active = "queue"
        await pilot.pause()
        table = app.query_one("#jobs", QueueTable)
        table.move_cursor(row=1)
        await pilot.pause()
        assert not app.query_one("#resume", Button).disabled
        assert str(app.query_one("#resume", Button).label) == "Запустить сейчас"
        await pilot.click("#resume")
        await pilot.pause()
        assert db.get(second)["run_requested"] == 1
        db.update(second, state="downloading", speed=200, progress_at=time.time())
        app.refresh_queue()
        await pilot.pause()
        assert set(table.inline_graphs) == {first, second}


def test_worker_dispatches_two_safe_jobs_and_frees_paused_slot(monkeypatch, tmp_path):
    from flow import worker as module
    db = Database()
    ids = [add(db, tmp_path) for _ in range(3)]
    entered = {jid: threading.Event() for jid in ids}
    release = threading.Event()
    monkeypatch.setattr(module.signal, "signal", lambda *args: None)
    monkeypatch.setattr(module, "maintain_seeding", lambda db: None)
    monkeypatch.setattr(module, "QueueSizes", lambda *args: nullcontext(type("Sizes", (), {"poll": lambda self: None})()))

    def perform(job):
        db.update(job["id"], state="uploading" if job["id"] == ids[0] else "downloading")
        entered[job["id"]].set()
        while not release.wait(.01):
            if db.get(job["id"])["control"] == "pause":
                db.update(job["id"], state="paused", control="")
                return
        db.update(job["id"], state="done")

    monkeypatch.setattr(module, "perform", perform)
    thread = threading.Thread(target=module.worker)
    thread.start()
    try:
        assert entered[ids[0]].wait(3)
        assert not entered[ids[1]].wait(.2)
        db.control(ids[1], "resume")
        assert entered[ids[1]].wait(3)
        assert not entered[ids[2]].is_set()
        db.control(ids[0], "pause")
        assert entered[ids[2]].wait(3)
        assert db.get(ids[0])["state"] == "paused"
    finally:
        release.set(); module.STOP.set(); thread.join(5)
    assert not thread.is_alive()


@pytest.mark.parametrize("resumable", [False, True])
async def test_cloud_pause_warns_only_for_nonresumable_engine(monkeypatch, tmp_path, resumable):
    from flow.ui import Confirm
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    db = Database()
    jid = add(db, tmp_path)
    db.update(jid, state="uploading", meta={"upload_resume_supported": resumable})
    app = FlowApp()
    async with app.run_test(size=(120, 40)) as pilot:
        app.query_one("#tabs", TabbedContent).active = "queue"
        await pilot.pause()
        await pilot.click("#pause")
        await pilot.pause()
        if resumable:
            assert not isinstance(app.screen, Confirm)
            assert db.get(jid)["control"] == "pause"
        else:
            assert isinstance(app.screen, Confirm)
            assert not db.get(jid)["control"]
            await pilot.click("#no")
            await pilot.pause()
            assert not db.get(jid)["control"]


async def test_expired_upload_restart_requires_explicit_confirmation(monkeypatch, tmp_path):
    from flow.ui import Confirm
    from flow.drive_upload import session_file
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    db = Database()
    jid = add(db, tmp_path)
    key = "a" * 64
    saved = session_file(key)
    saved.write_text("owned synthetic session")
    db.update(jid, state="error", meta={"upload_restart_key": key})
    app = FlowApp()
    async with app.run_test(size=(120, 40)) as pilot:
        app.query_one("#tabs", TabbedContent).active = "queue"
        await pilot.pause()
        await pilot.click("#resume")
        await pilot.pause()
        assert isinstance(app.screen, Confirm) and db.get(jid)["state"] == "error"
        await pilot.click("#no")
        await pilot.pause()
        assert saved.exists() and db.get(jid)["state"] == "error"
        await pilot.click("#resume")
        await pilot.pause()
        await pilot.click("#yes")
        await pilot.pause()
        assert not saved.exists() and db.get(jid)["state"] == "queued"
        assert db.get(jid)["run_requested"] == 1
