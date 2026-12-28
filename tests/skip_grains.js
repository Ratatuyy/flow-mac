// Exercise the renderer without browser timing or access to a user's player.
"use strict";
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const assert = require("node:assert/strict");
let tick=null, now=0, paints=0;
const context=vm.createContext({
  window:{devicePixelRatio:2},
  performance:{now:()=>now},
  requestAnimationFrame(fn){assert.equal(tick,null);tick=fn;return 1;},
  cancelAnimationFrame(){tick=null;}
});
const src=fs.readFileSync(path.join(__dirname,"../flow/skip_plugin/grains.js"),"utf8");
const {Field,Banner,LetterField,Pressure}=vm.runInContext(src+"\nFlowGrains",context);
const ctx={
  createImageData(width,height){return {width,height,data:new Uint8ClampedArray(width*height*4)};},
  clearRect(){}, putImageData(){paints++;}
};
function next(){
  const f=tick;tick=null;
  assert.ok(f);
  f(now+=1000/60);
}
// A 1 pt stroke with empty space both above and below the letter.
const mask=ctx.createImageData(64,32);
for(let y=9;y<22;y++)for(const x of [20,21]) mask.data[(64*y+x)*4+3]=255;
const letters=new LetterField(mask);
const field=new Field(32,16,()=>.5);
field.make(8,1,32,1);
field.y[0]=7;
field.vx[0]=192;
letters.slide(field,0,.025);
assert.ok(field.x[0]<10 && field.vx[0]<=0 && field.vy[0]<0);
field.y[0]=2;
field.x[0]=8;
field.vx[0]=192;
field.vy[0]=0;
letters.slide(field,0,.025);
assert.ok(field.x[0]>11);
// Progress by itself must never break a letter. Only impacts load the
// stroke, and repeated hits in the same spot open a path for later grains.
const guard=new LetterField(mask);
const pressure=guard.pressure=new Pressure(32,16);
const strike=()=>{
  field.x[0]=8;field.y[0]=7;field.vx[0]=192;field.vy[0]=0;
  guard.slide(field,0,.025);
};
const cell=pressure.cell(10,7);
pressure.step(10,.016);
strike();
assert.equal(pressure.load[cell],0);
for(let i=0;i<60;i++)pressure.step(32,1/60);
assert.ok(pressure.broken.every(x=>x===0));
strike();
assert.ok(pressure.load[cell]>0 && pressure.load[cell]<1);
assert.equal(pressure.broken[cell],0);
strike();
for(let i=0;i<6;i++)pressure.step(32,1/60);
assert.ok(pressure.broken[cell]>.22 && pressure.broken[cell]<1);
strike();
assert.ok(field.x[0]>11);
pressure.protect=9;
strike();
assert.ok(field.x[0]<10);
pressure.step(5,.016);
assert.ok(pressure.broken.every(x=>x===0) && pressure.load.every(x=>x===0));
// Strokes behind the sweep stop blocking the stream.
letters.cleared=14;
field.x[0]=8;
field.y[0]=7;
field.vx[0]=192;
field.step(.025,32,1,1,null,letters);
assert.ok(field.x[0]>10);
// Mouse repulsion stays local and works on both sides of the stream.
function deflection(pointerY){
  const f=new Field(64,32,()=>.5);
  f.make(20,20,64,1);
  f.y[0]=16;
  f.step(1/60,64,1,1,{x:20,y:pointerY},null);
  return f.y[0]-16;
}
assert.ok(deflection(13)>0 && deflection(19)<0);
assert.equal(deflection(4),0);
const bar=new Banner({getContext:()=>ctx});
assert.equal(bar.begin(0,32,false),false);
assert.ok(bar.begin(65,22,false));
for(let i=0;i<22;i++){
  bar.update(i/32,false);
  next();
}
assert.ok(bar.field.count>0 && bar.image.data.some(n=>n>0));
const before=bar.field;
bar.update(.66,true);
next();
assert.equal(tick,null);
bar.update(.66,true);
assert.equal(tick,null);
bar.update(.7,false);
next();
assert.equal(before,bar.field);
bar.update(.1,false);
next();
assert.notEqual(before,bar.field);
assert.ok(bar.level<20);
bar.dissolve();
const start=bar.scatter;
next();
bar.dissolve();
assert.equal(bar.scatter,start);
while(tick && now-start<900)next();
assert.ok(paints>45);
assert.equal(bar.field,null);
assert.equal(bar.image,null);
assert.equal(tick,null);

