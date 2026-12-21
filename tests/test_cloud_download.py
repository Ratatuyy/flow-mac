import contextlib
import hashlib
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from flow import cloud_download as d
from flow import watch_cache as cache
from flow.config import config
from flow.db import Database
from flow.safety import FlowError
from flow.worker import perform


class Source:
    def __init__(self, data, reads, *, gate=None, delay=0, checksum=None):
        self.data, self.reads, self.gate, self.delay = data, reads, gate, delay
        self.url = 'https://www.googleapis.com/drive/v3/files/synthetic'
        self.drive = SimpleNamespace(request=lambda *a, **kw: httpx.Response(200,
            request=httpx.Request('GET', self.url), json={'size': str(len(data)),
            'md5Checksum': checksum or hashlib.md5(data).hexdigest()}))
    def iter_range(self, start, length, stop):
        self.reads.append(start)
        if self.gate and start:
            while not self.gate.wait(.01):
                if stop.is_set():
                    raise FlowError('Просмотр завершён')
        for pos in range(start, start + length, 1024):
            if stop.is_set():
                raise FlowError('Просмотр завершён')
            if self.delay:
                time.sleep(self.delay)
            yield self.data[pos:min(start + length, pos + 1024)]
    def close(self):
        pass


@pytest.fixture
def fixture(monkeypatch, tmp_path):
    monkeypatch.setattr(cache, 'CHUNK', 16 * 1024)
    monkeypatch.setattr('flow.power.active_transfer', contextlib.nullcontext)
    data, reads = bytes(range(251)) * 4400, []
    info = {'Size': len(data), 'ID': 'owned', 'ModTime': 'version-1', 'IsDir': False,
            'Hashes': {'md5': hashlib.md5(data).hexdigest()}}
    monkeypatch.setattr(d, 'stat_file', lambda source: info)
    factory = lambda path, actual: Source(data, reads, delay=.005)
    monkeypatch.setattr('flow.drive_stream.drive_ranges', factory)
    folder = tmp_path / 'chosen';folder.mkdir()
    db = Database()
    opts = {**config(), 'video_variants': None, 'name': 'Own movie.mp4', 'expected_bytes': len(data),
            'split_variants': False, 'movie_folders': False, 'delete_original': False}
    def add():
        return db.add('cloud', 'cloud:Films/Own movie.mp4', 'Own movie.mp4', str(folder), opts,
                      {'title': 'Own movie.mp4', 'cloud_identity': {k: info[k] for k in ('Size', 'ID', 'ModTime')},
                       '_size': {'bytes': len(data), 'approximate': False}})
    return SimpleNamespace(data=data, reads=reads, info=info, db=db, folder=folder, add=add)


def test_cloud_download_enters_normal_queue_records_graph_and_publishes_verified_file(fixture):
    f=fixture;jid=f.add();perform(f.db.claim())
    job=f.db.get(jid)
    assert job['state']=='done',job['error']
    assert (f.folder/'Own movie.mp4').read_bytes()==f.data
    assert job['output']==str(f.folder/'Own movie.mp4')
    assert job['bytes_done']==job['bytes_total']==len(f.data)
    assert not list(f.folder.glob('.flow-download-*'))
    with f.db.connect() as conn:
        samples=conn.execute("SELECT speed FROM transfer_samples WHERE job_id=? AND phase='downloading'",(jid,)).fetchall()
    assert any(row['speed']>0 for row in samples)
    assert len(f.db.media())==1


def test_pause_resume_preserves_completed_cloud_parts(fixture, monkeypatch):
    f=fixture;jid=f.add();gate=threading.Event()
    monkeypatch.setattr('flow.drive_stream.drive_ranges',lambda *a:Source(f.data,f.reads,gate=gate))
    thread=threading.Thread(target=perform,args=(f.db.claim(),));thread.start()
    deadline=time.monotonic()+5
    while (f.db.get(jid)['bytes_done']<cache.CHUNK) and time.monotonic()<deadline:
        time.sleep(.05)
    f.db.control(jid,'pause');thread.join(5)
    assert not thread.is_alive() and f.db.get(jid)['state']=='paused'
    assert not (f.folder/'Own movie.mp4').exists()
    assert list(f.folder.glob('.flow-download-*'))
    gate.set();f.db.control(jid,'resume');perform(f.db.claim())
    assert f.db.get(jid)['state']=='done',f.db.get(jid)['error']
    assert f.reads.count(0)==1
    assert (f.folder/'Own movie.mp4').read_bytes()==f.data


