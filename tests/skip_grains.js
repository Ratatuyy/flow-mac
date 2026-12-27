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
letters.release(field);
assert.ok(field.count>1);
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
const classes=new Set(),props=new Map();
bar.line={classList:{add:c=>classes.add(c),remove:c=>classes.delete(c),contains:c=>classes.has(c)},
          style:{setProperty:(k,v)=>props.set(k,v)}};
bar.letters=letters;
const count=bar.field.count;
bar.dissolve();
assert.ok(bar.field.count>count && classes.has("eroding"));
const start=bar.scatter;
next();
bar.dissolve();
assert.equal(bar.scatter,start);
while(tick && now-start<900)next();
assert.ok(paints>45);
assert.equal(bar.field,null);
assert.equal(bar.image,null);
assert.equal(classes.size,0);
assert.ok(parseFloat(props.get("--start"))>100);
bar.begin(65,22,false);
bar.update(.3,false);
next();
bar.update(.3,true);
assert.equal(tick,null);
bar.letters=letters;
const onlyField=bar.field.count;
bar.dissolve(false);
assert.equal(bar.field.count,onlyField);
bar.stop();
assert.equal(tick,null);
bar.begin(180,32,true);
bar.update(.3,false);
bar.stop();
assert.equal(tick,null);
console.log("Flow Skip glyph collisions, seek, pause and dissolve verified");
