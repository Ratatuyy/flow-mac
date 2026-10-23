from pathlib import Path
import pytest
from flow.variants import selection, settings, geometry, copy_name, command, fingerprint
from flow.safety import FlowError, Interrupted
from flow.config import config
from flow.db import Database
from flow.worker import Executor, perform


def source_info(width=3840, height=2160, hdr=True):
    return {'format': {'duration': '20'}, 'streams': [
        {'index': 0, 'codec_type': 'video', 'codec_name': 'hevc', 'width': width, 'height': height,
         'r_frame_rate': '24/1', 'pix_fmt': 'yuv420p10le' if hdr else 'yuv420p',
         'color_transfer': 'smpte2084' if hdr else 'bt709', 'color_primaries': 'bt2020' if hdr else 'bt709'},
        {'index': 1, 'codec_type': 'audio', 'tags': {'language': 'rus'}},
        {'index': 2, 'codec_type': 'audio', 'tags': {'language': 'rus'}},
        {'index': 3, 'codec_type': 'audio', 'tags': {'language': 'eng'}},
        {'index': 4, 'codec_type': 'subtitle', 'codec_name': 'hdmv_pgs_subtitle', 'tags': {'language': 'eng'}},
        {'index': 5, 'codec_type': 'subtitle', 'codec_name': 'subrip', 'tags': {'language': 'rus'}},
    ]}


def test_plan_validation_and_legacy():
    assert selection({}) is None
    assert selection({'video_variants': {'high': ['destination']}}) == {'high': ['destination']}
    for plan in ({}, {'unknown': ['destination']}, {'fhd': ['cloud']}, {'fhd': 'local'}, ['fhd']):
        with pytest.raises(FlowError):
            selection({'video_variants': plan})
    with pytest.raises(FlowError):
        selection({'video_variants': {'fhd': ['local']}})
    with pytest.raises(FlowError):
        selection({'video_variants': {'fhd': ['destination']}, 'mode': 'stream'})


def test_geometry_hdr_audio_and_distinct_names(monkeypatch):
    monkeypatch.setattr("flow.variants.tool", lambda name: name)
    info = source_info()
    s = settings(info, 'high')
    assert s['hdr'] and s['audio'] == [1, 3] and s['subtitles'] == [5]
    assert geometry(info['streams'][0], 'qhd') == (2560, 1440)
    assert geometry(source_info(1920, 800)['streams'][0], 'high') == (1920, 800)
    assert copy_name('scope.mkv', source_info(3840, 1600), 'high').startswith('[4K')
    names = [copy_name('movie.mkv', source_info(1280, 720), key) for key in ('high', 'qhd', 'fhd', 'small')]
    assert len(set(names)) == 4
    args = command(Path('in.mkv'), Path('out.mp4'), info, 'high')
    assert 'hvc1' in args and 'main10' in args and 'smpte2084' in args
    assert '-y' in args  # only the app-owned temporary output; never the original


def test_incompatible_dolby_vision_is_rejected():
    info = source_info()
    info['streams'][0]['side_data_list'] = [{'side_data_type': 'DOVI configuration record', 'dv_bl_signal_compatibility_id': 0}]
    with pytest.raises(FlowError):
        settings(info, 'high')


def setup_upload(tmp_path, monkeypatch, *, plan=None, delete=False):
    import flow.variants as v
    p = tmp_path / 'source.mkv'; p.write_bytes(b'original')
    dest = tmp_path / 'cloud'; dest.mkdir()
    local = tmp_path / 'local'
    opts = {**config(), 'video_variants': plan or {'original': ['destination'], 'high': ['destination'], 'fhd': ['local']},
            'variants_local_dir': str(local), 'delete_original': delete}
    monkeypatch.setattr(v, 'probe', lambda p: source_info())
    def encoded(path, folder, info, key, *args):
        folder.mkdir(parents=True, exist_ok=True)
        out = folder / (key + '.mp4'); out.write_bytes(key.encode() * 3)
        return out
    monkeypatch.setattr(v, 'encode', encoded)
    db = Database(); jid = db.add('upload', str(p), 'movie', str(dest), opts, {'id': 'movie'})
    return db, jid, p, dest, local


