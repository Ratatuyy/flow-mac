"""Transfer animations follow the committed job, not its index or percentage."""

import asyncio

import pytest

from flow import menubar
from flow.config import save_config
from flow.db import Database
from flow.menu_ui import Workspace


def add(db, state):
    jid = db.add("http", "https://example.invalid/clip", "clip", "/dest", {})
    db.update(jid, state=state, progress=1)
    return jid


def test_summary_only_signals_confirmed_completions_once():
    db = Database()
    add(db, "done")
    completed, seeded, cancelled = [add(db, "downloading") for _ in range(3)]
    first = menubar.snapshot(db)
    assert "finishedIDs" not in first
    db.update(completed, state="done")
    db.update(seeded, state="seeding")
    db.update(cancelled, state="cancelled")
    final = menubar.snapshot(db, previous=first)
    assert final["items"] == [] and set(final["finishedIDs"]) == {completed, seeded}
    assert "finishedIDs" not in menubar.snapshot(db, previous=final)
    assert "finishedIDs" not in menubar.snapshot(db, previous={**first, "problem": True})


def test_summary_does_not_celebrate_a_row_displaced_by_the_limit():
    db = Database()
    for _ in range(menubar.LIMIT):
        add(db, "paused")
    first = menubar.snapshot(db)
    add(db, "downloading")
    second = menubar.snapshot(db, previous=first)
    assert second["count"] > len(second["items"])
    assert "finishedIDs" not in second


@pytest.fixture
def app(monkeypatch):
    save_config({"check_updates": False})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.capacity.mounted_volumes", lambda: [])
    monkeypatch.setattr(Workspace, "start_worker", lambda self: None)
    return Workspace()


def field(app, key):
    return next(f for f in app.view()["fields"] if f["key"] == key)


async def press(app, pilot, key, modal):
    view = app.view()
    assert app.apply(dict(op="press", id=field(app, key)["id"], screen=view["screen"], revision=view["revision"]))
    async with asyncio.timeout(4):
        while not app.screen.is_mounted or app.view()["modal"] != modal:
            await pilot.pause(.02)
    await pilot.pause(.03)


async def test_confirmed_remove_waits_for_worker_and_completion_can_win(app):
    db = Database()
    removed, completed = [add(db, "downloading") for _ in range(2)]
    async with app.run_test(size=(140, 45)) as pilot:
        assert app.apply(dict(op="tab", value="queue"))
        await pilot.pause()
        first = field(app, "jobs")
        assert "finishedIDs" not in first and "removedIDs" not in first
        app.queue_control(removed, "remove")
        app.queue_control(completed, "remove")
        assert db.job_control(removed) == "cancel"
        assert "removedIDs" not in field(app, "jobs")
        db.interrupted(removed)
        db.update(completed, state="done")
        app.refresh_queue()
        final = field(app, "jobs")
        assert final["rows"] == []
        assert final["removedIDs"] == [removed]
        assert final["finishedIDs"] == [completed]
        assert app.apply(dict(op="visible", value=False))
        assert app.apply(dict(op="visible", value=True))
        assert "finishedIDs" not in field(app, "jobs")
        assert "removedIDs" not in field(app, "jobs")


async def test_done_sibling_stays_visible_and_plain_cancel_is_not_a_delete(app):
    db = Database()
    completed, paused = [add(db, "downloading") for _ in range(2)]
    async with app.run_test(size=(140, 45)) as pilot:
        assert app.apply(dict(op="tab", value="queue"))
        await pilot.pause()
        db.update(completed, state="done")
        db.update(paused, state="paused")
        app.refresh_queue()
        group = field(app, "jobs")
        assert len(group["rows"]) == 2 and group["finishedIDs"] == [completed]
        app.queue_control(paused, "cancel")
        final = field(app, "jobs")
        assert final["rows"] == [] and "removedIDs" not in final


async def test_queue_and_history_confirmations_target_the_same_id(app):
    db = Database()
    jid = add(db, "paused")
    async with app.run_test(size=(140, 45)) as pilot:
        assert app.apply(dict(op="tab", value="queue"))
        await pilot.pause()
        await press(app, pilot, "remove", "Confirm")
        await press(app, pilot, "no", "")
        assert "removedIDs" not in field(app, "jobs")
        await press(app, pilot, "remove", "Confirm")
        await press(app, pilot, "yes", "")
        assert field(app, "jobs")["removedIDs"] == [jid]
        assert app.apply(dict(op="tab", value="history"))
        await pilot.pause()
        assert field(app, "history-table")["rowIDs"] == [jid]
        # A pending cleanup blocks forget, even after the user says yes.
        await press(app, pilot, "forget", "Confirm")
        await press(app, pilot, "yes", "")
        assert "removedIDs" not in field(app, "history-table")
        with db.connect() as conn:
            conn.execute("DELETE FROM removals WHERE job_id=?", (jid,))
        await press(app, pilot, "forget", "Confirm")
        await press(app, pilot, "yes", "")
        history = field(app, "history-table")
        assert history["rowIDs"] == [] and history["removedIDs"] == [jid]