def test_checksum_failure_and_existing_destination_never_publish_bad_data(fixture, monkeypatch):
    f=fixture
    monkeypatch.setattr('flow.drive_stream.drive_ranges',lambda *a:Source(f.data,[],checksum='0'*32))
    jid=f.add();perform(f.db.claim())
    assert f.db.get(jid)['state']=='error'
    assert not (f.folder/'Own movie.mp4').exists()
    existing=f.folder/'Own movie.mp4';existing.write_bytes(b'keep original')
    jid=f.add();perform(f.db.claim())
    assert f.db.get(jid)['state']=='error'
    assert existing.read_bytes()==b'keep original'


def test_ready_playback_cache_is_copied_without_network_and_original_retained(fixture, monkeypatch, tmp_path):
    f=fixture
    prepared=tmp_path/'cached-video';prepared.write_bytes(f.data)
    monkeypatch.setattr(cache.WatchCache,'ready',lambda *a:prepared)
    monkeypatch.setattr('flow.drive_stream.drive_ranges',lambda *a:pytest.fail('Unnecessary network download'))
    jid=f.add();perform(f.db.claim())
    assert f.db.get(jid)['state']=='done',f.db.get(jid)['error']
    assert f.db.get(jid)['meta']['cloud_cached_source']
    assert prepared.read_bytes()==(f.folder/'Own movie.mp4').read_bytes()==f.data


def test_changed_source_and_missing_volume_stop_without_creating_file(fixture):
    f=fixture;jid=f.add();f.info['ModTime']='changed';perform(f.db.claim())
    assert f.db.get(jid)['state']=='error'
    assert not list(f.folder.iterdir())
    assert not f.reads


def test_download_name_preserves_extension_without_path_traversal():
    assert d.download_name('a'*250+'.mkv').endswith('.mkv')
    assert len(d.download_name('a'*250+'.mkv'))<=160
    assert '/' not in d.download_name('../../outside.mp4')


def test_disconnected_destination_waits_without_downloading_or_fallback(fixture):
    f=fixture
    jid=f.db.add('cloud','cloud:owned','Own movie.mp4',str(f.folder),
        {**config(),'video_variants':None,'volume':{'mount':'/Volumes/FlowTest','device':-1}}, {})
    perform(f.db.claim())
    assert f.db.get(jid)['state']=='waiting_disk'
    assert not f.reads and not list(f.folder.iterdir())


def test_temporary_cloud_failure_returns_to_normal_retry_queue(fixture, monkeypatch):
    f=fixture
    def offline(*args):
        raise ConnectionError('synthetic network interruption')
    monkeypatch.setattr('flow.drive_stream.drive_ranges',offline)
    jid=f.add();perform(f.db.claim())
    assert f.db.get(jid)['state']=='waiting_network'
    assert not (f.folder/'Own movie.mp4').exists()


def test_folder_download_preserves_tree_with_shared_progress_and_no_overwrite(fixture, monkeypatch):
    f = fixture
    root = 'cloud:Movies/Example'
    rows = [
        {'Path': 'Extras', 'Name': 'Extras', 'IsDir': True, 'Size': -1},
        {'Path': 'Empty', 'Name': 'Empty', 'IsDir': True, 'Size': -1},
        {**f.info, 'Path': 'Movie.mp4', 'Name': 'Movie.mp4'},
        {**f.info, 'Path': 'Extras/Trailer.mp4', 'Name': 'Trailer.mp4'},
        {'Path': 'Empty/empty.txt', 'Name': 'empty.txt', 'IsDir': False, 'Size': 0},
    ]
    def stat(source):
        if source == root:
            return {'IsDir': True}
        return next(row for row in rows if source == root + '/' + row['Path'])

    monkeypatch.setattr(d, 'stat_file', stat)
    listings = []
    def listing(path, recursive):
        listings.append((path, recursive))
        return rows

    monkeypatch.setattr(d, 'listing', listing)
    job_id, created = d.enqueue(f.db, root, {'Name': 'Example', 'IsDir': True}, str(f.folder))
    assert created
    assert f.db.get(job_id)['state'] == 'queued' and not listings
    perform(f.db.claim())
    assert listings == [(root, True)]
    target = f.folder / 'Example'
    job = f.db.get(job_id)
    assert job['state'] == 'done', job['error']
    assert job['output'] == str(target)
    assert job['bytes_done'] == job['bytes_total'] == 2 * len(f.data)
    assert (target / 'Extras/Trailer.mp4').read_bytes() == f.data
    assert (target / 'Empty/empty.txt').stat().st_size == 0
    (target / 'Movie.mp4').write_bytes(b'keep me')
    job_id, _ = d.enqueue(f.db, root, {'Name': 'Example', 'IsDir': True}, str(f.folder))
    perform(f.db.claim())
    assert f.db.get(job_id)['state'] == 'error'
    assert (target / 'Movie.mp4').read_bytes() == b'keep me'


