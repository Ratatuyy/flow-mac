import pytest
from textual.widgets import Button, DataTable, TextArea

from flow.catalog import classify
from flow.config import save_config
from flow.db import Database
from flow.safety import FlowError
from flow.torrent import Transmission
from flow.torrent_preview import preview
from flow.ui import FlowApp


def test_rejects_torrent_sources_and_api(tmp_path):
    torrent = tmp_path / 'sample.torrent'
    torrent.write_bytes(b'test')
    for source in ('magnet:?xt=urn:btih:abc', str(torrent), 'https://example.com/file.torrent'):
        with pytest.raises(FlowError, match='BitTorrent временно отключён'):
            classify(source)
        with pytest.raises(FlowError, match='BitTorrent временно отключён'):
            Database().add('video', source, 'test', str(tmp_path), {})
    with pytest.raises(FlowError, match='BitTorrent временно отключён'):
        Database().add('torrent', 'source', 'test', str(tmp_path), {})
    with pytest.raises(FlowError, match='BitTorrent временно отключён'):
        Transmission().ensure()
    with pytest.raises(FlowError, match='BitTorrent временно отключён'):
        Transmission().start('abc')


def test_old_torrent_cannot_resume_or_block_ordinary_queue(tmp_path):
    db = Database()
    old = db.add('direct', 'https://example.com/old.mp4', 'old', str(tmp_path), {})
    normal = db.add('direct', 'https://example.com/file.mp4', 'normal', str(tmp_path), {})
    with db.connect() as c:
        c.execute("UPDATE jobs SET kind='torrent' WHERE id=?", (old,))
    for action in ('resume', 'queue'):
        with pytest.raises(FlowError, match='BitTorrent временно отключён'):
            db.control(old, action)
    assert db.claim_next()['id'] == normal


def test_local_torrent_preview_keeps_files_out_of_queue(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Local preview must not call Transmission")

    monkeypatch.setattr(Transmission, "ensure", unexpected)
    monkeypatch.setattr(Transmission, "call", unexpected)
    path = tmp_path / "sample.torrent"
    path.write_bytes(
        b"d4:infod5:filesld6:lengthi2e4:pathl5:a.bineed6:lengthi3e4:pathl3:dir5:b.bineee4:name4:Testee"
    )
    info = preview(path)
    assert info["files"] == [
        {"name": "Test/a.bin", "length": 2},
        {"name": "Test/dir/b.bin", "length": 3},
    ]
    assert info["totalSize"] == 5
    assert info["preview_only"]
    assert Database().jobs() == []
    path.write_bytes(b"d4:infod4:name1:xe")
    with pytest.raises(FlowError, match="Не удалось прочитать"):
        preview(path)


async def test_start_with_local_torrent_opens_preview_without_enqueuing(tmp_path, monkeypatch):
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    save_config({"destination": str(tmp_path)})
    path = tmp_path / "sample.torrent"
    path.write_bytes(b"d4:infod6:lengthi2e4:name5:a.binee")
    app = FlowApp()
    async with app.run_test(size=(100, 40)) as pilot:
        app.query_one("#sources", TextArea).load_text(str(path))
        await pilot.pause()
        app.start_download()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.screen.query_one("#tp-files", DataTable).row_count == 1
        assert not app.screen.query("#tp-policy")
        app.screen.query_one("#tp-accept", Button).press()
        await pilot.pause()
        assert app.results[0]["item"]["selected_files"] == [0]
        app.enqueue()
        assert Database().jobs() == []
