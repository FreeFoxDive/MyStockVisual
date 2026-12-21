/* Private chart instance. Only a bounded viewport is sent to ECharts while panning. */
(function () {
  'use strict';
  const clamp = (n,min,max) => Math.min(max,Math.max(min,n));
  const palette = ['#dd9f38','#548fff','#b878e3','#27b2aa','#d77591','#7e9b43'];
  const panels = {
    volume:['volume','vol_ma5','vol_ma10','vol_ma20'],macd:['macd_hist','macd_dif','macd_dea'],kdj:['kdj_k','kdj_d','kdj_j'],
    rsi:['rsi6','rsi12','rsi24'],obv:['obv','maobv'],atr:['atr14'],wr:['wr14'],cci:['cci14'],
    bias:['bias6','bias12','bias24'],dmi:['dmi_pdi','dmi_mdi','dmi_adx']
  };
  const precision = v => Number.isFinite(v) ? String(+v.toFixed(3)) : '—';
  const compact = v => Math.abs(v)>=1e8 ? precision(v/1e8)+'亿' : Math.abs(v)>=1e4 ? precision(v/1e4)+'万' : precision(v);
  function create(el, readout, onView) {
    const stage = el.parentElement;
    let ec, image, imageCanvas, frame, doc, secret, period, bars=[], values={}, offset=0, span=155, first=0;
    let zoom=1, dx=0, dy=0, slots, step, hiddenLeft=0, axes=[];
    function background() {
      if (image) return imageCanvas;
      if (!ec) return null;
      ec.dispatchAction({type:'hideTip'});
      ec.dispatchAction({type:'updateAxisPointer',currTrigger:'leave'});
      return ec.renderToCanvas({pixelRatio:Math.min(3,Math.max(2,devicePixelRatio))});
    }
    function project(p) {
      if (image) return {x:frame.x+p.time*frame.w,y:frame.y+p.price*frame.h};
      if (!ec || !bars.length || !step) return null;
      // 行情已按时间排序，逐根回放时无需反复为所有历史柱创建 Map。
      let lo=0, hi=bars.length;
      while (lo<hi) {
        const mid=(lo+hi)>>>1;
        if (bars[mid].time<p.time) lo=mid+1; else hi=mid;
      }
      const base = bars[lo]?.time===p.time ? lo : null;
      const index = base == null ? p.index : base + (p.offset || 0);
      // Persist the study name. Panel numbers change when other indicators
      // are toggled; an absent pane must never reappear on the price axis.
      const axis = p.panel ? axes.findIndex(a=>a.panel===p.panel) : 0;
      if (!Number.isFinite(index) || axis < 0) return null;
      const y = ec.convertToPixel({yAxisIndex:axis},p.price);
      return Number.isFinite(y) ? {x:10+(index-first+.5)*step, y} : null;
    }
    function unproject({x,y,continuous=false}) {
      if (image) return {time:(x-frame.x)/frame.w, price:(y-frame.y)/frame.h};
      if (!ec || !step || !bars.length) return null;
      const axis = Math.max(0, axes.findLastIndex(a=>y>=a.top));
      const exact = first + (x-10)/step - .5;
      const index = Math.max(0,Math.round(exact));
      const base = Math.min(index,bars.length-1);
      const point = {index,time:bars[base].time,price:ec.convertFromPixel({yAxisIndex:axis},y)};
      if (axis) point.panel = axes[axis].panel;
      // A brush stroke or privacy mask needs sub-bar precision even at high zoom.
      if (continuous || index>base) point.offset = (continuous ? exact : index)-base;
      return Number.isFinite(point.price) ? point : null;
    }
    function quote(i) {
      if (image || !bars.length) return;
      const b = bars[i] || bars.at(-1);
      const title = secret ? '第 '+(i+1)+' 根' : b.through || b.time;
      const fields = [title + (b.partial ? ' · 未完成' : ''),'开 '+precision(b.open),'高 '+precision(b.high),
        '低 '+precision(b.low),'收 '+precision(b.close), '量 '+compact(b.volume)];
      for (const [key,arr] of Object.entries(values)) {
        if ((key.startsWith('ma') && !key.startsWith('macd')) || key.startsWith('boll'))
          fields.push(key.toUpperCase()+' '+precision(arr[i]));
      }
      readout.textContent = fields.join('   ');
    }
    function render() {
      const w=el.clientWidth, h=el.clientHeight;
      if (!doc || !w || !h) return;
      if (image) {
        const ratio = Math.min(w/image.width,h/image.height)*zoom;
        const iw=image.width*ratio, ih=image.height*ratio;
        dx=clamp(dx,-iw*.8,iw*.8); dy=clamp(dy,-ih*.8,ih*.8);
        frame={x:(w-iw)/2+dx,y:(h-ih)/2+dy,w:iw,h:ih};
        const scale=Math.min(3,Math.max(2,devicePixelRatio));
        imageCanvas.width=w*scale; imageCanvas.height=h*scale;
        const g=imageCanvas.getContext('2d');
        g.scale(scale,scale);
        g.drawImage(image,frame.x,frame.y,iw,ih);
        onView();
        return;
      }
      if (!bars.length) {
        // 回退到开盘前时不能留下之前揭示的价格、图形和光标位置。
        ec?.clear();
        readout.textContent='当前进度暂无交易时段内的 K 线';
        step=first=hiddenLeft=offset=0;
        axes=[]; drag=null; fingers.clear();
        onView();
        return;
      }
      const css=getComputedStyle(document.documentElement);
      const color=k=>css.getPropertyValue('--'+k).trim();
      const panel=color('panel'), muted=color('muted'), line=color('line'), up=color('up'), down=color('down');
      if (!ec) {
        ec=echarts.init(el,null,{renderer:'canvas'});
        ec.on('updateAxisPointer',evt=>{
          const i=evt.axesInfo?.[0]?.value;
          if (Number.isInteger(i) && i>=0 && i<hiddenLeft) quote(first+i);
        });
        ec.getZr().on('globalout',()=>quote(bars.length-1));
      } else if (ec.getWidth()!==w || ec.getHeight()!==h) ec.resize({silent:true});
      const enabled = doc.indicators;
      const subs = Object.keys(panels).filter(k=>enabled[k]);
      const maxSpan = Math.max(1,Math.min(bars.length,5000));
      const range=clamp(span,1,maxSpan);
      offset=clamp(offset,0,bars.length-range);
      first=bars.length-offset-range;
      hiddenLeft=range;
      const rows=bars.slice(first,first+range);
      const space=Math.round(range*(doc.padding??15)/100);
      slots=range+space;
      const right=w<520 ? 54:76;
      step=(w-10-right)/slots;
      const dates=rows.map((b,i)=>secret ? String(first+i+1) : b.time).concat(Array(space).fill(''));
      const grid=[],xAxis=[],yAxis=[],series=[],graphic=[];
      const available=Math.max(60,h-36);
      const subH=Math.min(available*.194,available*.61/Math.max(subs.length,1));
      let top=9;
      const priceH=available-subH*subs.length;
      for(let i=0;i<=subs.length;i++) {
        const height=i ? subH : priceH;
        grid.push({left:10,right,top,height:Math.max(8,height-(i===subs.length?7:15))});
        xAxis.push({gridIndex:i,type:'category',data:dates,boundaryGap:true,axisLine:{lineStyle:{color:line}},
          axisTick:{show:false},axisLabel:{show:i===subs.length,color:muted,fontSize:10,hideOverlap:true,showMinLabel:false,
            formatter:t=>!t || secret ? t : (t.length>10?t.slice(5,16):t)},axisPointer:{label:{show:false}}});
        yAxis.push({gridIndex:i,type:i===0 && doc.logScale?'log':'value',scale:true,position:'right',splitNumber:i?2:5,
          splitLine:{lineStyle:{color:line,opacity:.72}},axisLabel:{color:muted,fontSize:10,formatter:compact,hideOverlap:true}});
        if(i) {
          const name=subs[i-1];
          graphic.push({type:'text',silent:true,left:13,top:top+3,z:6,style:{text:name==='volume'?'成交量':name.toUpperCase(),fill:muted,font:'11px sans-serif'}});
        }
        top+=height;
      }
      axes = grid.map((g,i)=>({top:g.top,panel:subs[i-1]}));
      const add = (part,i=0) => series.push({animation:false,emphasis:{disabled:true},xAxisIndex:i,yAxisIndex:i,...part});
      function signals(direction, dif) {
        const marks=[];
        if (!direction) return marks;
        rows.forEach((bar,i)=>{
          const sign=direction[first+i];
          if (!sign) return;
          const y=dif ? dif[first+i] : (sign>0 ? bar.low : bar.high);
          marks.push({name:sign>0?'金叉':'死叉',coord:[i,y],symbol:'triangle',symbolSize:8,
            symbolRotate:sign>0?0:180,itemStyle:{color:sign>0?up:down},
            label:{show:!dif,position:sign>0?'bottom':'top',formatter:'{b}',color:sign>0?up:down,fontSize:9}});
        });
        return marks;
      }
      const candle={type:'candlestick',name:'K',barMaxWidth:25,large:false,
        data:rows.map((b,i)=>{
          const value=[b.open,b.close,b.low,b.high];
          if (!enabled.impulse) return value;
          const sign=values.impulse[first+i];
          const c=sign>0?up:sign<0?down:'#5b8ff9';
          return {value,itemStyle:{color:c,color0:c,borderColor:c,borderColor0:c}};
        }),itemStyle:{color:up,color0:down,borderColor:up,borderColor0:down}};
      if(enabled.gap) candle.markArea=GapScanner.buildMarkArea(GapScanner.scanGaps(rows),dates);
      if(enabled.patterns) candle.markPoint={symbolSize:5,symbol:'circle',label:{position:'top',formatter:'{b}',fontSize:10,color:muted},
        data:PatternScanner.scanPatterns(rows).slice(-10).map(hit=>({name:hit.name,coord:[hit.idx,rows[hit.idx].high]}))};
      if (values.crossMa) {
        candle.markPoint ||= {data:[]};
        candle.markPoint.data.push(...signals(values.crossMa));
      }
      add(candle);
      const curve=(key,arr,i,j)=>{
        const part={type:'line',name:key.toUpperCase(),symbol:'none',showSymbol:false,
          lineStyle:{width:1.2,color:palette[j%palette.length]},itemStyle:{color:palette[j%palette.length]},data:arr};
        if (key==='macd_dif' && values.crossMacd)
          part.markPoint={data:signals(values.crossMacd,values.macd_dif)};
        add(part,i);
      };
      let j=0;
      for (const key of Object.keys(values)) if (/^(ma\d+|boll_)/.test(key))
        curve(key,values[key].slice(first,first+range),0,j++);
      if (enabled.channel) for (const mult of [-3,-2,-1,1,2,3]) {
        const data=rows.map((_,i)=>{
          const mid=values.ema13[first+i], atr=values.atr14[first+i];
          if (!Number.isFinite(mid) || !Number.isFinite(atr)) return null;
          const v=mid+mult*atr;
          return doc.logScale && v<=0 ? null : v;
        });
        add({name:(mult>0?'+':'')+mult+'ATR',type:'line',data,symbol:'none',showSymbol:false,
          lineStyle:{type:'dashed',width:1,color:muted,opacity:.48+.11*Math.abs(mult)}});
      }
      subs.forEach((key,k)=>panels[key].forEach((field,index)=>{
        if (field==='volume' || field==='macd_hist') {
          add({type:'bar',name:field==='volume'?'成交量':'MACD',barMaxWidth:25,data:rows.map((b,i)=>{
            const volume=field==='volume';
            const v=volume ? b.volume : values[field]?.[first+i];
            return {value:v,itemStyle:{color:(volume?b.close>=b.open:v>=0)?up:down,opacity:.82}};
          })},k+1);
        } else if (values[field]) curve(field,values[field].slice(first,first+range),k+1,index);
      }));
      ec.setOption({animation:false,backgroundColor:panel,grid,xAxis,yAxis,series,graphic,
        tooltip:{trigger:'axis',renderMode:'richText',confine:true,backgroundColor:panel,borderColor:line,
          textStyle:{color:color('text'),fontSize:11},axisPointer:{type:'cross'},formatter:items=>{
            const i=items[0]?.dataIndex;
            if(i==null || !rows[i]) return '';
            const b=rows[i];
            return [dates[i], '开 '+precision(b.open)+'    收 '+precision(b.close),
              '高 '+precision(b.high)+'    低 '+precision(b.low),...items.filter(p=>p.seriesName!=='K')
                .map(p=>p.seriesName+'   '+compact(p.value))].join('\n');
          }},axisPointer:{link:[{xAxisIndex:'all'}]}},{notMerge:true,silent:true});
      quote(bars.length-1);
      onView();
    }
    function set(data, view, target, hide, img, reset) {
      doc=data; secret=hide; period=target; image=img;
      bars=view?.bars || []; values=view?.values || {};
      if(reset) {
        offset=dx=dy=0; zoom=1;
        span=doc.view?.span || Math.min(180,Math.max(40,bars.length));
        offset=doc.view?.offset || 0;
      }
      if (image && ec) {ec.dispose(); ec=null;}
      if (image && !imageCanvas) {
        imageCanvas=document.createElement('canvas');
        imageCanvas.style.cssText='display:block;width:100%;height:100%';
        el.replaceChildren(imageCanvas);
      }
      if (!image && imageCanvas) {imageCanvas.remove(); imageCanvas=null;}
      render();
    }
    function scale(factor) {
      if (!image && !bars.length) return;
      if (!factor) {zoom=1; span=Math.min(5000,bars.length); offset=dx=dy=0;}
      else if(image) zoom=clamp(zoom*factor,.2,10);
      else span=clamp(Math.round(Math.min(span,bars.length)/factor),Math.min(6,bars.length),Math.min(5000,bars.length));
      render();
    }
    let drag=null, distance=0;
    const fingers=new Map();
    const gap=()=>{const [a,b]=fingers.values();return Math.hypot(a.x-b.x,a.y-b.y);};
    stage.addEventListener('wheel',e=>{ e.preventDefault();scale(e.deltaY<0?1.2:.83); },{passive:false});
    stage.addEventListener('pointerdown',e=>{
      if (!image && !bars.length) return;
      fingers.set(e.pointerId,{x:e.clientX,y:e.clientY});
      if(fingers.size===2){distance=gap();drag=null;}
      else drag={x:e.clientX,y:e.clientY,start:offset,dx,dy};
    });
    stage.addEventListener('pointermove',e=>{
      if(!fingers.has(e.pointerId)) return;
      fingers.set(e.pointerId,{x:e.clientX,y:e.clientY});
      if(fingers.size===2){
        const d=gap();if(Math.abs(d-distance)>5){scale(d/(distance||1));distance=d;}
      } else if(drag && e.buttons) {
        if(image){dx=drag.dx+e.clientX-drag.x;dy=drag.dy+e.clientY-drag.y;}
        else offset=drag.start+Math.round((e.clientX-drag.x)/step);
        render();
      }
    });
    for(const ev of ['pointerup','pointercancel','lostpointercapture']) window.addEventListener(ev,e=>{
      fingers.delete(e.pointerId);drag=null;
    },true);
    new ResizeObserver(()=>render()).observe(el);
    function clear() {
      ec?.dispose();
      if (imageCanvas) { imageCanvas.width=imageCanvas.height=0; imageCanvas.remove(); }
      ec=imageCanvas=image=doc=frame=drag=null;
      bars=[]; values={}; axes=[]; fingers.clear();
      readout.textContent='';
    }
    return {set,clear,render,project,unproject,background,scale,getBars:()=>bars,view:()=>({span,offset}),
      follow:()=>{offset=0;},frame:()=>image?frame:null};
  }
  window.ReviewChart={create};
})();
