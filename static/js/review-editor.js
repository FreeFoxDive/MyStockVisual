/* Editable review overlay. Geometry is in trading-time / price or normalized
 * image coordinates. Only a committed operation replaces the object array. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports)
    module.exports = factory(require('./drawings.js'), require('./draw-input.js'));
  else root.ReviewEditor = factory(root.Drawings, root.DrawInput);
})(typeof self !== 'undefined' ? self : this, function (D, DrawInput) {
  'use strict';

  const labels = {
    select:'选择', pen:'画笔', marker:'荧光笔', arrow:'箭头', line:'趋势线', rect:'矩形', ellipse:'椭圆',
    text:'文字', bubble:'气泡', label:'序号', horizontal:'水平线', vertical:'垂直线', ray:'射线',
    polyline:'折线', channel:'平行通道', regression:'回归通道', fibonacci:'斐波那契回撤',
    zone:'支撑压力区', pivot:'缠论中枢', measure:'区间测量', macdEllipse:'MACD 统计椭圆', long:'多头仓位', short:'空头仓位',
    prediction:'走势推演', mask:'遮挡', mosaic:'马赛克', eraser:'橡皮擦',
  };
  const groups = {
    shape:['marker','ellipse','bubble','label','mask','mosaic'],
    trend:['line','horizontal','vertical','ray','polyline','channel','regression','fibonacci','zone','pivot'],
    stats:['measure','macdEllipse','long','short'],
  };
  const icons = {
    select:'M4 3L20 13L13 14L10 21Z', pen:'M4 20L5 15L16 4Q18 2 21 6L9 19ZM14 6L19 11',
    arrow:'M4 20L20 4M9 4H20V15', rect:'M3 5H21V19H3Z', text:'M4 7V4H20V7M12 4V20M8 20H16',
    shape:'M13 9V3H3V13H9M21 15A6 6 0 1 0 9 15A6 6 0 0 0 21 15Z',
    trend:'M3 18L20 3M6 22L23 7M6 20L21 6',
    stats:'M2 15L15 2L22 9L9 22ZM5 12L8 15M9 8L12 11M13 4L16 7',
    prediction:'M2 17L8 10L12 14L21 4M15 4H21V10', eraser:'M11 20H8L2 14L14 2L21 9ZM7 9L14 16M11 20H22',
    undo:'M4 11H14Q20 11 20 17V20M10 5L4 11L10 17', redo:'M20 11H10Q4 11 4 17V20M14 5L20 11L14 17',
    visible:'M2 12Q12 -2 22 12Q12 26 2 12ZM15 12A3 3 0 1 0 9 12A3 3 0 1 0 15 12',
    hidden:'M3 3L21 21M3 9L2 12Q8 20 14 18M9 6Q16 4 22 12L20 15',
    locked:'M6 10H18V21H6ZM8 10V7A4 4 0 0 1 16 7V10M12 14V17',
    open:'M6 10H18V21H6ZM8 10V7A4 4 0 0 1 16 7M12 14V17',
  };
  const names = {shape:'形状',trend:'技术',stats:'测量',prediction:'推演',eraser:'擦除'};
  const mobileTools = new Set(['select','pen','arrow','rect','text','eraser','mask','mosaic','macdEllipse']);
  const technical = new Set(['channel','regression','fibonacci','zone','pivot','long','short','measure','macdEllipse']);
  const isMacd = o => o?.type==='macdEllipse';
  const free = new Set(['pen','marker','prediction']);
  const privacy = new Set(['mask','mosaic']);
  const textual = new Set(['text','bubble','label']);
  const single = new Set([...textual,'horizontal','vertical']);
  const triple = new Set(['channel','long','short']);
  const base = {color:'#eda635', width:2, dash:'solid', opacity:1, size:16, bg:'#172739'};
  const maxPoints = 4096, maxObjects = 300;
  const num = n => String(+n.toFixed(4));
  const dist = (a,b) => Math.hypot(a.x - b.x, a.y - b.y);
  const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));
  const xy = p => p && Number.isFinite(p.x) && Number.isFinite(p.y);
  const uid = () => D.uid();
  const copy = x => JSON.parse(JSON.stringify(x));
  function canShow(o, ctx, lastTime) {
    if (o.period && o.period !== ctx.period) return false;
    if (o.practice ? o.practice !== ctx.practice : ctx.blind) return false;
    if (o.progress != null && o.progress > ctx.progress) return false;
    // 预判框和原生柱的标签相同，框的实际取证时刻仍可能晚于当前进度。
    if (o.pivotThrough && ctx.lastBar?.partial && o.points.some(p=>p.time===ctx.lastBar.time) &&
        (!ctx.lastBar.through || o.pivotThrough>ctx.lastBar.through)) return false;
    if (isMacd(o)) {
      if (!lastTime || ctx.image || !ctx.macd || ctx.adjust!==o.adjust) return false;
      const slot=t=>D.periodBucket(t,ctx.period) ?? t;
      return slot(o.mode==='wave'?o.start:o.end)<=slot(lastTime);
    }
    // A forecast point is dated at the known anchor, with a positive offset.
    if (!ctx.image && lastTime && o.points.some(p => p.time && p.time > lastTime)) return false;
    return true;
  }

  function measurement(a, b, bars) {
    const x = Math.round(a.index), y = Math.round(b.index);
    const t1 = bars[x]?.time, t2 = bars[y]?.time;
    const stats = D.measureStats({[x]:t1, [y]:t2}, x, y, a.price, b.price);
    const minutes = Math.round(Math.abs(Date.parse(String(t2).replace(' ', 'T') + 'Z') -
      Date.parse(String(t1).replace(' ', 'T') + 'Z')) / 60000);
    const span = Number.isFinite(minutes) ?
      [Math.floor(minutes/1440)+' 天', Math.floor(minutes%1440/60)+' 小时', minutes%60+' 分钟']
        .filter(s => !s.startsWith('0 ')).join(' ') : '';
    const delta = (stats.dp > 0 ? '+' : '') + num(stats.dp);
    return [delta + (a.price ? '  ' + stats.pct.toFixed(2)+'%' : ''),
      (stats.bars + 1)+' 根 · '+stats.bars+' 个间隔', span].filter(Boolean).join('\n');
  }

  function validAnchors(type, points, bars) {
    if (technical.has(type) && points.some(p=>p.panel !== points[0].panel)) return '请在同一个图表区域内落点';
    if (['regression','pivot','long','short'].includes(type) && points[0].panel) return '请在主图中使用这个工具';
    if (type === 'measure' || type === 'regression') {
      const [a,b] = points.map(p => Math.round(p.index));
      if (a === b || !bars[a] || !bars[b]) return '请选择两根不同的已显示 K 线';
    }
    if (type === 'long' || type === 'short') {
      const [entry,target,stop] = points.map(p => p.price);
      if (!(type === 'long' ? target > entry && stop < entry : target < entry && stop > entry))
        return type === 'long' ? '多头需要目标高于入场，止损低于入场' : '空头需要目标低于入场，止损高于入场';
    }
    return '';
  }

  // Downsample within the selected rectangle only. Opaque base prevents
  // transparent pixels in a source image from weakening the redaction.
  function redact(g, source, box, pixelate, w, h) {
    const x = Math.max(0, Math.floor(box.x)), y = Math.max(0, Math.floor(box.y));
    const width = Math.min(w, Math.ceil(box.x+box.w)) - x;
    const height = Math.min(h, Math.ceil(box.y+box.h)) - y;
    if (width <= 0 || height <= 0) return;
    let pixels;
    if (pixelate && source && source.width && source.height) {
      pixels = document.createElement('canvas');
      pixels.width = Math.ceil(width/15);
      pixels.height = Math.ceil(height/15);
      pixels.getContext('2d').drawImage(source, x*source.width/w, y*source.height/h,
        width*source.width/w, height*source.height/h, 0,0,pixels.width,pixels.height);
    }
    g.globalAlpha = 1;
    g.fillStyle = '#111827';
    g.fillRect(x,y,width,height);
    if (pixels) {
      g.imageSmoothingEnabled = false;
      g.drawImage(pixels,x,y,width,height);
    }
  }

  function create(opts) {
    const {canvas,toolbar,properties,layers,project,unproject,getBars} = opts;
    const stage = canvas.parentElement;
    const mobile = window.matchMedia('(max-width:700px)');
    const ctx = {image:false, blind:false, practice:'', progress:0, period:''};
    const styleKey = opts.preferenceKey != null ? 'review-editor.style.'+opts.preferenceKey : null;
    let style = {...base}, favorite;
    try {
      if (styleKey) favorite = JSON.parse(localStorage.getItem(styleKey));
    } catch (_) { /* Local storage is optional. */ }
    let items = [], selection = new Set(), before = [], after = [];
    let tool = 'select', repeat = false, magnet = true, multi = false, handle = 0;
    let drag, draft = [], hover, preview, pending, cache = [], adapter, toastTimer;
    const listeners = new AbortController();
    let menu, editor, layerIds = [];
    const listen = (el,name,fn,extra) => el.addEventListener(name,fn,{...extra,signal:listeners.signal});
    const el = (tag,cls,text) => {
      const e = document.createElement(tag);
      if (cls) e.className = cls;
      if (text != null) e.textContent = text;
      return e;
    };
    function button(label,fn,icon,active=false) {
      const b = el('button','rv-ed-button');
      b.type = 'button';
      b.title = label;
      b.setAttribute('aria-label',label);
      if (icon) {
        const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
        svg.setAttribute('viewBox','0 0 24 24');
        svg.setAttribute('aria-hidden','true');
        const path = document.createElementNS(svg.namespaceURI,'path');
        path.setAttribute('d',icons[icon]);
        svg.append(path);
        b.append(svg);
      } else b.textContent = label;
      if (active) b.classList.add('active');
      b.addEventListener('click',fn);
      return b;
    }
    const hint = el('div','rv-ed-hint');
    const note = el('div','rv-ed-notice');
    const cursor = el('div','rv-ed-cursor');
    note.setAttribute('role','status');
    stage.append(hint,note,cursor);
    toolbar.classList.add('rv-ed-tools');
    properties.classList.add('rv-ed-attrs');
    layers.classList.add('rv-ed-layers');
    canvas.classList.add('rv-ed-ink');
    function message(text) {
      clearTimeout(toastTimer);
      note.textContent = text;
      toastTimer = setTimeout(() => {note.textContent = '';},3500);
    }
    const available = type => (!mobile.matches || mobileTools.has(type)) && (!ctx.image || !technical.has(type));
    const active = o => canShow(o,ctx,ctx.image ? null : getBars().at(-1)?.time);
    // 回放进度取原始行情计数，时间边界取本帧的最后一根可见柱。
    // 练习结束后可叠看原稿，笔的参照仍只取当前这份练习中的中枢。
    function pivots(lastTime, source=items) {
      if (ctx.image || !lastTime) return [];
      return source.filter(o=>o.type==='pivot' && !o.hidden && (o.practice||'')===ctx.practice &&
        o.points?.length===2 && !o.points.some(p=>p.panel) && canShow(o,ctx,lastTime));
    }
    const writable = o => !o.reference && available(o.type) && !!labels[o.type] &&
      (o.practice || '') === (ctx.practice || '') && active(o);
    const editable = o => writable(o) && !o.locked && !o.hidden;
    const chosen = o => selection.has(o.id) && editable(o);
    const selected = () => items.filter(chosen);
    let macdRedraw, macdMode='range';
    const macd = opts.macdFrame && globalThis.MacdEllipseUI?.create({
      host:stage, notify:message,
      refresh() {
        if (!macd.selected() && selected().some(isMacd)) {
          selection.clear();attrs();stack();
        }
        if (!macdRedraw) macdRedraw=requestAnimationFrame(()=>{macdRedraw=null;redraw();});
      },
      commit(next,prev) {
        const old=prev && items.find(o=>o.id===prev.id);
        if (prev && (!old || !editable(old))) return false;
        if (!old && items.length>=maxObjects) {message('每份复盘最多 '+maxObjects+' 个图形');return false;}
        if (!next) {commit(items.filter(o=>o!==old));return true;}
        const {id,start,end,mode,color,adjust,refs,reverse}=next;
        const item=stamp({...old,type:'macdEllipse',id,start,end,mode,color,adjust,reverse:!!reverse,refs:{...refs}});
        commit(old ? items.map(o=>o===old?item:o) : items.concat(item),[item.id]);
        return true;
      },
      finish() {
        if (!repeat) tool='select';
        else selection.clear();
        ui();
      }
    });

    function paintMacd(g,rows,editing) {
      if (!macd) return;
      const circles=rows.filter(isMacd);
      const frame=ctx.macd && (circles.length || tool==='macdEllipse') && opts.macdFrame();
      if (!frame) {
        if (editing) macd.suspend();
        return;
      }
      // 练习对照允许叠看原稿，但不允许两套图层互作参照。
      if (ctx.practice && !ctx.blind) {
        const source=circles.filter(o=>!o.practice);
        if (source.length) macd.paint(g,{...frame,items:source},true);
      }
      frame.items=circles.filter(o=>(o.practice || '')===ctx.practice);
      frame.mode=macdMode;
      if (editing && !macd.dragging()) {
        const id=frame.items.find(chosen)?.id;
        if (id && id!==macd.selected()) macd.select(id);
        if (!id && macd.selected()) macd.clear();
      }
      macd.paint(g,frame,!editing);
    }

    // A hit is calculated on the exact same projected paths as a painted shape.
    function drawShape(g, o, w, h, source, selecting) {
      const s = {...base,...o.style};
      const points = o.points.map(p=>project(p));
      if (!points.length || !points.every(xy)) return;
      if (o.type!=='horizontal' && o.type!=='ray' &&
          (points.every(p=>p.x<0) || points.every(p=>p.x>w))) return;
      const [a,b,c] = points, [pa,pb,pc] = o.points;
      const path = new Path2D(), regions = [];
      const box = b && {x:Math.min(a.x,b.x), y:Math.min(a.y,b.y), w:Math.abs(a.x-b.x), h:Math.abs(a.y-b.y)};
      const segment = (p,q) => {path.moveTo(p.x,p.y); path.lineTo(q.x,q.y);};
      const row = (x1,x2,y) => segment({x:x1,y},{x:x2,y});
      let fill = false;
      const badge = (x,y,text,size=12,bg=s.bg,fg='#fff') => {
        g.font = '500 '+size+'px system-ui, sans-serif';
        const lines = String(text).split('\n');
        const width = Math.min(w,Math.ceil(Math.max(...lines.map(line => g.measureText(line).width)))+12);
        const height = lines.length*(size+4)+6;
        x = clamp(x,0,w-width);
        y = clamp(y,0,h-height);
        regions.push({x,y,w:width,h:height});
        g.fillStyle = bg;
        g.fillRect(x,y,width,height);
        g.fillStyle = fg;
        g.textBaseline = 'middle';
        lines.forEach((line,i) => g.fillText(line,x+6,y+3+(i+.5)*(size+4),Math.max(1,width-12)));
      };
      g.save();
      g.globalAlpha = s.opacity;
      g.lineWidth = s.width;
      g.lineJoin = g.lineCap = 'round';
      g.strokeStyle = g.fillStyle = s.color;
      g.setLineDash(s.dash === 'dashed' ? [8,5] : s.dash === 'dotted' ? [1,5] : []);
      if (textual.has(o.type)) {
        if (o.type === 'bubble') segment(a,{x:a.x+12,y:a.y-16});
        badge(a.x+(o.type === 'bubble'?12:0),a.y-(o.type === 'bubble'?16+s.size:0),
          o.text || labels[o.type],s.size,s.bg,s.color);
      } else if (o.type === 'horizontal') {
        row(0,w,a.y);
        if (!ctx.image) badge(w-85,a.y-23,num(pa.price));
      } else if (o.type === 'vertical') {
        segment({x:a.x,y:0},{x:a.x,y:h});
      } else if (!b) {
        path.arc(a.x,a.y,3,0,2*Math.PI);
      } else switch (o.type) {
        case 'mosaic': case 'mask':
          redact(g,o.type === 'mosaic' ? source() : null,box,o.type === 'mosaic',w,h);
          regions.push(box);
          break;
        case 'pivot': case 'zone': case 'rect': case 'measure': {
          path.rect(box.x,box.y,box.w,box.h);
          fill = true;
          if (o.type === 'pivot' || o.type === 'zone') {
            row(box.x,box.x+box.w,box.y+box.h/2);
            badge(box.x,box.y-24,labels[o.type]+'  '+num(Math.min(pa.price,pb.price))+' – '+num(Math.max(pa.price,pb.price)));
          }
          if (o.type === 'measure') badge(box.x,box.y-63,measurement(pa,pb,getBars()));
          break;
        }
        case 'ellipse':
          path.ellipse(box.x+box.w/2,box.y+box.h/2,box.w/2,box.h/2,0,0,2*Math.PI);
          fill = true;
          break;
        case 'long': case 'short':
          segment(a,b);
          if (c) {
            const end = b.x === a.x ? c.x : b.x;
            for (const [point,color] of [[b,'#16ad92'],[c,'#ef5a67']]) {
              g.fillStyle = color;
              g.globalAlpha = s.opacity*.24;
              g.fillRect(a.x,a.y,end-a.x,point.y-a.y);
              g.globalAlpha = s.opacity;
              row(a.x,end,point.y);
            }
            row(a.x,end,a.y);
            badge(a.x,a.y-24,labels[o.type]+'  盈亏比 '+D.rrOf(pa.price,pb.price,pc.price).toFixed(2)+' : 1');
            badge(end,b.y-12,'目标 '+num(pb.price));
            badge(end,c.y-12,'止损 '+num(pc.price));
          }
          break;
        case 'channel': {
          segment(a,b);
          if (c) {
            const dx=b.x-a.x, dy=b.y-a.y;
            const t=(dx*(c.y-a.y)-dy*(c.x-a.x))/(dx*dx+dy*dy || 1);
            const shift=(p,r) => ({x:p.x-dy*t*r,y:p.y+dx*t*r});
            segment(shift(a,1),shift(b,1));
            segment(shift(a,.5),shift(b,.5));
          }
          break;
        }
        case 'regression': {
          const bars = getBars();
          const x1 = Math.max(0,Math.round(Math.min(pa.index,pb.index)));
          const x2 = Math.min(bars.length-1,Math.round(Math.max(pa.index,pb.index)));
          const fit = Number.isFinite(x1+x2) && D.regressionFit(bars,x1,x2);
          if (!fit) segment(a,b);
          else for (const factor of [-2,0,2]) {
            const at = i => project({time:bars[i].time,index:i,price:fit.f(i)+factor*fit.sigma});
            const start = at(x1), end = at(x2);
            if (xy(start) && xy(end)) segment(start,end);
          }
          break;
        }
        case 'fibonacci':
          for (const level of D.fibLevels({p:pa.price},{p:pb.price})) {
            const p = project({...pa,price:level.price});
            if (!xy(p)) continue;
            row(a.x,b.x,p.y);
            badge(box.x+box.w,p.y-11,num(level.r*100)+'%  '+num(level.price),11);
          }
          break;
        case 'ray': {
          const t = Math.max(1,(Math.hypot(w,h)+Math.hypot(a.x,a.y))/(dist(a,b)||1));
          segment(a,{x:a.x+(b.x-a.x)*t,y:a.y+(b.y-a.y)*t});
          break;
        }
        default:
          if (o.type === 'marker') {
            g.globalAlpha *= .36;
            g.lineWidth *= 6;
          }
          path.moveTo(a.x,a.y);
          for (let i=1;i<points.length;i++) path.lineTo(points[i].x,points[i].y);
          if (o.type === 'arrow' || o.type === 'prediction') {
            const q = points.at(-1), prev = points.at(-2);
            const angle = Math.atan2(q.y-prev.y,q.x-prev.x);
            const r = 10+s.width;
            for (const side of [-.52,.52]) segment(q,{x:q.x-r*Math.cos(angle+side),y:q.y-r*Math.sin(angle+side)});
          }
      }
      if (fill) {
        g.save();
        g.globalAlpha *= .14;
        g.fillStyle = s.color;
        g.fill(path);
        g.restore();
      }
      g.stroke(path);
      g.restore();
      if (selecting) {
        g.save();
        g.fillStyle = '#fff';
        g.strokeStyle = '#118a83';
        g.lineWidth = 2;
        points.forEach((p,i) => {
          if (free.has(o.type) && i && i!==points.length-1) return;
          g.beginPath();
          g.arc(p.x,p.y,4,0,2*Math.PI);
          g.fill(); g.stroke();
        });
        g.restore();
      }
      return {o,points,path,fill,regions};
    }

    function paint(target, editing) {
      const w = stage.clientWidth, h = stage.clientHeight;
      if (!w || !h) return;
      if (editing) {
        const dpr = window.devicePixelRatio || 1;
        const width = Math.round(w*dpr), height = Math.round(h*dpr);
        if (target.width !== width || target.height !== height) {
          target.width = width;
          target.height = height;
        }
        cache = [];
      }
      const g = target.getContext('2d');
      g.save();
      g.setTransform(target.width/w,0,0,target.height/h,0,0);
      if (editing) g.clearRect(0,0,w,h);
      let under;
      const source = () => {
        if (!editing) return target;
        if (!under) {
          const bg = opts.background?.();
          if (!bg) return null;
          under = document.createElement('canvas');
          under.width = canvas.width;
          under.height = canvas.height;
          const layer = under.getContext('2d');
          layer.drawImage(bg,0,0,under.width,under.height);
          layer.drawImage(canvas,0,0);
        }
        return under;
      };
      const rows = (editing && preview || items).filter(o => active(o) && !o.hidden);
      paintMacd(g,rows,editing);
      if (editing && (draft.length || hover) && tool!=='select' && tool!=='eraser') {
        const points = hover ? draft.concat(hover) : draft;
        if (points.length) rows.push({type:tool,points,style});
      }
      // Always redact after rendering text, technical labels, and other layers.
      for (const mask of [false,true]) {
        for (const o of rows) {
          if (isMacd(o) || privacy.has(o.type) !== mask) continue;
          const hit = drawShape(g,o,w,h,source,editing && chosen(o));
          if (editing && hit && o.id) cache.push(hit);
        }
      }
      g.restore();
    }
    let lastTime;
    function redraw() {
      const time = ctx.image ? null : getBars().at(-1)?.time;
      // Replay updates the progress and then swaps the visible bars. Synchronize
      // layer labels too, even if chart.set() runs after the context update.
      if (time !== lastTime) {
        lastTime = time;
        syncLayers();
      }
      paint(canvas,true);
    }
    function hitAt(point, touch) {
      const g = canvas.getContext('2d');
      const r = touch ? 14 : 8;
      for (let i=cache.length-1; i>=0; i--) {
        const {o,points,path,fill,regions} = cache[i];
        if (!editable(o)) continue;
        if (chosen(o)) {
          const n = points.findIndex((p,j) => (j===0 || j===points.length-1 || !free.has(o.type)) && dist(p,point)<r+2);
          if (n>=0) return {o,handle:n};
        }
        g.lineWidth = r*2;
        const {x,y} = point;
        if (g.isPointInStroke(path,x,y) || (fill && g.isPointInPath(path,x,y)) ||
          regions.some(a => x>=a.x-r && x<=a.x+a.w+r && y>=a.y-r && y<=a.y+a.h+r)) return {o,handle:-1};
      }
    }

    function closeMenu() { menu?.remove(); menu = null; }
    function resetGesture() {
      if (drag?.macd && macd.cancel()) {
        const id=macd.selected();
        selection=new Set(id?[id]:[]);
        attrs();stack();
      }
      drag = preview = hover = pending = null;
      draft = [];
      cursor.textContent = '';
      hint.textContent = '';
    }
    function cancel() {
      adapter?.cancel();
      closeMenu();
      resetGesture();
      tool = 'select';
      selection.clear();
      ui();
    }
    function choose(type) {
      if (!available(type) && !groups[type]) return;
      if (type==='macdEllipse') {
        opts.prepareMacd?.();
        if (!ctx.macd) {
          closeMenu();
          message('请先在「指标」中打开 MACD');
          return;
        }
        macdMode='range';
      }
      adapter?.cancel();
      resetGesture();
      closeMenu();
      selection.clear();
      tool = type;
      properties.scrollLeft = 0;
      ui();
    }
    function commit(next, ids=[]) {
      if (next.length > maxObjects) {
        message('每份复盘最多 '+maxObjects+' 个图形');
        redraw();
        return;
      }
      if (next !== items) {
        // 拖动和精确改价会替换锚点。即使两端仍落在过去，也不能让新位置改变之前的背驰。
        for (const [i,o] of next.entries()) {
          if (o.type==='pivot' && o.id===items[i]?.id && o.points!==items[i].points)
            next[i]=stamp({...o});
        }
        before.push({items,selection,progress:ctx.progress});
        if (before.length > 50) before.shift();
        after = [];
        items = next;
        opts.onChange?.();
      }
      selection = new Set(ids);
      ui();
    }
    function exchange(from,to) {
      if (!from.length) return;
      adapter?.cancel();
      resetGesture();
      closeMenu();
      to.push({items,selection,progress:ctx.progress});
      ({items,selection} = from.pop());
      selection = new Set([...selection].filter(id => items.some(o => o.id===id && editable(o))));
      tool = 'select';
      opts.onChange?.();
      ui();
    }
    function undo() {exchange(before,after);}
    function redo() {exchange(after,before);}
    function editSelected(fn) {
      if (!selected().length) return;
      commit(items.map(o => chosen(o) ? fn(o) : o),selection);
    }
    function remove() {
      if (selected().length) commit(items.filter(o => !chosen(o)));
    }
    function arrange(front) {
      const rest = items.filter(o => !chosen(o)), picked = selected();
      if (picked.length) commit(front ? rest.concat(picked) : picked.concat(rest),selection);
    }
    function group(split) {
      if (selected().some(isMacd)) return;
      const id = split ? '' : uid();
      editSelected(o => {
        const obj = {...o,group:id};
        if (split) delete obj.group;
        return obj;
      });
    }
    function toggle(o,prop) {
      if (!writable(o) && !(prop==='hidden' && o.reference && !ctx.practice && available(o.type))) return;
      commit(items.map(p => p===o ? {...p,[prop]:!p[prop]} : p));
    }
    function select(o,add=false) {
      // 统计圈使用副图专用坐标和手柄，不与主图几何图形一起移动或成组。
      if (isMacd(o) || selected().some(isMacd)) add=false;
      const ids = items.filter(p => editable(p) && (p===o || o.group && o.group===p.group)).map(p => p.id);
      const next = new Set(add ? selection : []);
      for (const id of ids) {
        if (add && selection.has(o.id)) next.delete(id);
        else next.add(id);
      }
      selection = next;
      handle = 0;
    }

    function stamp(o) {
      // 复制、拖动、改价都产生新的取证时刻。原图来源只随未改锚点的对象及其撤销记录保留。
      if (o.type==='pivot') {
        delete o.sourcePivot;
        delete o.pivotThrough;
      }
      if (ctx.practice) o.practice = ctx.practice;
      if (!ctx.image && ctx.progress > 0) o.progress = ctx.progress;
      if (!ctx.image) o.period = ctx.period;
      return o;
    }
    function shifted(o,dx,dy) {
      const points = o.points.map(p => {
        const pixel = project(p);
        if (!xy(pixel)) return p;
        return unproject({x:pixel.x+dx,y:pixel.y+dy,continuous:free.has(o.type) || privacy.has(o.type)}) || p;
      });
      return {...o,points};
    }
    // Resize a freehand stroke around its opposite endpoint. Moving a single
    // sample would tear the stroke instead of moving the predicted path.
    function resizeStroke(o,index,target) {
      const origin = project(index ? o.points[0] : o.points.at(-1));
      const end = project(o.points[index]);
      if (!xy(origin) || !xy(end) || dist(origin,end)<1) return o;
      const dx = end.x-origin.x, dy = end.y-origin.y;
      const tx = target.x-origin.x, ty = target.y-origin.y;
      const scaleX = (dx*tx + dy*ty) / (dx*dx+dy*dy);
      const scaleY = (dx*ty - dy*tx) / (dx*dx+dy*dy);
      return {...o,points:o.points.map(p=>{
        const q = project(p);
        if (!xy(q)) return p;
        const x = q.x-origin.x, y = q.y-origin.y;
        return unproject({x:origin.x+x*scaleX-y*scaleY, y:origin.y+x*scaleY+y*scaleX,continuous:true}) || p;
      })};
    }
    function duplicate() {
      if (selected().some(isMacd)) return;
      const groups = new Map();
      const copies = selected().map(o => {
        const item = stamp({...shifted(o,12,12),id:uid()});
        if (o.group) {
          if (!groups.has(o.group)) groups.set(o.group,uid());
          item.group = groups.get(o.group);
        }
        return item;
      });
      if (copies.length) commit(items.concat(copies),copies.map(x=>x.id));
    }
    function askText(o,isNew) {
      const dlg = el('dialog','rv-ed-dialog');
      const input = el('textarea');
      input.maxLength = 300;
      input.value = o.text || '';
      input.placeholder = '填写文字，按 Ctrl + Enter 确认';
      input.setAttribute('aria-label',labels[o.type]);
      const ok = () => {
        const value = input.value.trim();
        if (!value) { input.focus(); return; }
        dlg.close('ok');
      };
      const actions = el('div');
      actions.append(button('取消',()=>dlg.close()),button('确定',ok,null,true));
      dlg.append(el('strong','',labels[o.type]),input,actions);
      input.addEventListener('keydown',e => {
        if (e.key==='Enter' && (e.ctrlKey || e.metaKey)) ok();
      });
      dlg.addEventListener('close',() => {
        if (editor !== dlg) return;
        editor = null;
        dlg.remove();
        if (dlg.returnValue !== 'ok') {redraw(); return;}
        const item = {...o,text:input.value.trim()};
        if (isNew) insert(item);
        else if (items.includes(o) && editable(o)) commit(items.map(x => x===o ? item : x),[item.id]);
      });
      editor = dlg;
      document.body.append(dlg);
      dlg.showModal(); input.focus(); input.select();
    }
    function insert(o) {
      if (!repeat) tool = 'select';
      handle = 0;
      commit(items.concat(o),repeat ? [] : [o.id]);
    }
    function finish() {
      if (!draft.length || (draft.length < 2 && !single.has(tool))) {
        message('请先在图上标出起点和终点');
        return;
      }
      if (triple.has(tool) && draft.length !== 3) {message('还需放置第 3 个点');return;}
      const invalid = validAnchors(tool,draft,getBars());
      if (invalid) {
        message(invalid);
        draft.pop();
        guide(); redraw(); return;
      }
      const item = stamp({id:uid(),type:tool,points:draft,style:{...style}});
      resetGesture();
      if (tool === 'text' || tool === 'bubble') askText(item,true);
      else {
        if (tool === 'label') item.text = String(1+items.filter(p => active(p) && p.type==='label').length);
        insert(item);
      }
    }
    function guide() {
      const next = draft.length;
      let text = '';
      if (tool === 'macdEllipse') text = macdMode==='wave' ? '点选波段内任意一根柱' :
        macdMode==='both' ? '在 MACD 副图横向拖选 · 红绿柱分别累计' : '在 MACD 副图横向拖动 · 零轴上方选红柱，下方选绿柱';
      else if (tool === 'polyline') text = '逐点落笔 · 双击或点完成结束';
      else if (tool === 'channel') text = ['通道起点','基准线终点','平行线经过的点'][next];
      else if (tool === 'long' || tool === 'short') text = ['入场','目标','止损'][next];
      else if (tool === 'eraser') text = '点按图形擦除';
      else if (tool !== 'select' && !free.has(tool) && !single.has(tool)) text = next ? '选取终点' : '拖动或点击两点';
      hint.textContent = text || '';
      stage.classList.toggle('rv-ed-drawing',tool !== 'select');
    }

    // DrawInput owns a single pointer only. A second finger discards the
    // uncommitted gesture before returning control to chart zoom.
    const pos = e => ({x:e.offsetX,y:e.offsetY});
    function anchor(pixel,snap) {
      const p = unproject({...pixel,continuous:!snap});
      if (!p || !Number.isFinite(p.price)) return null;
      if (!snap || ctx.image || p.panel || !magnet || p.offset>0 || !Number.isFinite(p.index)) return p;
      const bars = getBars();
      const result = D.snap(bars,p.index,p.price,{y:value => project({...p,price:value})?.y},10);
      if (result.dist == null) return p;
      return {...p,index:result.idx,time:bars[result.idx].time,price:result.price,offset:0};
    }
    function start(e) {
      const pixel = pos(e);
      const add = multi || e.event.shiftKey || e.event.ctrlKey || e.event.metaKey;
      if (pending?.macd) {
        if (!macd.down(pixel.x,pixel.y,tool==='macdEllipse',e.event.pointerType!=='mouse')) return;
        drag={macd:true,at:pixel};
        const id=macd.selected();
        selection=new Set(id?[id]:[]);
        attrs();stack();
      } else if (tool==='select' || tool==='eraser') {
        if (!pending) return;
        const {o,handle:index} = pending;
        if (tool==='select') {
          if (!selection.has(o.id) || add) select(o,add);
          if (index>=0) handle = index;
          ui();
        }
        drag = {at:pixel,o,index,add};
      } else {
        drag = {at:pixel,point:anchor(pixel,!free.has(tool) && !privacy.has(tool))};
        if (free.has(tool)) draft = drag.point ? [drag.point] : [];
      }
      if (e.event.pointerType === 'touch') {
        drag.touch = e.event.pointerId;
        drag.last = pixel;
      }
    }
    function move(e) {
      if (!drag) return;
      const pixel = pos(e);
      drag.last = pixel;
      if (drag.macd) {
        if (tool!=='eraser') macd.move(pixel.x,pixel.y);
        return;
      }
      const moved = dist(pixel,drag.at)>=3;
      if (tool==='select') {
        if (drag.add || !selection.has(drag.o.id)) return;
        if (moved || preview) {
          preview = items.map(o => {
            if (!chosen(o)) return o;
            if (drag.index<0) return shifted(o,pixel.x-drag.at.x,pixel.y-drag.at.y);
            if (o!==drag.o) return o;
            if (free.has(o.type)) return resizeStroke(o,drag.index,pixel);
            const p = anchor(pixel,!free.has(o.type) && !privacy.has(o.type));
            if (!p) return o;
            const points = o.points.slice();
            points[drag.index] = p;
            return {...o,points};
          });
        }
      } else if (tool!=='eraser') {
        const point = anchor(pixel,!free.has(tool) && !privacy.has(tool));
        if (!point) return;
        if (free.has(tool)) {
          if (!draft.length || dist(pixel,project(draft.at(-1)) || pixel)>=1.8) {
            if (draft.length>=maxPoints) draft = draft.filter((_,i)=>i%2===0);
            draft.push(point);
          }
        } else {
          if (moved && !single.has(tool) && !draft.length && drag.point) draft = [drag.point];
          hover = point;
          if (e.event.pointerType!=='mouse' && !ctx.image) {
            cursor.textContent = num(point.price);
            cursor.style.left = clamp(pixel.x,40,stage.clientWidth-40)+'px';
            cursor.style.top = Math.max(5,pixel.y-62)+'px';
          }
        }
      }
      redraw();
    }
    function end(e) {
      if (!drag) return;
      const gesture = drag;
      drag = pending = hover = null;
      cursor.textContent = '';
      if (gesture.macd) {
        if (tool==='eraser') {
          const id=macd.selected();
          macd.cancel();
          commit(items.filter(o=>o.id!==id || !editable(o)));
        }
        else macd.up(e.offsetX,e.offsetY);
        redraw();
        return;
      }
      if (tool==='eraser') {
        if (gesture.o) commit(items.filter(o=>o!==gesture.o));
        return;
      }
      if (tool==='select') {
        const next = preview;
        preview = null;
        if (next) {
          for (const p of next) if (chosen(p)) {
            const invalid = validAnchors(p.type,p.points,getBars());
            if (invalid) {message(invalid);redraw();return;}
          }
          commit(next,selection);
        } else redraw();
        return;
      }
      if (free.has(tool)) {
        if (draft.length>=2) finish();
        else {draft=[];redraw();}
        return;
      }
      const point = anchor(pos(e),!privacy.has(tool));
      if (!point) {redraw();return;}
      if (draft.length && dist(project(draft.at(-1)) || pos(e),project(point) || pos(e))<1) {
        if (tool==='polyline' && draft.length>=2) finish();
        else {message('请选择不同的落点');redraw();}
        return;
      }
      draft.push(point);
      if (tool==='polyline' ? draft.length>=maxPoints : draft.length >= (single.has(tool)?1:triple.has(tool)?3:2)) finish();
      else {guide();redraw();}
    }

    // When the first pointer belonged to DrawInput, the chart never saw it.
    // In this case only, hand off to a two-finger zoom until both fingers lift.
    const fingers = new Map();
    let distance = 0;
    const gap = () => dist(...fingers.values());
    const finger = e => {
      const rect = stage.getBoundingClientRect();
      return {x:e.clientX-rect.left,y:e.clientY-rect.top};
    };
    listen(stage,'pointerdown',e=>{
      if (!opts.zoom || e.pointerType!=='touch') return;
      if (!fingers.size && drag?.touch != null && drag.touch!==e.pointerId) {
        fingers.set(drag.touch,drag.last);
        adapter.cancel({handoff:true});
      }
      if (!fingers.size) return;
      fingers.set(e.pointerId,finger(e));
      for (const id of fingers.keys()) {
        try {stage.setPointerCapture(id);} catch (_) { /* lifted concurrently */ }
      }
      if (fingers.size===2) distance = gap();
      e.preventDefault();
      e.stopImmediatePropagation();
    },{capture:true});
    listen(stage,'pointermove',e=>{
      if (!fingers.has(e.pointerId)) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      fingers.set(e.pointerId,finger(e));
      if (fingers.size===2 && Math.abs(gap()-distance)>5) {
        const next = gap();
        if (next && distance) opts.zoom(next/distance);
        distance = next;
      }
    },{capture:true});
    for (const type of ['pointerup','pointercancel']) listen(window,type,e=>{
      if (fingers.delete(e.pointerId) && fingers.size===2) distance=gap();
    },{capture:true});
    listen(window,'blur',()=>fingers.clear());
    adapter = DrawInput.bind(stage,{
      enabled:() => !editor,
      key:() => [ctx.period,ctx.practice,ctx.blind,tool].join('/'),
      creating:() => false, // Defer document mutations until pointerup for all devices.
      owns(e) {
        if (e.event.target?.closest?.('button,input,select,textarea,a,[role=dialog]')) return false;
        pending=null;
        if (tool==='macdEllipse' || tool==='select' || tool==='eraser') {
          if (macd?.owns(e.offsetX,e.offsetY,tool==='macdEllipse',e.event.pointerType!=='mouse')) {
            pending={macd:true};
            return true;
          }
          if (tool==='macdEllipse') return false;
        }
        if (tool!=='select' && tool!=='eraser') return true;
        pending = hitAt(pos(e),e.event.pointerType!=='mouse');
        if (!pending && selection.size && !multi) {selection.clear();ui();}
        return pending || tool==='eraser';
      },
      down:start,move,up:end,
      cancel() {resetGesture();guide();redraw();},
      doubleClick() {
        if (tool === 'polyline' && draft.length>1) {finish(); return true;}
        const [o] = selected();
        if (o && textual.has(o.type)) {askText(o,false);return true;}
        return false;
      },
    });
    listen(stage,'pointermove',e => {
      if (drag || !draft.length || free.has(tool) || e.pointerType!=='mouse') return;
      const r = stage.getBoundingClientRect();
      hover = anchor({x:e.clientX-r.left,y:e.clientY-r.top},!privacy.has(tool));
      redraw();
    });
    listen(stage,'pointerleave',() => {if (!drag && hover) {hover=null;redraw();}});

    function toggleMenu(group,trigger) {
      if (menu?.dataset.group === group) { closeMenu();return; }
      closeMenu();
      menu = el('div','rv-ed-menu');
      menu.dataset.group = group;
      for (const type of groups[group].filter(available)) {
        const action = button(labels[type],()=>choose(type),null,tool===type);
        action.dataset.tool = type;
        menu.append(action);
      }
      document.body.append(menu);
      const box = trigger.getBoundingClientRect();
      menu.style.top = clamp(mobile.matches ? box.top-menu.offsetHeight-6 : box.top,6,window.innerHeight-menu.offsetHeight-6)+'px';
      menu.style.left = clamp(mobile.matches ? box.left : box.right+6,6,window.innerWidth-menu.offsetWidth-6)+'px';
    }
    listen(document,'pointerdown',e => {
      if (menu && !menu.contains(e.target) && !toolbar.contains(e.target)) closeMenu();
    },{capture:true});
    listen(window,'resize',closeMenu);
    function tools() {
      const top = toolbar.scrollTop, left = toolbar.scrollLeft;
      toolbar.replaceChildren();
      const controls = ['select','pen','arrow','rect','text','shape','trend','stats','prediction','eraser'];
      for (const type of controls) {
        const group = groups[type];
        if (group ? !group.some(available) : !available(type)) continue;
        const active = group ? group.includes(tool) : tool===type;
        const name = names[type] || labels[type];
        const btn = button(name, () => group ? toggleMenu(type,btn) : choose(active?'select':type),type,active);
        btn.append(el('span','',name));
        btn.dataset.tool = type;
        btn.classList.toggle('has-menu',!!group);
        btn.setAttribute('aria-pressed',String(active));
        toolbar.append(btn);
      }
      toolbar.scrollTop = top;toolbar.scrollLeft = left;
    }

    function attrs() {
      const left = properties.scrollLeft;
      properties.replaceChildren();
      const picked = selected();
      const o = picked[0];
      const current = {...style,...o?.style};
      const attr = (label,callback,active,disabled,icon) => {
        const b = button(label,callback,icon,active);
        b.disabled = !!disabled;
        properties.append(b);
        return b;
      };
      const option = (title,value,entries,change) => {
        const sel = el('select');
        sel.title = title;
        sel.setAttribute('aria-label',title);
        for (const [id,name] of entries) sel.append(new Option(name,String(id)));
        sel.value = String(value);
        sel.addEventListener('change',()=>change(sel.value));
        properties.append(sel);
        return sel;
      };
      const update = patch => {
        style = {...style,...patch};
        if (picked.length) editSelected(p => ({...p,style:{...base,...p.style,...patch}}));
        else {attrs();redraw();}
      };
      const color = (title,key) => {
        const field = el('input');
        field.type = 'color'; field.title = title; field.value = current[key];
        field.setAttribute('aria-label',title);
        field.addEventListener('change',()=>update({[key]:field.value}));
        properties.append(field);
      };
      if (tool!=='select') {
        properties.append(el('span','rv-ed-name',labels[tool]));
        if (tool==='polyline') attr('完成',finish,true);
        attr('取消',cancel);
      }
      attr('撤销 (Ctrl+Z)',undo,false,!before.length,'undo');
      attr('重做 (Ctrl+Shift+Z)',redo,false,!after.length,'redo');
      if (isMacd(o) || tool==='macdEllipse') {
        if (tool==='macdEllipse') option('圈选方式',macdMode,
          [['range','区间同色'],['wave','连续同色段'],['both','红绿分算']],v=>{macdMode=v;guide();redraw();});
        if (o) attr('删除',remove);
        attr('连续',()=>{repeat=!repeat;attrs();},repeat).title='落笔后继续使用当前工具';
        return;
      }
      if (o) {
        if (textual.has(o.type)) attr('改文字',()=>askText(o,false));
        attr('复制',duplicate);
        attr('删除',remove);
      }
      color('颜色','color');
      option('线宽',current.width,[1,2,3,4,6,8].map(n=>[n,n+' px']),v=>update({width:+v}));
      option('线型',current.dash,[['solid','实线'],['dashed','虚线'],['dotted','点线']],v=>update({dash:v}));
      option('不透明度',current.opacity,[1,.8,.6,.4,.2].map(n=>[n,Math.round(n*100)+'%']),v=>update({opacity:+v}));
      if (textual.has(o?.type || tool)) {
        option('字号',current.size,[12,14,16,20,24,30,36,48].map(n=>[n,n+' 号']),v=>update({size:+v}));
        properties.append(el('span','','底色'));
        color('文字底色','bg');
      }
      if (!ctx.image) {
        attr('吸附',()=>{magnet=!magnet;attrs();},magnet).title='吸附开、高、低、收';
        if (picked.length===1 && o.type!=='vertical' && !free.has(o.type)) {
          handle = Math.min(handle,o.points.length-1);
          const price = el('input');
          price.type = 'number'; price.step = 'any';
          price.className = 'rv-ed-price';
          price.setAttribute('aria-label','锚点价格');
          price.title = '精确改价';
          price.value = num(o.points[handle].price);
          if (o.points.length>1) option('锚点',handle,o.points.map((_,i)=>[i,'点 '+(i+1)]),v=>{
            handle=+v;
            price.value=num(o.points[handle].price);
          });
          price.addEventListener('change',()=>{
            const value = price.valueAsNumber;
            if (!Number.isFinite(value)) {attrs();return;}
            const points = o.points.map((p,i)=>i===handle?{...p,price:value}:p);
            const invalid = validAnchors(o.type,points,getBars());
            if (invalid) {message(invalid);attrs();return;}
            editSelected(p=>({...p,points}));
          });
          properties.append(price);
        }
      }
      attr('连续',()=>{repeat=!repeat;attrs();},repeat).title='落笔后继续使用当前工具';
      attr('存为常用',()=>{
        favorite = {...current};
        try {if (styleKey) localStorage.setItem(styleKey,JSON.stringify(favorite));} catch (_) {}
        message('已记录当前样式');
        attrs();
      });
      attr('用常用样式',()=>update(favorite),false,!favorite);
      attr('默认样式',()=>update(base));
      properties.scrollLeft = tool!=='select' && !picked.length && !left ? 0 : left;
    }
    function stack() {
      const y = layers.scrollTop;
      layers.replaceChildren();
      const picked = selected();
      const controls = el('div','rv-ed-order');
      const action = (label,fn,enabled,on) => {
        const b = button(label,fn,null,on);
        b.disabled = !enabled;
        controls.append(b);
      };
      action('多选',()=>{multi=!multi;stack();},true,multi);
      action('成组',()=>group(false),picked.length>1);
      action('解组',()=>group(true),picked.some(o=>o.group));
      action('置顶',()=>arrange(true),picked.length>0);
      action('置底',()=>arrange(false),picked.length>0);
      action('锁定',()=>editSelected(o=>({...o,locked:true})),picked.length>0);
      action('隐藏',()=>editSelected(o=>({...o,hidden:true})),picked.length>0);
      action('删除',remove,picked.length>0);
      layers.append(controls);
      const visible = items.filter(active).reverse();
      layerIds = visible.map(o=>o.id);
      if (!visible.length) layers.append(el('p','rv-ed-empty',ctx.practice?'本次练习还没有批注':'选择画笔或技术工具，开始标注'));
      for (const o of visible) {
        const row = el('div','rv-ed-row');
        const dis = !writable(o);
        const panel = o.points?.[0]?.panel;
        let summary=o.text;
        if (isMacd(o)) {
          const from=globalThis.MacdEllipses.indexOf(getBars(),o.start,ctx.period);
          const mode=o.mode==='both'?'红绿分算':o.mode==='wave'?'连续同色':o.color==='red'?'红柱':'绿柱';
          summary=from>=0 ? mode+' · 第 '+(from+1)+' 根起' : mode;
        }
        const detail = [o.reference?'参考':dis?'只读':'',o.group?'组':'',panel && String(panel).toUpperCase(),labels[o.type]||'未知图形',summary]
          .filter(Boolean).join(' · ');
        const pick = button(detail,e=>{
          if (!editable(o)) return;
          resetGesture();
          tool = 'select';
          select(o,e.shiftKey || e.ctrlKey || e.metaKey || multi);
          ui();
        },null,chosen(o));
        pick.disabled = !editable(o);
        if (o.style?.color) pick.style.borderLeftColor = o.style.color;
        const vis = button(o.hidden?'显示':'隐藏',()=>toggle(o,'hidden'),o.hidden?'hidden':'visible');
        vis.disabled = dis && !(o.reference && !ctx.practice && available(o.type));
        const lock = button(o.locked?'解锁':'锁定',()=>toggle(o,'locked'),o.locked || dis?'locked':'open',o.locked);
        lock.disabled = dis;
        row.append(pick,vis,lock);
        layers.append(row);
      }
      layers.scrollTop = y;
    }
    function ui() {
      tools();attrs();stack();guide();redraw();
    }
    listen(document,'keydown',e=>{
      if (e.defaultPrevented || e.isComposing || e.altKey || document.querySelector('dialog[open]') ||
          e.target.closest?.('input,textarea,select,[contenteditable=true]')) return;
      const cmd = e.ctrlKey || e.metaKey;
      const k = e.key.toLowerCase();
      if (cmd && k==='z') e.shiftKey ? redo() : undo();
      else if (cmd && k==='y') redo();
      else if (cmd && k==='d' && selected().length) duplicate();
      else if (cmd && k==='g' && selected().length) group(e.shiftKey);
      else if (k==='escape' && (menu || draft.length || selection.size || tool!=='select')) cancel();
      else if ((k==='delete' || k==='backspace') && selected().length) remove();
      else if (k==='enter' && tool==='polyline' && draft.length>1 && !e.target.closest?.('button')) finish();
      else if (k==='enter' && selected().length===1 && textual.has(selected()[0].type) && !e.target.closest?.('button')) askText(selected()[0],false);
      else return;
      e.preventDefault();
    });
    listen(mobile,'change',()=>{
      closeMenu();
      if (!available(tool)) {
        adapter.cancel();
        resetGesture();
        tool = 'select';
      }
      before=[];after=[];
      ui();
    });

    function dismiss() {
      if (editor) {editor.close();editor.remove();editor=null;}
    }
    function setContext(next) {
      const changed = Object.keys(next).some(k=>next[k]!==ctx[k]);
      if (!changed) return;
      const reset = ['practice','period','image','blind'].some(k => k in next && next[k]!==ctx[k]);
      if (drag?.macd && (next.progress!==ctx.progress || !next.macd)) adapter.cancel();
      if (tool==='macdEllipse' && next.macd===false) cancel();
      if (!reset && next.progress < ctx.progress && (drag || draft.length || editor)) {
        dismiss();
        adapter.cancel();
        resetGesture();
        guide();
      }
      Object.assign(ctx,next);
      if (reset) {
        dismiss();
        before=[];after=[];
        cancel();
        return;
      }
      // A history entry must not reveal, edit, or delete later practice marks.
      if (before.some(x=>x.progress>ctx.progress) || after.some(x=>x.progress>ctx.progress)) {
        before=[];after=[];
        attrs();
      }
      syncLayers();
      redraw();
    }
    function syncLayers() {
      const ids = new Set(items.filter(active).map(o=>o.id));
      if (ids.size!==layerIds.length || layerIds.some(id=>!ids.has(id))) {
        selection = new Set([...selection].filter(id=>ids.has(id)));
        attrs();stack();
      }
    }
    function load(objects) {
      dismiss();
      items = copy(objects || []);
      before=[];after=[];
      multi = false;
      cancel();
    }
    function destroy() {
      dismiss(); closeMenu(); adapter.dispose();
      if (macdRedraw) cancelAnimationFrame(macdRedraw);
      macd?.destroy();
      listeners.abort();
      clearTimeout(toastTimer);
      hint.remove();note.remove();cursor.remove();
      toolbar.replaceChildren();properties.replaceChildren();layers.replaceChildren();
      stage.classList.remove('rv-ed-drawing');
      canvas.getContext('2d').clearRect(0,0,canvas.width,canvas.height);
    }
    ui();
    return {load,objects:()=>copy(items),pivots,redraw,cancel,undo,redo,setContext,destroy,
      macdTip:i=>macd?.tip(i),renderTo:target=>paint(target,false)};
  }

  return {create,canShow,measurement,validAnchors};
});
