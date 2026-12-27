// Adapted from Telegram Messenger LLP, Dictator (MIT, see Dictator.LICENSE).
// SettingsGrains.swift and DictatorGrainProgressView.swift at f780baafd3a8a3a650ea7763d68de0058f640b03.
// The transparent IINA overlay has no AppKit/Metal surface. Use a small,
// reusable RGBA tile and the same circular coverage as the Metal fragment.
"use strict";
const FlowGrains=(()=>{
  const clamp=x=>Math.min(1,Math.max(0,x));
  const reach=2.4, spread=8, touch=8, thin=.8, trail=16, escape=.12;
  const maxCount=6500;
  const passed=1, far=2, fading=4, chip=8, crest=16, contact=32;
  // The pressure grid follows the glyphs at 3 pt resolution. Time alone
  // cannot break a stroke: only normal impulses from real contacts add load.
  class Pressure {
    constructor(w,h) {
      this.width=w;
      this.stride=Math.ceil(w/3)+2;
      const size=this.stride*(Math.ceil(h/3)+2);
      this.load=new Float32Array(size);
      this.broken=new Float32Array(size);
      this.level=this.drive=0;
      this.protect=w;
    }
    cell(x,y) {
      return (1+Math.floor(y/3))*this.stride+1+Math.floor(x/3);
    }
    step(level,dt) {
      if(level<this.level-2){
        this.load.fill(0);this.broken.fill(0);
      }
      this.level=level;
      this.drive=clamp((level/this.width-.34)/.16);
      const {load,broken,stride}=this;
      for(let i=stride;i<load.length-stride;i++){
        if(load[i]<=0)continue;
        // Once a loaded patch loses its support the same pressure tears
        // off the remaining thin edge. Untouched patches stay intact.
        if(load[i]<1 && Math.max(broken[i-1],broken[i+1],broken[i-stride],broken[i+stride])>.2)
          load[i]+=dt*6;
        if(load[i]>=1)broken[i]=Math.min(1.25,broken[i]+dt*3.35);
      }
    }
    strike(cell,x,speed,radius) {
      // First the intact words divert the flow. As pressure builds, an
      // impact can shear adjacent parts of the same stroke as well.
      const force=clamp(((this.level-.32*x)/this.width-.36)/.125);
      if(!force || speed<=0)return;
      const impulse=force*Math.min(3,speed/38)*radius*radius;
      const row=this.stride;
      for(let j=cell-row;j<=cell+row;j+=row){
        const hit=impulse*(j===cell?1:.52);
        this.load[j-1]+=hit*.38;
        this.load[j]+=hit;
        this.load[j+1]+=hit*.72;
      }
    }
  }
  // One pressure reservoir per printed character. A strike on the bowl
  // also loads its stem, never a rectangular patch of the next letter.
  class Wash {
    constructor(mask) {
      const {width,height,data}=mask;
      this.width=this.protect=width/2;
      this.turn=.28;
      this.level=0;
      this.glyphs=mask.glyphs?.length?mask.glyphs:[{left:0,right:this.width}];
      const n=this.glyphs.length;
      // Bearings and spaces vary with the font and language. Use the
      // first ink of each glyph, not its typographic advance.
      this.faces=Float32Array.from(this.glyphs,g=>g.right);
      this.head=0;
      this.load=new Float32Array(n);
      this.pace=new Float32Array(n).fill(1);
      this.momentum=new Float32Array(n);
      this.work=new Float32Array(n);
      this.hits=new Float32Array(n);
      this.broken=new Float32Array(n);
      this.columns=new Uint16Array(width);
      this.chips=[];
      for(let x=0,i=0;x<width;x++){
        while(i+1<n && x>=this.glyphs[i].right+this.glyphs[i+1].left)i++;
        this.columns[x]=i;
        if(x%2)continue;
        for(let y=0;y<height;y+=2){
          if(data[4*(y*width+x)+3]>80){
            if(Math.abs(y-height*.5)<height*.17)this.faces[i]=Math.min(this.faces[i],x/2);
            this.chips.push({x:x/2,y:y/2,i,at:.25+this.delay(i,x/2)});
          }
        }
      }
    }
    cell(x) {return this.columns[Math.max(0,Math.min(this.columns.length-1,Math.floor(2*x)))];}
    delay(i,x) {
      const {left,right}=this.glyphs[i];
      return .36*clamp((x-left)/Math.max(1,right-left));
    }
    strike(i,x,speed,r,flags=crest) {
      // Only the oncoming body of the wave can wash away the caption.
      // The separate action already meets the leading flow after the gap.
      if(!this.glyphs[i].action && (!(flags&crest) || (flags&chip) || i!==this.head))return;
      if(x>=this.protect || speed<=0 || this.load[i]>=1)return;
      // Surface mass scales with area. Only the normal component of
      // an incoming collision compresses the stroke.
      const impulse=speed*r*r;
      this.hits[i]+=impulse;
      this.momentum[i]+=impulse;
      this.work[i]+=speed*impulse;
    }
    step(level,dt,field,pull,lead=5) {
      const {hits,load,broken}=this;
      if(level<this.level-2){
        hits.fill(0);load.fill(0);broken.fill(0);this.head=0;
        this.work.fill(0);this.momentum.fill(0);this.pace.fill(1);
      }
      this.level=level;
      const front=level/this.width;
      const step=dt*5/lead;
      const elapsed=step*3.62;
      for(let i=0;i<hits.length;i++){
        if(hits[i]>0 && load[i]<1){
          // Repeated contacts compact the leading edge. Downstream
          // letters hold their shape while the previous one shields them.
          const pressure=Math.min(1,hits[i]/6);
          // Impulse-weighted impact speed, in five-second playback units.
          // A faster flow breaks and entrains the glyph sooner. This is
          // independent of the word, its screen position and language.
          const impact=this.work[i]/this.momentum[i]*lead/5;
          // The first letter holds the flow until it is compressed.
          // Once released, that same moving front meets less resistance.
          let rate=i===0 ? .57+.00145*impact*impact : 10+.19*impact;
          if(this.glyphs[i].action){
            const exposure=i>0?clamp(2*broken[i-1]):0;
            rate=.39+.0011*impact*impact+.12*exposure*impact;
          }
          // A long translated label can have several exposed faces.
          const sheltered=i>0 && broken[i-1]<.33 && front<.64+.235*this.glyphs[i].left/this.width;
          load[i]=Math.min(sheltered ? .86 : 1,load[i]+Math.min(.4,pressure*step*rate));
          if(load[i]>=1)this.pace[i]=.64+.36*clamp(impact/40);
        }
        if(load[i]>=1)broken[i]=Math.min(1.6,broken[i]+elapsed*this.pace[i]);
      }
      while(this.head<broken.length && broken[this.head]>=.28)this.head++;
      this.face=this.faces[this.head]??this.width;
      this.active=this.head<broken.length && !this.glyphs[this.head].action;
      hits.fill(0);
      // Hand the dislodged ink back to the live field. It flows into
      // the opening, hits the next letter and travels on into the caption.
      for(const {x,y,i,at} of this.chips){
        if(broken[i]<at || broken[i]-elapsed*this.pace[i]>=at || x>=this.protect || field.count>=maxCount)continue;
        field.make(x,pull,level,.06,chip);
        const j=field.count-1;
        field.y[j]=y;
        field.vx[j]*=.65;
      }
    }
  }
  // The glyphs are stationary while the fill advances. Rasterize once per
  // layout and cache distance + normal in a narrow band around each stroke.
  class LetterField {
    static measure(line,w,h,track=false) {
      const mask=this.raster(line,w,h,track);
      return mask?new LetterField(mask):null;
    }
    static raster(line,w,h,track=false) {
      const tile=document.createElement("canvas");
      tile.width=Math.round(w*2);tile.height=Math.round(h*2);
      const ctx=tile.getContext("2d");
      if(!ctx)return null;
      const glyphs=[];
      const box=line.getBoundingClientRect();
      if(!box.width || !box.height)return null;
      const sx=tile.width/box.width,sy=tile.height/box.height;
      for(const label of line.querySelectorAll(".label")){
        const rect=label.getBoundingClientRect(),style=getComputedStyle(label);
        const base=label.querySelector("i").getBoundingClientRect().top;
        ctx.font=style.fontWeight+" "+style.fontSize+" -apple-system, sans-serif";
        const width=ctx.measureText(label.textContent).width;
        if(width<=0)continue;
        ctx.setTransform(sx*rect.width/width,0,0,2,sx*(rect.left-box.left),sy*(base-box.top));
        ctx.fillText(label.textContent,0,0);
        if(track){
          const action=!!label.closest("button");
          let prefix="",left=sx*(rect.left-box.left)/2;
          for(const letter of label.textContent){
            prefix+=letter;
            const right=sx*(rect.left-box.left+rect.width*ctx.measureText(prefix).width/width)/2;
            if(letter.trim())glyphs.push({left,right,action});
            left=right;
          }
        }
      }
      const close=line.querySelector(".dismiss svg");
      if(close){
        const rect=close.getBoundingClientRect();
        ctx.setTransform(sx*rect.width/12,0,0,sy*rect.height/12,
                         sx*(rect.left-box.left),sy*(rect.top-box.top));
        ctx.beginPath();
        ctx.lineCap="round";ctx.lineWidth=1.6;
        ctx.moveTo(2,2);ctx.lineTo(10,10);ctx.moveTo(10,2);ctx.lineTo(2,10);
        ctx.stroke();
      }
      const {data,width,height}=ctx.getImageData(0,0,tile.width,tile.height);
      return {data,width,height,glyphs};
    }
    constructor(mask) {
      const {data,width,height}=mask;
      this.width=width;this.height=height;
      this.mask=mask;
      const n=width*height, radius=4;
      this.nx=new Float32Array(n);this.ny=new Float32Array(n);
      this.distance=new Float32Array(n).fill(3);
      // At two samples per point even small counters and spaces remain open.
      for(let y=0;y<height;y++)for(let x=0;x<width;x++){
        const i=y*width+x;
        if(data[4*i+3]<80)continue;
        for(let dy=-radius;dy<=radius;dy++)for(let dx=-radius;dx<=radius;dx++){
          if(x+dx<0 || x+dx>=width || y+dy<0 || y+dy>=height)continue;
          const j=i+dy*width+dx;
          if(data[4*j+3]>=80)continue;
          const d=Math.sqrt(dx*dx+dy*dy),edge=(d-.5)*.5;
          if(edge<this.distance[j]){
            this.distance[j]=edge;
            this.nx[j]=dx/d;this.ny[j]=dy/d;
          }
          if(edge<Math.abs(this.distance[i])){
            this.distance[i]=-edge;
            this.nx[i]=dx/d;this.ny[i]=dy/d;
          }
        }
      }
    }
    slide(f,i,dt) {
      const {width,height,distance,nx,ny}=this;
      let x=f.x[i],y=f.y[i],vx=f.vx[i],vy=f.vy[i];
      // Resolve fast grains in short segments so they cannot tunnel through
      // a one-point stem. Preserve tangential motion and divert head-on hits.
      const steps=Math.min(8,Math.max(1,Math.ceil(Math.max(Math.abs(vx),Math.abs(vy))*dt/.7)));
      const delta=dt/steps, margin=f.r[i]+.32;
      for(let j=0;j<steps;j++){
        x+=vx*delta;y+=vy*delta;
        const px=Math.floor(x*2),py=Math.floor(y*2);
        if(px<0 || px>=width || py<0 || py>=height)continue;
        const k=py*width+px,dist=distance[k];
        if(dist>=margin)continue;
        const a=nx[k],b=ny[k],impact=Math.min(0,vx*a+vy*b);
        if(this.pressure){
          const contactX=(px+.5)*.5-a*(dist+.25);
          const contactY=(py+.5)*.5-b*(dist+.25);
          const cell=this.pressure.cell(contactX,contactY);
          if(this.pressure.broken[cell]>.22+(this.pressure.delay?.(cell,contactX)||0) && contactX<this.pressure.protect)continue;
          this.pressure.strike(cell,contactX,-impact,f.r[i],f.flags[i]);
        }
        x+=a*(margin-dist);y+=b*(margin-dist);
        vx-=a*impact*1.12;vy-=b*impact*1.12;
        if(a<-.7)vy+=(y<f.h*.5?1:-1)*impact*(this.pressure?.turn??.58);
      }
      f.x[i]=x;f.y[i]=y;f.vx[i]=vx;f.vy[i]=vy;
    }
  }
  class Field {
    constructor(width,height,random=Math.random) {
      this.w=width; this.h=height;
      this.random=random;
      this.source=16*Math.min(2.35,height/12);
      this.edge=0; this.count=0; this.feed=this.due=this.owed=0;
      // Structure of arrays keeps allocation independent of frames and seeks.
      const names=['x','y','vx','vy','r','tone','pace','age','stop','fx','fy','room'];
      for (const name of names) this[name]=new Float32Array(maxCount);
      this.flags=new Uint8Array(maxCount);
      this.state=[this.x,this.y,this.vx,this.vy,this.r,this.tone,this.pace,this.age,this.stop,this.flags,this.fx,this.fy];
      this.cols=Math.ceil((width+75)/reach);
      this.rows=Math.ceil(height/reach)+1;
      this.head=new Int32Array(this.cols*this.rows);
      this.next=new Int32Array(maxCount);
    }
    make(pos,pull,level,age,flags=0) {
      if(this.count===maxCount) return;
      const i=this.count++, random=this.random, depth=random();
      const r=.34+.2*random(), inset=r+.6;
      this.r[i]=r; this.x[i]=pos;
      this.y[i]=inset+random()*(this.h-2*inset);
      this.tone[i]=.55+.33*depth+.12*random();
      this.pace[i]=.97+.06*depth;
      this.vx[i]=pull*this.pace[i]/(1-thin*clamp(pos/level));
      this.vy[i]=0;this.age[i]=age;this.flags[i]=flags;
      this.stop[i]=3+Math.min(60,-trail*Math.log(Math.max(.0001,1-random())));
    }
    pressures(level,wash) {
      const {head,next,x,y,fx,fy,r,room,count,rows,cols,flags}=this;
      head.fill(-1);fx.fill(0,0,count);fy.fill(0,0,count);
      for(let i=0;i<count;i++){
        if(wash){
          if((flags[i]&chip) || x[i]>wash.face+2 || Math.abs(y[i]-this.h*.5)>this.h*.17){
            flags[i]&=~(crest|contact);
          } else {
            flags[i]|=contact;
            if(x[i]<=wash.faces[0])flags[i]|=crest;
          }
        }
        const col=Math.max(0,Math.min(cols-1,Math.floor((x[i]+4)/reach)));
        const cell=col*rows+Math.max(0,Math.min(rows-1,Math.floor(y[i]/reach)));
        next[i]=head[cell];head[cell]=i;
        room[i]=Math.min(reach,1.28/Math.sqrt(1-thin*clamp(x[i]/level)))*(.2+.625*r[i]);
      }
      for(let c=0;c<head.length;c++) {
        if(head[c]<0)continue;
        const row=c%rows, col=(c-row)/rows;
        for(let i=head[c];i>=0;i=next[i]) {
          // Exactly one visit per pair. A fast, sparse grain can interact
          // across several cells without an all-pairs pass over the track.
          const long=(flags[i]&far)!==0, n=long?4:1;
          for(let dx=0;dx<=n && col+dx<cols;dx++) {
            const from=dx===0?row:Math.max(0,row-n),to=Math.min(rows-1,row+n);
            for(let k=from;k<=to;k++){
              const slot=(col+dx)*rows+k;
              for(let j=slot===c?next[i]:head[slot];j>=0;j=next[j]) {
                const a=x[j]-x[i], b=y[j]-y[i], d=a*a+b*b;
                if(d<1e-6) continue;
                if(d<reach*reach) {
                  const dist=Math.sqrt(d), range=room[i]+room[j];
                  if(dist<range){
                    // Compression can travel between touching grains but
                    // cannot jump over intact ink or via its fragments.
                    if(wash?.head && (flags[i]&flags[j]&contact) && ((flags[i]^flags[j])&crest)){
                      flags[i]|=crest;flags[j]|=crest;
                    }
                    const f=58*(range-dist)/dist;
                    fx[i]-=a*f;fy[i]-=b*f;fx[j]+=a*f;fy[j]+=b*f;
                  }
                }
                if(long && (flags[j]&far) && d<spread*spread){
                  const dist=Math.sqrt(d), push=a*30*(1-dist/spread)/dist;
                  fx[i]-=push;fx[j]+=push;
                }
              }
            }
          }
        }
      }
    }
    step(dt,level,flow,energy,cursor,letters,lead=5) {
      if(!(level>0 && dt>0))return;
      const contactTime=Math.min(1/24,dt);
      dt=Math.min(.025,dt);
      const {x,y,vx,vy,fx,fy,flags,age,stop,r,pace,random,source,w,h,edge}=this;
      const pressure=letters?.pressure;
      const pull=(13+20*Math.pow(flow,1.2))*energy;
      if(pressure)pressure.step(level,pressure.chips?contactTime:dt,this,pull,lead);
      const fresh=energy>0?0:1,fade=Math.min(10,Math.max(3,level*.3)),end=Math.max(level,w)+3;
      const wash=pressure?.active?pressure:null;
      this.pressures(level,wash);
      const blend=1-Math.exp(-dt/.1),mid=h/2;
      for(let i=0;i<this.count;i++) {
        let ax=fx[i],ay=fy[i];
        if(cursor) {
          const a=x[i]-cursor.x,b=y[i]-cursor.y,d=a*a+b*b;
          if(d<touch*touch){
            const dist=Math.max(.5,Math.sqrt(d)), near=1-dist/touch, f=3000*near*near/dist;
            ax+=a*f;ay+=b*f;
          }
        }
        if(ax<0)ax*=clamp(x[i]/8);
        const place=clamp(x[i]/level),across=(y[i]-mid)/mid, past=flags[i]&passed;
        if(edge && edge!==level && !past) {
          const ratio=(1-thin*clamp(x[i]/edge))/(1-thin*place);
          vx[i]*=ratio;
          if(ratio>1 && !(flags[i]&fading) && random()*ratio>1){
            flags[i]|=fading;age[i]=Math.min(.25,age[i]);
          }
        }
        let jet=pressure?.drive?1+.68*pressure.drive*clamp(1.4-2*Math.abs(across)):1;
        if(wash?.head){
          // Only compressed neighbours accelerate into a newly opened
          // stroke. Let the surrounding flow close the wake behind it.
          const behind=wash.face-x[i];
          if(flags[i]&crest)jet+=1.5*clamp(1-Math.abs(behind)/30);
          if(behind>8){
            const refill=clamp(1-Math.abs(behind-29)/21)*clamp(2.5-3*Math.abs(across));
            ay-=across*pull*5*refill;
          }
        }
        const target=pull*jet*(past?1:pace[i]*(1-.06*across*across))/(1-thin*place);
        vx[i]+=(target-vx[i])*blend+ax*dt;vy[i]+=-vy[i]*blend+ay*dt;
        // Let the current return to the middle in spaces between words.
        if(letters && x[i]>=(letters.cleared||0)){
          if(x[i]>h && Math.abs(across)>.35)vy[i]-=across*pull*.9*dt;
          letters.slide(this,i,dt);
        }
        else { x[i]+=vx[i]*dt;y[i]+=vy[i]*dt; }
        age[i]+=flags[i]&fading?-dt:dt;
        const inset=r[i]+.6;
        if(y[i]<inset){y[i]=inset;vy[i]=Math.max(0,vy[i]);}
        if(y[i]>h-inset){y[i]=h-inset;vy[i]=Math.min(0,vy[i]);}
        if(x[i]<-4){x[i]=-4;vx[i]=Math.max(0,vx[i]);}
        if(past && !(flags[i]&fading) && x[i]<level) {
          flags[i]|=fading;age[i]=Math.min(.25,age[i]);
        }
        if(!past && x[i]>=level) {
          flags[i]|=passed;
          if(!(flags[i]&fading) && (this.owed+=escape)>=1) {
            this.owed--;flags[i]|=far;
            age[i]=Math.min(age[i],clamp((Math.min(end-1,level+stop[i]-1)-x[i]+vx[i]*dt)/fade)/4);
          }
        }
        if(((flags[i]&fading) && age[i]<=0) || x[i]>(flags[i]&far?end:Math.min(end,level+stop[i]))) {
          const tail=--this.count;
          for(const a of this.state)a[i]=a[tail];
          i--;
        }
      }
      if(!edge) {
        // Start inside the filled portion, including after a seek. Only
        // grains that actually cross the front can enter the space ahead.
        const count=Math.min(maxCount,Math.floor(level*source*(1-thin/2)));
        for(let i=0;i<count;i++){
          const at=(1-Math.sqrt(1-2*thin*random()*(1-thin/2)))/thin;
          this.make(at*level,pull,level,1);
        }
      } else {
        const old=Math.min(edge,level),start=Math.min(level,old+pull/(1-thin*old/level)*dt);
        const under=thin/2*old*(level-old)/level;
        const over=(level-start)*(1-thin/2*(level+start)/level);
        this.due+=source*(under+over);
        while(this.due>=1 && this.count<maxCount){
          this.due--;
          const at=random()*(under+over)<under?old*Math.sqrt(random()):
            level*(1-Math.sqrt(Math.max(0,1-2*thin*(start-thin/2*start*start/level+random()*over)/level)))/thin;
          this.make(Math.min(at,level),pull,level,fresh);
        }
        this.feed+=source*pull*.98*dt;
        while(this.feed>=1 && this.count<maxCount) {
          this.feed--;this.make(0,pull,level,1);
          x[this.count-1]=-r[this.count-1]-random()*Math.max(.6,pull*dt);
        }
        if(this.count===maxCount){this.due=0;this.feed=0;}
      }
      this.edge=level;
    }
  }
  class Banner {
    constructor(canvas) {
      this.canvas=canvas;
      this.ctx=canvas.getContext('2d');
      this.tick=now=>this.animate(now);
      this.frame=0;this.cursor=null;
    }
    begin(width,height,pale,line=null,style="") {
      this.stop();
      if(!this.ctx || !width || !height)return false;
      const dpr=this.dpr=Math.min(2,window.devicePixelRatio||1);
      this.canvas.width=Math.round(width*dpr);this.canvas.height=Math.round(height*dpr);
      this.image=this.ctx.createImageData(this.canvas.width,this.canvas.height);
      this.field=new Field(width,height);
      this.line=line;this.style=style;
      this.letters=line?LetterField.measure(line,width,height,style==="wash"):null;
      if(this.letters && style==="wash")this.letters.pressure=new Wash(this.letters.mask);
      if(this.letters && style==="erosion")this.letters.pressure=new Pressure(width,height);
      this.pale=pale;this.paused=false;this.last=0;this.scatter=0;
      this.fraction=null;
      this.flow=this.energy=this.level=this.velocity=0;
      return true;
    }
    update(progress,paused,lead=5) {
      if(!this.field || this.scatter)return;
      const next=Number.isFinite(progress)?clamp(progress):0;
      if(this.fraction!==null && Math.abs(this.fraction-next)>.2){
        const callback=this.onLevel;
        this.begin(this.field.w,this.field.h,this.pale,this.line,this.style);
        this.onLevel=callback;
      }
      if(paused && this.fraction===next && !this.scatter && this.last){
        this.paused=true;
        this.field.stamp=null;
        this.onLevel?.(this.level);
        if(this.frame)cancelAnimationFrame(this.frame);
        this.frame=0;
        return;
      }
      if(this.paused)this.last=0;
      this.paused=paused;this.lead=Math.max(3,Math.min(7,lead));
      this.fraction=next;
      if(!this.frame)this.frame=requestAnimationFrame(this.tick);
    }
    dissolve() {
      if(!this.field || this.scatter)return;
      this.scatter=performance.now();this.paused=false;
      if(!this.frame)this.frame=requestAnimationFrame(this.tick);
    }
    stop(){
      this.onLevel=null;
      if(this.frame)cancelAnimationFrame(this.frame);
      this.frame=0;this.field=this.image=this.line=this.letters=null;this.cursor=null;
      if(this.ctx)this.ctx.clearRect(0,0,this.canvas.width,this.canvas.height);
    }
    animate(now) {
      this.frame=0;
      const f=this.field;
      if(!f)return;
      if(now-this.last<15 && !this.paused){this.frame=requestAnimationFrame(this.tick);return;}
      const dt=this.last?Math.min(.05,(now-this.last)/1000):1/60;
      this.last=now;
      const spread=this.scatter?clamp((now-this.scatter)/790):0;
      if(spread>=1){this.stop();return;}
      if(!this.scatter){
        // Bring in the clock compensation gradually, so the first flecks
        // enter with the capsule instead of jumping several points ahead.
        const start=clamp(this.fraction*this.lead/.24);
        const ahead=this.paused?0:.16*start*start*(3-2*start)/this.lead;
        const goal=Math.max(1,Math.min(1,this.fraction+ahead)*f.w);
        if(this.paused || this.level===0 || goal<this.level-4 || goal>this.level+40) {
          this.level=goal;this.velocity=0;
        }
        // The clock already provides a continuous countdown. Feed
        // its measured slope forward so the last grains arrive before seek.
        this.energy=this.paused?0:this.energy+(1-this.energy)*Math.min(1,dt*4);
        this.velocity+=((goal-this.level)*90-this.velocity*19)*dt;
        this.level+=this.velocity*dt;
        this.flow+=(Math.min(1.3,Math.pow(this.fraction,1.15)+Math.min(.4,Math.abs(this.velocity)/300))-this.flow)*Math.min(1,dt*1.5);
        if(this.style==="sweep" && this.letters)this.letters.cleared=Math.max(0,this.level-2);
        // The original flow was tuned for four seconds. Scale the feed and
        // horizontal pull with the front, leaving collisions in real time.
        f.step(dt,this.level,this.flow,this.energy*4/this.lead,this.cursor,this.letters,this.lead);
        f.stamp=this.paused?null:now;
        if(this.onLevel)this.onLevel(this.level);
        else this.line?.style.setProperty("--front",this.level.toFixed(1)+"px");
      }
      this.draw(spread);
      if(!this.paused)this.frame=requestAnimationFrame(this.tick);
    }
    draw(scatter) {
      const {x,y,r,flags,age,stop,tone,count,w,h}=this.field;
      const {width,height,data}=this.image,scale=this.dpr;
      const level=this.level, fade=Math.min(10,Math.max(3,level*.3)),end=Math.max(level,w)+2;
      const soft=.1+.3/scale, drift=Math.sin(Math.min(1,scatter*2.15)*Math.PI);
      data.fill(0);
      for(let i=0;i<count;i++) {
        const left=flags[i]&far?(end-x[i])/12:(Math.min(end,level+stop[i]-1)-x[i])/fade;
        let alpha=tone[i]*clamp(age[i]*4)*clamp(left),cx=x[i],cy=y[i];
        if(scatter) {
          // The same particles coast apart. No random positions between frames.
          const t=clamp((scatter-.12*cx/w)*1.14),e=t*t*(3-2*t);
          cx+=(tone[i]-.43)*49*e+drift*3;
          cy+=((cy-h/2)*1.4+(r[i]-.44)*126)*e;
          cy+=(h*.5-cy)*drift*(.15+.48*(tone[i]-.55));
          alpha*=1-e;
        }
        if(alpha<=0)continue;
        cx*=scale;cy*=scale;
        const R=(r[i]+soft)*scale;
        for(let py=Math.max(0,Math.floor(cy-R));py<height && py<cy+R;py++){
          const dy=py+.5-cy;
          for(let px=Math.max(0,Math.floor(cx-R));px<width && px<cx+R;px++){
            const dx=px+.5-cx, d=dx*dx+dy*dy;
            if(d>=R*R)continue;
            const t=clamp((R-Math.sqrt(d))/(2*soft*scale));
            const a=t*t*(3-2*t)*alpha, k=(py*width+px)*4;
            data[k]=this.pale?25:232;data[k+1]=this.pale?37:240;data[k+2]=this.pale?48:246;
            data[k+3]+=(255-data[k+3])*a;
          }
        }
      }
      this.ctx.putImageData(this.image,0,0);
    }
  }
  return {Field,Banner,LetterField,Pressure};
})();
