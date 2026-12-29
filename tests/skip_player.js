// Run the actual IINA entry point with a deterministic player clock.
"use strict";
const fs = require("node:fs"), path = require("node:path");
const assert = require("node:assert/strict"), vm = require("node:vm");
const dir = path.join(__dirname, "../flow/skip_plugin");
const {preferenceDefaults:prefs, version} = JSON.parse(fs.readFileSync(path.join(dir,"Info.json")));
const [major,minor] = version.split(".").map(Number);
assert.ok(major > 1 || (major === 1 && minor >= 13),"Flow must offer an upgrade to the stream-aware plugin");
const events = {}, messages = {}, controls = [], jumps = [], tags = {}, timers = new Map();
const hooks = {};
let startOption="none", playerSeeking=false;
let source="local.mkv", relayData=null;
let delay, clickable = false, serial = 0, time = 0, paused = false, speed = 1, banner, now = 0, respond;
const click = (op="primary",message=banner) => messages.action({op,id:message.id,token:message.token});
const iina = {
  file: {exists(p){assert.equal(p,"@data/layout.json");return true;},
    read(){return JSON.stringify({mode:2,x:.4,y:.3});}},
  overlay: {loadFile(){}, setClickable(v){clickable=v;}, show(){}, postMessage(k,v){ if (k === "paint") banner=v; },
    onMessage(k,fn){ messages[k]=fn; }},
  event:{on(k,fn){ events[k]=fn; }},
  mpv:{getNative(k){
      if(k==="user-data/flow-skip")return relayData;
      return k==="osd-dimensions"?{h:1000,mb:65}:tags;
    },getFlag(k){return k==="seeking"?playerSeeking:paused;},
    addHook(k,p,fn){hooks[k]=fn;},
    getString(k){if(k==="path")return source;assert.equal(k,"start");return startOption;},
    set(k,v){assert.equal(k,"start");startOption=v;},
    getNumber(k){return {"time-pos":time,speed,duration:100}[k];},
    command(k,[s,mode]){assert.equal(k,"seek");assert.equal(mode,"absolute+exact");jumps.push(Number(s));}},
  core:{window:{fullscreen:true},seekTo(n){jumps.push(n);}, osd(){}},
  menu:{item(label,fn,opts){return {label,fn,opts};},addItem(it){controls.push(it);}},
  preferences:{get:k=>prefs[k], set(k,v){prefs[k]=v;}, sync(){}},
  http:{get(url){assert.ok(url.startsWith("https://sponsor.ajay.app/api/skipSegments/abcd?"));
    return new Promise(resolve=>{respond=resolve;});}}
};
const context = vm.createContext({iina,Date:{now:()=>now},
  setTimeout(fn,ms){delay=ms;timers.set(++serial,fn);return serial;}, clearTimeout(id){timers.delete(id);}});
vm.runInContext(fs.readFileSync(path.join(dir,"main.js"),"utf8"),context);
function frame(t) {
  time=t;
  now+=32;
  const list=Array.from(timers.values());
  timers.clear();
  list.forEach(fn=>fn());
}
const info={id:"abcDEF_0123",prefix:"abcd",duration:100,highlight:48,excluded:[],
  segments:[[5,12,"sponsor"],[11,13,"intro"],[20,26,"sponsor"]],cats:["sponsor","intro"]};
