import asyncio
import json
import sqlite3
import subprocess
import threading

import pytest
from textual.widgets import Button, Collapsible, DataTable, Input, Static

from flow.config import config, save_config
from flow.catalog import suggested_folder
from flow.db import Database
from flow.safety import FlowError
from flow.sizes import selected_size, size_label, total_label, byte_progress
from flow.ui import FlowApp


def test_selected_formats_sum_and_unknown_are_honest():
    assert selected_size({"requested_formats": [{"filesize": 100}, {"filesize_approx": 20}]}) == (120, True)
    assert selected_size({"requested_formats": [{"filesize": 100}, {}]}) == (0, True)
    assert selected_size({"duration": 10, "tbr": 800}) == (1000000, True)
    assert selected_size({"duration": 10, "requested_formats": [{"tbr": 800}, {"tbr": 80}]}) == (1100000, True)
    assert selected_size({"filesize": float("inf")}) == (0, True)
    assert size_label({"bytes": 0}) == "Не сообщён"
    assert "≥ " in total_label([{"_size": {"bytes": 1024}}, {}])
    assert "ещё 1" in total_label([{"_size": {"bytes": 1024}}, {}])
    assert byte_progress({"bytes_done": 1024, "bytes_total": 2048}) == "1.0 КБ / 2.0 КБ"


def test_estimate_uses_same_format_as_download_and_does_not_save_media(monkeypatch):
    from flow import catalog
    from flow.engines import video_format

    calls = []
    monkeypatch.setattr(catalog, "tool", lambda name: "yt-dlp-test")
    monkeypatch.setattr(
        catalog,
        "json_run",
        lambda args, **kw: calls.append(args) or {"requested_formats": [{"filesize": 100}, {"filesize": 20}]},
    )
    options = {**config(), "quality": "720", "audio_language": "ru"}
    assert catalog.size_details({"webpage_url": "https://example.test/video"}, options)["bytes"] == 120
    args = calls[0]
    assert args[args.index("--format") + 1] == video_format(options)
    assert "--skip-download" in args and "--no-playlist" in args


def test_best_quality_prioritizes_resolution_and_preview_excludes_storyboards(monkeypatch):
    from flow import catalog
    from flow.engines import video_format_args
    from flow.sizes import resolution_label

    picture = {"width": 15360, "height": 8640, "vcodec": "av1", "acodec": "none", "filesize": 1600}
    sound = {"vcodec": "none", "acodec": "opus", "filesize": 20}
    monkeypatch.setattr(catalog, "tool", lambda name: name)

    def details(args, **kwargs):
        assert args[args.index("--format"):args.index("--format") + 5] == video_format_args({"quality": "best"})
        assert args[args.index("--format-sort") + 1] == "res"
        return {"requested_formats": [picture, sound], "formats": [
            picture, sound, {"width": 32000, "height": 18000, "protocol": "mhtml"},
            {**picture, "width": 32000, "height": 18000, "has_drm": True},
        ]}

    monkeypatch.setattr(catalog, "json_run", details)
    info = catalog.size_details({"webpage_url": "https://example.test/video"}, {"quality": "best"})
    assert info["bytes"] == 1620
    assert resolution_label(info["resolution"]) == "15360×8640 (16K)"


def test_video_progress_accumulates_separate_audio_and_video(tmp_path, monkeypatch):
    from flow import engines

    stage = tmp_path / "stage"
    stage.mkdir()
    samples = []

    def downloader(args, guard, callback):
        for name, got, total in [("video", 50, 100), ("video", 100, 100), ("audio", 20, 30)]:
            callback("FLOW:" + json.dumps({"filename": name, "downloaded_bytes": got, "total_bytes": total}))
        (stage / "own.mkv").write_bytes(b"own fixture")

    monkeypatch.setattr(engines, "tool", lambda name: name)
    monkeypatch.setattr("flow.catalog.video_details", lambda *a, **kw: {})
    monkeypatch.setattr(engines, "monitored", downloader)
    monkeypatch.setattr(engines.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, "{}", ""))
    engines.video(
        "https://example.test/video",
        stage,
        {**config(), "expected_bytes": 130},
        lambda: None,
        lambda *a, **kw: samples.append((a, kw)),
    )
    assert [s[1]["downloaded"] for s in samples] == [50, 100, 120]
    assert samples[-1][1]["total"] == 130


