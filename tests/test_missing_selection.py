"""Regression: wrong folder -> actual legacy season -> missing-only selection."""

import time

from textual.widgets import Button, DataTable, Input, Static

from flow.catalog import compare_or_wait, suggested_folder
from flow.config import config, save_config
from flow.db import Database
from flow.ui import FlowApp


def own_items(count=24):
    return [{"id": str(n), "title": f"Own series - S04E{n:02}", "series": "Own series",
             "season_number": 4, "episode_number": n, "playlist_title": "Own fourth season",
             "webpage_url": f"https://example.test/own/{n}", "_size": {"bytes": 1000, "approximate": True}}
            for n in range(1, count + 1)]


async def preparation_finished(app, pilot, destination=None):
    # Background filesystem work must complete, not merely fit a fixed 0.5s sleep.
    deadline = time.monotonic() + 10
    await pilot.pause(.05)
    while app.preparing or (destination is not None and app.analysis_destination != destination):
        assert time.monotonic() < deadline, "Destination comparison did not complete"
        await pilot.pause(.05)


async def test_wrong_folder_then_legacy_season_selects_only_three_missing_and_enqueues_there(tmp_path, monkeypatch):
    items = own_items()
    missing = {21, 22, 24}
    season = tmp_path / "Own series (TV collection)" / "Сезон 04"
    season.mkdir(parents=True)
    for item in items:
        if item["episode_number"] not in missing:
            (season / (item["title"] + ".mkv")).write_bytes(b"own legacy media")
    wrong = str(tmp_path / "wrong")
    save_config({"destination": wrong})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    rows = compare_or_wait(items, wrong, options=config())
    assert all(r["state"] == "missing" and r["selected"] for r in rows)
    for row in rows:
        row.update(kind="video", group="own")
    app = FlowApp(["https://example.test/own-list"])
    async with app.run_test(size=(110, 40)) as pilot:
        await pilot.pause()
        app.results, app.analysis_destination = rows, wrong
        app.analysis_source = "https://example.test/own-list"
        app.fill_analysis()
        app.query_one("#destination", Input).value = str(season)
        await preparation_finished(app, pilot, str(season))
        assert not app.preparing
        assert sum(r["state"] == "uncertain" for r in app.results) == 21
        assert {r["item"]["episode_number"] for r in app.results if r["selected"]} == missing
        assert "Не скачано 3" in str(app.query_one("#analysis-status", Static).render())
        assert all(r["dest"] == str(season) for r in app.results)
        assert not app.query("#select-all")
        assert str(app.query_one("#select-missing", Button).label) == "Отметить нескачанные"
        # Deliberately select an existing match and deselect one missing episode.
        table = app.query_one("#analysis", DataTable)
        table.move_cursor(row=0)
        app.toggle_selected()
        table.move_cursor(row=20)
        app.toggle_selected()
        assert app.results[0]["selected"] and not app.results[20]["selected"]
        app.query_one("#selection").collapsed = False
        # Lay out the expanded list before computing its scroll position.
        await pilot.pause()
        app.query_one("#select-missing").scroll_visible(animate=False)
        await pilot.pause()
        assert await pilot.click("#select-missing")
        await pilot.pause()
        assert {r["item"]["episode_number"] for r in app.results if r["selected"]} == missing
        before = [dict(r) for r in app.results]
        app.suggest_folder()
        await pilot.pause()
        assert len(app.screen_stack) == 1
        assert app.results == before
        assert app.query_one("#destination", Input).value == str(season)
        assert table.row_count == 24
        app.enqueue()
        jobs = [j for j in Database().jobs() if j["kind"] != "variant"]
        assert len(jobs) == 3
        assert {j["meta"]["episode_number"] for j in jobs} == missing
        assert all(j["dest"] == str(season) for j in jobs)
        assert not (season / "Own series").exists()


async def test_refresh_deselects_newly_found_file_and_keeps_manual_skip(tmp_path, monkeypatch):
    items = own_items(2)
    season = tmp_path / "Own series" / "Сезон 04"
    season.mkdir(parents=True)
    save_config({"destination": str(season)})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.ui.analyze", lambda *a, **kw: {"kind": "video", "items": items, "is_playlist": True})
    app = FlowApp(["https://example.test/own-list"])
    async with app.run_test(size=(110, 40)) as pilot:
        await pilot.pause()
        app.results = compare_or_wait(items, str(season), options=config())
        for row in app.results:
            row.update(kind="video", group="own")
        app.analysis_source = "https://example.test/own-list"
        app.analysis_destination = str(season)
        app.results[1]["selected"] = False
        app.fill_analysis()
        (season / (items[0]["title"] + ".mkv")).write_bytes(b"own media arrived")
        app.analyze_sources()
        await preparation_finished(app, pilot)
        assert [r["state"] for r in app.results] == ["uncertain", "missing"]
        assert [r["selected"] for r in app.results] == [False, False]
        app.select_missing()
        assert [r["selected"] for r in app.results] == [False, True]


def test_explicit_season_with_custom_parent_is_idempotent():
    item = own_items(1)[0]
    for path in ("gdrive:TV collection/Сезон 04", "/tmp/Own library alias/Season 4"):
        assert suggested_folder(path, item, config()) == path


def test_corrupt_existing_file_is_not_marked_as_not_downloaded(tmp_path):
    item = own_items(1)[0]
    target = tmp_path / "own.mkv"
    target.write_bytes(b"original fixture")
    Database().record(item, str(target), target.stat().st_size, {})
    target.write_bytes(b"changed")
    from flow.catalog import compare

    row, = compare([item], str(tmp_path))
    assert row["state"] == "corrupt" and not row["selected"]


async def test_late_size_result_ignored_after_form_unmount(monkeypatch):
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    app = FlowApp()
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.pause()
        await app.query_one('#analysis', DataTable).remove()
        app.size_marker = 'late-result'
        item = {'webpage_url': 'https://example.test/late'}
        app.size_complete('late-result', item, {'bytes': 100, 'approximate': False})
        assert '_size' not in item


def test_cancelled_size_result_is_ignored():
    app = FlowApp()
    app.size_marker = 'cancelled-result'
    app.size_cancel.set()
    item = {'webpage_url': 'https://example.test/cancelled'}
    app.size_complete('cancelled-result', item, {'bytes': 100, 'approximate': False})
    assert '_size' not in item