const script=fs.readFileSync(path.join(__dirname,"../flow/skip_plugin/lettering.js"),"utf8");
const {Lettering,samples,routes}=vm.runInContext(script+"\nFlowType",context);
const classes=new Set(),props=new Map();
const pill={classList:{add:c=>classes.add(c),remove:c=>classes.delete(c)},
  style:{setProperty:(k,v)=>props.set(k,v),removeProperty:k=>props.delete(k)}};
const caption=new Lettering({getContext:()=>ctx,style:{}},pill);
const ink=[215,226,234], dots=samples(mask);
for(const {paths} of [routes(before,dots,dots,65,22),routes(null,dots.slice(0,3),dots,32,16)]){
  const bound=paths.filter(g=>g.to);
  const destinations=bound.filter(g=>!g.merge).map(g=>g.to);
  assert.deepEqual(destinations,dots);
  assert.equal(new Set(destinations).size,dots.length);
  assert.ok(bound.every((d,i)=>!i || bound[i-1].x<=d.x));
}
// Both modes assign one owner per pixel. Extra grains merge into a stroke
// or continue past it. Virtual samples after a seek never inflate the exit.
const pack=new Field(64,32,()=>.5);
for(let i=0;i<120;i++)pack.make(6+i*.43,30,64,1);
for(const assembly of ["stream","all"]){
  const {paths,total}=routes(pack,[],dots,64,32,assembly);
  assert.equal(total,120);
  assert.equal(paths.length,total);
  const free=paths.filter(d=>!d.to);
  if(assembly==="stream")assert.ok(free.length>=20 && free.length<60);
  else assert.equal(free.length,0);
  assert.deepEqual(paths.filter(d=>d.to && !d.merge).map(d=>d.to),dots);
  assert.equal(paths.filter(d=>d.merge).length,total-dots.length-free.length);
}
// Half of the real stream supplies the caption. Surviving ink and extra
// samples used for antialiasing are not new grains. Break up the left rim.
const mix=new Field(128,32,()=>.5);
for(const [x,y] of [[3,16],[57,16],[58,16],[59,16],[60,16],[62,16],[59,3],[59,29],[90,16],[121,16]]){
  mix.make(x,20,128,1);
  mix.y[mix.count-1]=y;
}
const stroke=Array.from({length:24},(_,i)=>({x:i?56+i/4:16,y:16,a:1}));
const hybrid=routes(mix,dots.slice(0,2),stroke,128,32,"blend");
assert.equal(hybrid.total,12);
const live=hybrid.paths.filter(d=>d.r && d.a);
assert.equal(live.length,10);
const chosen=live.filter(d=>d.to);
assert.equal(chosen.length,5);
assert.ok(chosen.some(d=>d.x===3));
assert.ok(chosen.every(d=>d.y===16 && d.x<65));
assert.deepEqual(Array.from(hybrid.paths.filter(d=>d.to && !d.merge),d=>d.to),stroke);
assert.deepEqual(hybrid,routes(mix,dots.slice(0,2),stroke,128,32,"blend"));
const sparse=routes(null,dots.slice(0,3),dots,32,16);
assert.equal(sparse.total,3);
assert.equal(sparse.paths.filter(d=>d.a).length,3);
// Start as the warning fades in. No grain is pre-seeded ahead of the
// leading edge, even when a seek starts partway through the countdown.
let level;
for(const mode of ["air","erosion"]){
  bar.begin(216,38,false,null,mode);
  bar.onLevel=x=>level=x;
  bar.update(.007,false,4);next();
  assert.ok(level>0 && level<4 && bar.field.count>0);
  assert.ok(bar.field.x.subarray(0,bar.field.count).every(x=>x<=level));
  for(let i=2;i<=12;i++){
    bar.update(i/240,false,4);next();
    assert.ok(bar.field.x.subarray(0,bar.field.count).every(x=>x<22));
  }
  assert.ok(bar.image.data.some((a,k)=>k%4===3 && a>0));
  assert.equal(bar.field.stamp,now);
  bar.update(12/240,true);
  assert.equal(bar.field.stamp,null);
  bar.update(.62,false,4);next();
  assert.ok(level>120 && bar.field.x.subarray(0,bar.field.count).every(x=>x<=level));
  bar.stop();
}

