from pathlib import Path

import pytest
from textual.widgets import TabbedContent

from flow.config import config
from flow.db import Database
from flow.queue_stats import display_group, group_totals
from flow.removal import drain, remember
from flow.safety import Interrupted
from flow.ui import FlowApp
from flow.worker import Executor, perform


def test_batch_survives_restart_and_does_not_leak_into_next_queue(tmp_path):
    db = Database()
    first, second = [db.add('direct', str(i), str(i), str(tmp_path), {}) for i in range(2)]
    db.update(first, state='done', bytes_total=200)
    db.update(second, state='processing', bytes_total=600, bytes_done=200)
    rows = display_group(Database().jobs())
    totals = group_totals(rows, {})
    assert totals['fraction'] == .5 and totals['received'] == 400 and totals['total'] == 800
    assert (totals['ready'], totals['count']) == (1, 2)
    db.update(second, state='downloading', bytes_done=150)
    staged = group_totals(display_group(Database().jobs()), {})
    assert staged['received'] == 350 and staged['fraction'] == 350 / 800
    db.control(second, 'pause')
    third = db.add('video', 'x', 'three', str(tmp_path), {})
    db.update(second, state='done')
    assert [j['id'] for j in display_group(Database().jobs())] == [first, second, third]
    db.update(third, state='done')
    assert not display_group(Database().jobs())
    last = db.add('direct', 'y', 'last', str(tmp_path), {})
    assert [j['id'] for j in display_group(db.jobs())] == [last]


async def test_queue_clears_only_after_last_job_and_confirm_is_bound_to_id(monkeypatch, tmp_path):
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    monkeypatch.setattr(FlowApp, 'start_worker', lambda app: None)
    db = Database()
    first, second = [db.add('direct', str(i), str(i), str(tmp_path), {}) for i in range(2)]
    db.update(first, state='done', progress=1, bytes_total=250)
    db.update(second, state='paused', bytes_total=750)
    app = FlowApp()
    async with app.run_test(size=(100, 33)) as pilot:
        app.query_one('#tabs', TabbedContent).active = 'queue'
        await pilot.pause()
        table = app.query_one('#jobs')
        footer = app.query_one('#queue-totals')
        assert table.row_count == 2 and '✓' in table.get_row(first)[0].plain
        assert '25%' in footer.render().plain and footer.display
        table.move_cursor(row=1)
        await pilot.pause()
        assert await pilot.click('#remove')
        await pilot.pause()
        assert app.focused.id == 'no'
        await pilot.press('escape')
        assert db.get(second)['state'] == 'paused'
        assert await pilot.click('#remove')
        await pilot.pause()
        table.move_cursor(row=0)
        assert await pilot.click('#yes')
        await pilot.pause()
        assert db.get(second)['state'] == 'cancelled' and db.get(first)['state'] == 'done'
        assert table.row_count == 0 and not footer.display and footer.render().plain == ''
        assert app.query_one('#history-table').row_count == 2


def test_remove_waits_for_worker_and_keeps_original_and_published_files(tmp_path):
    source, ready = tmp_path / 'original', tmp_path / 'published'
    source.write_bytes(b'own')
    ready.write_bytes(b'copy')
    db = Database()
    jid = db.add('upload', str(source), 'own', str(tmp_path), {})
    ex = Executor(db.claim_next())
    partial = ex.stage / 'incomplete'
    partial.write_bytes(b'partial')
    assert db.control(jid, 'remove')
    assert db.control(jid, 'resume') is False and db.control(jid, 'forget') is False
    with pytest.raises(Interrupted):
        ex.guard()
    drain(db, {jid})
    assert partial.exists()
    drain(Database(), set())
    assert db.get(jid)['state'] == 'cancelled'
    assert not ex.stage.exists() and ready.read_bytes() == b'copy' and source.read_bytes() == b'own'


def test_remove_cleans_only_unchanged_download_parts(tmp_path):
    db = Database()
    jid = db.add('cloud', 'remote:example', 'own', str(tmp_path), {})
    root = tmp_path / ('.flow-download-' + jid) / ('a' * 64)
    root.mkdir(parents=True)
    part, state, other = [root / name for name in ('video', 'state.json', 'keep')]
    for p in (part, state, other):
        p.write_bytes(b'x')
    remember(db, jid, (part, state))
    state.write_bytes(b'modified')
    db.control(jid, 'remove')
    drain(db, set())
    assert not part.exists() and other.exists() and state.read_bytes() == b'modified'
    assert db.get(jid)['error']


