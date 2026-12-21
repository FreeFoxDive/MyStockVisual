/* 看盘与复盘共用的 Canvas 图层。每个可点击图元都记录它对应的结构。 */
(function(root) {
  'use strict';
  const clamp=(x,lo,hi)=>Math.max(lo,Math.min(x,hi));
  const levelName=n=>n===0?'笔重叠':n===1?'基础中枢':'上'+(n-1)+'级中枢';
  const signalName=s=>({estimate:'预',double:'双',area:'积',dif:'DIF'})[s.kind];
  const levelColor=n=>n===0?'#8798a9':n===1?'#328ad7':n===2?'#a76bd5':n===3?'#cb8032':'hsl('+((n*137)%360)+' 66% 50%)';
  function hit(shapes,px,py,radius) {
    let best=null,score=Infinity;
    for (let i=shapes.length-1;i>=0;i--) {
      const h=shapes[i];
      const d=h.box?Math.hypot(px-clamp(px,h.x,h.x2),py-clamp(py,h.y,h.y2)):
        root.Drawings.pointSegDist(px,py,h.x,h.y,h.x2,h.y2);
      const rank=d+h.bias;
      if (d<=radius && rank<score) {best={...h,dist:d};score=rank;}
    }
    return best;
  }
  function paint(c,P,v,opts={}) {
    const {line,result:r,bars}=v, {show,color}=line;
    const {left,top,right,bottom}=P.grid;
    const x=i=>P.x(v.map?v.map(i):i), y=p=>P.y(p);
    const step=Math.abs(P.x(1)-P.x(0)) || 1;
    const shapes=opts.hits, occupied=opts.occupied || [], labels=[];
    const focus=opts.focus;
    const add=(kind,item,X,Y,X2=X,Y2=Y,bias=0,box=false)=>{
      if (shapes && [X,Y,X2,Y2].every(Number.isFinite))
        shapes.push({id:line.id,kind,item,x:X,y:Y,x2:X2,y2:Y2,bias,box});
    };
    const inX=(a,b=a)=>Number.isFinite(a)&&Number.isFinite(b)&&b>=left-6&&a<=right+6;
    const stroke=(x1,y1,x2,y2,ink,width=1,dash=[])=>{
      c.lineWidth=width;c.strokeStyle=ink;c.setLineDash(dash);
      c.beginPath();c.moveTo(x1,y1);c.lineTo(x2,y2);c.stroke();
    };
    const dot=(X,Y,ink,size,solid)=>{
      c.beginPath();c.arc(X,Y,size,0,Math.PI*2);c.setLineDash([]);
      c.fillStyle=solid?ink:opts.bg;c.fill();c.strokeStyle=ink;c.lineWidth=1.6;c.stroke();
    };
    function tag(text,X,Y,ink,kind,item,force=false) {
      if (!inX(X) || !Number.isFinite(Y)) return;
      const w=c.measureText(text).width+8;
      let l=clamp(X-w/2,left+1,right-w-1);
      // 长中枢可以沿上沿横移标签，先让开日期、均线图例和同级标注。
      if (kind==='center') {
        const limit=Math.min(right,x(item.to))-w-1;
        for (const [a,b,u,v] of occupied) {
          if (a<l+w && u>l && b<Y+8 && v>Y-8 && u+5<=limit) l=u+5;
        }
      }
      let t;
      for (const shift of [0,-17,17,-34,34]) {
        t=clamp(Y-8+shift,top+1,bottom-17);
        if (!occupied.some(a=>a[0]<l+w && a[2]>l && a[1]<t+16 && a[3]>t)) break;
        if (shift===34 && !force) return;
      }
      occupied.push([l,t,l+w,t+16]);
      labels.push({text,ink,l,t,w,opacity:c.globalAlpha});
      if (kind) add(kind,item,l,t,l+w,t+16,-1,true);
    }
    c.save();
    c.beginPath();c.rect(left,top,right-left,bottom-top);c.clip();
    c.font='11px "Microsoft YaHei", sans-serif';c.textBaseline='middle';c.textAlign='left';c.lineJoin='round';
    const alpha=c.globalAlpha;
    for (const centers of [show.overlaps?r.overlaps:[],show.centers?r.centers:[]]) {
      for (const z of centers) {
        if (line.levels.includes(z.level)) continue;
        const pad=z.level?step*.46:0;
        const a=x(z.from)-pad, b=x(z.to)+pad;
        const h=y(z.high), l=y(z.low);
        if (!inX(a,b)||!Number.isFinite(h+l)||h>bottom||l<top) continue;
        const ink=levelColor(z.level);
        const chosen=focus?.item===z;
        c.fillStyle=ink;c.globalAlpha=alpha*(chosen ? .20 : z.level ? .13 : .06);
        c.fillRect(a,h,b-a,l-h);
        c.globalAlpha=alpha;c.strokeStyle=ink;c.lineWidth=chosen?3:z.level>1?2:z.level?1.5:1;
        c.setLineDash(z.level&&z.confirmed?[]:[4,3]);c.strokeRect(a,h,b-a,l-h);
        const kind=z.level?'center':'overlap';
        add(kind,z,a,h,b,l,12,true);
        const label=levelName(z.level)+' '+z.number+(z.confirmed?'':' · 候选');
        if (z.level) tag(label,clamp(a+42,left+40,right-42),h-10,ink,kind,z,chosen);
        else if (chosen || b-a>=c.measureText(label).width+8)
          tag(label,(a+b)/2,h-10,ink,kind,z,chosen);
      }
    }
    if (show.merged && step>=2) for (const m of r.merged) {
      if (m.to<r.start || m.to===m.from) continue;
      const a=x(Math.max(r.start,m.from))-step*.38,b=x(m.to)+step*.38;
      const h=y(m.high),l=y(m.low);
      if (!inX(a,b)||!Number.isFinite(h+l)) continue;
      c.strokeStyle=color;c.lineWidth=1;c.setLineDash([2,2]);c.strokeRect(a,h-2,b-a,l-h+4);
      add('merged',m,a,h-3,b,l+3,5,true);
      if (b-a>=26) tag('合'+(m.to-m.from+1),(a+b)/2,l+11,color,'merged',m);
    }
    function unit(u,kind,ink,width,pattern,interactive) {
      const a=x(u.start.i), b=x(u.end.i), h=y(u.start.p), l=y(u.end.p);
      if (!inX(a,b) || !Number.isFinite(h+l)) return;
      stroke(a,h,b,l,ink,width,pattern);
      if (!interactive) return;
      add(kind,u,a,h,b,l,kind==='segment' ? .45 : 0);
      if (kind==='segment' && (u.confirmed||u.candidate)&&inX(b)) {
        dot(b,l,ink,4,u.confirmed);
        add(kind,u,b,l,b,l,-1);
        if (u.candidate) tag('待确认',b,l-u.dir*16,ink,kind,u,true);
      }
      if (show.numbers && opts.numbers!==false && (b-a>55 || (kind==='segment' && b-a>32)))
        tag((kind==='segment'?'段':'笔')+u.number,(a+b)/2,(h+l)/2-10,ink,kind,u);
    }
    const ink=opts.segmentInk||'#da8627';
    function drawUnits(type,kind,base,width) {
      if (!show[type]) return;
      const compare=v.diff?.[type], different=compare && new Set(compare.here);
      for (const u of r[type]) {
        c.globalAlpha=alpha*(different && !different.has(u) ? .16 : 1);
        unit(u,kind,base,width,u.confirmed?[]:[5,4],true);
      }
      c.globalAlpha=alpha;
      for (const u of compare?.there||[]) unit(u,kind,'#c856a5',width+.5,[3,3],false);
    }
    drawUnits('pens','pen',color,line.width);
    drawUnits('segments','segment',ink,line.width+1.6);
    if (show.fractals) for (const f of r.fractals) {
      const X=x(f.i),Y=y(f.p),s=f.type==='top'?-1:1;
      if (f.i<r.start || !inX(X)||!Number.isFinite(Y)) continue;
      const a=clamp(Y+s*7,top+4,bottom-4);
      c.beginPath();c.moveTo(X,a+3*s);c.lineTo(X-3,a-2*s);c.lineTo(X+3,a-2*s);c.closePath();
      c.strokeStyle=color;c.fillStyle=color;c.lineWidth=1;c.setLineDash([]);
      if (f.confirmed) c.fill(); else c.stroke();
      add('fractal',f,X,a);
    }
    if (show.turns) for (const turn of r.turns) {
      if (turn.i<r.start || (turn.kind==='dif'&&!opts.selected)) continue;
      const isTop=turn.type==='top', bar=bars[turn.i];
      const X=x(turn.i),Y=y(isTop?bar.high:bar.low)+(isTop?-1:1)*(turn.kind==='dif'?33:20);
      tag((turn.kind==='dif'?'DIF':'柱')+(isTop?'峰':'谷'),X,Y,opts.text,'turn',turn);
    }
    if (show.signals) for (const s of r.signals) {
      const end=s.current.end, X=x(end.i),Y=y(end.p)-s.current.dir*19;
      const tint=s.current.dir===1?opts.up:opts.down;
      tag(signalName(s)+(s.confirmed||s.kind==='estimate'?'':'?'),X,Y,tint,'signal',s,focus?.item===s);
    }
    if (show.signals && focus?.kind==='signal') {
      for (const [u,tint] of [[focus.item.reference,'#9870dd'],[focus.item.current,color]])
        unit(u,'focus',tint,4,[],false);
    } else if ((focus?.kind==='pen' && show.pens) || (focus?.kind==='segment' && show.segments)) {
      unit(focus.item,'focus',opts.text,2,[2,3],false);
    }
    const start=bars[r.start], X=x(r.start),Y=y(start.low);
    if (start && inX(X) && Number.isFinite(Y) && opts.edit) {
      const handle=clamp(Y+12,top+7,bottom-7);
      stroke(X,Y,X,handle,color);dot(X,handle,color,5,!!opts.selected);
      add('start',start,X,handle,X,handle,-2);
      if (opts.selected || !r.pens.length) tag('起',X+15,handle,color,'start',start);
    }
    const gap=r.gaps?.at(-1), from=gap?gap.at+Number(gap.skip):r.start;
    const tip=r.pens.at(-1)?.end;
    const a=tip?.i>=from ? tip : r.fractals.at(-1);
    if (a && a.i>=from && opts.quote && Number.isFinite(x(a.i))) {
      const q=opts.quote, endX=clamp(q.x,left,right-1);
      stroke(x(a.i),y(a.p),endX,y(q.price),color,1.3,[2,4]);
      tag('现价预览 '+q.time,endX,y(q.price)-10,color);
    }
    // 几何图元先画完，防止高级别边框或后续线段穿过已排好的文字。
    for (const {text,ink,l,t,w,opacity} of labels) {
      c.globalAlpha=opacity;
      c.fillStyle=opts.bg;c.fillRect(l,t,w,16);
      c.fillStyle=ink;c.fillText(text,l+4,t+8);
    }
    c.restore();
    if (opts.macd) {
      const pane=opts.macd;
      c.save();c.beginPath();c.rect(left,pane.top,right-left,pane.bottom-pane.top);c.clip();
      if (show.signals && focus?.kind==='signal') {
        for (const [u,tint] of [[focus.item.reference,'#9870dd'],[focus.item.current,color]]) {
          c.fillStyle=tint;c.globalAlpha=alpha*.2;
          c.fillRect(x(u.start.i)-step/2,pane.top,x(u.end.i)-x(u.start.i)+step,pane.bottom-pane.top);
        }
      }
      c.globalAlpha=alpha;
      if (show.turns) for (const t of r.turns) {
        if (t.i<r.start||!inX(x(t.i))||(t.kind==='dif'&&!opts.selected)) continue;
        const Y=pane.y(t.value);
        if (Number.isFinite(Y)) dot(x(t.i),Y,t.kind==='hist'?color:ink,2.8,t.confirmed);
      }
      c.restore();
    }
  }
  root.ChanOverlay={paint,hit,levelName,levelColor,signalName};
})(globalThis);