def test_pipeline_all_targets_and_safe_move(tmp_path, monkeypatch):
    db, jid, p, dest, local = setup_upload(tmp_path, monkeypatch, delete=True)
    perform(db.claim())
    j = db.get(jid)
    assert j['state'] == 'done', j['error']
    assert not p.exists() and (dest / p.name).read_bytes() == b'original'
    assert len(list(dest.glob('*.mp4'))) == 1 and len(list(local.glob('*.mp4'))) == 1
    assert len(j['meta']['variant_receipts']) == 3
    assert len(db.media()) == 3


def test_interruption_keeps_source_and_verified_receipts(tmp_path, monkeypatch):
    db, jid, p, dest, local = setup_upload(tmp_path, monkeypatch)
    old_publish = Executor.publish
    def interrupt(self, path, dest, meta, **kwargs):
        if meta.get('variant') == 'high':
            raise Interrupted('pause')
        return old_publish(self, path, dest, meta, **kwargs)
    monkeypatch.setattr(Executor, 'publish', interrupt)
    perform(db.claim())
    assert p.exists() and (dest / p.name).exists()
    assert len(db.get(jid)['meta']['variant_receipts']) == 1
    monkeypatch.setattr(Executor, 'publish', old_publish)
    db.control(jid, 'resume')
    perform(db.claim())
    assert db.get(jid)['state'] == 'done', db.get(jid)['error']
    assert len(db.get(jid)['meta']['variant_receipts']) == 3


def test_failed_variant_never_deletes_original(tmp_path, monkeypatch):
    import flow.variants as v
    db, jid, p, dest, local = setup_upload(tmp_path, monkeypatch, delete=True)
    monkeypatch.setattr(v, 'encode', lambda *a: (_ for _ in ()).throw(FlowError('encoder failed')))
    perform(db.claim())
    assert db.get(jid)['state'] == 'error' and p.exists()
    assert (dest / p.name).read_bytes() == b'original'


def test_changed_destination_is_not_overwritten(tmp_path, monkeypatch):
    db, jid, p, dest, local = setup_upload(tmp_path, monkeypatch)
    job = db.claim(); ex = Executor(job)
    ex.deliver(p, str(dest / p.name), {})
    target = next(dest.glob('*.mp4')); target.write_bytes(b'changed externally')
    with pytest.raises(FlowError):
        Executor(db.get(jid)).deliver(p, str(dest / p.name), {})
    assert p.exists() and target.read_bytes() == b'changed externally'


def test_cache_receipt_binds_source(tmp_path):
    p = tmp_path / 'source'; p.write_bytes(b'a')
    before = fingerprint(p); p.write_bytes(b'b')
    assert fingerprint(p) != before


async def test_ui_defaults_and_selective_local_retention(tmp_path, monkeypatch):
    from flow.ui import FlowApp
    from textual.widgets import Input, Checkbox, Collapsible
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    monkeypatch.setattr(FlowApp, 'start_worker', lambda self: None)
    app = FlowApp()
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.pause(.2)
        assert app.query_one('#variants-enabled', Checkbox).value
        assert app.query_one('#variant-dest-original', Checkbox).value
        assert app.query_one('#variant-dest-high', Checkbox).value
        assert app.query_one('#variant-dest-fhd', Checkbox).value
        assert not app.query_one('#variant-dest-qhd', Checkbox).value
        app.query_one('#viewing-options', Collapsible).collapsed = False
        app.query_one('#variant-dest-high', Checkbox).value = False
        app.query_one('#variant-local-qhd', Checkbox).value = True
        app.query_one('#variants-local-dir', Input).value = str(tmp_path / 'keep')
        app.query_one('#destination', Input).value = str(tmp_path / 'destination')
        app.results = [{'selected': True, 'kind': 'direct', 'group': 'test', 'state': 'new',
                        'item': {'id': 'test', 'title': 'clip', 'webpage_url': 'https://example.com/clip.mp4'}}]
        app.enqueue()
        job = Database().jobs()[0]
        assert job['options']['video_variants']['qhd'] == ['local']
        assert job['options']['video_variants']['high'] == []


def test_prepared_copies_do_not_confuse_original_matches(tmp_path, monkeypatch):
    from flow.catalog import compare
    db, jid, p, dest, local = setup_upload(tmp_path, monkeypatch)
    perform(db.claim())
    copies = [{'Path': str(f.relative_to(dest)), 'Name': f.name, 'Size': f.stat().st_size,
               'IsDir': False, 'Hashes': {}} for f in dest.iterdir()]
    monkeypatch.setattr('flow.catalog.listing', lambda *a, **kw: copies)
    result = compare([{'id': str(p), 'title': 'source'}], str(dest))
    assert result[0]['state'] == 'present'


