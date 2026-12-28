"""The folder checked in preview must be the folder actually enqueued."""

import asyncio

import pytest
from textual.widgets import DataTable, Input, Static

from flow.catalog import compare_or_wait, folder_key, planned_destinations, suggested_folder
from flow.config import config, save_config
from flow.db import Database
from flow.safety import FlowError
from flow.ui import FlowApp


def own_episode(season, number):
    return {"id": f"{season}-{number}", "series": "Own series", "season_number": season,
            "episode_number": number, "title": f"Own series - S{season:02}E{number:02}",
            "webpage_url": f"https://example.test/{season}/{number}"}


def library(tmp_path):
    root = tmp_path / "Own series"
    season = root / "Сезон 03"
    season.mkdir(parents=True)
    item = own_episode(3, 1)
    target = season / (item["title"] + ".mkv")
    target.write_bytes(b"own media fixture")
    Database().record(item, str(target), target.stat().st_size, {})
    return str(root), str(season)


def test_missing_episode_reuses_siblings_folder_before_and_after_suggestion(tmp_path):
    root, season = library(tmp_path)
    items = [own_episode(3, n) for n in (1, 2)]
    before = compare_or_wait(items, root, options=config())
    assert [r["state"] for r in before] == ["present", "missing"]
    assert [r["selected"] for r in before] == [False, True]
    assert [r["dest"] for r in before] == [season, season]
    proposed = suggested_folder(root, items[0], config())
    after = compare_or_wait(items, proposed, options=config())
    assert after == before
    assert suggested_folder(proposed, items[0], config()) == proposed


def test_new_and_mixed_seasons_keep_order_and_do_not_land_at_series_root(tmp_path):
    root, old = library(tmp_path)
    items = [own_episode(5, 1), own_episode(3, 2), own_episode(5, 2)]
    rows = compare_or_wait(items, root, options=config())
    assert [r["item"]["id"] for r in rows] == [i["id"] for i in items]
    assert [r["dest"] for r in rows] == [root + "/Сезон 05", old, root + "/Сезон 05"]
    assert all(r["selected"] for r in rows)
    assert planned_destinations(items, old, config()) == [r["dest"] for r in rows]


@pytest.mark.parametrize("name", ["Season 3", "3 сезон", "Сезон 3"])
def test_existing_season_names_are_reused_without_duplicate_folders(tmp_path, name):
    root = tmp_path / "Own series"
    (root / name).mkdir(parents=True)
    item = own_episode(3, 2)
    assert planned_destinations([item] * 3, str(root), config()) == [str(root / name)] * 3
    assert suggested_folder(str(root / name), item, config()) == str(root / name)
    disabled = {**config(), "series_folders": False}
    assert planned_destinations([item], str(root), disabled) == [str(root)]


def test_ambiguous_season_folders_require_explicit_choice(tmp_path):
    root = tmp_path / "Own series"
    for name in ("Season 3", "3 сезон"):
        (root / name).mkdir(parents=True)
    with pytest.raises(FlowError, match="несколько папок"):
        planned_destinations([own_episode(3, 2)], str(root), config())
    assert planned_destinations([own_episode(3, 2)], str(root / "Season 3"), config()) == [str(root / "Season 3")]


def test_cloud_folder_listing_is_bounded_to_once_per_series(monkeypatch):
    calls = []
    monkeypatch.setattr("flow.catalog.listing", lambda path, **kw: calls.append(path) or [
        {"Name": "3 сезон", "IsDir": True}])
    targets = planned_destinations([own_episode(3, n) for n in range(1, 25)], "gdrive:Own series", config())
    assert targets == ["gdrive:Own series/3 сезон"] * 24
    assert calls == ["gdrive:Own series"]


def test_manual_metadata_and_folder_use_same_episode_values(tmp_path):
    options = {**config(), "series": "Edited series", "season": "7"}
    item = own_episode(3, 2)
    assert planned_destinations([item], str(tmp_path), options) == [str(tmp_path / "Edited series" / "Сезон 07")]
    assert folder_key(item, options) == (True, "Edited series", 7)


async def test_terminal_enqueues_the_exact_preview_folder(tmp_path, monkeypatch):
    root, season = library(tmp_path)
    save_config({"destination": root})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    rows = compare_or_wait([own_episode(3, 1), own_episode(3, 2)], root, options=config())
    for row in rows:
        row.update(kind="video", group="own")
    app = FlowApp()
    async with app.run_test(size=(110, 40)) as pilot:
        await pilot.pause()
        app.results, app.analysis_destination = rows, root
        app.fill_analysis()
        table = app.query_one("#analysis", DataTable)
        assert str(table.get_cell("1", "match")) == season
        assert season in str(app.query_one("#size-summary", Static).render())
        app.enqueue()
        await pilot.pause()
        jobs = [j for j in Database().jobs() if j["kind"] != "variant"]
        assert len(jobs) == 1
        assert jobs[0]["dest"] == season
        assert jobs[0]["meta"]["id"] == "3-2"
        assert app.query_one("#season", Input).value == ""


async def test_changed_season_is_rechecked_instead_of_using_stale_plan(tmp_path, monkeypatch):
    root, season = library(tmp_path)
    save_config({"destination": root})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    rows = compare_or_wait([own_episode(3, 2)], root, options=config())
    rows[0].update(kind="video", group="own")
    app = FlowApp()
    async with app.run_test(size=(110, 40)) as pilot:
        await pilot.pause()
        app.results, app.analysis_destination = rows, root
        app.query_one("#season", Input).value = "5"
        app.fill_analysis()
        app.enqueue()
        async with asyncio.timeout(5):
            while app.recheck_rows is not None:
                await pilot.pause(0.02)
        assert Database().jobs() == []
        assert app.results[0]["dest"] == root + "/Сезон 05"
        app.enqueue()
        assert Database().jobs()[0]["dest"] == root + "/Сезон 05"


def test_command_line_queues_new_season_in_resolved_folder(tmp_path, monkeypatch):
    from flow import cli

    root, _ = library(tmp_path)
    monkeypatch.setattr("flow.catalog.analyze", lambda source: {"kind": "video", "items": [own_episode(5, 1)]})
    args = cli.parser().parse_args(["--enqueue", "--dest", root])
    cli.enqueue(["https://example.test/own-list"], args)
    assert Database().jobs()[0]["dest"] == root + "/Сезон 05"
