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
  function splitCloud(cloud,target,width,height,moving){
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
      // Keep a few through paths at letter height. Prefer origins upstream
      // of the ink so that fewer grains have to turn back into a stroke.
      const bias=moving ? .46*(d.x/width)**3:0;
      d.cost=dist[cell(d)]+height*(bias-.8*tail*tail+d.u*(moving ? .61:.35));
    }
    cloud.sort((a,b)=>a.cost-b.cost);
    return cloud.splice(Math.ceil(cloud.length/2));
  }
  // Assign by horizontal rank to keep nearby streams together. Every pixel
  // in the final antialiased lettering has one destination, including the X.
  function routes(field,source,target,width,height,assembly="stream",span=1.16,moving=false) {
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
    if(assembly==="blend"){
      free=splitCloud(bound,target,width,height,moving);
      // Lifetime is independent of direction, so late grains do not
      // all drift towards the same edge.
      if(moving)for(let i=0;i<free.length;i++)free[i].life=noise(i+3217);
    }
    for(const dot of source)bound.push({...dot,vx:0,vy:0});
    if(assembly==="wave" && bound.length)return wave(bound,target,width,height,span);
    bound.sort((a,b)=>a.x-b.x);
    if(!bound.length && free.length)bound.push(free.shift());
    // Map every origin to a stroke in "all". Several origins can merge into
    // one pixel. A sparse field after a seek shares origins, never opacity.
    const n=bound.length,m=target.length,paths=[];
    for(let i=0,count=Math.max(n,m);i<count;i++){
      const j=Math.floor(i*n/count), k=Math.floor(i*m/count);
      const from=bound[j],to=target[k];
      const d=!from || from.to ? {...(from||to),a:0} : from;
      d.to=to;
      d.merge=i>0 && paths[i-1].to===to;
      paths.push(d);
    }
    return {paths:paths.concat(free),total:n+free.length};
  }

  // Continue the measured inlet briefly after the glass goes away. Birth
  // density tapers to zero. This tail is separate from the incoming grains
  // split between the lettering and the free stream, and never seeds an exit.
  function inlet(field,span){
    const tail=[];
    if(!field)return tail;
    const length=Math.min(.4,span*.37);
    for(let i=0;i<field.count && tail.length<512;i++){
      const vx=field.vx[i];
      if(vx<=0 || field.x[i]<0 || field.x[i]>Math.min(field.h*.55,vx*length*.95))continue;
      const y=field.y[i],v=noise(i+1981),u=noise(i+6683);
      const born=length*(1-Math.sqrt(1-noise(i+3367)));
      // Feather the source across the former cap. Late grains are both
      // fewer and dimmer, with no hard boundary at their point of origin.
      const x=field.h*(.33+.54*(noise(i+7351)+noise(i+5531)-1));
      const a=field.tone[i]*.53*(1-ease(born/length));
      tail.push({born,x,y,r:field.r[i],a,vx,vy:field.vy[i],u,v,life:noise(i+3181)});
    }
    return tail;
  }

  // Vertical motion is independent of the side of the capsule. Both the
  // free stream and the optional exit follow the same rightward current.
  function drift(motion,x,u,v,t){
    if(motion==="ripple")return 9*Math.sin(x*.054-5.2*t+v*.78)+(u-.5)*9;
    if(motion==="gust")return (v-.62)*39+6*Math.sin(x*.094+3*t+u*3);
    return (v-.5)*5;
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
      this.matchExit=this.motion && matchExit;
      this.air=this.blend || assembly==="wave" || ["air","erosion","wash"].includes(style);
      this.dots=samples(mask);
      this.duration=Math.min(this.air?1160:850,Math.max(360,after*580));
      const result=settled?{paths:[],total:0}:
        routes(field,from,this.dots,this.width,this.height,assembly,this.duration/1000,!!this.motion);
      if(this.motion && !settled)this.inlet=inlet(field,this.duration/1000);
      this.cloud=result.paths;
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
      const carry=elapsed>0 && elapsed<=33?elapsed:0;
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
      if(this.inlet)for(const d of this.inlet){
        const age=seconds-d.born;
        if(age>0)this.coast(d,time,age,ease(age/.07));
      }
      for(const d of this.cloud){
        const to=d.to;
        if(!to){
          if(this.motion){
            this.coast(d,time,seconds,1);
            continue;
          }
          // Missed the letters. Coast at the actual incoming speed until
          // transparent, including across the old right edge of the pill.
          const x=d.x+d.vx*seconds;
          const y=d.y+d.vy*seconds/(1+seconds*5)+time*time*((d.v-.5)*h*.8+d.y-h*.5);
          const fade=ease((time-.32-.2*d.v)/.47);
          const edge=1-ease((x-w-3)/(margin-6));
          if(edge>0 && fade<1)this.grain(x,y,d.r,d.a*edge*(1-fade));
          continue;
        }
        // Fly at stream speed until the stroke comes into reach. Then
        // bend into the stroke with matching velocity at both ends.
        const vx=d.vx||0,vy=d.vy||0;
        const dx=to.x-d.x,dy=to.y-d.y;
        const end=this.motion ? .39+.36*to.x/w+.24*d.v : .55+.29*to.x/w+.15*d.v;
        const span=end*this.duration/1000;
        const cruise=vx>0?Math.min(span*.52,Math.max(0,dx/vx-.42*span)):0;
        const t=limit((seconds-cruise)/(span-cruise));
        const bend=t*t*(3-2*t);
        const arc=4*bend*(1-bend);
        const coast=Math.min(seconds,cruise)*(1-bend)+(span-cruise)*t*(1-t)*(1-t);
        // Preserve velocity at handoff, even when a stroke is close.
        // Limit overshoot instead of sending fast grains back across it.
        const beyond=this.motion?Math.max(0,vx*coast-Math.max(0,dx)*.45):0;
        const x=d.x+vx*coast-beyond*beyond/(3+beyond)+dx*bend+(d.u-.5)*arc*(this.motion?1:4);
        const flow=limit(time/end);
        const rise=flow*flow*(3-2*flow);
        const sway=this.motion?drift(this.motion,d.x,d.u,d.v,time)*1.5:(d.v-.5)*18;
        const y=d.y+vy*seconds*(1-flow)**2+dy*rise+sway*rise*(1-rise);
        const thin=ease((flow-.23)/.59);
        const a=d.merge?d.a*(1-ease((flow-.7)/.3)):d.a+(to.a-d.a)*rise;
        if(d.r && thin<1)this.grain(x,y,d.r,a*(1-thin));
        this.paint(x,y,a*(d.r?thin:1));
      }
    }
    coast(d,time,seconds,opacity){
      // Keep the incoming tangent, even when a grain has bounced. Let
      // the field thin at different times instead of clipping a moving edge.
      const fade=ease((time-.18-.34*d.life)/.47);
      if(fade>=1)return;
      const open=seconds*seconds/(seconds+.18);
      const speed=this.motion==="gust"?16+46*d.u:this.motion==="ripple"?15*d.u:3*d.u;
      const x=d.x+d.vx*seconds+open*(speed+Math.max(0,-d.vx));
      const edge=1-ease((x-this.width-2)/(margin-5));
      if(edge<=0)return;
      const spread=this.motion==="ripple"?ease(time/.58):open;
      const y=d.y+d.vy*seconds/(1+seconds*(6+Math.abs(d.vy)*.35))+
        spread*drift(this.motion,d.x,d.u,d.v,time);
      this.grain(x,y,d.r,d.a*edge*opacity*(1-fade));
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
      let split=0;
      for(const d of this.dots){
        const delay=this.matchExit ? .29*d.x/this.width+.13*d.v:.22*d.x/this.width+.085*d.v;
        const t=limit((time-delay)/(1-delay));
        const travel=t*t*(2-t);
        const curl=t*t*(1-t)*4;
        const speed=this.motion==="gust"?Math.min(48,this.width+margin-18-d.x):31;
        const x=d.x+travel*(this.matchExit?16+speed*d.u:10+29*d.u);
        const y=this.matchExit ? d.y+travel*drift(this.motion,d.x,d.u,d.v,t) :
          d.y+travel*((d.v-.53)*35+(d.y-this.height*.5)*.65)+curl*(d.u-.5)*5;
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
          if(this.matchExit){
            this.paint(d.x+travel*(13+speed*d.v),d.y+travel*drift(this.motion,d.x,d.v,1-d.u,t),a);
            if(count===2)this.paint(d.x+travel*(10+speed*(1-d.u)),d.y+travel*drift(this.motion,d.x,1-d.u,1-d.v,t),a);
          } else {
            const x2=d.x+travel*(11+28*d.v);
            const y2=d.y+travel*((.5-d.u)*36+(d.y-this.height*.5)*.55)-curl*(d.v-.5)*6;
            this.paint(x2,y2,a);
            if(count===2)this.paint(d.x+travel*(38-27*d.u),d.y+travel*(.5-d.v)*34,a);
          }
        }
      }
    }
    advance(now){
      this.frame=0;
      if(this.phase==="collect")this.collect(limit((now-this.start)/this.duration));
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