@pytest.mark.parametrize('keep_original', [False, True])
def test_cloud_folder_versions_reuse_verified_source_and_keep_subfolders(fixture, monkeypatch, tmp_path, keep_original):
    from test_variants import source_info

    f = fixture
    root = 'cloud:Movies/Collection'
    items = [{**f.info, 'Path': 'Extras/Movie.mp4', 'Name': 'Movie.mp4'}]
    monkeypatch.setattr(d, 'listing', lambda path, recursive: items)
    monkeypatch.setattr(d, 'stat_file', lambda path: {'IsDir': True} if path == root else f.info)
    monkeypatch.setattr('flow.variants.probe', lambda path: source_info())
    monkeypatch.setattr('flow.variant_jobs.probe', lambda path: source_info())

    def encode(path, folder, info, profile, *args):
        assert path.read_bytes() == f.data
        folder.mkdir(parents=True, exist_ok=True)
        output = folder / 'encoded.mp4'
        output.write_bytes(b'encoded video')
        return output

    monkeypatch.setattr('flow.variants.encode', encode)
    plan = {'fhd': ['destination', 'local']}
    if keep_original:
        plan['original'] = ['destination']
    jid, _ = d.enqueue(f.db, root, {'Name': 'Collection', 'IsDir': True}, str(f.folder),
                       contents=d.folder_contents(root),
                       variants={'video_variants': plan, 'variants_local_dir': str(tmp_path / 'copies')})
    perform(f.db.claim_next())
    parent = f.db.get(jid)
    assert parent['state'] == 'done', parent['error']
    destination = f.folder / 'Collection' / 'Extras'
    assert (destination / 'Movie.mp4').exists() == keep_original
    stage = parent['meta']['variant_sources'][0]['path']
    child = f.db.claim_next()
    assert child['kind'] == 'variant'
    perform(child)
    result = f.db.get(child['id'])
    assert result['state'] == 'done', result['error']
    assert any(p.read_bytes() == b'encoded video' for p in destination.glob('*.mp4'))
    assert next((tmp_path / 'copies' / 'Collection' / 'Extras').glob('*.mp4')).read_bytes() == b'encoded video'
    assert f.reads.count(0) == 1
    assert f.db.get(jid)['meta']['variant_cleanup_done']
    assert Path(stage).exists() == keep_original


def test_download_verifies_after_close_when_filesystem_finalizes_timestamp(fixture, monkeypatch):
    opened = {}
    open_fd, close_fd = os.open, os.close

    def open_file(path, flags, *args, **kwargs):
        fd = open_fd(path, flags, *args, **kwargs)
        if Path(path).name == 'video' and flags & os.O_RDWR:
            opened[fd] = Path(path)
        return fd

    def close_file(fd):
        path = opened.pop(fd, None)
        close_fd(fd)
        if path:
            at = path.stat()
            os.utime(path, ns=(at.st_atime_ns, at.st_mtime_ns + 1_000_000_000))

    monkeypatch.setattr(cache.os, 'open', open_file)
    monkeypatch.setattr(cache.os, 'close', close_file)
    f = fixture
    jid = f.add()
    thread = threading.Thread(target=perform, args=(f.db.claim(),))
    thread.start()
    try:
        thread.join(8)
        assert not thread.is_alive()
        assert f.db.get(jid)['state'] == 'done'
        assert (f.folder / 'Own movie.mp4').read_bytes() == f.data
    finally:
        if thread.is_alive():
            f.db.control(jid, 'pause')
            thread.join(5)