def test_legacy_database_migration_preserves_jobs_and_adds_byte_counters(tmp_path, monkeypatch):
    from flow import db as module

    old = Database()
    jid = old.add("direct", "https://example.test/own", "Own job", "gdrive:own", config())
    folder = tmp_path / "legacy"
    folder.mkdir()
    target = folder / "flow.sqlite3"
    with old.connect() as source, sqlite3.connect(target) as legacy:
        source.backup(legacy)
        # A real pre-history database has neither telemetry triggers nor data.
        legacy.execute("DROP TRIGGER IF EXISTS record_transfer_sample")
        legacy.execute("DROP TRIGGER IF EXISTS record_transfer_pause")
        legacy.execute("DROP TRIGGER IF EXISTS forget_transfer_pauses")
        legacy.execute("DROP TABLE IF EXISTS transfer_pauses")
        legacy.execute("DROP TRIGGER IF EXISTS record_encoding_sample")
        legacy.execute("DROP TRIGGER IF EXISTS forget_transfer_samples")
        legacy.execute("DROP TABLE IF EXISTS transfer_samples")
        for name in ("bytes_done", "bytes_total", "bytes_approx"):
            legacy.execute("ALTER TABLE jobs DROP COLUMN " + name)
    monkeypatch.setattr(module, "HOME", folder)
    monkeypatch.setattr(module, "init_paths", lambda: None)
    migrated = Database()
    row = migrated.get(jid)
    assert row["title"] == "Own job" and row["state"] == "queued"
    assert row["bytes_done"] == row["bytes_total"] == row["bytes_approx"] == 0


def test_finder_choice_verifies_identity_and_never_returns_local_path(tmp_path, monkeypatch):
    from flow import drive_folders as d

    root = tmp_path / "My Drive"
    root.mkdir()
    folder = root / "Season"
    folder.mkdir()
    monkeypatch.setattr(d, "item_id", lambda p: "own-id")
    monkeypatch.setattr(d, "listing", lambda p: [{"Name": "Season", "IsDir": True, "ID": "own-id"}])
    assert d.cloud_choice("gdrive-flow:", root, folder) == "gdrive-flow:Season"
    monkeypatch.setattr(d, "listing", lambda p: [{"Name": "Season", "IsDir": True, "ID": "other-account"}])
    with pytest.raises(FlowError):
        d.cloud_choice("gdrive-flow:", root, folder)
    with pytest.raises(FlowError):
        d.cloud_choice("gdrive-flow:", root, tmp_path)
    monkeypatch.setattr(d, "listing", lambda p: [{"Name": "Season", "IsDir": True, "ID": "own-id"}] * 2)
    with pytest.raises(FlowError):
        d.cloud_choice("gdrive-flow:", root, folder)


async def test_suggest_folder_keeps_rows_choices_and_sizes_and_rechecks(tmp_path, monkeypatch):
    save_config({"destination": str(tmp_path)})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    calls = []
    monkeypatch.setattr(
        "flow.ui.compare_or_wait",
        lambda items, dest, **kw: (
            calls.append(dest) or [{"item": i, "state": "missing", "selected": True, "file": None} for i in items]
        ),
    )
    app = FlowApp(["https://example.test/list"])
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.pause()
        app.analysis_source = "https://example.test/list"
        app.analysis_destination = str(tmp_path)
        app.results = [
            {
                "kind": "video",
                "group": "source",
                "state": "missing",
                "selected": i == 1,
                "file": None,
                "item": {
                    "id": str(i),
                    "title": f"Own episode {i}",
                    "webpage_url": f"https://example.test/{i}",
                    "playlist_title": "Own playlist",
                    "_size": {"bytes": 1024 * (i + 1), "approximate": True},
                },
            }
            for i in range(3)
        ]
        app.fill_analysis()
        app.query_one("#selection", Collapsible).collapsed = False
        app.suggest_folder()
        await pilot.pause()
        await pilot.click("#yes")
        await pilot.pause(0.3)
        assert app.query_one("#analysis", DataTable).row_count == 3
        assert [r["selected"] for r in app.results] == [False, True, False]
        assert all("_size" in r["item"] for r in app.results)
        assert app.analysis_destination == str(tmp_path / "Own playlist") == calls[-1]
        assert str(app.query_one("#analyze", Button).label) == "Обновить список и совпадения"
        assert app.query_one("#analysis-status", Static).display
        assert "Весь список (3)" in str(app.query_one("#size-summary", Static).render())


