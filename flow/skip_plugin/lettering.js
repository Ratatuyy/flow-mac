// Particle lettering for the local IINA overlay. All coordinates in the
// motion model are points. The small raster tile uses two samples per point.
"use strict";
const FlowType=(()=>{
  const limit=x=>Math.max(0,Math.min(1,x));
  const ease=x=>{const t=limit(x);return t*t*(3-2*t);};
  const margin=42;
  // Stable offsets for each speck. A held frame or a seek is reproducible.
  function noise(i) {
    let n=Math.imul(i+71,0x9e3779b1);
    n=Math.imul(n^(n>>>16),0x21f0aaad);
    return ((n^(n>>>15))>>>0)/4294967296;
  }
  function samples(mask,inset=0) {
    const {width,height,data}=mask, dots=[];
    for(let x=inset;x<width-inset;x++)for(let y=inset;y<height-inset;y++){
      const i=y*width+x, a=data[i*4+3]/255;
      if(a>.035)dots.push({x:(x-inset)*.5,y:(y-inset)*.5,a,u:noise(i),v:noise(i+4711)});
    }
    return dots;
  }
  // A horizontal pass through the new glyph mask. Search only the
  // one-point lane containing the pixel. A grain can leave several ink
  // samples along its route, then merges at its last contact.
  function wave(cloud,target,width,height,span){
    const lanes=Array.from({length:Math.ceil(height)},()=>[]);
    for(const d of cloud){
      if(!d.r)d.vx=width/5;
      if(d.vx>0 && d.a>.01)lanes[Math.floor(d.y)].push(d);
    }
    const marks=[];
    for(const to of target){
      const ideal=.14+.47*to.x/width+.21*to.u;
      let best=null,score=Infinity,at=ideal;
      for(const d of lanes[Math.floor(to.y)]){
        const time=(to.x-d.x)/(d.vx*span);
        if(time<0 || time>.86)continue;
        const cost=Math.abs(time-ideal)+Math.abs(to.y-d.y)*.1;
        if(cost<score){score=cost;best=d;at=time;}
      }
      if(best && (best.stop===undefined || best.stop<at)){
        best.stop=at;
        best.baseline=to.y;
      }
      // A seek can leave an empty lane. Fade in its missing coverage in
      // place rather than pulling an unrelated particle across the text.
      marks.push({to,at});
    }
    return {paths:cloud,total:cloud.length,marks};
  }
  // One distance tile per transition. Two short passes find the nearest
  // stroke on a 1 pt grid without comparing every grain with every pixel.
  function splitCloud(cloud,target,width,height,lookAhead=0){
    const w=Math.ceil(width)+1,h=Math.ceil(height)+1;
    const dist=new Uint16Array(w*h).fill(w+h);
    const cell=d=>Math.round(d.y)*w+Math.round(d.x);
    for(const to of target)dist[cell(to)]=0;
    for(let i=0;i<dist.length;i++){
      if(i%w)dist[i]=Math.min(dist[i],dist[i-1]+1);
      if(i>=w)dist[i]=Math.min(dist[i],dist[i-w]+1);
    }
    for(let i=dist.length-1;i>=0;i--){
      if((i+1)%w)dist[i]=Math.min(dist[i],dist[i+1]+1);
      if(i+w<dist.length)dist[i]=Math.min(dist[i],dist[i+w]+1);
    }
    for(const d of cloud){
      // Prefer nearby ink. Draw the curved tail into the first letters
      // before the backing disappears. Soft variation avoids a cut line.
      const tail=limit(1-d.x/height);
      // A fast grain already beside a stroke will be well past it when
      // the glass clears. Prefer one arriving from further upstream.
      const x=d.x+d.vx*lookAhead;
      const at=lookAhead?Math.round(d.y)*w+Math.round(Math.max(0,Math.min(x,width))):cell(d);
      d.cost=dist[at]+Math.max(0,x-width)-height*.8*tail*tail+d.u*height*.35;
    }
    cloud.sort((a,b)=>a.cost-b.cost);
    return cloud.splice(Math.ceil(cloud.length/2));
  }
  // Assign by horizontal rank to keep nearby streams together. Every pixel
  // in the final antialiased lettering has one destination, including the X.
  function routes(field,source,target,width,height,assembly="stream",span=1.16,glide=false) {
    if(!target.length)return {paths:[],total:0};
    const bound=[];
    let free=[];
    if(field)for(let i=0;i<field.count;i++){
      const x=field.x[i],y=field.y[i];
      const edge=Math.max(0,height*.5-Math.min(x,width-x));
      if(edge*edge+(y-height*.5)**2>(height*.5)**2)continue;
      const vignette=.76-.24*limit((Math.min(y,height-y)/height-.12)/.26);
      const a=field.tone[i]*limit(field.age[i]*4)*vignette;
      const d={x,y,a,r:field.r[i],u:noise(i),v:noise(i+975),
               vx:field.vx[i],vy:field.vy[i]};
      // Grains near the right edge would have to double back. Prefer
      // them for the through stream. No random choices between frames.
      const side=x/width;
      if(assembly==="stream" && d.vx>0 && d.u<.1+.79*side*side)free.push(d);
      else bound.push(d);
    }
    // Only live grains count towards the split. Any surviving warning ink
    // is already part of the text and must not displace an incoming grain.
    if(assembly==="blend")free=splitCloud(bound,target,width,height,glide?span*.33:0);
    for(const dot of source)bound.push({...dot,vx:0,vy:0});
    if(assembly==="wave" && bound.length)return wave(bound,target,width,height,span);
    bound.sort((a,b)=>a.x-b.x);
    if(!bound.length && free.length)bound.push(free.shift());
    // Map every origin to a stroke in "all". Several origins can merge into
    // one pixel. A sparse field after a seek shares origins, never opacity.
    const n=bound.length,m=target.length,paths=[],total=n+free.length;
    for(let i=0,count=Math.max(n,m);i<count;i++){
      const j=Math.floor(i*n/count), k=Math.floor(i*m/count);
      const from=bound[j],to=target[k];
      const shared=i>0 && j===Math.floor((i-1)*n/count);
      let d=!from || shared ? {...(from||to),a:0} : from;
      if(glide && d.r && to.x-d.x<Math.max(0,d.vx*span*.16)){
        // On a seek an entire stroke can be behind the field. Let the
        // original pass and restore the missing coverage in place.
        if(!shared)free.push(d);
        d={...to,a:0,vx:0,vy:0};
      }
      d.to=to;
      d.merge=i>0 && paths[i-1].to===to;
      paths.push(d);
    }
    return {paths:paths.concat(free),total};
  }

  // A few grains are already in flight behind the left cap at handoff.
  // Keep only those real trajectories. Replaying visible grains here
  // makes a second, glowing outline as the rest of the cloud moves on.
  function inflow(field,height,span){
    const queue=[];
    if(!field)return queue;
    const mid=height/2;
    for(let i=0;i<field.count;i++){
      const x=field.x[i],y=field.y[i],vx=field.vx[i],vy=field.vy[i];
      if(x>=mid || vx<=0 || noise(i)>.125)continue;
      const dx=mid-x,dy=mid-y;
      if(dx*dx+dy*dy<=mid*mid)continue;
      // Intersect the flight with the old cap once, allowing for the
      // antialiasing radius. Each point has its own short lifetime.
      const r=field.r[i],radius=mid-r-.25;
      const speed2=vx*vx+vy*vy;
      const along=dx*vx+dy*vy;
      const delta=speed2*radius*radius-(dx*vy-dy*vx)**2;
      if(radius<=0 || delta<=0 || along<=0)continue;
      const enter=(along-Math.sqrt(delta))/speed2/span;
      if(enter>.26 || x+vx*enter*span>mid)continue;
      const a=field.tone[i]*limit(field.age[i]*4)*.37;
      if(a>0)queue.push({x,y,vx,vy,r,a,enter,life:.10+.15*noise(i+975)});
    }
    return queue;
  }

  class Lettering {
    constructor(canvas,pill) {
      this.canvas=canvas;
      this.pill=pill;
      this.ctx=canvas.getContext("2d");
      this.tick=t=>this.advance(t);
      this.frame=0;
    }
    prepare(mask) {
      this.width=mask.width/2;this.height=mask.height/2;
      const w=mask.width+4*margin,h=mask.height+4*margin;
      if(!this.image || w!==this.image.width || h!==this.image.height){
        this.canvas.width=w;this.canvas.height=h;
        this.canvas.style.inset=-margin+"px";
        this.canvas.style.width="calc(100% + "+(2*margin)+"px)";
        this.canvas.style.height="calc(100% + "+(2*margin)+"px)";
        this.image=this.ctx.createImageData(w,h);
      }
      this.pill.classList.add("typeset");
    }
    // Subpixel splats converge to the exact original glyph coverage. Keep
    // that very frame during the hold, without switching to a DOM text layer.
    paint(x,y,a) {
      if(a<.002)return;
      const {width,height,data}=this.image;
      x=(x+margin)*2;y=(y+margin)*2;
      if(x<0 || y<0 || x>=width-1 || y>=height-1)return;
      const ix=x|0,iy=y|0;
      x-=ix;y-=iy;
      const k=(iy*width+ix)*4;
      this.pixel(data,k,(1-x)*(1-y)*a);
      if(x)this.pixel(data,k+4,x*(1-y)*a);
      if(y)this.pixel(data,k+width*4,(1-x)*y*a);
      if(x && y)this.pixel(data,k+width*4+4,x*y*a);
    }
    // Match the radius and edge coverage used by Banner.draw at handoff.
    // A glyph sample occupies only one pixel. Shrink to it as the cloud folds.
    grain(x,y,r,a){
      const {width,height,data}=this.image;
      x=(x+margin)*2;y=(y+margin)*2;
      const R=2*r+.5;
      for(let j=Math.max(0,Math.floor(y-R));j<height && j<y+R;j++){
        const dy=j+.5-y;
        for(let i=Math.max(0,Math.floor(x-R));i<width && i<x+R;i++){
          const dx=i+.5-x,dist=dx*dx+dy*dy;
          if(dist<R*R)this.pixel(data,4*(j*width+i),ease(R-Math.sqrt(dist))*a);
        }
      }
    }
    pixel(data,k,a){
      data[k]=this.red;data[k+1]=this.green;data[k+2]=this.blue;
      data[k+3]+=Math.min(1,a)*(255-data[k+3]);
    }
    clear(bright=0){
      this.image.data.fill(0);
      const rgb=this.ink;
      this.red=rgb[0]+(249-rgb[0])*bright;
      this.green=rgb[1]+(251-rgb[1])*bright;
      this.blue=rgb[2]+(255-rgb[2])*bright;
    }
    show(){this.ctx.putImageData(this.image,0,0);}
    warn(mask,style,ink,buttonStart) {
      this.stop();
      this.prepare(mask);
      this.style=style;this.ink=ink;
      this.dots=samples(mask);
      this.buttonStart=buttonStart;
      this.phase="warning";
      this.hover=false;
      this.warning(0);
    }
    warning(level,letters){
      if(this.phase!=="warning")return;
      this.level=level;
      const pressure=letters?.pressure;
      if(pressure)pressure.protect=this.hover?this.buttonStart:this.width;
      this.clear();
      for(const d of this.dots){
        const front=level-d.x;
        const intact=this.hover && d.x>=this.buttonStart;
        const alpha=d.a*(.78+.15*ease((front+5)/10));
        if(pressure && !intact){
          const cell=pressure.cell(d.x,d.y);
          const strain=Math.min(1,pressure.load[cell]);
          const delay=pressure.delay?.(cell,d.x)||0;
          const t=limit((pressure.broken[cell]-delay-.14*d.v)/(.85+.2*d.u));
          if(t>=1)continue;
          // Compress first. Fragments peel off at different speeds and
          // accelerate in the direction of the incoming grains.
          const inWave=pressure.glyphs && !pressure.glyphs[cell].action;
          const travel=(inWave?2+4*d.u:8+15*d.u)*(pressure.pace?.[cell]??1);
          const x=d.x+.45*strain+t*(.32+.68*t)*travel;
          const y=d.y+t*((d.v-.5)*11+(d.y-this.height*.5)*.35);
          this.paint(x,y,alpha*(1-ease(t)));
        } else {
          const t=!intact && this.style==="sweep"?ease((front+3-d.v*4)/15):0;
          if(t<1)this.paint(d.x+t*(.7+4*d.u),d.y+t*(d.v-.5)*7,alpha*(1-t));
        }
      }
      this.show();
    }
    gather(mask,field,style,after,ink,settled=false,assembly="stream",motion="classic",matchExit=false) {
      // Use the last visible warning pixels, including a partially eroded word
      // or a hovered action, even when the player seeks before the final tick.
      const from=!settled && this.phase==="warning"?samples(this.image,2*margin):[];
      this.stop();
      this.prepare(mask);
      this.ink=ink;this.style=style;
      this.blend=assembly==="blend";
      this.motion=this.blend && motion!=="classic"?motion:null;
      this.matchExit=!!this.motion && matchExit;
      this.air=this.blend || assembly==="wave" || ["air","erosion","wash"].includes(style);
      this.dots=samples(mask);
      this.duration=Math.min(this.air?1160:850,Math.max(360,after*580));
      const result=settled?{paths:[],total:0}:
        routes(field,from,this.dots,this.width,this.height,assembly,this.duration/1000,this.motion==="glide");
      this.cloud=result.paths;
      if(this.motion && !settled)this.inlet=inflow(field,this.height,this.duration/1000);
      this.marks=result.marks;
      // Retain the population, not the whole moving cloud, during the hold.
      // Bound the work for very short translations or a rebuilt caption.
      const n=this.dots.length;
      this.fragments=Math.min(2*n,Math.max(Math.round(.35*n),result.total-n));
      this.phase="collect";
      // Route construction and the seek should not insert a still frame.
      // Only carry a live frame interval, never a long player stall.
      const now=performance.now();
      const elapsed=now-(field?.stamp??now);
      // A busy handoff can span two frames. Carry the live interval across
      // that boundary, tapering stale samples to zero after 50 ms.
      const carry=this.motion==="glide" ? Math.max(0,Math.min(elapsed,100-elapsed)) :
        elapsed>0 && elapsed<=33?elapsed:0;
      this.handoff=now;
      this.start=now-(settled?this.duration:carry);
      this.advance(now);
    }
    collect(time){
      const w=this.width,h=this.height;
      this.clear(this.air?ease((time-.26)/.38):0);
      // Let the backing fade as the glyphs release into the moving stream.
      if(this.air)this.pill.style.setProperty("--glass",1-ease(time/(this.marks || this.blend ? .29 : .455)));
      if(time>=1){
        for(const d of this.dots)this.paint(d.x,d.y,d.a);
        this.cloud=this.marks=this.inlet=null;this.phase="hold";
        return;
      }
      const seconds=time*this.duration/1000;
      if(this.marks){
        this.pass(time,seconds);
        return;
      }
      if(this.inlet)this.feed(time,seconds);
      const glide=this.motion==="glide";
      const soft=this.motion==="soft" || glide;
      const jitter=soft ? .68 : this.motion==="balanced" ? .74 : .8;
      const spread=soft ? .16 : this.motion==="balanced" ? .58 : 1;
      for(const d of this.cloud){
        const to=d.to;
        if(!to){
          // Missed the letters. Coast at the actual incoming speed until
          // transparent, including across the old right edge of the pill.
          const x=d.x+d.vx*seconds;
          // Change only vertical travel. Brightness and horizontal speed
          // stay identical to the original across the whole cloud.
          const y=this.motion==="inertia" ? d.y+d.vy*seconds :
            d.y+d.vy*seconds/(1+seconds*5)+time*time*((d.v-.5)*h*jitter+(d.y-h*.5)*spread);
          const fade=ease((time-.32-.2*d.v)/.47);
          const edge=1-ease((x-w-3)/(margin-6));
          if(edge>0 && fade<1)this.grain(x,y,d.r,d.a*edge*(1-fade));
          continue;
        }
        // Fly at stream speed until the stroke comes into reach. Then
        // bend into the stroke with matching velocity at both ends.
        const vx=glide?Math.max(0,d.vx||0):d.vx||0,vy=d.vy||0;
        const dx=to.x-d.x,dy=to.y-d.y;
        const end=.55+.29*to.x/w+.15*d.v;
        let span=end*this.duration/1000;
        let cruise=vx>0?Math.min(span*.52,Math.max(0,dx/vx-.42*span)):0;
        if(glide && vx>0){
          // Keep momentum as the glass clears. The initial tangent of the
          // remaining cubic must be below 3 to land without overshooting.
          const travel=dx/vx;
          cruise=Math.min(span*.30,travel*.5);
          span=Math.min(span,cruise+2.4*(travel-cruise));
        }
        const t=limit((seconds-cruise)/(span-cruise));
        const bend=t*t*(3-2*t);
        const arc=4*bend*(1-bend);
        const coast=Math.min(seconds,cruise)*(1-bend)+(span-cruise)*t*(1-t)*(1-t);
        const x=d.x+vx*coast+dx*bend+(glide?0:(d.u-.5)*arc*4);
        // Horizontal contact never advances the reveal of the last letters.
        const flow=limit(time/end);
        const rise=flow*flow*(3-2*flow);
        const y=d.y+vy*seconds*(1-flow)**2+dy*rise+(d.v-.5)*rise*(1-rise)*18;
        const thin=ease((flow-.23)/.59);
        const a=d.merge?d.a*(1-ease((flow-.7)/.3)):d.a+(to.a-d.a)*rise;
        if(d.r && thin<1)this.grain(x,y,d.r,a*(1-thin));
        this.paint(x,y,a*(d.r?thin:1));
      }
    }
    feed(time,seconds){
      const mid=this.height/2;
      for(const d of this.inlet){
        const age=(time-d.enter)/d.life;
        if(age<=0 || age>=1)continue;
        const x=d.x+d.vx*seconds,y=d.y+d.vy*seconds;
        if(Math.max(0,mid-x)**2+(mid-y)**2>(mid-d.r-.25)**2)continue;
        this.grain(x,y,d.r,d.a*ease(age*5)*(1-ease((age-.4)/.6)));
      }
    }
    pass(time,seconds){
      for(const d of this.cloud){
        const captured=d.stop!==undefined;
        const flight=captured?Math.min(d.stop*this.duration/1000,seconds):seconds;
        // Keep the original velocity at handoff. Turbulence gradually
        // breaks up the silhouette after the stream leaves the glass.
        const spread=captured?0:time*time;
        const x=d.x+d.vx*flight+spread*(d.u-.4)*18;
        const edge=1-ease((x-this.width-3)/(margin-6));
        if(!edge)continue;
        const fade=captured?ease((time-d.stop)/.13):ease((time-.42-.15*d.v)/.42);
        const drift=spread*((d.v-.5)*14+(d.y-this.height*.5)*.62);
        const coast=d.vy*flight/(1+flight*(9+Math.abs(d.vy)));
        const offset=captured?(d.baseline-d.y-coast)*ease(time/Math.max(.001,d.stop)):drift;
        const y=d.y+coast+offset;
        const a=d.a*edge*(1-fade);
        if(a<.002)continue;
        if(d.r)this.grain(x,y,d.r,a);
        else this.paint(x,y,a);
      }
      for(const {to,at} of this.marks){
        if(time>at)this.paint(to.x,to.y,to.a*ease((time-at)/.13));
      }
    }
    leave(finish){
      if(this.phase!=="hold")return false;
      this.phase="leave";this.start=performance.now();
      this.finish=finish;
      this.advance(this.start);
      return true;
    }
    depart(time){
      this.clear(this.air?1:0);
      if(!this.air)this.pill.style.setProperty("--glass",1-ease(time/.88));
      const flight=this.matchExit && this.motion==="inertia";
      const spread=!this.matchExit ? 1 : flight ? .87 : this.motion==="balanced" ? .9 : .8;
      let split=0;
      for(const d of this.dots){
        const delay=.22*d.x/this.width+.085*d.v;
        const t=limit((time-delay)/(1-delay));
        // Preserve the original delays, breakup, curl and fade. Releasing
        // a little earlier keeps more of the forward momentum in flight.
        const travel=t*t*(2-t)+(flight ? .32:0)*t*t*(1-t);
        const curl=t*t*(1-t)*4;
        const x=d.x+travel*(10+29*d.u);
        const y=d.y+travel*spread*((d.v-.53)*35+(d.y-this.height*.5)*.65)+curl*(d.u-.5)*5;
        const fade=d.a*(1-ease(t));
        split+=this.fragments;
        const count=Math.floor(split/this.dots.length);
        split-=count*this.dots.length;
        // Additional flecks share the stroke's brightness as they peel
        // away, so the held frame stays exact and there is no white flash.
        const peel=count?ease(t/.36):0;
        this.paint(x,y,fade*(1-.22*peel));
        if(peel){
          const a=fade*peel*.62/count;
          const x2=d.x+travel*(11+28*d.v);
          const y2=d.y+travel*spread*((.5-d.u)*36+(d.y-this.height*.5)*.55)-curl*(d.v-.5)*6;
          this.paint(x2,y2,a);
          if(count===2)this.paint(d.x+travel*(38-27*d.u),d.y+travel*spread*(.5-d.v)*34,a);
        }
      }
    }
    advance(now){
      this.frame=0;
      if(this.phase==="collect"){
        // WebKit's first animation timestamp can precede the synchronous draw.
        if(this.motion==="glide")now=Math.max(now,this.handoff);
        this.collect(limit((now-this.start)/this.duration));
      }
      else if(this.phase==="leave"){
        const t=limit((now-this.start)/750);
        this.depart(t);
        if(t===1){
          const finish=this.finish;
          finish();
          this.stop();
          return;
        }
      } else return;
      this.show();
      if(this.phase!=="hold")this.frame=requestAnimationFrame(this.tick);
    }
    freeze(){
      if(this.frame)cancelAnimationFrame(this.frame);
      this.frame=0;
    }
    stop(){
      this.freeze();
      this.phase=this.finish=this.cloud=this.inlet=this.dots=this.marks=null;
      this.fragments=0;
      this.pill.classList.remove("typeset");
      this.pill.style.removeProperty("--glass");
      if(this.image)this.ctx.clearRect(0,0,this.canvas.width,this.canvas.height);
    }
  }
  return {Lettering,samples,routes};
})();
