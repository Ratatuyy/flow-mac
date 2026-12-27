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
const {Field,Banner,LetterField}=vm.runInContext(src+"\nFlowGrains",context);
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
// Strokes behind the sweep stop blocking the stream.
letters.cleared=14;
field.x[0]=8;
field.y[0]=7;
field.vx[0]=192;
field.step(.025,32,1,1,null,letters);
assert.ok(field.x[0]>10);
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
const destinations=routes(before,dots,dots,65,22).filter(g=>g.to).map(g=>g.to);
assert.deepEqual(destinations,dots);
assert.equal(new Set(destinations).size,dots.length);
const snapshot=()=>Buffer.from(caption.image.data);
const alpha=()=>caption.image.data.some((v,k)=>k%4===3 && v>0);
for(const mode of ["grains","sweep","air"]){
  caption.warn(mask,mode,ink,false);
  assert.ok(!alpha());
  caption.warning(now+500,0,false);
  assert.ok(alpha());
  caption.warning(now+600,32,false);
  assert.equal(alpha(),mode!=="sweep");
  caption.gather(mask,before,mode,3,ink);
  assert.equal(caption.phase,"collect");
  for(let i=0;i<85 && tick;i++)next();
  assert.equal(caption.phase,"hold");
  assert.equal(tick,null);
  assert.equal(caption.cloud,null);
  assert.ok(classes.has("typeset") && alpha());
  assert.equal(props.get("--glass")===0,mode==="air");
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
console.log("Flow Skip particles, collision, sweep, collection, hold and exit verified");
