import pytest

from flow.catalog import classify
from flow.db import Database
from flow.safety import FlowError
from flow.torrent import Transmission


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