@pytest.mark.parametrize("replace", [False, True])
def test_interrupted_folder_skips_only_unchanged_verified_outputs(fixture, monkeypatch, replace):
    f = fixture
    root = 'cloud:Batch'
    rows = [{**f.info, 'Path': name, 'Name': name, 'ID': name} for name in ('a.bin', 'b.bin', 'c.bin')]
    reads, failures = [], {'b.bin', 'c.bin'}
    def stat(source):
        if source == root:
            return {'IsDir': True}
        name = source.split('/')[-1]
        reads.append(name)
        if name in failures:
            failures.remove(name)
            raise FlowError('dial tcp: lookup example.test: no such host')
        return next(row for row in rows if row['Name'] == name)

    monkeypatch.setattr(d, 'stat_file', stat)
    monkeypatch.setattr(d, 'listing', lambda *a, **kw: rows)
    monkeypatch.setattr('flow.drive_stream.drive_ranges', lambda *a: Source(f.data, f.reads))
    jid, _ = d.enqueue(f.db, root, {'Name': 'Batch', 'IsDir': True}, str(f.folder))
    f.db.update(jid, options={**f.db.get(jid)['options'], 'retries': 1})
    perform(f.db.claim_next())
    job = f.db.get(jid)
    assert job['state'] == 'waiting_network' and job['meta']['cloud_completed'] == 1
    assert 'автоматически' in job['error']
    first = f.folder / 'Batch/a.bin'
    if replace:
        first.unlink()
        first.write_bytes(b'x' * len(f.data))
    f.db.update(jid, next_try=0)
    perform(f.db.claim_next())
    job = f.db.get(jid)
    if replace:
        assert job['state'] == 'error' and 'Перезапись' in job['error']
        assert first.read_bytes() == b'x' * len(f.data)
        return
    assert job['state'] == 'waiting_network' and job['meta']['cloud_completed'] == 2
    f.db.update(jid, next_try=0)
    perform(f.db.claim_next())
    assert f.db.get(jid)['state'] == 'done'
    assert reads == ['a.bin', 'b.bin', 'b.bin', 'c.bin', 'c.bin']
    assert all((f.folder / 'Batch' / row['Name']).read_bytes() == f.data for row in rows)
    assert not f.db.get(jid)['meta']['cloud_verified']


def test_disk_wait_does_not_spend_network_retries_and_retries_are_bounded(fixture, monkeypatch):
    import errno

    f = fixture
    jid = f.add()
    f.db.update(jid, options={**f.db.get(jid)['options'], 'retries': 1})
    errors = iter([OSError(errno.ENXIO, 'gone'), OSError(errno.ENOSPC, 'full'), TimeoutError(), TimeoutError()])
    def fail(*args):
        raise next(errors)

    monkeypatch.setattr(d, 'stat_file', fail)
    for state in ('waiting_disk', 'waiting_space', 'waiting_network', 'error'):
        f.db.update(jid, next_try=0)
        perform(f.db.claim_next())
        assert f.db.get(jid)['state'] == state
    assert 'Продолжить' in f.db.get(jid)['error']
    assert not f.reads


@pytest.mark.parametrize('action', ['pause', 'cancel'])
def test_control_during_network_failure_cannot_strand_job(fixture, monkeypatch, action):
    f = fixture
    jid = f.add()
    def fail(*args):
        f.db.control(jid, action)
        raise ConnectionError('interrupted')

    monkeypatch.setattr(d, 'stat_file', fail)
    perform(f.db.claim_next())
    job = f.db.get(jid)
    assert job['state'] == ('paused' if action == 'pause' else 'cancelled')
    assert not job['control']
    assert not job['error']


def test_remove_stops_cloud_reader_then_cleans_only_job_cache(fixture, monkeypatch):
    from flow.removal import drain
    f = fixture
    jid = f.add()
    gate = threading.Event()
    monkeypatch.setattr('flow.drive_stream.drive_ranges', lambda *a: Source(f.data, f.reads, gate=gate))
    thread = threading.Thread(target=perform, args=(f.db.claim(),))
    thread.start()
    try:
        deadline = time.monotonic() + 8
        while f.db.get(jid)['bytes_done'] < cache.CHUNK and time.monotonic() < deadline:
            time.sleep(.05)
        assert f.db.control(jid, 'remove')
        thread.join(5)
        assert not thread.is_alive() and f.db.get(jid)['state'] == 'cancelled'
        other = f.folder / '.flow-download-unrelated'
        other.mkdir()
        drain(Database(), set())
        assert list(f.folder.iterdir()) == [other]
    finally:
        gate.set()
        thread.join(5)
