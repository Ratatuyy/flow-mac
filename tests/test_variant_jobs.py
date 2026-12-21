import pytest
from flow.config import config
from flow.db import Database
from flow.worker import perform
from flow.variant_jobs import children, details, visible_queue
from test_variants import source_info


def family(tmp_path, monkeypatch, *, move=False, plan=None):
    import flow.variants as v
    import flow.variant_jobs as tasks
    p=tmp_path/'movie.mkv';p.write_bytes(b'original payload')
    monkeypatch.setattr(v,'probe',lambda p: source_info())
    monkeypatch.setattr(tasks,'probe',lambda p: source_info())
    def encode(path, folder, info, key, *args):
        folder.mkdir(parents=True,exist_ok=True)
        out=folder/(key+'.mp4');out.write_bytes(key.encode());return out
    monkeypatch.setattr(v,'encode',encode)
    opts={**config(),'split_variants':True,'video_variants':plan or {
        'original':['destination'],'high':['destination'],'qhd':['destination'],'fhd':['local']},
        'variants_local_dir':str(tmp_path/'keep'),'delete_original':move}
    d=Database();pid=d.add('upload',str(p),'Movie',str(tmp_path/'out'),opts,{'id':'fixture'})
    return d,pid,p


def test_family_is_atomic_ordered_and_idempotent(tmp_path,monkeypatch):
    d,pid,p=family(tmp_path,monkeypatch)
    assert len(d.jobs())==4
    assert d.jobs()[0]['id']==pid
    assert [j['options']['variant_profile'] for j in children(d,pid)]==['high','qhd','fhd']
    ids=[j['id'] for j in children(d,pid)]
    d.expand_versions(pid)
    assert [j['id'] for j in children(d,pid)]==ids
    assert len({j['group_id'] for j in d.jobs()})==1


def test_original_then_versions_and_deferred_source_removal(tmp_path,monkeypatch):
    d,pid,p=family(tmp_path,monkeypatch,move=True)
    perform(d.claim_next())
    assert d.get(pid)['state']=='done',d.get(pid)['error']
    assert p.exists() and (tmp_path/'out/movie.mkv').exists()
    assert len(visible_queue(d.jobs()))==4  # keep completed original beside its versions
    for index in range(3):
        job=d.claim_next()
        assert job['kind']=='variant'
        perform(job)
        assert d.get(job['id'])['state']=='done',d.get(job['id'])['error']
        if index<2:assert p.exists()
    assert not p.exists()
    assert d.get(pid)['meta']['variant_cleanup_done']
    assert not visible_queue(d.jobs())
    assert len(list((tmp_path/'out').glob('*.mp4')))==2
    assert len(list((tmp_path/'keep').glob('*.mp4')))==1


def test_pause_future_version_only_affects_that_version(tmp_path,monkeypatch):
    d,pid,p=family(tmp_path,monkeypatch)
    paused=children(d,pid)[0]
    d.control(paused['id'],'pause')
    perform(d.claim_next())
    second=d.claim_next();assert second['options']['variant_profile']=='qhd'
    perform(second)
    assert d.get(paused['id'])['state']=='paused' and p.exists()
    d.control(paused['id'],'queue')
    first=d.claim_next();assert first['id']==paused['id']
    perform(first)
    perform(d.claim_next())
    assert all(j['state']=='done' for j in d.jobs())


def test_dependency_blocks_premature_manual_start_but_allows_ready_source(tmp_path,monkeypatch):
    from flow.worker import Executor
    d,pid,p=family(tmp_path,monkeypatch)
    child=children(d,pid)[0];d.control(child['id'],'resume')
    parent=d.claim_next(2);assert parent['id']==pid
    assert d.claim_next(2,allow_serial=False) is None
    # Source is complete locally, original upload can still be in progress.
    Executor(parent).deliver(p,str(tmp_path/'out/movie.mkv'),{})
    child=d.claim_next(2,allow_serial=False)
    assert child['options']['variant_parent']==pid
    assert d.get(pid)['state']!='done'


def test_cancelled_version_retains_original(tmp_path,monkeypatch):
    d,pid,p=family(tmp_path,monkeypatch,move=True)
    perform(d.claim_next())
    kid=children(d,pid)[0];d.control(kid['id'],'cancel')
    for _ in range(2):perform(d.claim_next())
    assert p.exists() and not d.get(pid)['meta'].get('variant_cleanup_done')
    assert 'отменена' in details(d.get(kid['id']),d)


def test_failed_version_preserves_source_and_other_history(tmp_path,monkeypatch):
    import flow.variants as v
    from flow.safety import FlowError
    d,pid,p=family(tmp_path,monkeypatch,move=True)
    perform(d.claim_next())
    monkeypatch.setattr(v,'encode',lambda *a: (_ for _ in ()).throw(FlowError('encoder failed')))
    kid=d.claim_next();perform(kid)
    assert d.get(kid['id'])['state']=='error' and p.exists()
    assert d.get(pid)['state']=='done'
    assert not list((tmp_path/'out').glob('*.mp4'))