// Use the real banner loop and a fixed glyph mask to verify lifecycle.
const measure=LetterField.measure;
LetterField.measure=()=>new LetterField(mask);
bar.begin(32,16,false,{},"erosion");
bar.onLevel=x=>level=x;
bar.update(.7,false);next();
const pressed=bar.letters.pressure;
pressed.load[cell]=1;
bar.update(.72,false);next();
assert.ok(pressed.broken[cell]>0);
const wear=pressed.broken.slice();
bar.update(.72,true);
assert.equal(tick,null);
assert.deepEqual(pressed.broken,wear);
bar.update(.12,false);next();
assert.notEqual(bar.letters.pressure,pressed);
assert.ok(bar.letters.pressure.broken.every(x=>x===0));
bar.begin(32,16,false,{},"air");
assert.equal(bar.letters.pressure,undefined);
bar.stop();

// Whole letters collect actual impacts, including the top and bottom of
// the same stroke. A neighbouring untouched letter must remain intact.
const pair=ctx.createImageData(64,32);
pair.glyphs=[{left:9,right:12},{left:16,right:20}];
for(let y=9;y<22;y++)for(const x of [20,21,36,37])pair.data[(64*y+x)*4+3]=255;
LetterField.measure=()=>new LetterField(pair);
bar.begin(32,16,false,{},"wash");
const wash=bar.letters.pressure;
const chips=new Field(32,16,()=>.5);
const push=()=>wash.step(29,1/60,chips,30,5);
assert.equal(wash.cell(10,5),wash.cell(10,10));
assert.notEqual(wash.cell(10),wash.cell(18));
wash.strike(0,10,60,.5);
for(let i=0;i<120;i++)push();
assert.ok(wash.load[0]>0 && wash.load[0]<1);
assert.equal(wash.broken[0],0);
assert.equal(chips.count,0);
for(let i=0;i<45;i++){
  wash.strike(0,10,60,.5);
  push();
}
assert.ok(wash.broken[0]>=1.5);
assert.equal(chips.count,6);
assert.ok(chips.vx.subarray(0,chips.count).every(v=>v>0));
assert.equal(wash.broken[1],0);
// Even repeated, fast collisions of the fragments released by the first
// letter cannot release its neighbour. Neither can scouts ahead of the wave.
for(let i=0;i<60;i++){
  wash.strike(1,18,80,.5,chips.flags[0]);
  wash.strike(1,18,80,.5,0);
  push();
}
assert.equal(wash.load[1],0);
assert.equal(wash.momentum[1],0);
// A chain of touching grains leading from the first face does carry
// pressure. Remove one link and a fresh downstream grain stays isolated.
function front(gap){
  const f=new Field(32,16,()=>.5);
  for(let x=9;x<=17;x++){
    if(gap && x===13)continue;
    f.make(x,20,29,1);
  }
  for(let frame=0;frame<f.count;frame++)f.pressures(29,wash);
  return f.flags[f.count-1];
}
const isolated=front(true),connected=front(false);
assert.notEqual(connected,isolated);
wash.strike(1,18,80,.5,isolated);
push();
assert.equal(wash.load[1],0);
wash.strike(1,18,80,.5,connected);
push();
assert.ok(wash.load[1]>0);
const stored=wash.load[1];
wash.protect=15;
for(let i=0;i<45;i++){wash.strike(1,18,60,.5);push();}
assert.equal(wash.load[1],stored);
assert.equal(chips.count,6);
wash.step(2,1/60,chips,30,5);
assert.ok(wash.load.every(v=>v===0) && wash.broken.every(v=>v===0));
assert.ok(wash.momentum.every(v=>!v) && wash.work.every(v=>!v));
// The very same glyph held at the very same fill level yields later and
// peels more slowly under weaker impacts, independent of the caption text.
function release(speed){
  const f=new Field(32,16,()=>.5);
  wash.step(1,1/60,f,30,5);
  for(let frame=1;frame<=360;frame++){
    wash.strike(0,10,speed,.5);
    wash.step(29,1/60,f,30,5);
    if(wash.broken[0]>0)return {frame,pace:wash.pace[0]};
  }
  assert.fail("Sustained impacts should release the glyph");
}
const weak=release(12),strong=release(60);
assert.ok(weak.frame>strong.frame && weak.pace<strong.pace);
assert.equal(strong.pace,1);
bar.stop();
LetterField.measure=measure;

