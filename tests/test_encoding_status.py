import hashlib
from pathlib import Path
import pytest
from textual.widgets import Static, TabbedContent
from flow.config import config
from flow.db import Database
from flow.encoding_status import register_running, status, amount_label, rate_label, description, percent_label
from flow.history import history_window
from flow.ui import FlowApp, Details
from flow.queue_view import QueueTable
from test_variants import source_info


def running(tmp_path):
    d=Database();source=tmp_path/'original.mkv';source.write_bytes(b'original')
    opts={**config(),'video_variants':{'qhd':['destination']},'split_variants':True}
    pid=d.add('upload',str(source),'Synthetic video',str(tmp_path/'out'),opts)
    kid=next(j for j in d.jobs() if j['kind']=='variant')
    info=source_info();info['format']['duration']='100'
    d.update_meta(pid,variant_sources=[{'path':str(source),'dest':str(tmp_path/'out/movie.mkv'),'meta':{},'info':info,'snapshot':[0,0,20*1024**2]}])
    d.update_meta(kid['id'],variant_step='encode',_size={'bytes':10*1024**2})
    d.update(kid['id'],state='processing',progress_at=100,progress=0)
    with d.connect() as c:c.execute("UPDATE events SET at=100 WHERE job_id=? AND state='processing'",(kid['id'],))
    folder=Path(config()['temp_dir'])/kid['id']/'viewing'
    folder.mkdir(parents=True)
    token=hashlib.sha256((str(source.resolve())+'qhd').encode()).hexdigest()[:24]
    partial=folder/(token+'.partial.mp4');partial.write_bytes(b'x'*(2*1024**2))
    return d,kid['id'],partial


def advance(d,jid):
    register_running(d.get(jid),d)
    for at in range(102,121,2):d.update(jid,progress_at=at,progress=(at-100)/100)


def test_old_worker_progress_becomes_persistent_media_rate_without_restart(tmp_path):
    d,jid,p=running(tmp_path);advance(d,jid)
    j=d.get(jid);v=status(j,d,now=120)
    assert j['state']=='processing' and p.exists() and j['progress']==.2
    assert v['processed']==20 and v['duration']==100 and v['size']==2*1024**2
    assert v['estimate']==10*1024**2 and v['eta']==pytest.approx(80)
    assert v['rate']==pytest.approx(1) and v['recent']
    assert rate_label(v['rate'])=='1,00 с/с' and ' / ≈ ' in amount_label(v)
    assert 'Обработано видео' in description(v)
    with d.connect() as c:
        w=history_window(c,jid,'encoding',None,40)
        assert w['count']==10 and w['peak']==pytest.approx(1)
    assert status(j,d,now=130)['rate'] is None
    assert status({**j,'state':'paused'},d,now=120) is None


def test_encode_restart_and_missing_partial_do_not_invent_progress_or_rate(tmp_path):
    d,jid,p=running(tmp_path);advance(d,jid)
    d.update_meta(jid,encoding_started_at=200)
    d.update(jid,progress_at=200,progress=0)
    d.update(jid,progress_at=202,progress=.02)
    with d.connect() as c:
        recent=c.execute("SELECT speed FROM transfer_samples WHERE job_id=? AND phase='encoding' AND at>=200",(jid,)).fetchall()
        assert len(recent)==1 and recent[0]['speed']==pytest.approx(1)
    p.unlink()
    v=status(d.get(jid),d,now=202)
    assert v['size']==0 and v['estimate']==10*1024**2 and v['rate'] is None
    d.update(jid,progress_at=204,progress=.999)
    v=status(d.get(jid),d,now=204)
    assert v['finishing'] and v['eta'] is None


@pytest.mark.parametrize('width',[140,80])
async def test_encoding_values_use_existing_columns_and_details(monkeypatch,tmp_path,width):
    monkeypatch.setattr('flow.ui.remotes',lambda:[])
    d,jid,p=running(tmp_path);advance(d,jid)
    monkeypatch.setattr('flow.encoding_status.time.time',lambda:120)
    app=FlowApp()
    async with app.run_test(size=(width,45)) as pilot:
        app.query_one('#tabs',TabbedContent).active='queue';app.refresh_queue();await pilot.pause()
        table=app.query_one('#jobs',QueueTable);row=table.get_row(jid)
        assert len(table.columns)==(7 if width>=114 else 5)
        if width>=114:
            assert str(row[2]).startswith('20%')
            assert '≈' in row[3].plain and row[4]=='1,00 с/с' and row[5]=='≈ 1м20с'
        else:
            assert row[2].plain.splitlines()[0]=='20%'
            assert '1,00 с/с' in row[2].plain and '≈' in row[2].plain and row[3]=='≈ 1м20с'
        app.push_screen(Details(d.get(jid)));await pilot.pause()
        assert app.screen.phase=='encoding'
        text=str(app.screen.query_one('#detail-file',Static).render())
        assert 'Обработано видео: 0м20с / 1м40с' in text and 'Создано:' in text
        assert 'с/с' in str(app.screen.query_one('#detail-current-speed',Static).render())
        assert 'МБ/с' not in str(app.screen.query_one('#detail-stats',Static).render())
        assert p.exists() and d.get(jid)['progress']==.2


def test_growing_output_does_not_report_zero_for_a_flat_mux_timestamp(tmp_path):
    import os
    d,jid,p=running(tmp_path);advance(d,jid)
    for at in range(122,161,2):d.update(jid,progress_at=at,progress=.2)
    os.utime(p,(160,160))
    value=status(d.get(jid),d,now=160)
    assert value['rate']>0 and value['estimated_rate'] and value['eta']>0
    assert value['delayed'] and not value['recent']
    # Even delayed heartbeats are not a stop if the output is being written.
    os.utime(p,(171,171))
    value=status(d.get(jid),d,now=171)
    assert value['rate']>0 and value['fresh'] and value['eta']>0
    os.utime(p,(100,100))
    assert status(d.get(jid),d,now=175)['rate'] is None


def test_initial_output_has_explicit_approximate_progress_until_video_time_arrives(tmp_path):
    import os
    d,jid,p=running(tmp_path);register_running(d.get(jid),d)
    os.utime(p,(110,110))
    v=status(d.get(jid),d,now=110)
    assert v['approximate_progress'] and v['fraction']==pytest.approx(.2)
    assert v['rate']>0 and v['eta']>0 and v['estimated_rate']
    assert percent_label(.003)=='0,3%'