async def test_late_old_destination_cannot_replace_new_rows(tmp_path, monkeypatch):
    save_config({"destination": str(tmp_path)})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    release = threading.Event()

    def compare(items, dest, **kw):
        if dest.endswith("slow"):
            release.wait(2)
        return [{"item": i, "state": "missing", "selected": True, "file": None} for i in items]

    monkeypatch.setattr("flow.ui.compare_or_wait", compare)
    app = FlowApp(["https://example.test/list"])
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.pause()
        app.analysis_source = "https://example.test/list"
        app.analysis_destination = str(tmp_path)
        app.results = [
            {
                "kind": "video",
                "group": "s",
                "state": "missing",
                "selected": True,
                "file": None,
                "item": {"id": "1", "title": "Own", "webpage_url": "https://example.test/1"},
            }
        ]
        app.fill_analysis()
        app.query_one("#destination", Input).value = str(tmp_path / "slow")
        await pilot.pause(0.1)
        app.query_one("#destination", Input).value = str(tmp_path / "latest")
        await pilot.pause(0.2)
        release.set()
        await pilot.pause(0.2)
        assert app.analysis_destination == str(tmp_path / "latest")
        assert len(app.results) == 1 and not app.preparing


async def test_finder_button_keeps_cloud_transfer_destination(tmp_path, monkeypatch):
    from flow import drive_folders as d

    save_config({"destination": "gdrive-flow:"})
    native = tmp_path / "My Drive"
    native.mkdir()
    selected = native / "Own folder"
    selected.mkdir()
    starts = []
    monkeypatch.setattr("flow.ui.remotes", lambda: ["gdrive-flow:"])
    monkeypatch.setattr(d, "finder_root", lambda remote: native)
    monkeypatch.setattr(d, "cloud_choice", lambda remote, root, path: "gdrive-flow:Own folder")
    monkeypatch.setattr("flow.ui.choose_folder", lambda start: starts.append(start) or str(selected))
    app = FlowApp()
    async with app.run_test(size=(100, 40)) as pilot:
        app.destination_chosen(("drive-finder", "gdrive-flow:"))
        # The callback saves preferences before the UI receives Input.Changed.
        # Verify both sides, including the label shown to the user.
        async with asyncio.timeout(5):
            while "Own folder" not in str(app.query_one("#destination-summary", Static).content):
                await pilot.pause(0.05)
        assert starts == [str(native)]
        assert app.query_one("#destination", Input).value == "gdrive-flow:Own folder"
        assert config()["destination"] == "gdrive-flow:Own folder"


async def test_late_finder_result_after_close_is_ignored():
    app = FlowApp()
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.pause()
        field = app.query_one("#destination", Input)
        event = Input.Changed(field, field.value)
        saved = config()["destination"]
    app.destination_changed(event)
    app.picked("cloud:closed-window")
    assert config()["destination"] == saved


def test_byte_counters_follow_current_transfer_stage(tmp_path):
    from flow.worker import Executor

    db = Database()
    jid = db.add("direct", "https://example.test/file", "Own", str(tmp_path), config())
    executor = Executor(db.get(jid))
    executor.progress(0.5, downloaded=500, total=1000, approximate=True)
    assert db.get(jid)["bytes_done"] == 500 and db.get(jid)["bytes_approx"] == 1
    executor.state("uploading")
    executor.transfer_total = 1100
    executor.upload_progress(json.dumps({"stats": {"bytes": 600}}))
    row = db.get(jid)
    assert row["bytes_done"] == 600 and row["bytes_total"] == 1100 and row["bytes_approx"] == 0


