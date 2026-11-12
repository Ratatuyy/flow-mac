from textual.widgets import Button, DataTable, TextArea

from flow.config import save_config
from flow.db import Database
from flow.ui import FlowApp


def test_upgrade_pauses_legacy_torrents_without_blocking_new_downloads(tmp_path):
    db = Database()
    old = db.add("torrent", "old.torrent", "old", str(tmp_path), {})
    with db.connect() as c:
        c.execute("DELETE FROM settings WHERE key='torrent_downloads_restored'")
    Database._schemas.discard(db.path)
    db = Database()
    assert db.get(old)["state"] == "paused"
    new = db.add("torrent", "new.torrent", "new", str(tmp_path), {})
    assert db.claim_next()["id"] == new
    assert db.get(old)["state"] == "paused"


async def test_start_with_local_torrent_selects_files_and_enqueues(tmp_path, monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    save_config({"destination": str(tmp_path)})
    path = tmp_path / "sample.torrent"
    path.write_bytes(b"d4:infod6:lengthi2e4:name5:a.binee")
    monkeypatch.setattr("flow.torrent.inspect", lambda *args, **kwargs: (
        "fixture", {"name": "test", "files": [{"name": "a.bin", "length": 2}], "totalSize": 2},
    ))
    app = FlowApp()
    async with app.run_test(size=(100, 40)) as pilot:
        app.query_one("#sources", TextArea).load_text(str(path))
        await pilot.pause()
        app.start_download()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.screen.query_one("#tp-files", DataTable).row_count == 1
        assert app.screen.query_one("#tp-policy").value == "keep"
        app.screen.query_one("#tp-accept", Button).press()
        await pilot.pause()
        job, = [item for item in Database().jobs() if item["kind"] == "torrent"]
        assert job["kind"] == "torrent"
        assert job["options"]["torrent_files"] == [0]
        assert job["options"]["torrent_policy"] == "keep"