function load(data=info) {
  time=0;
  tags.COMMENT="FlowSkip1:"+JSON.stringify(data)+"\nAttribution";
  events["iina.file-loaded"]();
}
events["iina.window-loaded"]();
frame(0);
messages.ready();
load();
for(let i=1;i<=4;i++) frame(i);
assert.equal(clickable,true);
assert.equal(banner.action,"Смотреть");
assert.equal(banner.title,"8 с рекламы");
assert.equal(banner.accent,"ink");
const warningId = banner.id;
assert.equal(banner.layout.mode,2);
const stale = banner;
assert.ok(Math.abs(banner.fill-.8)<.001);
assert.equal(banner.classic,false);
assert.equal(banner.dissolve,true);
assert.equal(banner.lead,5);
assert.equal(banner.assembly,"blend");
assert.equal(banner.motion,"glide");
assert.equal(banner.matchExit,true);
assert.equal(banner.after,4);
assert.equal(banner.inset,.065);
assert.equal(banner.full,true);
assert.equal(banner.fillStyle,"wash");
paused=true;
frame(5);
assert.equal(banner.paused,true);
assert.equal(jumps.length,0);
paused=false;
frame(5);
frame(5);
assert.deepEqual(jumps,[13]);
assert.equal(prefs.count,0);
frame(13);
assert.equal(prefs.saved,8);
assert.equal(banner.id,warningId);
assert.equal(banner.title,"Пропущено 8 с");
assert.equal(banner.action,"Отменить");
assert.equal(banner.fill,1);
click("primary",stale);
assert.equal(jumps.length,1);
click();
assert.deepEqual(jumps,[13,5]);
assert.equal(clickable,false);
frame(5.1);
assert.equal(prefs.count,0);
assert.equal(prefs.saved,0);
assert.equal(banner.manual,true);
assert.equal(banner.skip,"Пропустить");
assert.equal(jumps.length,2);
events["mpv.seek"]();
frame(22);
frame(23);
assert.equal(banner.manual,true);
const close = banner;
click("close");
frame(24);
assert.equal(clickable,false);
frame(27);
events["mpv.seek"]();
frame(22);
assert.equal(banner.manual,true);
click("close",close);
assert.equal(clickable,true);
assert.equal(jumps.length,2);
controls[1].fn();
assert.equal(jumps.at(-1),48);
load();
speed=2;
frame(1);
assert.equal(banner.done,false);
click();
frame(3);
frame(5);
assert.equal(jumps.length,3);
assert.equal(banner.manual,true);
frame(7);
click("skip");
frame(13);
assert.equal(jumps.pop(),13);
assert.equal(prefs.saved,6);
assert.equal(banner.title,"Пропущено 6 с");
click();
assert.equal(jumps.pop(),7);
frame(7);
assert.equal(prefs.saved,0);
assert.equal(banner.manual,true);
click("close");
frame(8);
assert.equal(clickable,false);
prefs.quiet=true;
load();
frame(2);
frame(4);
frame(5);
assert.equal(jumps.length,4);
assert.equal(banner.hide,true);
frame(13);
events["mpv.seek"]();
frame(3);
frame(5);
assert.equal(jumps.pop(),13);
frame(13);
controls[0].fn();
assert.equal(jumps.at(-1),5);
assert.equal(controls[0].opts.keyBinding,"Alt+z");
prefs.quiet=false;
load({...info,segments:[[5,12,"sponsor"]],excluded:["5000-12000-sponsor"]});
frame(2); frame(4); frame(5);
assert.equal(jumps.length,5);
load({...info,duration:50});
for (let t=1;t<10;t++) frame(t);
assert.equal(jumps.length,5);
assert.equal(timers.size,0);
load({...info,segments:[]});
controls[2].fn();
load({...info,segments:[]});
respond({data:[{videoID:info.id,segments:[{actionType:"skip",category:"sponsor",segment:[1,9]}]}]});
setImmediate(()=>{
  frame(1);
  assert.equal(jumps.length,5);
  events["mpv.end-file"]();
  assert.equal(timers.size,0);
  speed=1;
  for(const mode of ["grains","sweep","air","erosion","wash"]){
    prefs.fillStyle=mode;
    load();frame(3);
    assert.equal(banner.dissolve,true);
    assert.equal(banner.fillStyle,mode);
    click();
    frame(4);frame(5);
    assert.equal(banner.manual,true);
    click("close");
  }
  prefs.fillStyle="silver";
  load();
  frame(3);
  assert.equal(banner.dissolve,false);
  assert.equal(banner.classic,false);
  prefs.fillStyle="bar";
  frame(4);
  assert.equal(banner.classic,true);
  frame(5);
  frame(13);
  click("close");
  assert.equal(clickable,false);
  frame(13);
  assert.equal(banner.hide,true);
  prefs.language="en";
  load({...info,segments:[[5,13,"sponsor"]]});
  frame(3);
  assert.equal(banner.title,"Sponsor 8s");
  assert.equal(delay,32);
  frame(4);
  frame(5);
  frame(13);
  assert.equal(banner.action,"Undo");
  now+=6000;
  frame(14);
  assert.equal(clickable,false);
  assert.equal(delay,250);
  events["mpv.end-file"]();
  assert.equal(timers.size,0);
  // A lead is real time even at 2x. Switch to fine ticks before the first
  // frame, then use exactly the same duration for the overlay and the skip.
  for(const [stored,lead] of [[1,3],[3,3],[4,4],[5,5],[6,6],[7,7],[15,7],[undefined,5]]){
    for(speed of [.5,1,2]){
      prefs.lead=stored;
      prefs.assembly=lead===4?"all":lead===6?"wave":lead===5?"blend":"stream";
      prefs.fillStyle=lead===6?"wash":"erosion";
      load({...info,segments:[[30,36,"sponsor"]]});
      frame(30-(lead+.45)*speed);
      assert.equal(delay,250);
      frame(30-(lead+.2)*speed);
      assert.equal(delay,32);
      assert.equal(clickable,false);
      frame(30-(lead+.1)*speed);
      assert.equal(delay,12);
      assert.equal(clickable,false);
      frame(30-lead*speed);
      assert.equal(clickable,true);
      assert.equal(banner.lead,lead);
      assert.equal(banner.fill,0);
      assert.equal(banner.assembly,prefs.assembly);
      frame(30-lead*speed/2);
      assert.equal(banner.fill,.5);
      frame(30-.25*speed);
      frame(30);
      frame(36);
      assert.equal(jumps.pop(),36);
      assert.equal(banner.done,true);
      assert.equal(banner.assembly,prefs.assembly);
      events["mpv.end-file"]();
    }
  }
  // The warning clock and the undo window are independent. Explicit
  // preferences, including the previous timing, survive a change of motion.
  speed=1;
  prefs.lead=5;
  prefs.assembly="blend";
  for(const [motion,after] of [["soft",4],["glide",4],["balanced",4],["inertia",5],["classic",1],["current",4],[undefined,4],["unknown",4]]){
    prefs.after=after;
    prefs.motion=motion;
    prefs.matchExit=motion!=="classic";
    load({...info,segments:[[5,13,"sponsor"]]});
    frame(4);frame(5);frame(13);
    assert.equal(banner.done,true);
    assert.equal(banner.motion,["unknown","current",undefined].includes(motion)?"glide":motion);
    assert.equal(banner.matchExit,prefs.matchExit);
    assert.equal(banner.after,after);
    now+=after*1000-33;
    frame(13);
    assert.equal(clickable,true);
    frame(13.03);
    assert.equal(clickable,false);
    events["mpv.end-file"]();
  }
  // With native pointer reporting, observe the lead-in only in automatic
  // mode. No notice or enabled button before the actual warning.
  messages.ready({pointer:true});
  prefs.position="auto";
  load({...info,segments:[[30,36,"sponsor"]]});
  frame(20);
  assert.equal(clickable,false);
  frame(24);
  assert.equal(clickable,true);
  assert.equal(banner.hide,true);
  paused=true;
  frame(24);
  assert.equal(clickable,false);
  paused=false;
  frame(24.5);
  assert.equal(clickable,true);
  events["mpv.end-file"]();
  assert.equal(clickable,false);
  // Start at the end of an opening sponsor without rendering its first frame.
  // Simulate the ordering of IINA callbacks, including mpv's own initial seek.
  prefs.language="ru";
  prefs.lead=5;
  prefs.after=4;
  prefs.count=prefs.saved=0;
  jumps.length=0;
  const opening={...info,segments:[[0,8.605,"sponsor"],[30,36,"sponsor"]]};
  tags.COMMENT="FlowSkip1:"+JSON.stringify(opening);
  hooks.on_preloaded();
  assert.equal(startOption,"8.605");
  events["iina.file-started"]();
  time=8.605;
  playerSeeking=true;
  events["iina.file-loaded"]();
  events["mpv.seek"]();
  assert.equal(prefs.count,0);
  playerSeeking=false;
  time=8.62;
  events["mpv.playback-restart"]();
  assert.equal(startOption,"none");
  assert.deepEqual(jumps,[]);
  assert.equal(prefs.count,1);
  assert.equal(prefs.saved,8.605);
  assert.equal(banner.done,true);
  click();
  assert.deepEqual(jumps,[0]);
  events["mpv.seek"]();
  frame(0);
  assert.equal(banner.manual,true);
  assert.equal(prefs.count,0);
  frame(.75);
  frame(1.5);
  assert.deepEqual(jumps,[0]);
  // Restarting from zero is different from intentionally seeking inside it.
  events["mpv.seek"]();
  frame(0);
  assert.deepEqual(jumps,[0,8.605]);
  frame(8.62);
  events["mpv.seek"]();
  frame(2);
  assert.equal(banner.manual,true);
  frame(9);
  events["mpv.seek"]();
  frame(0);
  assert.equal(jumps.length,3);
  frame(8.62);
  assert.equal(banner.done,true);
  events["mpv.seek"]();
  frame(22);
  assert.equal(banner.hide,true);
  frame(25);
  assert.equal(banner.fill,0);
  click();
  frame(30);
  assert.equal(banner.manual,true);
  click("close");
  frame(31);
  assert.equal(banner.hide,true);
  events["mpv.seek"]();
  frame(24);
  frame(25);
  assert.equal(banner.action,"Смотреть");
  frame(29.85);
  assert.equal(delay,12);
  assert.equal(jumps.length,3);
  frame(29.90);
  assert.equal(jumps.pop(),36);
  assert.equal(prefs.count,2);
  playerSeeking=true;
  events["mpv.seek"]();
  frame(36);
  assert.equal(prefs.count,2);
  playerSeeking=false;
  events["mpv.playback-restart"]();
  assert.equal(prefs.count,3);
  assert.equal(banner.done,true);
  events["mpv.seek"]();
  frame(24);
  assert.equal(banner.hide,true);
  controls[0].fn();
  assert.equal(jumps.pop(),30);
  frame(30);
  assert.equal(banner.manual,true);
  frame(33);
  frame(36);
  events["mpv.seek"]();
  frame(24);
  frame(25);
  frame(29.96);
  assert.equal(jumps.pop(),36);
  frame(36);
  assert.equal(prefs.count,3);
  events["mpv.end-file"]();
  // Explicit resume and option changes by other plugins must survive.
  startOption="3";
  hooks.on_preloaded();
  assert.equal(startOption,"3");
  time=3;
  events["iina.file-loaded"]();
  assert.equal(banner.manual,true);
  events["mpv.playback-restart"]();
  assert.equal(startOption,"3");
  events["mpv.end-file"]();
  startOption="none";
  hooks.on_preloaded();
  startOption="45";
  hooks.on_unload();
  assert.equal(startOption,"45");
  startOption="none";
  hooks.on_preloaded();
  hooks.on_unload();
  assert.equal(startOption,"none");
  // Metadata may arrive after playback starts. It must not turn an opening
  // sponsor into a manual seek or accept file-supplied arbitrary commands.
  tags.COMMENT="";
  hooks.on_preloaded();
  events["iina.file-loaded"]();
  frame(.3);
  for(let n=1;n<=8;n++)frame(n*.4);
  assert.equal(timers.size,0);
  tags.COMMENT="FlowSkip1:"+JSON.stringify(opening);
  events["mpv.metadata.changed"]();
  assert.equal(jumps.pop(),8.605);
  frame(8.62);
  assert.equal(banner.done,true);
  // A rejected seek retries once without claiming a skip or looping.
  const savedCount=prefs.count;
  jumps.length=0;
  load({...info,segments:[[12,18,"sponsor"]]});
  frame(11.95);
  frame(12);
  assert.equal(jumps.length,1);
  now+=300;frame(12.3);
  now+=300;frame(12.6);
  now+=300;frame(12.9);
  assert.deepEqual(jumps,[18,18]);
  assert.equal(prefs.count,savedCount);
  assert.equal(banner.manual,true);
  click("skip");
  frame(18);
  assert.equal(prefs.count,savedCount+1);
  events["mpv.end-file"]();
  // The clock must remain tied to playback under slow polling, speed
  // changes, and pause. A delayed tick isn't itself a deliberate seek.
  jumps.length=0;
  load({...info,segments:[[12,18,"sponsor"]]});
  frame(6);
  speed=2;
  events["mpv.speed.changed"]();
  assert.equal(banner.fill,.4);
  paused=true;
  events["mpv.pause.changed"]();
  assert.equal(banner.paused,true);
  now+=5000;frame(6);
  assert.equal(banner.fill,.4);
  paused=false;
  events["mpv.pause.changed"]();
  now+=3100;frame(12.2);
  assert.deepEqual(jumps,[18]);
  frame(18);
  speed=1;
  events["mpv.end-file"]();
  assert.equal(timers.size,0);

  // An authenticated local relay receives its opt-in via IPC only. Simulate
  // track setup taking longer than all metadata polling, then a seek to zero.
  const prefix="/Test-_01";
  const url="http://127.0.0.1:53402"+prefix+"x".repeat(24)+"/video.mp4";
  const packet=(data=opening)=>JSON.stringify([prefix,"FlowSkip1:"+JSON.stringify(data)]);
  source=url;
  jumps.length=0;
  time=0;
  paused=true;
  tags.COMMENT="FlowSkip1:"+JSON.stringify(opening);
  hooks.on_preloaded();
  assert.equal(startOption,"none");
  events["iina.file-loaded"]();
  for(let i=0;i<9;i++)frame(0);
  assert.equal(timers.size,0);
  relayData=packet();
  events["mpv.seek"]();
  events["mpv.playback-restart"]();
  assert.deepEqual(jumps,[]);
  paused=false;
  events["mpv.pause.changed"]();
  assert.deepEqual(jumps,[8.605]);
  frame(8.62);
  assert.equal(banner.done,true);
  click();
  frame(0);
  assert.equal(banner.manual,true);
  assert.deepEqual(jumps,[8.605,0]);
  events["mpv.end-file"]();
  // A previous IPC value must never apply to any other video or track.
  tags.COMMENT="";
  jumps.length=0;
  time=0;
  for(source of ["local.mkv",url.replace(prefix,"/Other_01"),url.replace("video","audio"),
    url.replace("127.0.0.1","127.0.0.1.example"),url.replace(":53402",":65536"),url+"?x",
    url.replace("/video","/extra/video"),url.replace("xxxx","xxx")]){
    events["iina.file-loaded"]();
    events["mpv.playback-restart"]();
    frame(0);
    events["mpv.end-file"]();
  }
  source=url.replace(".mp4",".webm");
  for(relayData of ["{",null,[prefix,"FlowSkip1:"+JSON.stringify(opening)],packet({...opening,duration:120})]){
    events["iina.file-loaded"]();
    frame(0);
    events["mpv.end-file"]();
  }
  assert.deepEqual(jumps,[]);
  // Markers arriving on a retry still respect explicit resume and seek.
  time=3;
  startOption="3";
  events["iina.file-loaded"]();
  relayData=packet();
  frame(3);
  assert.equal(banner.manual,true);
  assert.deepEqual(jumps,[]);
  events["mpv.seek"]();
  frame(0);
  assert.deepEqual(jumps,[8.605]);
  events["mpv.end-file"]();
  assert.equal(timers.size,0);
  console.log("Flow Skip player events verified");
});