const snapshot=()=>Buffer.from(caption.image.data);
const alpha=()=>caption.image.data.some((v,k)=>k%4===3 && v>0);
for(const mode of ["grains","sweep","air","erosion"]){
  caption.warn(mask,mode,ink,9);
  assert.ok(alpha());
  const obstacle=new LetterField(mask);
  if(mode==="erosion")obstacle.pressure=new Pressure(32,16);
  caption.warning(13,obstacle);
  assert.ok(alpha());
  caption.warning(32,obstacle);
  assert.equal(alpha(),mode!=="sweep");
  if(mode==="erosion"){
    const p=obstacle.pressure;
    p.step(32,0);
    for(const y of [4.5,7,10])for(let i=0;i<4;i++)p.strike(p.cell(10,y),10,190,.5);
    p.step(32,.12);caption.warning(32,obstacle);
    const paused=snapshot();
    caption.warning(32,obstacle);
    assert.deepEqual(snapshot(),paused);
    assert.ok(alpha());
    p.step(32,.3);caption.warning(32,obstacle);
  }
  if(mode==="sweep" || mode==="erosion"){
    assert.ok(!alpha());
    caption.hover=true;
    caption.warning(32,obstacle);
    assert.ok(alpha());
    if(obstacle.pressure)assert.equal(obstacle.pressure.protect,9);
    caption.hover=false;
    caption.warning(32,obstacle);
    assert.ok(!alpha());
  }
  caption.gather(mask,before,mode,5,ink);
  assert.equal(caption.phase,"collect");
  const floating=mode==="air" || mode==="erosion";
  if(floating){
    assert.ok(caption.duration>=1000 && caption.duration<=1200);
    assert.equal(props.get("--glass"),1);
    for(let i=0;i<34;i++)next();
    assert.equal(props.get("--glass"),0);
    assert.equal(caption.phase,"collect");
  }
  for(let i=0;i<120 && tick;i++)next();
  assert.equal(caption.phase,"hold");
  assert.equal(tick,null);
  assert.equal(caption.cloud,null);
  assert.ok(classes.has("typeset") && alpha());
  assert.equal(props.get("--glass")===0,floating);
  // A static caption remeasured after resize must be bit-for-bit identical.
  const still=snapshot();
  caption.gather(mask,null,mode,3,ink,true);
  assert.deepEqual(snapshot(),still);
  let ends=0;
  assert.ok(caption.leave(()=>ends++));
  assert.deepEqual(snapshot(),still);
  while(tick)next();
  assert.equal(ends,1);
  assert.equal(props.size,0);
  assert.equal(classes.size,0);
  assert.equal(caption.phase,null);
  caption.gather(mask,before,mode,1,ink);
  next();
  caption.stop();
  assert.equal(tick,null);
}
// Measure the actual drawn position across handoff. A moving grain starts
// with its incoming velocity and keeps travelling as the caption forms.
const probe=new Lettering({getContext:()=>ctx,style:{}},pill);
const single=ctx.createImageData(128,64);
single.data[(128*32+74)*4+3]=255;
const stream=new Field(64,32,()=>.5);
stream.make(5,1,64,1);
stream.vx[0]=45;stream.vy[0]=-8;
let point;
probe.grain=probe.paint=(x,y)=>{point={x,y};};
probe.gather(single,stream,"air",5,ink);
const startPoint=point;
const step=.0001*probe.duration/1000;
probe.collect(.0001);
assert.ok(Math.abs((point.x-startPoint.x)/step-45)<.25);
assert.ok(Math.abs((point.y-startPoint.y)/step+8)<.25);
// Over the first 100 ms the incoming flow should still be travelling at
// its previous speed, rather than starting a new animation at rest.
probe.collect(100/probe.duration);
assert.ok(Math.abs((point.x-startPoint.x)*10-45)<12);
const firstTenth=point.x;
stream.stamp=now-15;
probe.gather(single,stream,"air",5,ink);
assert.ok(point.x>startPoint.x && point.x<firstTenth);
assert.equal(probe.start,now-15);
for(let i=1;i<=10;i++){
  const last=point;
  probe.collect(.05*i);
  assert.ok(point.x>last.x+.3);
}
probe.collect(1);
assert.equal(point.x,37);
assert.equal(point.y,16);
probe.stop();