def test_details_show_plan_destinations_ratio_and_retention(tmp_path,monkeypatch):
    d,pid,p=family(tmp_path,monkeypatch)
    pending=details(children(d,pid)[0],d)
    assert '4K' in pending and str(tmp_path/'out') in pending and 'уточняется' in pending
    perform(d.claim_next());kid=d.claim_next();perform(kid)
    text=details(d.get(kid['id']),d)
    assert '3840×2160' in text and 'по готовым файлам' in text and 'Меньше оригинала' in text
    assert 'остаётся' in text and 'Локальная копия этой версии' in text
    local=children(d,pid)[-1]
    assert str(tmp_path/'keep') in details(local,d)


def test_cannot_forget_parent_while_versions_need_it(tmp_path,monkeypatch):
    d,pid,p=family(tmp_path,monkeypatch)
    perform(d.claim_next())
    with pytest.raises(ValueError,match='исходник'):d.control(pid,'forget')
    assert d.get(pid)


def test_family_records_survive_until_shared_cleanup_finishes(tmp_path,monkeypatch):
    d,pid,p=family(tmp_path,monkeypatch)
    for job in d.jobs():d.update(job['id'],state='done')
    kid=children(d,pid)[0]['id']
    for jid in (pid,kid):
        with pytest.raises(ValueError,match='очистки'):d.control(jid,'forget')
    d.update_meta(pid,variant_cleanup_done=True)
    d.control(kid,'forget')
    assert d.get(kid) is None and p.exists()


def test_only_full_hd_does_not_upload_original(tmp_path,monkeypatch):
    d,pid,p=family(tmp_path,monkeypatch,plan={'fhd':['destination']})
    perform(d.claim_next())
    assert not (tmp_path/'out/movie.mkv').exists()
    assert d.get(pid)['meta']['original_download_only']
    assert not d.get(pid)['output']
    perform(d.claim_next())
    assert len(list((tmp_path/'out').glob('*.mp4')))==1 and p.exists()


def test_cancel_source_before_download_cancels_waiting_versions(tmp_path,monkeypatch):
    d,pid,p=family(tmp_path,monkeypatch)
    d.control(pid,'cancel')
    assert all(j['state']=='cancelled' for j in d.jobs())
    assert d.claim_next() is None and p.exists()


def test_family_footer_counts_every_version_once(tmp_path,monkeypatch):
    from flow.queue_stats import display_group,group_totals
    d,pid,p=family(tmp_path,monkeypatch)
    perform(d.claim_next())
    for _ in range(3): perform(d.claim_next())
    jobs=d.jobs();events=d.job_events([j['id'] for j in jobs])
    assert not display_group(jobs)
    totals=group_totals(jobs,events)
    # Original payload 16B plus each of the three 3/4-byte synthetic encodings.
    assert totals['received']==totals['total']==16+4+3+3
    assert totals['ready']==totals['count']==4 and totals['fraction']==1


def test_apfs_clone_is_independent_and_preserves_source(tmp_path):
    import sys
    from flow.storage import clone_local
    p=tmp_path/'source';p.write_bytes(b'original')
    out=tmp_path/'copy'
    if sys.platform!='darwin':
        assert not clone_local(p,out);return
    if not clone_local(p,out):
        pytest.skip('Filesystem does not support copy-on-write cloning')
    assert p.stat().st_ino!=out.stat().st_ino
    out.write_bytes(b'changed')
    assert p.read_bytes()==b'original'
    assert not clone_local(p,out)


async def test_queue_rows_details_and_controls_address_the_selected_version(tmp_path,monkeypatch):
    import time
    from flow.ui import FlowApp
    from textual.widgets import DataTable,TabbedContent,Button,Static
    d,pid,p=family(tmp_path,monkeypatch)
    perform(d.claim_next())
    child=children(d,pid)[0]
    d.update_meta(child['id'],upload_resume_supported=True)
    d.update(child['id'],state='uploading')
    d.update(child['id'],speed=1000,bytes_done=3,bytes_total=10,progress=.3,progress_at=time.time())
    monkeypatch.setattr('flow.ui.remotes',lambda:[])
    app=FlowApp()
    async with app.run_test(size=(140,45)) as pilot:
        app.query_one('#tabs',TabbedContent).active='queue'
        app.refresh_queue();await pilot.pause()
        table=app.query_one('#jobs',DataTable)
        assert table.row_count==4
        table.move_cursor(row=1);await pilot.pause()
        assert app.selected_job()['id']==child['id']
        app.query_one('#pause',Button).press();await pilot.pause()
        assert d.get(child['id'])['control']=='pause' and d.get(pid)['state']=='done'
        d.update(child['id'],state='paused',control='')
        app.refresh_queue();await pilot.pause()
        app.query_one('#details',Button).press();await pilot.pause()
        assert app.screen.job['id']==child['id']
        text=str(app.screen.query_one('#detail-file',Static).render())
        assert 'Версия:' in text and str(tmp_path/'out') in text and 'Меньше оригинала' in text
        app.screen.action_close();await pilot.pause()
        app.query_one('#resume',Button).press();await pilot.pause()
        assert d.get(child['id'])['state']=='queued' and d.get(child['id'])['run_requested']==1
        assert all(j['state']=='queued' for j in children(d,pid)[1:])


def test_remove_parent_cancels_its_versions_and_keeps_local_input(tmp_path, monkeypatch):
    from flow.removal import drain
    db, jid, source = family(tmp_path, monkeypatch)
    db.control(jid, 'remove')
    drain(db, set())
    assert source.exists() and all(j['state'] == 'cancelled' for j in db.jobs())
    assert db.claim_next() is None
