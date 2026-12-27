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
  // Assign by horizontal rank to keep nearby streams together. Every pixel
  // in the final antialiased lettering has one destination, including the X.
  function routes(field,source,target,width,height) {
    const cloud=[];
    if(field)for(let i=0;i<field.count;i++){
      const x=field.x[i],y=field.y[i];
      const edge=Math.max(0,height*.5-Math.min(x,width-x));
      if(edge*edge+(y-height*.5)**2>(height*.5)**2)continue;
      const vignette=.76-.24*limit((Math.min(y,height-y)/height-.12)/.26);
      const a=field.tone[i]*limit(field.age[i]*4)*vignette;
      cloud.push({x,y,a,r:field.r[i],u:noise(i),v:noise(i+975),
                  vx:field.vx[i],vy:field.vy[i]});
    }
    for(const dot of source)cloud.push({...dot,vx:0,vy:0});
    cloud.sort((a,b)=>a.x-b.x);
    // A seek or a short lead may leave fewer origins than glyph samples.
    // Share nearby origins with zero starting opacity, preserving their order.
    if(cloud.length<target.length){
      return target.map((to,i)=>{
        const j=Math.floor(i*cloud.length/target.length);
        const from=cloud[j];
        const shared=!from || (i && from===cloud[Math.floor((i-1)*cloud.length/target.length)]);
        return shared?{...(from||to),a:0,to}:{...from,to};
      });
    }
    let index=0;
    for(let i=0;i<cloud.length;i++){
      if((i+1)*target.length>=(index+1)*cloud.length)cloud[i].to=target[index++];
    }
    return cloud;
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
          const t=limit((pressure.broken[cell]-.14*d.v)/(.85+.2*d.u));
          if(t>=1)continue;
          // Compress first. Fragments peel off at different speeds and
          // accelerate in the direction of the incoming grains.
          const x=d.x+.45*strain+t*(.32+.68*t)*(8+15*d.u);
          const y=d.y+t*((d.v-.5)*11+(d.y-this.height*.5)*.35);
          this.paint(x,y,alpha*(1-ease(t)));
        } else {
          const t=!intact && this.style==="sweep"?ease((front+3-d.v*4)/15):0;
          if(t<1)this.paint(d.x+t*(.7+4*d.u),d.y+t*(d.v-.5)*7,alpha*(1-t));
        }
      }
      this.show();
    }
    gather(mask,field,style,after,ink,settled=false) {
      // Use the last visible warning pixels, including a partially eroded word
      // or a hovered action, even when the player seeks before the final tick.
      const from=!settled && this.phase==="warning"?samples(this.image,2*margin):[];
      this.stop();
      this.prepare(mask);
      this.ink=ink;this.style=style;
      this.air=style==="air" || style==="erosion";
      this.dots=samples(mask);
      this.cloud=settled?[]:routes(field,from,this.dots,this.width,this.height);
      this.duration=Math.min(this.air?1480:850,Math.max(360,after*580));
      this.phase="collect";
      this.start=performance.now()-(settled?this.duration:0);
      this.advance(performance.now());
    }
    collect(time){
      const w=this.width,h=this.height;
      this.clear(this.air?ease((time-.26)/.38):0);
      // Let the backing fade as the glyphs release into the moving stream.
      if(this.air)this.pill.style.setProperty("--glass",1-ease((time-.055)/.49));
      if(time>=1){
        for(const d of this.dots)this.paint(d.x,d.y,d.a);
        this.cloud=null;this.phase="hold";
        return;
      }
      // Continue with the last measured velocity. Drag transfers momentum
      // to the stream while the same grains are drawn into the new strokes.
      const seconds=time*this.duration/1000;
      const thin=ease((time-.09)/.43);
      for(const d of this.cloud){
        const side=d.x/w;
        const delay=d.r?0:.105*side+.04*d.u;
        const flow=Math.max(0,time-delay);
        const lift=flow*flow/(.057+flow*flow);
        // Accelerated grains near the right edge have less room to coast.
        // Limit travel with drag rather than clipping their initial velocity.
        const coast=seconds/(1+seconds*(9+Math.max(0,d.vx||0)/(3+.25*(w-d.x))));
        const tx=d.x+(d.vx||0)*coast+lift*(2+6*d.v);
        const ty=d.y+(d.vy||0)*coast+lift*((.5-d.u)*h*.29+(h*.5-d.y)*.4);
        const progress=limit(flow/(.61+.27*side+.115*d.v-delay));
        const t=ease(progress);
        const arc=4*t*(1-t);
        const to=d.to;
        const x=tx+(to?to.x-tx:12)*t+(d.u-.42)*arc*6;
        const y=ty+(to?to.y-ty:(d.u-.5)*h*.42)*t+(d.v-.5)*arc*8;
        const a=(d.a+((to?to.a:0)-d.a)*t)*(1-ease((x-w)/8));
        if(d.r && thin<1)this.grain(x,y,d.r,a*(1-thin));
        this.paint(x,y,a*(d.r?thin:1));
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
      for(const d of this.dots){
        const delay=.22*d.x/this.width+.085*d.v;
        const t=limit((time-delay)/(1-delay));
        const travel=t*t*(2-t);
        const curl=t*t*(1-t)*4;
        const x=d.x+travel*(10+29*d.u);
        const y=d.y+travel*((d.v-.53)*35+(d.y-this.height*.5)*.65)+curl*(d.u-.5)*5;
        this.paint(x,y,d.a*(1-ease(t)));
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
      this.phase=this.finish=this.cloud=this.dots=null;
      this.pill.classList.remove("typeset");
      this.pill.style.removeProperty("--glass");
      if(this.image)this.ctx.clearRect(0,0,this.canvas.width,this.canvas.height);
    }
  }
  return {Lettering,samples,routes};
})();