// A grain missing the caption travels at its measured horizontal speed
// through the former pill edge, then fades before reaching the canvas edge.
const tail=new Lettering({getContext:()=>ctx,style:{}},pill);
tail.gather(single,pack,"erosion",5,ink);
const escaped=tail.cloud.find(d=>!d.to && d.x>49);
assert.ok(escaped);
tail.cloud=[escaped];
let flewPast=false;
tail.grain=(x,y,r,a)=>{point={x,y,a};};
for(const ms of [0,100,200,300,400]){
  point=null;
  tail.collect(ms/tail.duration);
  assert.ok(point && point.a>0);
  assert.ok(Math.abs(point.x-escaped.x-escaped.vx*ms/1000)<1e-6);
  if(point.x>64)flewPast=true;
}
assert.ok(flewPast);
point=null;
tail.collect(.999);
assert.equal(point,null);
tail.stop();
// Different trajectories settle on exactly the same caption. No jump
// when the per-frame motion stops or when the user resizes the window.
let held;
for(const assembly of ["stream","all","blend"]){
  caption.gather(single,pack,"erosion",5,ink,false,assembly);
  assert.equal(caption.cloud.some(d=>!d.to),assembly!=="all");
  caption.collect(.999);
  const landed=snapshot();
  while(tick)next();
  assert.deepEqual(landed,snapshot());
  if(held)assert.deepEqual(held,snapshot());
  held=snapshot();
  caption.stop();
}

