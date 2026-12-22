"""Exercise the actual browser handoff functions with disposable media state."""
from pathlib import Path
import subprocess


def test_handoff_releases_every_stream_retains_frame_and_refreshes_resume():
    source = (Path(__file__).parents[1] / 'flow/watch.js').read_text()
    release = source[source.index('function releaseBrowser()'):source.index('function ensureHls()')]
    suspend = source[source.index('function suspendBrowser('):source.index('function pausedFrame()')]
    resume = source[source.index('async function continueInBrowser()'):source.index("$('play-browser').onclick = continueInBrowser;")]
    script = r'''
    const assert=require('node:assert/strict');
    const nodes={video:{hidden:false,paused:false,currentTime:100,videoWidth:3840,videoHeight:2160,
        src:'cloud-stream',controls:true,style:{},pause(){this.paused=true;},
        removeAttribute(name){delete this[name];},load(){this.loads=(this.loads||0)+1;}},
        'play-browser':{},'original-seek':{},'retry-play':{},'codec':{},'title':{textContent:'Owned movie'},'play-status':{}};
    const $=id=>nodes[id], calls=[];
    const endpoint=path=>path;
    let playing='own.mp4',playVersion=1,positionReady=true,browserSuspended=false,resumeWhenReady=true;
    let aborts=0,revokes=0,destroys=0,cleared=0;
    let originalFetch={abort(){aborts++;}},originalObjectURL='blob:owned',loadTimer=42;
    let hls={destroy(){destroys++;}},browserSession='owned-session',serverReadySeconds=40;
    const URL={revokeObjectURL(){revokes++;}};
    const clearInterval=()=>cleared++;
    let positions={'own.mp4':100},failResume=false;
    const fetch=async(path,opts)=>{
        calls.push([path,opts]);
        return {ok:!failResume,json:async()=>({positions:{'own.mp4':215},error:'offline'})};
    };
    let resumed;
    const play=async(...args)=>{resumed=args;};
    ''' + release + suspend + resume + r'''
    (async()=>{
      suspendBrowser('data:image/jpeg;owned-frame');
      assert.equal(nodes.video.hidden,false);
      assert.equal(nodes.video.poster,'data:image/jpeg;owned-frame');
      assert.equal(nodes.video.src,undefined);
      assert.equal(nodes.video.preload,'none');
      assert.equal(nodes.video.controls,false);
      assert.equal(nodes['play-browser'].disabled,false);
      assert.equal(nodes['play-browser'].hidden,false);
      assert.match(nodes['play-browser'].textContent,/Продолжить/);
      assert.equal(positionReady,false); // Cleared video cannot overwrite the IINA position.
      assert.equal(browserSuspended,true);
      assert.equal(resumeWhenReady,false);
      assert.deepEqual([aborts,revokes,destroys,cleared],[1,1,1,1]);
      assert.equal(browserSession,'');
      assert.equal(calls[0][0],'/api/browser-stop');
      failResume=true;
      await continueInBrowser();
      assert.equal(resumed,undefined);
      assert.equal(nodes['play-browser'].disabled,false);
      assert.equal(nodes.video.poster,'data:image/jpeg;owned-frame');
      failResume=false;
      await continueInBrowser();
      assert.equal(positions['own.mp4'],215);
      assert.equal(calls.at(-1)[0],'/api/browser-resume');
      assert.deepEqual(JSON.parse(calls.at(-1)[1].body),{path:'own.mp4'});
      assert.deepEqual(resumed,['own.mp4','Owned movie',null,true]);
      // A stale reply must not open the old file after the user selects another.
      resumed=undefined;
      const pending=continueInBrowser();playVersion++;
      await pending;
      assert.equal(resumed,undefined);
    })().catch(error=>{console.error(error);process.exitCode=1;});
    '''
    subprocess.run(['node', '-e', script], check=True)



def test_browser_handoff_pauses_only_the_matching_flow_player():
    from flow.player_sync import PlayerSync
    from flow.watch import watch_positions
    manager = PlayerSync()
    manager.sock = object()
    manager.current = ('cloud:', 'own.mp4', 'owned-url')
    commands = []
    def request(cmd):
        commands.append(cmd)
        if cmd[0] == 'set_property':
            return None
        return {'path': 'owned-url', 'time-pos': 123, 'duration': 600}[cmd[-1]]
    manager.request = request
    manager.handoff_to_browser('cloud:', 'other.mp4')
    assert commands == [] and manager.current
    manager.handoff_to_browser('cloud:', 'own.mp4')
    assert ['set_property', 'pause', True] in commands
    assert manager.current is None
    assert watch_positions('cloud:')['own.mp4'] == 123
    watch_positions('cloud:', 'own.mp4', 150)
    manager.sample()
    assert watch_positions('cloud:')['own.mp4'] == 150  # Paused IINA no longer overwrites the browser.
    commands.clear()
    manager.current = ('cloud:', 'own.mp4', 'owned-url')
    manager.request = lambda cmd: commands.append(cmd) or 'another-file'
    manager.handoff_to_browser('cloud:', 'own.mp4')
    assert commands == [['get_property', 'path']]


def test_browser_monitor_only_reports_current_media_and_original_position():
    source = (Path(__file__).parents[1] / 'flow/watch.js').read_text()
    buffered = source[source.index('function bufferedSeconds()'):source.index('function showBuffer()')]
    observation = source[source.index('let reporting ='):source.index('setInterval(async()=>{', source.index('let reporting ='))]
    script = r'''
    const assert=require('node:assert/strict');
    const calls=[], endpoint=path=>path, location={search:process.argv[1]};
    const video={currentTime:4, videoWidth:1920, videoHeight:1080, paused:false, readyState:4,
        buffered:{length:1,start(){return 0},end(){return 22}}};
    const $=id=>video, fetch=async (path,req)=>calls.push([path,JSON.parse(req.body)]);
    let positionReady=false, playing='film.mp4', browserSuspended=false, originalPlayback=true,
        originalStart=30, originalDuration=75, browserSession='', serverReadySeconds=0;
    ''' + buffered + observation + r'''
    reportPlayback();
    positionReady=true; video.seeking=true; reportPlayback();
    video.seeking=false; browserSuspended=true; reportPlayback();
    assert.equal(calls.length,0);
    browserSuspended=false; reportPlayback(); reportPlayback();
    if(location.search==='?monitor=1'){
        assert.equal(calls.length,1);
        assert.equal(calls[0][0],'/api/browser-sample');
        const p=calls[0][1];
        assert.equal(p.position,34);assert.equal(p.duration,75);
        assert.equal(p.reserve,18);assert.equal(p.width,1920);assert.equal(p.path,'film.mp4');
    }else assert.equal(calls.length,0);
    '''
    for search in ('?monitor=1', ''):
        subprocess.run(['node', '-e', script, search], check=True, timeout=10)
