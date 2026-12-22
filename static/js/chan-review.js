/* 复盘仅分析已揭示的原始 K 线和它们的历史预热区。 */
(function(root) {
  'use strict';
  function build(doc, visible, period, regions=[]) {
    const mode=doc.chanMode || (doc.chanLines?.length?'source':'off');
    const native=period===doc.period;
    if (mode==='off' || !visible.length || (mode==='source' && !native)) return [];
    const past=native?(doc.warmup||[]):ReviewReplay.resample(doc.warmup||[],doc,period)
      .filter(b=>b.time<visible[0].time);
    const source=past.concat(visible);
    const cols=ChartIndicators.calculate(source,period,{macd:true},native?doc.macdParams:null,
      doc.bollParams,native?doc.warmupCloses:null);
    const original=native && ['chart','snapshot'].includes(doc.source);
    const bars=source.map((b,i)=>{
      const get=key=>b.macd_pending?null:original && Object.hasOwn(b,key)?b[key]:cols[key][i];
      // 已出现下一桶时，之前的合成桶若仍未满就是缺数，不能与新尾桶一起当作预判。
      const incomplete=b.incomplete || (!native && b.partial && i<source.length-1);
      return {date:b.time,through:b.through,low:b.low,high:b.high,partial:b.partial,incomplete,
        macd_pending:b.macd_pending,macd_hist:get('macd_hist'),macd_dif:get('macd_dif')};
    });
    const lines=mode==='source'?(doc.chanLines||[]):[{start:visible[0].time,rule:mode}];
    // progress 按原始行情计数，复盘图横轴按显示周期计数。即使编辑的是过去的框，
    // 也要等编辑时的那根行情揭示后才能据此更改参照。时间轴不能截到冻结线的终点。
    function pivotAt(rect,rows,config) {
      const index=rect.progress-1;
      const stamped=Number.isInteger(index) && index>=0;
      // 整个预测区都可以在同一根柱上画出。游标走进框内时，不能拿新末柱重定证据时间。
      let i=rect.anchorAt ?? (stamped ? 0 : Math.ceil(rect.right));
      if (i<0 || i>=visible.length) return null;
      let time;
      if (stamped) {
        if (native) {
          if (index>=visible.length) return null;
          i=Math.max(i,index);
          // 续播会用正式柱替换原稿末柱，原稿上的框仍然是在截取时就已可见。
          if (doc.finalBar && i===doc.bars.length-1) {
            const original=doc.bars[i];
            time=original.through || original.time;
          }
        } else {
          // 合成柱序号由实际分桶决定。确认该步已经揭示后才读原稿的落笔时间。
          const bucket=ReviewReplay.bucketIndex(visible,index);
          if (bucket<0) return null;
          if (bucket>=i) {
            const raw=index<doc.bars.length ? doc.bars[index] : doc.future?.[index-doc.bars.length];
            i=bucket;
            time=raw?.through || raw?.time;
          }
        }
      }
      const at=past.length+i;
      // 右锚点落在冻结时尚未收盘的槽上，沿用该线当时的证据。后来才编辑的框按编辑进度计时。
      if (native && rect.sourcePivot && i===rect.anchorAt) {
        if (config.until && rows[at]?.through) time=rows[at].through;
        else if (!config.until && mode==='source' && rect.pivotThrough) time=rect.pivotThrough;
      }
      return {at,time:time || bars[at]?.through || bars[at]?.date};
    }
    const views=[];
    const slot=t=>ChanLines.slot(t,period);
    for (const config of lines) {
      const until=config.until && slot(config.until);
      const end=until?bars.findLastIndex(b=>slot(b.date)<=until):bars.length-1;
      if (end<past.length || slot(config.start)>slot(bars[end].date)) continue;
      let rows=end===bars.length-1?bars:bars.slice(0,end+1);
      // 不让后补行情改变旧线，也不改写与其它折线共享的原始行。
      const missing=config.frozenGaps ? ChanLines.missingRanges(config.frozenGaps,rows,period) : config.missingRanges;
      if (missing?.length) {
        rows=rows.slice();
        for (const [a,b] of missing) {
          if (a>end) break;
          if (a===b) rows[a]={...rows[a],gapBefore:true};
          for (let i=a;i<b && i<=end;i++) rows[i]={...rows[i],incomplete:true};
        }
      }
      // 冻结时仍未完成的柱不能用后来收盘的状态确认。只标记已揭示的交集，
      // 避免在回退或未包含分钟预判柱的稿件中把前一根已完成柱降为候选。
      if (config.partialFrom) {
        const from=slot(config.partialFrom);
        if (slot(rows[end].date)>=from) {
          rows=rows.slice();
          // 旧包仅保存带实际截止时间的分钟柱。周月柱换标后仍按所属周期匹配。
          const savedBars=config.frozenBars || config.frozenMinutes;
          const frozen=new Map(savedBars?.map(row=>[slot(row[0]),row]));
          for (let i=end;i>=0 && slot(rows[i].date)>=from;i--) {
            const row=rows[i]={...rows[i],partial:true};
            const saved=frozen.get(slot(row.date));
            if (saved) {
              const [date,high,low,macd_hist,macd_dif,through]=saved;
              Object.assign(row,{date,high,low,macd_hist,macd_dif,through,macd_pending:false});
            }
          }
          // 冻结时指标尚未到达。即使截取时已经同步，也不补写旧线或影响同图跟踪线。
          if (config.macdPending && slot(rows[end].date)===until)
            Object.assign(rows[end],{macd_pending:true,macd_hist:null,macd_dif:null});
        }
      }
      const v=ChanLines.view(ChanLines.settings(config),rows,period,rows.at(-1).partial,false,doc);
      if (v) {
        v.map=i=>i-past.length;
        v.pivotAt=rect=>pivotAt(rect,rows,config);
        v.frozen=!!config.until;
        ChanLines.applyPivots(v,regions);
        views.push(v);
      }
    }
    return views;
  }
  function draw(canvas,views,ec,grid,subs,first,step,w,h,colors,selection) {
    if (selection) selection.hits=[];
    canvas.hidden=!views.length;
    if (canvas.hidden) return;
    const scale=Math.min(3,devicePixelRatio||1);
    canvas.width=Math.round(w*scale);canvas.height=Math.round(h*scale);
    const c=canvas.getContext('2d');
    c.scale(scale,scale);
    const main=grid[0],ma=subs.indexOf('macd')+1;
    const P={grid:{left:main.left,right:w-main.right,top:main.top,bottom:main.top+main.height},
      x:i=>main.left+(i-first+.5)*step,y:p=>ec.convertToPixel({yAxisIndex:0},p)};
    const macd=ma?{top:grid[ma].top,bottom:grid[ma].top+grid[ma].height,y:v=>ec.convertToPixel({yAxisIndex:ma},v)}:null;
    if (selection) selection.grid=P.grid;
    const occupied=[];
    for (const v of views) {
      const hits=selection && macd && v.line.show.signals ? [] : null;
      const focus=selection?.focus?.view===v ? selection.focus : null;
      ChanOverlay.paint(c,P,v,{...colors,macd,occupied,hits,focus});
      if (!hits) continue;
      // 多条来源线可能没有 id 或复用相同笔号，临时命中只关联本帧的视图。
      for (const hit of hits) {
        if ((hit.kind==='signal' && hit.item.unit==='pen') ||
            (hit.kind==='pen' && v.result.comparisons[hit.item.number-1]?.reference)) {
          hit.view=v;
          selection.hits.push(hit);
        }
      }
    }
  }
  root.ChanReview={build,draw};
})(globalThis);