// Only an oncoming grain in the same horizontal lane can leave a mark.
// The free grains keep their own velocity and never turn into the text.
const passing=new Field(64,32,()=>.5);
for(const [x,y] of [[15,16],[15,9],[15,24],[43,16]]){
  const i=passing.count;
  passing.make(x,1,64,1);
  passing.y[i]=y;
  passing.vx[i]=40;
}
const wave=routes(passing,[],samples(single),64,32,"wave",1);
assert.equal(wave.marks.length,1);
assert.equal(wave.marks[0].at,.55);
assert.equal(wave.paths.filter(d=>d.stop!==undefined).length,1);
assert.equal(wave.paths[0].stop,.55);
assert.equal(wave.paths[0].y,16);
const trace=new Lettering({getContext:()=>ctx,style:{}},pill);
trace.gather(single,passing,"wash",5,ink,false,"wave");
const particles=[],pixels=[];
trace.grain=(x,y)=>particles.push([x,y]);
trace.paint=(x,y,a)=>pixels.push([x,y,a]);
trace.collect(.25);
assert.equal(pixels.length,0);
assert.equal(particles.length,4);
assert.ok(particles[1][1]<11 && particles[2][1]>21);
assert.ok(particles[1][0]>25 && particles[2][0]>25);
trace.collect(.7);
assert.deepEqual(pixels,[[37,16,1]]);
trace.stop();
assert.equal(trace.marks,null);
assert.equal(tick,null);
caption.gather(single,passing,"wash",5,ink,false,"wave");
caption.collect(.999);
const waveFrame=snapshot();
while(tick)next();
assert.deepEqual(waveFrame,snapshot());
assert.deepEqual(snapshot(),held);
assert.equal(caption.marks,null);
caption.stop();

// With and without the initial text, the exit tracks the number of
// incoming particles. Additional flecks never change the first frame.
for(const incoming of [38,65,500]){
  const f=new Field(32,16,()=>.5);
  for(let i=0;i<incoming;i++)f.make(12,1,32,1);
  const c=new Lettering({getContext:()=>ctx,style:{}},pill);
  c.gather(mask,f,"erosion",5,ink);
  while(tick)next();
  const expected=Math.min(incoming,3*dots.length);
  assert.equal(c.fragments+dots.length,expected);
  let visible=0;
  c.paint=(_x,_y,a)=>{if(a>.002)visible++;};
  c.depart(0);
  assert.equal(visible,dots.length);
  visible=0;
  c.depart(.55);
  assert.equal(visible,expected);
  c.stop();
}

