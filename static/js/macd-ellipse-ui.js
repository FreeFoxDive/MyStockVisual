/* 看盘与区间复盘共享同一套圈选操作。只保存时间锚点，像素、面积和参照都随当前帧计算。 */
(function(root) {
  'use strict';
  const sides=['red','green'], name={red:'红',green:'绿'};
  const stamp=b=>b.date||b.time;
  const clamp=(v,min,max)=>Math.max(min,Math.min(v,max));
  const fmt=v=>v==null?'—':Number(v.toPrecision(6)).toString();
  const pct=v=>v==null?'':v!==0&&Math.abs(v)<.01?(v<0?'缩小不足 0.01%':'增大不足 0.01%'):
    (v>0?'+':'')+Number(v.toFixed(2))+'%';
  const alertText=s=>s.status==='confirmed'?'● 背驰':s.status==='candidate'?'○ 背驰':'';
  const dateText=(f,i)=>f.blind?'第 '+(i+1)+' 根':(f.bars[i].through||stamp(f.bars[i]));
  const ticker=(r,side)=>name[side]+' '+fmt(r.area)+(r.status==='none'?'':' '+alertText(r));
  const inGrid=(p,x,y)=>p&&x>=p.left&&x<=p.right&&y>=p.top&&y<=p.bottom;

  function geometry(f,v) {
    const {first,last,item}=v, a=f.x(first), b=f.x(last), step=Math.abs(f.x(1)-f.x(0));
    if (!Number.isFinite(a+b+step) || b<f.grid.left-step || a>f.grid.right+step) return null;
    let hi=0,lo=0;
    for (let i=first;i<=last;i++) {
      const h=f.bars[i].macd_hist;
      if (!Number.isFinite(h)) continue;
      if (v.red) hi=Math.max(hi,h);
      if (v.green) lo=Math.min(lo,h);
    }
    const y=value=>clamp(f.y(value),f.grid.top+2,f.grid.bottom-2);
    const top=y(hi),bottom=y(lo);
    if (!Number.isFinite(top+bottom)) return null;
    const cx=(a+b)/2,cy=(top+bottom)/2;
    const rx=Math.max(10,(b-a)/2+Math.min(step*.65,22)+4);
    const ry=Math.max(8,(bottom-top)*.57+5);
    return {v,id:item.id,a,b,cx,cy,rx,ry,step,labels:[]};
  }
  // 时间边界 a、b 固定在柱心。只挪动编辑拉点，绘制与命中共用同一组坐标。
  function handles(s,{grid,palette}) {
    const y=clamp(s.cy,grid.top+6,grid.bottom-6);
    const covered=palette && palette.top<y+6 && palette.bottom>y-6;
    const min=Math.max(grid.left,covered?palette.right:grid.left)+6,max=grid.right-6;
    if (max<=min || s.cx+s.rx<grid.left || s.cx-s.rx>grid.right) return null;
    const gap=Math.min(24,max-min);
    const left=clamp(Math.min(s.a,s.cx-gap/2),min,max-gap);
    const right=clamp(Math.max(s.b,s.cx+gap/2),left+gap,max);
    return {left,right,y};
  }
  function paintShapes(g,f,views,selected) {
    const {grid}=f, accent=f.dark?'#84baff':'#155ec3', ink=f.dark?'#f2f6ff':'#16243e';
    const paper=f.dark?'#171f2c':'#ffffff', ref=f.dark?'#f3be70':'#98600d';
    const current=views.find(v=>v.item.id===selected);
    const refs=new Set(sides.map(k=>current?.[k]?.refId).filter(Boolean));
    const shapes=views.map(v=>geometry(f,v)).filter(Boolean);
    const priority=s=>s.id===selected?2:refs.has(s.id)?1:0;
    shapes.sort((a,b)=>priority(a)-priority(b));
    const boxes=[...(f.occupied||[])];
    if (f.palette) boxes.push(f.palette);
    g.save();
    try {
      g.beginPath();g.rect(grid.left,grid.top,grid.right-grid.left,grid.bottom-grid.top);g.clip();
      for (const s of shapes) {
        const {v,cx,cy,rx,ry,a,b}=s, active=s.id===selected;
        const color=active?accent:refs.has(s.id)?ref:v.red&&v.green?accent:v.red?f.up:f.down;
        g.save();
        g.strokeStyle=g.fillStyle=color;
        g.beginPath();g.ellipse(cx,cy,rx,ry,0,0,Math.PI*2);
        g.globalAlpha=active?.11:.055;g.fill();g.globalAlpha=active?1:.88;
        g.lineWidth=active?2:1.4;
        if (refs.has(s.id)) g.setLineDash([5,3]);
        g.stroke();
        if (active && !v.item.locked) {
          // 时间边界才决定纳入哪些柱。用顶端圆点消除弧线扫过异色柱带来的歧义。
          if (s.step>=3) {
            for (let i=v.first;i<=v.last;i++) {
              const h=f.bars[i].macd_hist;
              if (!Number.isFinite(h)||!h||!(h>0?v.red:v.green)?.count) continue;
              const x=f.x(i);
              if (x<grid.left||x>grid.right) continue;
              const y=clamp(f.y(h)-(h>0?3:-3),grid.top+2,grid.bottom-2);
              g.fillStyle=h>0?f.up:f.down;
              g.beginPath();g.arc(x,y,Math.min(s.step*.28,2.2),0,Math.PI*2);g.fill();
            }
          }
          g.lineWidth=1;g.strokeStyle=accent;g.setLineDash([2,3]);
          for (const x of a===b?[a]:[a,b]) {
            g.beginPath();g.moveTo(x,grid.top);g.lineTo(x,grid.bottom);g.stroke();
          }
          if (v.item.mode!=='wave') s.handles=handles(s,f);
          if (s.handles) {
            const {left,right,y}=s.handles;
            g.setLineDash([]);g.fillStyle=paper;
            // 贴边时拉点可能超出椭圆，短线标明它们属于哪个圈。
            for (const x of [left,right]) {
              const edge=clamp(x,cx-rx,cx+rx);
              if (Math.abs(x-edge)>4) {
                g.beginPath();g.moveTo(edge,cy);g.lineTo(x,y);g.stroke();
              }
            }
            g.lineWidth=2;
            for (const x of [left,right]) {
              g.beginPath();g.arc(x,y,4,0,Math.PI*2);g.fill();g.stroke();
              boxes.push({left:x-6,right:x+6,top:y-6,bottom:y+6});
            }
          }
        }
        g.restore();
      }
      g.font='600 11px "Segoe UI","Microsoft YaHei",sans-serif';
      g.textAlign='left';g.textBaseline='middle';
      for (const s of [...shapes].reverse()) {
        for (const k of sides) {
          const r=s.v[k];
          if (!r) continue;
          const text=ticker(r,k),w=Math.min(g.measureText(text).width+12,grid.right-grid.left);
          const top=s.cy-s.ry-18,bottom=s.cy+s.ry+1;
          const ys=k==='red'?[top,bottom]:[bottom,top];
          const xs=[s.cx-w/2,s.b+5,s.a-w-5];
          const overlap=p=>boxes.some(q=>p.left<q.right&&p.right>q.left&&p.bottom>q.top&&p.top<q.bottom);
          let box;
          outer:for (const y of [...ys,grid.top+2,grid.bottom-18,s.cy-8]) {
            for (const x of xs) {
              const left=clamp(x,grid.left,grid.right-w),t=clamp(y,grid.top,grid.bottom-16);
              const p={left,top:t,right:left+w,bottom:t+16};
              if (!overlap(p)) {box=p;break outer;}
            }
          }
          if (!box) continue; // 空间不足时仍可点选圈身查看完整详情
          boxes.push(box);s.labels.push(box);
          const {left,top:t}=box;
          g.fillStyle=paper;g.globalAlpha=.95;g.fillRect(left,t,w,16);
          g.globalAlpha=1;g.fillStyle=k==='red'?f.up:f.down;g.fillRect(left,t+2,2,12);
          g.fillStyle=s.id===selected?accent:refs.has(s.id)?ref:ink;
          g.fillText(text,left+6,t+8,Math.max(1,w-9));
        }
      }
    } finally {g.restore();}
    return shapes;
  }

  function create({host,refresh,commit,finish,notify}) {
    let frame,views=[],shapes=[],selected=null,drag=null;
    const panel=document.createElement('section');
    panel.className='me-tools';panel.hidden=true;
    panel.dataset.drawControl='';
    panel.setAttribute('aria-label','MACD 椭圆详情');
    panel.innerHTML='<div><strong>MACD 椭圆</strong><select aria-label="统计方式" data-mode>'+
      '<option value="range">区间同色</option><option value="wave">连续同色段</option><option value="both">红绿分算</option></select>'+
      '<select aria-label="柱色" data-color><option value="red">红柱</option><option value="green">绿柱</option></select>'+
      '<button type="button" data-remove>删除</button><button type="button" data-close aria-label="关闭椭圆详情">×</button></div>'+
      '<div class="me-range">'+['起点','终点'].map((label,i)=>'<span class="me-edge"><button type="button" aria-label="'+label+'前移一根" data-shift="-'+(i+1)+'">−</button>'+
      '<span data-time="'+i+'"></span><button type="button" aria-label="'+label+'后移一根" data-shift="'+(i+1)+'">+</button></span>').join('<span class="me-to">至</span>')+'</div>'+
      sides.map(k=>'<div data-side="'+k+'"><span data-summary></span><select data-ref="'+k+'" aria-label="'+name[k]+'柱参照"></select><span data-result></span></div>').join('');
    host.appendChild(panel);
    for (const type of ['pointerdown','mousedown','touchstart','click','dblclick','wheel']) panel.addEventListener(type,e=>e.stopPropagation());
    const el=q=>panel.querySelector(q);
    const view=()=>views.find(v=>v.item.id===selected);
    const at=x=>clamp(Math.round(frame.idx(x)),0,frame.bars.length-1);
    const time=i=>stamp(frame.bars[i]);
    // 盲练和回退时连隐藏的时间与参照选项也要清掉，避免读到另一次练习。
    function resetRow(row) {
      const selector=row.querySelector('select');
      row.hidden=true;
      if (!selector.dataset.key) return;
      selector.replaceChildren();
      delete selector.dataset.key;
      row.querySelector('[data-summary]').textContent='';
      row.querySelector('[data-result]').textContent='';
    }
    function hideDetails() {
      if (panel.hidden) return;
      panel.hidden=true;
      for (const t of panel.querySelectorAll('[data-time]')) t.textContent='';
      for (const row of panel.querySelectorAll('[data-side]')) resetRow(row);
    }
    function select(id) {
      drag=null;selected=id||null;
      if (!selected) hideDetails();
    }
    function clear() { select(null); }
    function suspend() { clear();frame=null;views=[];shapes=[]; }
    function cancel() {
      if (!drag) return false;
      select(drag.previous);refresh();return true;
    }
    function edit(next,prev) {
      if (prev?.locked || commit(next,prev)===false) {refresh();return false;}
      select(next?.id);refresh();return true;
    }
    function remove() {
      const prev=view()?.item;
      if (!prev||prev.locked||drag) return false;
      return edit(null,prev);
    }
    function shift(s) {
      const v=view();
      if (!v||drag||v.item.mode==='wave') return;
      const start=Math.abs(s)===1;
      const i=(start?v.first:v.last)+Math.sign(s);
      if (i<0||i>=frame.bars.length||(start?i>v.last:i<v.first)) return;
      // 周、月柱可能已改标。两端都从当前帧取时间，避免收窄至单柱时新起点晚于旧终点。
      edit({...v.item,start:time(start?i:v.first),end:time(start?v.last:i)},v.item);
    }
    panel.addEventListener('click',e=>{
      const data=e.target.dataset;
      if ('close' in data) {clear();refresh();}
      if ('remove' in data) remove();
      if (data.shift) shift(Number(data.shift));
    });
    panel.addEventListener('change',e=>{
      const v=view();
      if (!v||drag||v.item.locked) return;
      const {value,dataset}=e.target,prev=v.item,next={...prev};
      if ('mode' in dataset) {
        next.mode=value;
        next.start=time(v.first);next.end=time(v.last);
        if (prev.mode==='wave') next.color=v.red?'red':'green';
        if (value==='wave') {
          const anchor=prev.reverse?v.last:v.first;
          const h=frame.bars[anchor].macd_hist;
          if (!Number.isFinite(h)||!h) {
            notify?.('起点没有有效 MACD 柱，请调整起点');e.target.value=prev.mode;return;
          }
          next.start=next.end=time(anchor);
          next.color=h>0?'red':'green';
        }
      } else if ('color' in dataset) next.color=value;
      else if (dataset.ref) {
        next.refs={...prev.refs};
        if (value) next.refs[dataset.ref]=value;
        else delete next.refs[dataset.ref];
      } else return;
      edit(next,prev);
    });
    function details() {
      const v=view();
      if (!v||v.item.locked) {hideDetails();return;}
      const {first,last,item}=v, wave=item.mode==='wave';
      const w=host.clientWidth, h=host.clientHeight;
      const narrow=w-(frame.inset||0)<450;
      panel.classList.toggle('me-narrow',narrow);
      const mode=el('[data-mode]'),color=el('[data-color]');
      mode.value=item.mode;color.value=item.color;color.hidden=item.mode!=='range';
      const start=dateText(frame,first),end=dateText(frame,last);
      const compact=narrow&&!frame.blind&&start.slice(0,5)===end.slice(0,5);
      const trim=compact?(start.length>10&&start.slice(0,10)===end.slice(0,10)?11:5):0;
      el('[data-time="0"]').textContent=start.slice(trim);
      el('[data-time="1"]').textContent=end.slice(trim);
      for (const b of panel.querySelectorAll('[data-shift]')) {
        const s=Number(b.dataset.shift);
        b.hidden=wave;
        b.disabled=s===-1?first===0:s===2?last===frame.bars.length-1:first===last;
      }
      for (const k of sides) {
        const r=v[k],row=el('[data-side="'+k+'"]');
        if (!r) {resetRow(row);continue;}
        row.hidden=false;
        row.querySelector('[data-summary]').textContent=name[k]+'柱 '+r.count+' 根 · '+fmt(r.area);
        const selector=row.querySelector('select'),bound=item.refs?.[k]||'';
        const choices=[['','自动参照']];
        for (const id of r.options) {
          const other=views.find(o=>o.item.id===id);
          if (other) choices.push([id,'指定 '+dateText(frame,other.first)+' · '+fmt(other[k].area)]);
        }
        if (bound&&!r.options.includes(bound)) choices.push([bound,bound==='@missing'?'参照未截入':
          bound===r.refId?'指定参照数据不足':'指定参照失效']);
        const key=JSON.stringify(choices);
        if (selector.dataset.key!==key) {
          selector.replaceChildren(...choices.map(([id,text])=>new Option(text,id)));
          selector.dataset.key=key;
        }
        selector.value=bound;
        const peer=views.find(o=>o.item.id===r.refId);
        row.querySelector('[data-result]').textContent=[
          !bound&&peer?dateText(frame,peer.first)+' · '+fmt(r.refArea):'',
          pct(r.change),alertText(r),r.reason
        ].filter(Boolean).join('  ');
      }
      panel.hidden=false;
      const {grid}=frame, margin=6;
      const above=grid.top-margin,below=h-grid.bottom-margin;
      const space=Math.max(above,below);
      panel.style.maxHeight=Math.max(72,space-margin)+'px';
      panel.style.maxWidth=Math.max(0,w-2*margin-(frame.inset||0))+'px';
      panel.style.left=Math.max(margin+(frame.inset||0),Math.min(grid.right,w-margin)-panel.offsetWidth)+'px';
      panel.style.top=(above>=below?Math.max(margin,above-panel.offsetHeight):grid.bottom+margin)+'px';
    }
    function paint(g,f,exporting=false) {
      if (!f?.grid || !f.bars?.length) {if (!exporting) suspend();return;}
      let items=f.items;
      if (!exporting && drag) {
        if (drag.origin!==stamp(f.bars[0]) || drag.next.adjust!==f.adjust ||
            drag.prev&&!items.some(it=>it.id===drag.prev.id)) clear();
        else items=items.filter(it=>it.id!==drag.next.id).concat(drag.next);
      }
      const result=items.length?root.MacdEllipses.analyze(items,f.bars,f):[];
      const hit=paintShapes(g,f,result,exporting?null:selected);
      if (exporting) return;
      frame=f;views=result;shapes=hit;
      if (selected&&!view()&&!drag) clear();
      details();
    }
    function pick(x,y,touch) {
      for (let i=shapes.length-1;i>=0;i--) {
        const s=shapes[i];
        if (s.v.item.locked) continue;
        const {cx,cy,rx,ry}=s;
        if (s.id===selected && s.handles) {
          const {left,right,y:hy}=s.handles,mid=(left+right)/2;
          const radius=touch?20:7;
          // 两个热区重叠时按距离选边，留出中间区域平移圈身。
          if (Math.abs(x-mid)>Math.min((right-left)*.24,touch?9:4)) {
            const start=x<mid;
            if (Math.hypot(x-(start?left:right),y-hy)<=radius) return {s,part:start?'left':'right'};
          } else if (Math.abs(y-hy)<=radius) return {s,part:'body'};
        }
        const pad=touch?9:3;
        if (s.labels.some(box=>inGrid(box,x,y))||Math.hypot((x-cx)/(rx+pad),(y-cy)/(ry+pad))<=1)
          return {s,part:'body'};
      }
    }
    function owns(x,y,creating,touch) {
      return !!(inGrid(frame?.grid,x,y)&&(creating||pick(x,y,touch)));
    }
    function down(x,y,creating,touch,creationMode) {
      if (!inGrid(frame?.grid,x,y)) return false;
      const hit=creating?null:pick(x,y,touch);
      if (!creating&&!hit) {clear();refresh();return false;}
      const previous=selected,prev=hit?hit.s.v.item:null;
      // 手动区间拖动以真实端点为基准，平移以起点为基准。按下处可能在可见柱之外。
      const anchor=prev && prev.mode!=='wave' ? (hit.part==='right'?hit.s.v.last:hit.s.v.first) : null;
      const index=anchor??at(x);
      const mode=creationMode||frame.mode||'range',h=frame.bars[index].macd_hist;
      if (creating&&mode==='wave'&&(!Number.isFinite(h)||!h)) {
        notify?.('请从有效的红柱或绿柱起笔');return true;
      }
      const next=prev?{...prev}:{id:root.crypto?.randomUUID?.()||'me-'+Date.now()+'-'+Math.random().toString(36).slice(2),
        start:time(index),end:time(index),mode,color:(mode==='wave'?h>0:y<=frame.y(0))?'red':'green',adjust:frame.adjust,refs:{}};
      selected=next.id;
      drag={prev,next,previous,origin:time(0),part:hit?.part||'new',index,first:hit?.s.v.first,last:hit?.s.v.last,
        gripOffset:anchor==null?0:x-frame.x(anchor)};
      refresh();return true;
    }
    function move(x) {
      if (!drag||!Number.isFinite(x)) return false;
      const {part,index,first,last,prev}=drag;
      // 从按下位置计算相对位移，避免单击或拖动错位的拉点时跳过多根柱。
      const i=at(x-drag.gripOffset);
      let left=first,right=last;
      if (prev&&i===index) {
        drag.next={...prev};refresh();return true;
      }
      if (part==='new') {
        if (drag.next.mode==='wave') return true;
        left=Math.min(index,i);right=Math.max(index,i);
        if (i<index) drag.next.reverse=true;
        else delete drag.next.reverse;
      }
      if (part==='left') left=Math.min(i,last);
      if (part==='right') right=Math.max(i,first);
      if (part==='body') {
        if (prev.mode==='wave') {
          if (i>=first&&i<=last) {drag.next={...prev};refresh();return true;}
          const h=frame.bars[i].macd_hist;
          if (!Number.isFinite(h)||!h) return true;
          drag.next.color=h>0?'red':'green';
          left=right=i;
        } else {
          left=clamp(i,0,frame.bars.length-1-(last-first));
          right=left+last-first;
        }
      }
      drag.next.start=time(left);drag.next.end=time(right);refresh();return true;
    }
    function up(x) {
      if (!drag) return false;
      if (Number.isFinite(x)) move(x);
      const {prev,next}=drag;
      drag=null;
      if (prev&&prev.start===next.start&&prev.end===next.end) {refresh();return true;}
      if (edit(next,prev)&&!prev) finish?.();
      return true;
    }
    function tip(i) {
      return views.filter(v=>v.first<=i&&v.last>=i).map(v=>'MACD 圈  '+sides.filter(k=>v[k])
        .map(k=>ticker(v[k],k)).join(' · ')).join('\n');
    }
    return {paint,down,move,up,owns,clear,cancel,tip,select,suspend,remove,
      selected:()=>selected,dragging:()=>!!drag,destroy(){suspend();panel.remove();}};
  }
  root.MacdEllipseUI={create};
})(globalThis);
