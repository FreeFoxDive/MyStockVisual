/* 看盘、区间复盘和盲练共享 MACD 统计。只读取调用方给出的可见 K 线，绝不修改原始圈。 */
(function (root) {
  'use strict';
  const node=typeof module!=='undefined';
  const drawings=node ? require('./drawings.js') : root.Drawings;
  const DrawingStore=node ? require('./drawing-store.js') : root.DrawingStore;
  const replay=node ? require('./review-replay.js') : root.ReviewReplay;
  const Store=DrawingStore && class extends DrawingStore {
    constructor(symbol,period,user_id,changed) {
      super(symbol,period,user_id,changed,{url:'/api/macd-ellipses',key:'items',label:'MACD 椭圆'});
    }
  };
  const colors=['red','green'];
  const empty={red:'无红柱',green:'无绿柱'};
  const slot=(stamp,period)=>drawings.periodBucket(stamp,period) ?? stamp;

  function indexOf(bars,stamp,period) {
    if (!stamp) return -1;
    const wanted=slot(stamp,period);
    let lo=0,hi=bars.length-1;
    while (lo<=hi) {
      const mid=(lo+hi)>>>1, bar=bars[mid];
      const key=slot(bar.date || bar.time,period);
      if (key===wanted) return mid;
      if (key<wanted) lo=mid+1;
      else hi=mid-1;
    }
    return -1;
  }

  // 椭圆和笔的完整柱群都显示六位有效数字。区间与完整性由各自的调用方决定。
  const formatArea=v=>v==null?'—':Number(v.toPrecision(6)).toString();
  function sumSide(bars,first,last,sign) {
    let count=0, sum=0, drift=0, micros=0;
    for (let i=first;i<=last;i++) {
      const h=bars[i].macd_hist;
      if (!Number.isFinite(h) || sign*h<=0) continue;
      // 压缩行情常用六位小数。仅在每根柱值都能无损转成整数时按整数累加，
      // 使 0.1 + 0.2 等于 0.3。更高精度的副图原值始终走补偿求和。
      const value=sign*h;
      if (Number.isSafeInteger(micros)) {
        const units=Math.round(value*1e6);
        micros=units/1e6===value ? micros+units : NaN;
      }
      const next=value-drift, added=sum+next;
      drift=(added-sum)-next;
      sum=added;
      count++;
    }
    if (Number.isSafeInteger(micros)) sum=micros/1e6;
    return {sum,count};
  }

  function measure(bars,first,last,color,problem) {
    const {sum,count}=sumSide(bars,first,last,color==='red'?1:-1);
    const reason=problem || (!count ? empty[color] : !Number.isFinite(sum) ? '数据不足' : '');
    return {area:reason?null:sum, count, refId:null, refArea:null, change:null,
      status:'none', reason, options:[]};
  }

  function waveStart(bars,index) {
    const h=bars[index]?.macd_hist;
    if (!Number.isFinite(h) || !h) return -1;
    const sign=Math.sign(h);
    while (index>0 && Math.sign(bars[index-1].macd_hist)===sign) index--;
    return index;
  }

  // 锚点已载入也可能只看到了波段的后半段，直到出现左分界才停止补页。
  function historyTarget(items,bars,period,segment) {
    if (!bars.length) return;
    const left=slot(bars[0].date||bars[0].time,period);
    for (const item of items) {
      if (!segment && slot(item.start,period)<left) return item.start;
      if (item.mode==='wave' && waveStart(bars,indexOf(bars,item.start,period))===0) return item.start;
    }
  }

  function locate(item,bars,{period,pending,forming,hasMore},gap) {
    const wave=item.mode==='wave', tail=bars.length-1;
    let first=indexOf(bars,item.start,period);
    let last=wave?first:indexOf(bars,item.end,period), color=item.color;
    if (first<0 || last<0) return null;
    if (last<first) [first,last]=[last,first];
    const start=wave ? waveStart(bars,first) : -1;
    if (start>=0) {
      const sign=Math.sign(bars[start].macd_hist);
      color=sign>0?'red':'green';
      first=start;
      while (last<tail && Math.sign(bars[last+1].macd_hist)===sign) last++;
    }
    // 连续段必须等第一根零柱或反色柱收盘。相邻的缺数不代表有效分界。
    const until=wave ? last+1 : last;
    const open=until>tail || (until===tail && (forming || bars[tail].partial));
    const from=wave?Math.max(0,first-1):first;
    let missing=!!hasMore && start===0;
    for (let i=from; i<=Math.min(until,tail) && !missing; i++) {
      const b=bars[i];
      if (!Number.isFinite(b.macd_hist) || b.incomplete || (b.partial && i<tail) ||
          (i>from && gap?.(bars[i-1],b))) missing=true;
    }
    const view={item,first,last};
    if (wave && missing) view.incompleteWave=true;
    const problem=pending && until>=tail ? '待更新' : missing ? '数据不足' : '';
    for (const k of item.mode==='both'?colors:[color]) view[k]=measure(bars,first,last,k,problem);
    return {view,open};
  }

  function compare({view,open,start},color,ordered) {
    const stat=view[color], manual=view.item.refs?.[color];
    let ref;
    for (const prior of ordered) {
      if (prior.end>=start || prior.item.adjust!==view.item.adjust) continue;
      if (prior.view) {
        const other=prior.view[color];
        if (!other || other.reason===empty[color]) continue;
        stat.options.push(prior.item.id);
      } else if (prior.item.mode!=='both' && prior.item.color!==color) continue;
      // 锚点缺数的圈保留原比较顺位，但不生成可点击的假位置。
      if (!ref && (!manual || prior.item.id===manual)) ref=prior;
    }
    if (!ref) {
      stat.reason ||= manual==='@missing'?'参照未截入':manual?'参照失效':'无参照';
      return;
    }
    stat.refId=ref.item.id;
    stat.refArea=ref.view?.[color].area ?? null;
    if (stat.area==null) return;
    if (stat.refArea==null) {
      stat.reason='参照数据不足';
      return;
    }
    const diff=stat.area-stat.refArea;
    stat.change=Number((diff/stat.refArea*100).toPrecision(12));
    if (diff<0) stat.status=open?'candidate':'confirmed';
  }

  function analyze(items,bars,options={}) {
    if (!bars.length) return [];
    const entries=[],ordered=[];
    const {period}=options;
    const keyAt=i=>slot(bars[i].date || bars[i].time,period);
    const left=keyAt(0),right=keyAt(bars.length-1);
    const gap=replay.minuteGap(period,options.calendar||options);
    for (const item of items) {
      if (options.adjust && item.adjust!==options.adjust) continue;
      const located=locate(item,bars,options,gap), view=located?.view;
      // 用同一时间口径排列已定位和缺锚点的圈。连续段优先采用本帧展开出的真实范围。
      // 只保留当前已揭示区间内的参照，不用尚未回放到的终点。
      const start=view ? keyAt(view.first) : slot(item.start,period);
      const end=view ? keyAt(view.last) : item.mode==='wave' ? start : slot(item.end,period);
      if (end<left || end>right) continue;
      const entry={item,start,end,...located};
      ordered.push(entry);
      if (view) entries.push(entry);
    }
    // 参照按实际终点从近到远排列。同终点取更晚的起点，完全同区间则以 ID 稳定裁决。
    const cmp=(a,b)=>a===b?0:a<b?-1:1;
    ordered.sort((a,b)=>cmp(b.end,a.end) || cmp(b.start,a.start) || cmp(a.item.id,b.item.id));
    for (const entry of entries)
      for (const color of colors) if (entry.view[color]) compare(entry,color,ordered);
    return entries.map(e=>e.view);
  }
  const api={slot,indexOf,analyze,historyTarget,sumSide,formatArea,Store};
  if (node) module.exports=api;
  else root.MacdEllipses=api;
})(globalThis);