// Both fill modes disperse in the direction of the incoming stream.
const centre=()=>{
  let x=0,y=0,total=0;
  const {width,data}=caption.image;
  for(let i=0;i<data.length/4;i++){
    const a=data[i*4+3];
    x+=a*(i%width);y+=a*Math.floor(i/width);total+=a;
  }
  return [x/total,y/total];
};
for(const mode of ["air","erosion"]){
  caption.gather(mask,null,mode,5,ink,true);
  const [left,top]=centre();
  caption.depart(.64);
  const [x,y]=centre();
  assert.ok(x-left>Math.abs(y-top)+4);
  caption.stop();
}
// A new motion must preserve the handoff and destination frames, including
// the old exit when the matching option is off. The taper isn't part of
// the population released from the text.
const originalExit=[],arrivals=new Set(),exits=new Set();
const water=new Field(32,16,()=>.5);
for(let x=1;x<=30;x++)for(let y=2;y<=14;y+=2){
  water.make(x,20,32,1);
  water.y[water.count-1]=y;
}
let settledFrame,fragmentCount;
// Use one initial field for all takes. Both the pixel assignments and
// the trajectories that actually form the letters must match the reference.
const expectedRoutes=routes(water,[],dots,32,16,"blend");
const expectedFrames=[];
for(const motion of ["classic","inertia","soft","balanced"]){
  const moving=motion!=="classic";
  caption.gather(mask,water,"wash",4,ink,false,"blend",motion,true);
  assert.deepEqual(caption.cloud,expectedRoutes.paths);
  const probe=new Lettering({getContext:()=>ctx,style:{}},pill);
  caption.freeze();
  probe.gather(mask,water,"wash",4,ink,false,"blend",motion,true);
  probe.freeze();
  probe.cloud=probe.cloud.filter(d=>d.to);
  probe.inlet=null;
  for(const [i,t] of [0,.05,.2,.4,.63,.81,.95].entries()){
    probe.collect(t);
    const pixels=Buffer.from(probe.image.data);
    if(!moving)expectedFrames.push(pixels);
    else assert.deepEqual(pixels,expectedFrames[i]);
  }
  if(moving){
    // Visible residuals must clear the arc including their antialiased
    // radius. No particle may appear in empty space outside the old cap.
    assert.ok(caption.inlet.length && caption.inlet.length<=water.count);
    // Every late arrival must have been hidden at handoff. Repeating the
    // trajectories of visible grains leaves a luminous second silhouette.
    const origins=new Set();
    for(const d of caption.inlet){
      assert.ok(Math.hypot(8-d.x,8-d.y)>8);
      const i=water.x.findIndex((x,i)=>i<water.count && x===d.x && water.y[i]===d.y &&
        water.vx[i]===d.vx && water.vy[i]===d.vy);
      assert.ok(i>=0 && !origins.has(i));
      origins.add(i);
    }
    let points=0,peak=0;
    probe.inlet=caption.inlet;
    probe.grain=(x,y,r,a)=>{
      assert.ok(Math.hypot(Math.max(0,8-x),8-y)+r+.25<=8);
      assert.ok(a>0 && a<.4);
      points++;
    };
    probe.feed(0,0);
    assert.equal(points,0);
    for(let i=1;i<60;i++){
      points=0;
      probe.feed(i/60,i*1.16/60);
      peak=Math.max(peak,points);
    }
    assert.ok(peak>0 && points===0);
    // The free-flight version keeps both velocity components. The soft
    // version preserves horizontal velocity and reduces the outward push.
    probe.inlet=null;
    probe.cloud=[{x:5,y:3,vx:17,vy:0,u:.7,v:.5,a:.88,r:.44}];
    let pos;
    probe.grain=(x,y)=>{pos={x,y};};
    for(const t of [.001,.2,.44,.64]){
      probe.collect(t);
      assert.ok(Math.abs(pos.x-(5+17*1.16*t))<1e-6);
      if(motion==="inertia")assert.equal(pos.y,3);
      else {
        const push=motion==="soft" ? .16 : .58;
        assert.ok(Math.abs(pos.y-(3-5*push*t*t))<1e-6);
      }
    }
    if(motion==="inertia"){
      probe.cloud[0].vy=3;
      probe.collect(.5);
      assert.ok(Math.abs(pos.y-(3+3*.58))<1e-6);
    }
  }
  probe.stop();
  caption.advance(caption.start);
  caption.collect(.43);
  const mid=snapshot();
  arrivals.add(mid.toString("base64"));
  caption.collect(.43);
  assert.deepEqual(snapshot(),mid);
  caption.collect(.9999);
  const landed=snapshot();
  while(tick)next();
  assert.equal(caption.inlet,null);
  assert.equal(caption.cloud,null);
  assert.deepEqual(snapshot(),landed);
  if(!moving){
    settledFrame=snapshot();
    fragmentCount=caption.fragments;
  }
  assert.deepEqual(snapshot(),settledFrame);
  assert.equal(caption.fragments,fragmentCount);
  caption.depart(0);
  assert.deepEqual(snapshot(),settledFrame);
  const [startX]=centre();
  caption.depart(.61);
  assert.ok(centre()[0]>startX);
  exits.add(snapshot().toString("base64"));
  caption.stop();
  caption.gather(mask,water,"wash",4,ink,false,"blend",motion,false);
  while(tick)next();
  for(const [i,t] of [0,.15,.4,.72,.91,1].entries()){
    caption.depart(t);
    if(!moving)originalExit.push(snapshot());
    else assert.deepEqual(snapshot(),originalExit[i]);
  }
  assert.ok(!alpha());
  caption.stop();
  // No artificial incoming flow when the warning was hidden or resized.
  caption.gather(mask,null,"wash",1,ink,false,"blend",motion,true);
  assert.ok(!caption.inlet?.length);
  while(tick)next();
  assert.deepEqual(snapshot(),settledFrame);
  caption.stop();
  caption.gather(mask,water,"wash",4,ink,false,"blend",motion,true);
  next();caption.stop();
  assert.equal(tick,null);
  assert.equal(caption.inlet,null);
}
assert.equal(arrivals.size,4);
assert.equal(exits.size,4);