async def test_preview_refresh_keeps_visible_rows_and_manual_selection(tmp_path, monkeypatch):
    save_config({"destination": str(tmp_path)})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    gate = threading.Event()
    items = [{"id": str(i), "title": f"Own {i}", "webpage_url": f"https://example.test/{i}"} for i in range(2)]
    monkeypatch.setattr("flow.ui.size_details", lambda item, *a, **kw: {
        "bytes": 1000, "resolution": (7680, 4320) if item["id"] == "0" else (1920, 1080),
    })

    def analyze(source, **kwargs):
        gate.wait(2)
        return {"kind": "video", "items": items, "is_playlist": True}

    monkeypatch.setattr("flow.ui.analyze", analyze)
    monkeypatch.setattr(
        "flow.ui.compare_or_wait",
        lambda items, dest, **kw: [{"item": i, "state": "missing", "selected": True, "file": None} for i in items],
    )
    app = FlowApp(["https://example.test/list"])
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.pause()
        app.analysis_source = "https://example.test/list"
        app.analysis_destination = str(tmp_path)
        app.results = [
            {"kind": "video", "group": "source", "state": "missing", "selected": i == 1, "file": None, "item": item}
            for i, item in enumerate(items)
        ]
        app.fill_analysis()
        app.analyze_sources()
        await pilot.pause(0.1)
        assert app.query_one("#analysis", DataTable).row_count == 2
        gate.set()
        await pilot.pause(0.3)
        assert [r["selected"] for r in app.results] == [False, True]
        assert app.query_one("#analysis", DataTable).row_count == 2
        summary = str(app.query_one("#size-summary", Static).render())
        assert "Максимум у источника: 7680×4320 (8K)" in summary


@pytest.mark.parametrize("root", ["gdrive:Library", "/tmp/own-library"])
def test_suggested_folder_does_not_nest_existing_series_or_playlist(root):
    options = {"series_folders": True, "playlist_folders": True}
    item = {"series": "Own series", "season_number": 2}
    expected = root + "/Own series/Сезон 02"
    assert suggested_folder(root, item, options) == expected
    assert suggested_folder(root + "/Own series", item, options) == expected
    assert suggested_folder(expected, item, options) == expected
    assert suggested_folder(root + "/Own series/Сезон 01", item, options) == expected
    playlist = {"playlist_title": "Own playlist"}
    assert suggested_folder(root + "/Own playlist", playlist, options) == root + "/Own playlist"
    assert suggested_folder("gdrive:", playlist, options) == "gdrive:Own playlist"
    assert suggested_folder(root, {}, options) is None


async def test_suggest_existing_season_keeps_present_statuses_and_missing_selection(tmp_path, monkeypatch):
    target = str(tmp_path / "Own series" / "Сезон 02")
    save_config({"destination": target})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    calls = []
    monkeypatch.setattr("flow.ui.compare_or_wait", lambda *args, **kw: calls.append(args) or [])
    app = FlowApp()
    async with app.run_test(size=(110, 40)) as pilot:
        await pilot.pause()
        app.analysis_destination = target
        app.results = [
            {"kind": "video", "group": "own", "state": "missing" if i == 1 else "present",
             "selected": i == 1, "file": None if i == 1 else {"Path": f"Own {i}.mkv"},
             "item": {"id": str(i), "title": f"Own {i}", "series": "Own series", "season_number": 2,
                      "_size": {"bytes": 1000, "approximate": True}}}
            for i in range(3)]
        app.fill_analysis()
        original = [dict(r) for r in app.results]
        app.suggest_folder()
        app.suggest_folder()
        await pilot.pause()
        assert app.query_one("#destination", Input).value == target
        assert app.results == original
        assert [r["state"] for r in app.results] == ["present", "missing", "present"]
        assert [r["selected"] for r in app.results] == [False, True, False]
        assert not calls and not app.preparing
        assert "Уже есть 2" in str(app.query_one("#analysis-status", Static).render())
