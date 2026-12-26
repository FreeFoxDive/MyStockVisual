/* 看盘与复盘共用的 Canvas 图层。每个可点击图元都记录它对应的结构。 */
(function(root) {
  'use strict';
  const lines=typeof module!=='undefined' ? require('./chan-lines.js') : root.ChanLines;
  const evidence=typeof module!=='undefined' ? require('./chan-macd-evidence.js') : root.ChanMacdEvidence;
  const clamp=(x,lo,hi)=>Math.max(lo,Math.min(x,hi));
  const levelName=n=>n===0?'笔重叠':n===1?'基础中枢':'上'+(n-1)+'级中枢';
  const centerState=z=>!z.confirmed?'候选':
    ({extending:'延伸中',pendingRetest:'待回试',departed:'已离开'})[z.state] || '已确认';
  const diffInk='#c856a5';
  const signalTypes={estimate:'预',double:'双',area:'积',dif:'DIF'};
  const suffix=(s,v)=>v && s.unit==='pen' && s.confirmed ? evidence.suffix(v,s) : '';
  const signalName=(s,v)=>signalTypes[s.kind]+suffix(s,v);
  const fixedColors=['#8798a9','#328ad7','#a76bd5','#cb8032'];
  function levelColor(n) {
    if (fixedColors[n]) return fixedColors[n];
    // 保持原来的 hsl(n*137 66% 50%)，转为取色器可直接使用的 #rrggbb。
    const hue=((n*137)%360)/30;
    return '#'+[0,8,4].map(offset=>{
      const k=(hue+offset)%12;
      return Math.round(255*(.5-.33*clamp(Math.min(k-3,9-k),-1,1))).toString(16);
    }).join('');
  }
  // 已确认段、延伸中的段、段外连续笔分别比较新旧。行情断档两侧不能共用一组。
  function signalGroups(r) {
    const groups=new Map(), byPen=new Map(), boundaries=new Set();
    for (const s of r.signals) if (s.unit==='pen') byPen.set(s.current.number,s);
    if (!byPen.size) return groups;
    for (const u of r.segments) {
      boundaries.add(u.firstPen);
      boundaries.add(u.lastPen+1);
    }
    let group=[], prev;
    for (const p of r.pens) {
      if (prev?.end.i!==p.start.i || boundaries.has(p.number)) group=[];
      prev=p;
      const s=byPen.get(p.number);
      if (s) {group.push(s);groups.set(s,group);}
    }
    return groups;
  }
  // 平移、缩放和悬停反复投影同一份分析。重算（含参照变化）产生新的结果对象。
  const paintedGroups=new WeakMap();
  const arcRadius=13, halfAngle=1, halfWidth=arcRadius*Math.sin(halfAngle);
  function arcDistance(h,px,py) {
    const {cx,cy,dir}=h.arc, dx=px-cx, dy=py-cy;
    const d=Math.hypot(dx,dy);
    if (!d) return arcRadius;
    // 在顶弧或底弧所在的半圆内，径向投影还须落在该信号分得的弧段上。
    const x=cx+dx*arcRadius/d;
    if (dy*dir<=0 && x>=h.x && x<=h.x2) return Math.abs(d-arcRadius);
    return Math.min(Math.hypot(px-h.x,py-h.y),Math.hypot(px-h.x2,py-h.y2));
  }
  function hit(shapes,px,py,radius) {
    let best=null,score=Infinity;
    for (let i=shapes.length-1;i>=0;i--) {
      const h=shapes[i];
      const d=h.arc?arcDistance(h,px,py):
        h.box?Math.hypot(px-clamp(px,h.x,h.x2),py-clamp(py,h.y,h.y2)):
        root.Drawings.pointSegDist(px,py,h.x,h.y,h.x2,h.y2);
      if (h.selectedStart && d<=radius) return {...h,dist:d};
      const rank=d+h.bias;
      if (d<=radius && rank<score) {best={...h,dist:d};score=rank;}
    }
    return best;
  }
  function paint(c,P,v,opts={}) {
    const {line,result:r,bars}=v, {show,color}=line;
    if (line.hidden) return;
    const {left,top,right,bottom}=P.grid;
    const x=i=>P.x(v.map?v.map(i):i), y=p=>P.y(p);
    const step=Math.abs(P.x(1)-P.x(0)) || 1;
    const shapes=opts.hits, occupied=opts.occupied || [], labels=[];
    const focus=opts.focus;
    const selectedSignal=show.signals && focus?.kind==='signal' && r.signals.includes(focus.item) ? focus.item : null;
    // 点笔也联动副图。只读取当前视图最终参照，主图仍按原来的笔选中样式绘制。
    const reading=opts.macd && show.pens && show.signals && focus?.kind==='pen' &&
      r.comparisons?.[focus.item.number-1];
    const comparison=selectedSignal || (reading?.reference && reading.current===focus.item ?
      r.signals.find(s=>s.unit==='pen' && s.current===reading.current) || reading : null);
    const referenceColor=color==='#9870dd'?'#109bba':'#9870dd';
    const spans=comparison ? [[comparison.reference,referenceColor],[comparison.current,color]] : [];
    const add=(kind,item,X,Y,X2=X,Y2=Y,bias=0,box=false,arc=null)=>{
      if (shapes && [X,Y,X2,Y2].every(Number.isFinite))
        shapes.push({id:line.id,kind,item,x:X,y:Y,x2:X2,y2:Y2,bias,box,arc,
          selectedStart:kind==='start' && !box && !!opts.selected});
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
    // 选中线最后绘制。其标记可以覆盖淡化的旧线，但仍须让开主图标题、图例和本线标记。
    const before=occupied.length, reserved=opts.reserved??before, panel=opts.panelRect;
    const intersects=(a,l,t,w,h)=>a[0]<l+w && a[2]>l && a[1]<t+h && a[3]>t;
    const free=(l,t,w,h)=>!(panel && intersects(panel,l,t,w,h)) &&
      !occupied.some((a,i)=>!(opts.selected && i>=reserved && i<before) && intersects(a,l,t,w,h));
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
      const shifts=force?[0,-17,17,-34,34,-51,51]:[0,-17,17,-34,34];
      for (const shift of shifts) {
        const t=clamp(Y-8+shift,top+1,bottom-17);
        if (!free(l,t,w,16)) continue;
        occupied.push([l,t,l+w,t+16]);
        labels.push({text,ink,l,t,w,opacity:c.globalAlpha});
        if (kind) add(kind,item,l,t,l+w,t+16,-1,true);
        return;
      }
    }
    c.save();
    c.beginPath();c.rect(left,top,right-left,bottom-top);c.clip();
    c.font='11px "Microsoft YaHei", sans-serif';c.textBaseline='middle';c.textAlign='left';c.lineJoin='round';
    const alpha=c.globalAlpha;
    // 先把手柄的位置留给选中的线。普通画线层画完后，仍可用同一位置置顶手柄。
    const start=bars[r.start], startIndex=v.map?v.map(r.start):r.start;
    const X=P.x(startIndex), Y=start && y(start.low);
    let paintHandle;
    if (start && startIndex>=0 && inX(X) && Number.isFinite(Y) && opts.edit) {
      const innerLeft=Math.min(Math.max(left,opts.handleLeft??left)+7,right-7);
      const hx=opts.selected?clamp(X,innerLeft,right-7):X, hy=clamp(Y+12,top+7,bottom-7);
      add('start',start,hx,hy,hx,hy,-2);
      if (opts.selected) occupied.push([hx-7,hy-7,hx+7,hy+7]);
      if (opts.selected || !r.pens.length) tag('起',hx+(hx+26>right?-17:17),hy,color,'start',start);
      paintHandle=()=>{
        c.save();
        c.globalAlpha=alpha;
        if (opts.selected) dot(hx,hy,opts.bg,6,true);
        dot(hx,hy,color,5,!!opts.selected);
        c.restore();
      };
      stroke(X,Y,hx,hy,color);
    }
    // 先为弧线和信号标记占位，再排普通编号。笔和段同点时共用弧线，文字各自可点。
    const markers=[];
    if (show.signals && r.signals.length) {
      if (!paintedGroups.has(r)) paintedGroups.set(r,signalGroups(r));
      const groups=paintedGroups.get(r), at=new Map();
      // 只检查候选文字下方的几根蜡烛。冻结线要避开主图的行情，复盘需扣除预热区。
      const prices=v.chartBars||bars, origin=v.chartBars?P.x(0):x(0);
      function clearPrices(l,t,w,h) {
        const first=Math.max(0,Math.ceil((l-origin)/step-.45));
        const last=Math.min(prices.length-1,Math.floor((l+w-origin)/step+.45));
        for (let i=first;i<=last;i++)
          if (y(prices[i].high)<t+h+2 && y(prices[i].low)>t-2) return false;
        return true;
      }
      for (const s of r.signals) {
        const {end,dir,number}=s.current, X=x(end.i);
        if (!inX(X)) continue;
        const Y=y(end.p);
        if (!Number.isFinite(Y) || Y<top || Y>bottom) continue;
        const key=end.i*dir;
        if (!at.has(key)) {
          const apex=clamp(Y-dir*(show.fractals?19:15),top+2,bottom-2);
          // 价格贴边时把弧线移到同一折点旁，留出实心段端点和选中圈。
          const offset=clamp(step*.46+13,16,24);
          const side=Math.abs(Y-apex)<12 && [X+offset,X-offset].find(cx=>cx>=left+12 && cx<=right-12 &&
            free(cx-12,apex-4+dir*3,24,8) && clearPrices(cx-12,apex-4+dir*3,24,8));
          const marker={X:side||X,anchor:X,Y,apex,dir,ink:dir===1?opts.up:opts.down,badges:[],priority:0};
          markers.push(marker);at.set(key,marker);
          occupied.push([Math.min(X,marker.X)-12,Math.min(apex,Y)-3,
            Math.max(X,marker.X)+12,Math.max(apex,Y)+3]);
        }
        const marker=at.get(key), group=groups.get(s);
        const chosen=s===selectedSignal, pending=s.kind==='estimate';
        const old=!pending && group && group.findLast(m=>m.confirmed)!==s;
        const u=s.unit==='segment' ? (s.level>1?'上'+(s.level-1):'')+'段' : '笔';
        const n=show.numbers && opts.numbers!==false ? number : '';
        const name=signalTypes[s.kind], plus=suffix(s,v);
        const extra=plus ? Math.ceil(c.measureText(plus).width)+1 : 0;
        marker.badges.push({s,chosen,pending,old,full:u+n+'·'+name,short:u+name,plus,extra});
        marker.priority=Math.max(marker.priority,chosen?3:old?0:pending?1:2);
      }
      markers.sort((a,b)=>b.priority-a.priority);
      for (const {badges,X,apex,dir,ink} of markers) {
        badges.sort((a,b)=>a.s.level-b.s.level);
        // 贴边先侧移保留全签。窄屏再缩短或换行，连短签也放不下时保留弧线和命中。
        for (const format of ['full','short']) {
          const widths=badges.map(b=>Math.ceil(c.measureText(b[format]).width)+10+b.extra);
          const w=widths.reduce((a,b)=>a+b+4,-4);
          if (w>right-left-4) continue;
          const l=clamp(X-w/2,left+2,right-w-2), t=apex-dir*13-9;
          const side=clamp(t,top+2,bottom-20);
          const slots=[[l,t]];
          if (panel && intersects(panel,l-1,t-1,w+2,20)) {
            if (X<=panel[0]) slots.push([panel[0]-w-4,t]);
            if (X>=panel[2]) slots.push([panel[2]+4,t]);
          }
          if (format==='short') slots.push([l,t-dir*21]);
          slots.push([X+15,side],[X-15-w,side]);
          const pos=slots.find(([a,b])=>a>=left+2 && a+w<=right-2 && b>=top+2 &&
            b+18<=bottom-2 && free(a-1,b-1,w+2,20) && clearPrices(a,b,w,18));
          if (!pos) continue;
          let [a,b]=pos;
          occupied.push([a-1,b-1,a+w+1,b+19]);
          badges.forEach((badge,i)=>{
            labels.push({text:badge[format],ink,l:a,t:b,w:widths[i],badge});
            add('signal',badge.s,a,b,a+widths[i],b+18,-2,true);
            a+=widths[i]+4;
          });
          break;
        }
      }
    }
    const diff=show.centers && v.diff?.centers;
    const different=diff && new Set(diff.here);
    const selectedCenter=diff && focus?.kind==='center' && !lines.boxStyle(v,focus.item).hidden ? focus.item : null;
    // 对照框仅绘制虚线轮廓，先画在当前框下方，不抢占标签或点击区域。
    if (diff) for (const z of diff.there) {
      const a=x(z.from)-step*.46,b=x(z.to)+step*.46,h=y(z.high),l=y(z.low);
      if (!inX(a,b) || !Number.isFinite(h+l) || h>bottom || l<top || lines.boxStyle(v,z).hidden) continue;
      // 同框异判时让粉色虚线露在选中描边两侧，不移动价格或时间边界。
      const same=selectedCenter && z.from===selectedCenter.from && z.to===selectedCenter.to &&
        z.high===selectedCenter.high && z.low===selectedCenter.low;
      c.strokeStyle=diffInk;c.lineWidth=same?6:3;c.setLineDash([5,4]);c.strokeRect(a,h,b-a,l-h);
    }
    for (const centers of [show.overlaps?r.overlaps:[],show.centers?r.centers:[]]) {
      for (const z of centers) {
        const pad=z.level?step*.46:0;
        const a=x(z.from)-pad, b=x(z.to)+pad;
        const h=y(z.high), l=y(z.low);
        if (!inX(a,b)||!Number.isFinite(h+l)||h>bottom||l<top) continue;
        const style=lines.boxStyle(v,z);
        if (style.hidden) continue;
        const ink=style.color||levelColor(z.level);
        const chosen=focus?.item===z;
        const opacity=alpha*(z.level && different && !different.has(z) && !chosen ? .3 : 1);
        c.fillStyle=ink;c.globalAlpha=opacity*(chosen ? .20 : z.level ? .13 : .06);
        c.fillRect(a,h,b-a,l-h);
        c.globalAlpha=opacity;c.strokeStyle=ink;c.lineWidth=chosen?3:z.level>1?2:z.level?1.5:1;
        c.setLineDash(z.level&&z.confirmed?[]:[4,3]);c.strokeRect(a,h,b-a,l-h);
        const kind=z.level?'center':'overlap';
        add(kind,z,a,h,b,l,12,true);
        const label=levelName(z.level)+' '+z.number+
          (z.confirmed?'':z.level>1?' · 候选待回试':' · 候选');
        if (z.level) {
          tag(label,clamp(a+42,left+40,right-42),h-10,ink,kind,z,chosen);
          if (z.confirmed && z.state && z.state!=='confirmed' && b-a>130)
            tag(centerState(z),b-26,h-10,ink,kind,z,chosen);
        } else if (chosen || b-a>=c.measureText(label).width+8)
          tag(label,(a+b)/2,h-10,ink,kind,z,chosen);
        c.globalAlpha=alpha;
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
      for (const u of compare?.there||[]) unit(u,kind,diffInk,width+.5,[3,3],false);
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
    if (selectedSignal) {
      for (const [u,tint] of spans) {
        const prior=u===comparison.reference, X=x(u.end.i), Y=y(u.end.p);
        unit(u,'focus',tint,3.5,prior || !u.confirmed ? [5,3] : [],false);
        if (!inX(X) || !Number.isFinite(Y)) continue;
        c.beginPath();c.arc(X,Y,6.5,0,Math.PI*2);c.lineWidth=1.8;
        c.strokeStyle=tint;c.setLineDash(prior?[2,3]:[]);c.stroke();
      }
    } else if ((focus?.kind==='pen' && show.pens) || (focus?.kind==='segment' && show.segments)) {
      unit(focus.item,'focus',opts.text,2,[2,3],false);
    }
    const gap=r.gaps?.at(-1), from=gap?gap.at+Number(gap.skip):r.start;
    const tip=r.pens.at(-1)?.end;
    const a=tip?.i>=from ? tip : r.fractals.at(-1);
    if (a && a.i>=from && opts.quote && Number.isFinite(x(a.i))) {
      const q=opts.quote, endX=clamp(q.x,left,right-1);
      stroke(x(a.i),y(a.p),endX,y(q.price),color,1.3,[2,4]);
    }
    c.lineCap='round';
    for (const {X,anchor,Y,apex,dir,ink,priority,badges} of markers) {
      const mid=-dir*Math.PI/2, cy=apex+dir*arcRadius;
      c.globalAlpha=alpha*(priority?1:.55);
      if (X!==anchor) {
        const d=Math.sign(X-anchor);
        stroke(anchor+d*4,Y,X-d*11,apex+dir*6,ink,1);
      }
      c.beginPath();c.arc(X,cy,arcRadius,mid-halfAngle,mid+halfAngle);
      c.lineWidth=priority?2.5:1.5;
      c.strokeStyle=ink;c.setLineDash(badges.every(b=>b.pending)?[3,3]:[]);c.stroke();
      if (shapes) {
        // 同一折点上的笔、段按屏幕从左到右分弧，底弧也保持相同顺序。
        const arc={cx:X,cy,dir}, part=2*halfWidth/badges.length;
        const yAt=x=>cy-dir*Math.sqrt(arcRadius**2-(x-X)**2);
        badges.forEach(({s},i)=>{
          const l=X-halfWidth+i*part, r=X-halfWidth+(i+1)*part;
          add('signal',s,l,yAt(l),r,yAt(r),-1.5,false,arc);
        });
      }
    }
    // 几何图元先画完，防止高级别边框或后续线段穿过已排好的文字。
    for (const {text,ink,l,t,w,opacity,badge} of labels) {
      if (badge) {
        const {s,chosen,old,pending,plus,extra}=badge;
        const muted=old && !chosen;
        const solid=!pending && !old && (chosen || s.unit!=='segment');
        c.save();c.globalAlpha=alpha;
        c.beginPath();
        if (c.roundRect) c.roundRect(l,t,w,18,4);
        else c.rect(l,t,w,18);
        c.fillStyle=solid?ink:opts.bg;c.fill();
        if (!muted && (!solid || chosen)) {
          c.setLineDash(pending?[2,3]:[]);
          c.strokeStyle=solid?opts.text:ink;c.lineWidth=chosen?2:1;c.stroke();
        }
        if (!muted) c.font='bold 11px "Microsoft YaHei", sans-serif';
        c.globalAlpha=alpha*(muted ? .8 : 1);
        c.fillStyle=solid?opts.bg:ink;c.textAlign='center';c.fillText(text,l+(w-extra)/2,t+9);
        if (plus) c.fillText(plus,l+w-5-extra/2,t+8);
        c.restore();
        continue;
      }
      c.globalAlpha=opacity;
      c.fillStyle=opts.bg;c.fillRect(l,t,w,16);
      c.fillStyle=ink;c.fillText(text,l+4,t+8);
    }
    if (paintHandle) {
      if (opts.selected && opts.deferHandle) opts.deferHandle(paintHandle);
      else paintHandle();
    }
    c.restore();
    if (opts.macd) {
      const pane=opts.macd;
      c.save();c.beginPath();c.rect(left,pane.top,right-left,pane.bottom-pane.top);c.clip();
      for (const [u,tint] of spans) {
        const a=x(u.start.i)-step/2, b=x(u.end.i)+step/2, prior=u===comparison.reference;
        if (!inX(a,b)) continue;
        c.fillStyle=tint;c.globalAlpha=alpha*.12;
        c.fillRect(a,pane.top,b-a,pane.bottom-pane.top);
        c.globalAlpha=alpha;
        stroke(a,pane.bottom-1,b,pane.bottom-1,tint,2,prior?[4,3]:[]);
        // 只加强真正计入面积的同向柱，避免把反向柱误画为证据。
        if (comparison.kind==='dif') continue;
        c.globalAlpha=alpha*.6;
        const zero=pane.y(0);
        for (let i=u.start.i;i<=u.end.i;i++) {
          const h=bars[i]?.macd_hist;
          if (!Number.isFinite(h) || h*u.dir<=0 || !inX(x(i))) continue;
          const Y=pane.y(h);
          if (Number.isFinite(Y+zero)) stroke(x(i),zero,x(i),Y,tint,clamp(step*.4,1,6));
        }
      }
      c.globalAlpha=alpha;
      // 完整同向柱群以峰外横括线标出。仅随选择临时绘制，不生成椭圆或命中区。
      if (comparison && (comparison.unit==='pen' || comparison===reading)) {
        const pair=evidence.compare(v,comparison);
        if (pair?.comparable) for (const [u,tint] of spans) {
          const prior=u===comparison.reference, side=prior?pair.reference:pair.current;
          for (const {first,last,peak} of side.waves) {
            const a=x(first)-step*.4, b=x(last)+step*.4;
            if (!inX(a,b)) continue;
            const yPeak=pane.y(u.dir*peak);
            if (!Number.isFinite(yPeak)) continue;
            const h=clamp(yPeak-u.dir*5,pane.top+2,pane.bottom-5);
            stroke(a,h,b,h,tint,1.6,prior?[4,3]:[]);
            for (const edge of [a,b]) stroke(edge,h,edge,h+u.dir*4,tint,1.6);
          }
        }
      }
      if (show.turns) for (const t of r.turns) {
        if (t.i<r.start||!inX(x(t.i))||(t.kind==='dif'&&!opts.selected)) continue;
        const Y=pane.y(t.value);
        if (Number.isFinite(Y)) dot(x(t.i),Y,t.kind==='hist'?color:ink,2.8,t.confirmed);
      }
      if ((comparison?.kind==='dif' || comparison?.kind==='double') &&
          Number.isFinite(comparison.referenceDif) && Number.isFinite(comparison.dif)) {
        const a=x(comparison.reference.end.i), b=x(comparison.current.end.i);
        const h=pane.y(comparison.referenceDif), l=pane.y(comparison.dif);
        if (inX(a,b) && Number.isFinite(h+l)) {
          stroke(a,h,b,l,opts.text,1.4,[4,4]);
          dot(a,h,referenceColor,3.8,false);dot(b,l,color,3.2,true);
        }
      }
      c.restore();
    }
  }
  root.ChanOverlay={paint,hit,levelName,levelColor,centerState,signalName,signalGroups};
})(globalThis);