// Across a two-frame handoff keep the last live velocity, even when the
// first animation callback predates the synchronous draw. A stale field
// must not skip part of the new animation.
{
  const moving=new Lettering({getContext:()=>ctx,style:{}},pill);
  let x;
  moving.paint=moving.grain=px=>{x=px;};
  const incoming=new Field(64,32,()=>.5);
  incoming.make(17,40,64,1);
  incoming.vx[0]=40;
  for(const lag of [16,33,34,45,400]){
    incoming.stamp=now-lag;
    moving.gather(single,incoming,"wash",4,ink,false,"blend","glide",true);
    const start=17+40*(lag===400?0:lag/1000);
    assert.ok(Math.abs(x-start)<1e-6);
    const raf=tick;
    tick=null;
    raf(now-3);
    assert.ok(Math.abs(x-start)<1e-6);
    moving.freeze();
    moving.collect(200/moving.duration);
    assert.ok(Math.abs(x-25)<1e-6);
    for(let i=21;i<=116;i++){
      const prev=x;
      moving.collect(i/116);
      assert.ok(x>=prev-1e-6 && x<=37+1e-6);
    }
    assert.equal(x,37);
    moving.stop();
  }
  // After a seek the entire field may already have passed the glyph.
  // The real grain carries on and the missing coverage fades in place.
  incoming.x[0]=46;
  assert.equal(routes(incoming,[],samples(single),64,32,"blend",.58,true).total,1);
  moving.gather(single,incoming,"wash",1,ink,false,"blend","glide",true);
  assert.equal(moving.cloud.filter(p=>p.r && !p.to).length,1);
  moving.collect(.25);
  assert.ok(x>46);
  moving.stop();
}
for(const match of [false,true]){
  let softExit;
  for(const motion of ["soft","glide"]){
    caption.gather(mask,water,"wash",4,ink,false,"blend",motion,match);
    assert.equal(caption.cloud.filter(p=>p.r && p.a).length,expectedRoutes.total);
    while(tick)next();
    assert.deepEqual(snapshot(),settledFrame);
    const frames=[0,.18,.47,.78,1].map(t=>{caption.depart(t);return snapshot();});
    if(softExit)assert.deepEqual(frames,softExit);
    else softExit=frames;
    caption.stop();
  }
}

// Only displacement can change the width of the cloud. A veil based on
// position would alter opacity at the rim even with identical particles.
const paths={};
for(const motion of ["classic","balanced","soft","inertia","glide"]){
  const probe=new Lettering({getContext:()=>ctx,style:{}},pill);
  probe.gather(mask,null,"wash",4,ink,false,"blend",motion,true);
  probe.freeze();
  probe.cloud=[.9,3,8,13,15.1].map(y=>({x:7,y,vx:12,vy:1.2,u:.31,v:.59,a:.73,r:.46}));
  const list=paths[motion]=[];
  probe.grain=(x,y,r,a)=>list.push({x,y,r,a});
  for(const t of [0,.12,.33,.45,.6])probe.collect(t);
  assert.equal(list.length,25);
  probe.stop();
}
assert.deepEqual(paths.glide,paths.soft);
for(const [i,d] of paths.classic.entries()){
  for(const motion of ["balanced","soft","inertia"]){
    const p=paths[motion][i];
    assert.equal(p.a,d.a);
    assert.equal(p.x,d.x);
    assert.equal(p.r,d.r);
  }
  assert.ok(Math.abs(paths.balanced[i].y-(d.y+paths.soft[i].y)/2)<1e-6);
}
console.log("Flow Skip particles, impact, sweep, momentum, hold and exit verified");