// Exercise the actual overlay listeners, including the entrance transform.
// The controls and the ink live in different layers of IINA's WebView.
{
  const page=fs.readFileSync(path.join(dir,"overlay.html"),"utf8");
  assert.match(page, /id="done">[^]*?class="dismiss" data-clickable data-op="primary"/);
  assert.match(page, /id="watch">[^]*?class="dismiss" data-clickable data-op="close"/);
  const js=page.match(/<script>([\s\S]*?)<\/script>/)[1];
  const listeners={},actions=[];
  const pill={addEventListener(){},matches:()=>false,
    getBoundingClientRect:()=>({left:20,top:110,width:180,height:36})};
  const watch={dataset:{op:"primary"},addEventListener(k,v){listeners[k]=v;}};
  const close={dataset:{op:"close"}};
  const box=vm.createContext({
    performance:{now:()=>0},setTimeout(){},setInterval(){},clearTimeout(){},
    addEventListener(k,v){listeners[k]=v;},matchMedia(){return {addEventListener(){}};},
    iina:{onMessage(){},postMessage(k,v){actions.push([k,v.op,v.id,v.token]);}},
    document:{documentElement:{addEventListener(){}},addEventListener(){},
      querySelector:k=>k==="#ad button"?watch:pill,
      querySelectorAll:k=>k==="button"?[watch,close]:[]},
    FlowGrains:{Banner:class {constructor(){this.field={w:200,h:40};}}},
    FlowType:{Lettering:class {constructor(){this.phase="warning";this.style="wash";} warning(){}}}
  });
  const {grains,lettering}=vm.runInContext(js+'\ncurrent={id:"test",token:3};({grains,lettering})',box);
  listeners.mousemove({clientX:110,clientY:128});
  assert.equal(grains.cursor.x,100);
  assert.equal(grains.cursor.y,20);
  listeners.mouseenter();
  assert.equal(lettering.hover,true);
  listeners.mouseleave();
  assert.equal(lettering.hover,false);
  listeners.mousemove({clientX:500,clientY:110});
  assert.equal(grains.cursor,null);
  watch.onclick();close.onclick();watch.disabled=true;watch.onclick();
  assert.deepEqual(actions,[["action","primary","test",3],["action","close","test",3]]);

  // IINA may ask for native hit tests without dispatching DOM mousemove.
  // Replay this sequence in the same running banner, including a reversal.
  let clock=0,queued;
  Object.assign(box,{innerWidth:800,innerHeight:450,
    performance:{now:()=>clock},requestAnimationFrame:fn=>{queued=fn;return 7;}});
  pill.offsetHeight=32;
  pill.style={setProperty(k,v){this[k]=v;}};
  const run=code=>vm.runInContext(code,box);
  assert.equal(run("observePointer()"),false);
  box.iina._hitTest=(x,y)=>x===130 && y===129;
  assert.equal(run("observePointer()"),true);
  assert.equal(run("observePointer()"),true);
  run('current=null');
  assert.equal(box.iina._hitTest(130,129),false);
  queued();
  run('current={position:"auto",layout:{mode:0,x:.5,y:.1},inset:0};place()');
  assert.equal(pill.style['--y'],"281px");
  pill.offsetWidth=180;
  run('drawnWidth=180;drawnHeight=32;');
  box.innerWidth=900;
  listeners.resize({type:"resize"});
  assert.equal(pill.style['--x'],"450px","a resize must move the live field without rebuilding it");
  box.innerWidth=800;
  listeners.resize({type:"resize"});
  assert.equal(box.iina._hitTest(130,129),true);
  assert.equal(box.iina._hitTest(110,128),false);
  queued();
  assert.equal(grains.cursor.x,100);
  clock=3000;
  run("settle()");
  assert.equal(pill.style['--y'],"281px","hold the target under the pointer");
  for(const [mode,top] of [[0,"281px"],[1,"86px"],[2,"356px"]]){
    run('current.layout.mode='+mode+';place()');
    box.iina._hitTest(450,170);queued();
    assert.equal(pill.style['--y'],top);
    clock+=2495;run("settle()");
    assert.equal(pill.style['--y'],top,"hold until the IINA idle timeout");
    clock+=6;run("settle()");
    assert.equal(pill.style['--y'],top,"ignore one-frame reversals at the start of the fade");
    clock+=65;run("settle()");
    assert.equal(pill.style['--y'],"401px");
    box.iina._hitTest(451,170);
    assert.equal(pill.style['--y'],top);
    assert.equal(pill.style['--x'],"400px");
  }
  box.iina._hitTest(450,435);queued();
  clock+=3100;run("settle()");
  assert.equal(pill.style['--y'],"356px","keep clear while scrubbing the timeline");
  box.iina._hitTest(470,210);queued();
  clock+=3100;run("current.inset=.1;settle()");
  assert.equal(pill.style['--y'],"356px","stay inside the picture");
  run("current.inset=.2;controls(true)");
  assert.equal(pill.style['--y'],"311px","lower controls in a black bar must not pull the banner down");
  run("current.layout.mode=1;place()");
  assert.equal(pill.style['--y'],"107px","stay in the picture below the upper controls");
  run("controls(false)");
  run("current.inset=0;current.layout.mode=0;current.layout.x=.3;current.layout.y=.9;delay=0;settle()");
  assert.equal(pill.style['--y'],"104px","use the space below a high island");
  assert.equal(pill.style['--x'],"240px");
  run('delay=2500;activeUntil=performance.now()-120;px=py=undefined;controls(false)');
  box.iina._hitTest(390,180);
  assert.equal(run("visible"),false,"a first hit test during auto-hide is not mouse movement");
  box.iina._hitTest(391,180);
  assert.equal(run("visible"),true,"real movement must lift immediately");
}