def test_symlink_and_completed_transfer_are_never_removed(tmp_path):
    db = Database()
    jid = db.add('video', 'test', 'own', str(tmp_path), {})
    stage = Path(config()['temp_dir']) / jid
    stage.parent.mkdir(exist_ok=True, parents=True)
    stage.mkdir()
    from flow.removal import register_stage
    register_stage(db, jid, stage)
    stage.rmdir()
    stage.symlink_to(tmp_path, target_is_directory=True)
    source = tmp_path / 'source'
    source.write_bytes(b'x')
    db.control(jid, 'remove')
    drain(db, set())
    assert db.get(jid)['error'] and source.exists()
    finished = db.add('video', 'test2', 'own2', str(tmp_path), {})
    db.update(finished, state='done')
    assert db.control(finished, 'remove') is False


def test_real_partial_local_copy_cancelled_and_cleaned(tmp_path, monkeypatch):
    db = Database()
    source = tmp_path / 'test.bin'
    source.write_bytes(b'1' * (3 * 1024 ** 2))
    target = tmp_path / 'target'
    jid = db.add('upload', str(source), 'copy', str(target), {})
    monkeypatch.setattr('flow.storage.clone_local', lambda *a: False)
    original = Executor.upload_progress
    def cancel(ex, line):
        original(ex, line)
        if any(target.glob('.flow-*.part')):
            db.control(jid, 'remove')
    monkeypatch.setattr(Executor, 'upload_progress', cancel)
    perform(db.claim_next())
    assert db.get(jid)['state'] == 'cancelled'
    assert any(target.glob('.flow-*.part'))
    drain(db, set())
    assert not list(target.iterdir()) and source.stat().st_size == 3 * 1024 ** 2


async def test_drive_form_resets_only_on_success_and_keeps_destination(monkeypatch, tmp_path):
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    monkeypatch.setattr(FlowApp, 'start_worker', lambda app: None)
    app = FlowApp()
    async with app.run_test(size=(102, 42)) as pilot:
        app.query_one('#source-kind').value = 'cloud'
        await pilot.pause()
        app.cloud_source_chosen(('drive:one', {'Name': 'one'}))
        app.cloud_destination_chosen(str(tmp_path))
        app.query_one('#variant-dest-fhd').value = True
        app.audio_selections['test'] = ['ru']
        app.cloud_finished(None, False, 'test')
        assert app.cloud_source and app.query_one('#variant-dest-fhd').value
        jid = Database().add('cloud', 'drive:one', 'one', str(tmp_path), {})
        app.cloud_finished(jid, True, '')
        await pilot.pause()
        assert app.cloud_source is None and app.cloud_destination == str(tmp_path)
        assert not app.audio_selections and not app.query_one('#variant-dest-fhd').value
        assert app.query_one('#variant-dest-original').value
        assert app.query_one('#tabs').active == 'queue'


def test_remove_discards_youtube_fragments_and_mux_cache_only_for_its_job(tmp_path):
    db = Database()
    jid = db.add('video', 'fixture', 'clip', str(tmp_path), {})
    ex = Executor(db.claim_next())
    other = ex.root / ('a' * 32)
    other.mkdir(exist_ok=True)
    (other / 'media.part').write_bytes(b'other')
    for name in ('picture/media.part-Frag2', 'audio-en/media.webm', 'media-audio.tmp.mkv', 'output.json'):
        part = ex.stage / name
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(b'fragment')
    db.control(jid, 'remove')
    drain(db, {jid})
    assert ex.stage.exists()
    drain(db, set())
    assert not ex.stage.exists() and (other / 'media.part').read_bytes() == b'other'


def test_replacement_volume_never_adopted_or_cleaned_as_torrent_output(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from flow import safety
    from flow.removal import torrent_parts

    db = Database()
    drive = {'mount': str(tmp_path), 'device': 7, 'uuid': 'first'}
    jid = db.add('torrent', 'sample', 'example', str(tmp_path),
                 {'volume': drive}, {'torrent_exclusive': True})
    ex = Executor(db.claim_next())
    part = tmp_path / 'test.bin.part'
    part.write_bytes(b'keep')
    client = SimpleNamespace(info=lambda tid: {
        'hashString': tid, 'downloadDir': str(tmp_path), 'status': 0, 'percentDone': .5,
        'files': [{'name': 'test.bin', 'length': 8, 'bytesCompleted': 4}],
    })
    current = dict(drive, uuid='replacement')
    monkeypatch.setattr(safety, 'volume_identity', lambda _: current)
    with pytest.raises(safety.WaitDisk):
        torrent_parts(ex, client, 'torrent', tmp_path)
    current.update(drive)
    torrent_parts(ex, client, 'torrent', tmp_path)
    # Even an identical inode, size and timestamp cannot grant permission to
    # delete files from another volume mounted before deferred cleanup runs.
    current.update(uuid='replacement')
    db.control(jid, 'remove')
    drain(db, set())
    assert db.get(jid)['error']
    assert part.read_bytes() == b'keep'