def test_footer_counts_verified_copies_during_encoding(tmp_path, monkeypatch):
    from flow.queue_stats import group_totals
    import time
    db, jid, p, dest, local = setup_upload(tmp_path, monkeypatch)
    j = db.get(jid)
    j.update(state='processing', bytes_done=0)
    j['meta'].update(variants_total_bytes=100, variant_receipts={'done': {'size': 60}},
                     variant_active_target='done', variants_size_approximate=True)
    totals = group_totals([j], {jid: [{'state':'uploading','at': time.time()-10},
                                      {'state':'processing','at': time.time()-1}]})
    assert totals['received'] == 60 and totals['total'] == 100
    assert totals['approximate'] and totals['eta'] is None


def test_multi_file_folder_retention_and_totals(tmp_path, monkeypatch):
    import flow.variants as v
    root = tmp_path / 'input'; (root / 'a').mkdir(parents=True); (root / 'b').mkdir()
    for folder in ('a', 'b'):
        (root / folder / 'episode.mkv').write_bytes(b'original')
    monkeypatch.setattr(v, 'probe', lambda p: source_info())
    def encoded(path, folder, info, key, *args):
        folder.mkdir(parents=True, exist_ok=True)
        out=folder/'test.mp4'; out.write_bytes(b'copy'); return out
    monkeypatch.setattr(v, 'encode', encoded)
    opts={**config(),'video_variants':{'fhd':['local']}, 'variants_local_dir':str(tmp_path/'keep')}
    db=Database(); jid=db.add('upload',str(root),'folder',str(tmp_path/'dest'),opts,{})
    perform(db.claim())
    j=db.get(jid)
    assert j['state']=='done',j['error']
    assert len(list((tmp_path/'keep').rglob('*.mp4')))==2
    assert j['meta']['variants_total_bytes']==8
    assert len(j['meta']['variant_receipts'])==2


def test_encoding_cache_and_cancel_keep_original(tmp_path, monkeypatch):
    import flow.variants as v
    from types import SimpleNamespace
    p=tmp_path/'source.mkv'; p.write_bytes(b'original')
    folder=tmp_path/'cache'; calls=[]
    monkeypatch.setattr(v, 'tool', lambda name: name)
    monkeypatch.setattr(v, 'validate_copy', lambda *a: source_info())
    def monitored(args, guard, progress, **kwargs):
        calls.append(args)
        Path(args[-1]).write_bytes(b'complete')
        guard()
    monkeypatch.setattr(v, 'monitored', monitored)
    first=v.encode(p,folder,source_info(),'high',lambda:None,lambda n:None,0)
    assert v.encode(p,folder,source_info(),'high',lambda:None,lambda n:None,0)==first
    assert len(calls)==1
    p.write_bytes(b'changed source')
    v.encode(p,folder,source_info(),'high',lambda:None,lambda n:None,0)
    assert len(calls)==2
    def cancel():
        raise Interrupted('pause')
    with pytest.raises(Interrupted):
        v.encode(p,folder,source_info(),'fhd',cancel,lambda n:None,0)
    assert p.read_bytes()==b'changed source' and not list(folder.glob('*.partial.mp4'))
    monkeypatch.setattr(v.shutil,'disk_usage', lambda p: SimpleNamespace(free=0))
    with pytest.raises(FlowError):
        v.encode(p,folder,source_info(),'qhd',lambda:None,lambda n:None,1)
    assert len(calls)==3


def test_encode_progress_uses_video_frames_even_when_mux_time_is_missing_or_stuck(tmp_path,monkeypatch):
    import flow.variants as v
    monkeypatch.setattr(v,'tool',lambda name:name)
    info=source_info();info['streams'][0]['avg_frame_rate']='24/1';info['format']['duration']='100'
    p=tmp_path/'owned.mkv';p.write_bytes(b'owned');values=[]
    monkeypatch.setattr(v,'validate_copy',lambda *a:info)
    def monitored(args,guard,progress,**kwargs):
        for line in ['frame=24','out_time_us=N/A','frame=48','out_time_us=90000000','frame=72','out_time_us=90000000']:
            progress(line)
        Path(args[-1]).write_bytes(b'complete')
    monkeypatch.setattr(v,'monitored',monitored)
    v.encode(p,tmp_path/'cache',info,'fhd',lambda:None,values.append,0)
    assert values==pytest.approx([.01,.02,.03])
