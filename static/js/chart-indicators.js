/* 看盘与复盘共用的自定义均线、布林带和历史指标计算。 */
(function (root) {
  'use strict';

  function sma(values, n) {
    const out = new Array(values.length).fill(null);
    let sum = 0, count = 0, same = 0, added = 0, removed = 0;
    for (let i = 0; i < values.length; i++) {
      // 与 pandas rolling.mean 一样，分别补偿出窗、入窗的舍入误差。
      if (i >= n && Number.isFinite(values[i - n])) {
        const delta = -values[i-n]-removed, next = sum+delta;
        removed = (next-sum)-delta;
        sum = next; count--;
      }
      if (Number.isFinite(values[i])) {
        const delta = values[i]-added, next = sum+delta;
        added = (next-sum)-delta;
        sum = next; count++;
      }
      same = i && values[i]===values[i-1] ? same+1 : 1;
      if (count === n) out[i] = same>=n ? values[i] : sum/n;
    }
    return out;
  }

  function boll(values, n, k) {
    const mid = sma(values, n);
    const up = new Array(values.length).fill(null);
    const low = new Array(values.length).fill(null);
    for (let i = n - 1; i < values.length; i++) {
      if (mid[i] == null || n < 2) continue;
      let acc = 0;
      for (let j = i - n + 1; j <= i; j++) {
        const d = values[j] - mid[i];
        acc += d * d;
      }
      const std = Math.sqrt(acc / (n - 1)); // indicators.boll 使用样本标准差
      up[i] = mid[i] + k * std;
      low[i] = mid[i] - k * std;
    }
    return {mid, up, low};
  }

  const isCustomMa = ns => ns.length!==3 || ns[0]!==5 || ns[1]!==10 || ns[2]!==20;
  const isCustomBoll = p => !!p && (p.n!==20 || p.k!==2);

  // 看盘和复盘共用同一段预热收盘价，不把它们当成有成交量的 K 线。
  function priceWindow(bars, seed) {
    let closes;
    const get = () => closes ||= (seed || []).concat(bars.map(b=>b.close));
    const trim = values => seed?.length ? values.slice(seed.length) : values;
    return {
      ma: n => trim(sma(get(), n)),
      boll: ({n,k}) => {
        const {mid,up,low} = boll(get(), n, k);
        return {mid:trim(mid),up:trim(up),low:trim(low)};
      },
    };
  }

  function shiftObv(bars, oldObv, newObv) {
    if (!Number.isFinite(oldObv) || !Number.isFinite(newObv)) return;
    const shift = oldObv - newObv;
    for (const bar of bars) {
      if (Number.isFinite(bar.obv)) bar.obv += shift;
      if (Number.isFinite(bar.maobv)) bar.maobv += shift;
    }
  }

  const defaults = {ma:true, volume:true, boll:true, macd:true, impulse:true, kdj:true,
    rsi:true, atr:true, atr20:true, dmi:true, cci:true, obv:true, bias:true, wr:true};

  // 与 indicators.compute_all_indicators 对照测试。整段一次递推，不在分页处重置 EMA、RSI 和 OBV。
  function calculate(bars, period, opts = defaults, params, bollParams, warmupCloses) {
    const values = {};
    const slowPeriod = period === '1w' || period === '1M';
    const fast = params?.fast || (slowPeriod ? 6 : 12);
    const slow = params?.slow || (slowPeriod ? 13 : 26);
    const signal = params?.signal || (slowPeriod ? 5 : 9);
    let f = bars[0]?.close, s = f, dea = 0, obv = 0, K = 50, D = 50, hasK = false, ema13 = f;
    const gains = {}, losses = {};
    const ema = (prev,v,n) => prev === v ? prev : (1-2/(n+1))*prev + 2/(n+1)*v;
    const push = (key,val,i) => { (values[key] ||= [])[i] = val; };
    const tp = opts.cci && bars.map(b => (b.high+b.low+b.close)/3);
    const tpAvg = tp && sma(tp,14);
    const tr = [], plus = [], minus = [];
    bars.forEach((b,i) => {
      const c = b.close, prev = bars[i-1] || b, delta = c-prev.close;
      if (opts.impulse || opts.channel) {
        ema13 = ema(ema13,c,13);
        push('ema13',ema13,i);
      }
      if (opts.macd || opts.impulse) {
        f = ema(f,c,fast); s = ema(s,c,slow); dea = ema(dea,f-s,signal);
        push('macd_dif',f-s,i); push('macd_dea',dea,i); push('macd_hist',2*(f-s-dea),i);
      }
      if (opts.rsi) for (const n of [6,12,24]) {
        // Wilder 的初值取前 n 个涨跌差的简单平均。
        const up = Math.max(delta,0), down = Math.max(-delta,0);
        if (i<=n) {
          gains[n] = (gains[n] || 0) + up;
          losses[n] = (losses[n] || 0) + down;
          if (i===n) {gains[n]/=n; losses[n]/=n;}
        } else {
          gains[n] = (gains[n]*(n-1)+up)/n;
          losses[n] = (losses[n]*(n-1)+down)/n;
        }
        push('rsi'+n,i<n ? null : 100*gains[n]/(gains[n]+losses[n] || 1),i);
      }
      if (opts.obv) {
        obv += Math.sign(delta)*(b.volume || 0);
        push('obv',b.volume == null ? null : obv,i);
      }
      for (const n of [9,14]) {
        if (n===9 ? !opts.kdj : !opts.wr) continue;
        let high = -Infinity, low = Infinity;
        if (i>=n-1) for (let j=i-n+1;j<=i;j++) {
          high=Math.max(high,bars[j].high); low=Math.min(low,bars[j].low);
        }
        if (n===9) {
          if (high-low>=1e-8) {
            const rsv = 100*(c-low)/(high-low);
            K = (2*K+rsv)/3; D = (2*D+K)/3; hasK = true;
          }
          push('kdj_k',hasK?K:null,i); push('kdj_d',hasK?D:null,i); push('kdj_j',hasK?3*K-2*D:null,i);
        } else push('wr14', high>low ? 100*(high-c)/(high-low) : null,i);
      }
      if (opts.atr || opts.dmi || opts.channel) {
        tr.push(Math.max(b.high-b.low,Math.abs(b.high-prev.close),Math.abs(b.low-prev.close)));
        if (opts.dmi) {
          const up = b.high-prev.high, down = prev.low-b.low;
          plus.push(up>0 && up>down ? up : 0);
          minus.push(down>0 && down>up ? down : 0);
        }
      }
      if (opts.cci) {
        let mad=0;
        if (i>=13) {
          // indicators.cci 的偏差分母使用 NumPy 窗口均值，分子使用滚动均值。
          // 按相同次序归约，避免连续平价时把零偏差放大成 ±66.67。
          const a=i-13;
          let sum=((tp[a]+tp[a+1])+(tp[a+2]+tp[a+3]))+((tp[a+4]+tp[a+5])+(tp[a+6]+tp[a+7]));
          for (let j=a+8;j<=i;j++) sum+=tp[j];
          const mean=sum/14;
          for (let j=a;j<=i;j++) mad+=Math.abs(tp[j]-mean);
        }
        push('cci14',mad ? (tp[i]-tpAvg[i])*14/(.015*mad) : null,i);
      }
    });
    if (opts.obv) values.maobv = sma(values.obv,30);
    if (tr.length) {
      values.atr14 = sma(tr,14);
      if (opts.atr20) values.atr20 = sma(tr,20);
    }
    if (opts.dmi) {
      const di = moves => sma(moves,14).map((v,i) => values.atr14[i] ? 100*v/values.atr14[i] : null);
      const p = values.dmi_pdi = di(plus), m = values.dmi_mdi = di(minus);
      const dx = p.map((x,i)=> x+m[i]>0 ? 100*Math.abs(x-m[i])/(x+m[i]) : null);
      values.dmi_adx = sma(dx,6);
    }
    if (opts.ma || opts.bias || opts.boll) {
      const close = bars.map(b=>b.close);
      if (opts.ma) for (const n of [5,10,20]) values['ma'+n] = sma(close,n);
      if (opts.bias) for (const n of [6,12,24]) {
        values['bias'+n] = sma(close,n).map((x,i) => x ? (close[i]-x)/x*100 : null);
      }
      if (opts.boll) {
        const bands = isCustomBoll(bollParams) ? priceWindow(bars,warmupCloses).boll(bollParams) : boll(close,20,2);
        for (const key of ['mid','up','low']) values['boll_'+key] = bands[key];
      }
    }
    if (opts.volume && opts.volumeMa !== false) {
      const volume = bars.map(b=>b.volume);
      for (const n of [5,10,20]) values['vol_ma'+n] = sma(volume,n);
    }
    if (opts.impulse) {
      const e=values.ema13, h=values.macd_hist;
      values.impulse = bars.map((b,i)=> !i ? 0 :
        e[i]>e[i-1] && h[i]>h[i-1] ? 1 : e[i]<e[i-1] && h[i]<h[i-1] ? -1 : 0);
    }
    return values;
  }

  function rebuild(data, startIndex) {
    const seed = data.history_warmup.map(([open,high,low,close,volume])=>({open,high,low,close,volume}));
    const values = calculate(seed.concat(data.klines), data.period, defaults, data.macd_params);
    const keys = Object.keys(values);
    // 一次建立所有属性，再原位写入数值。逐根动态扩展三十多个字段会大幅增加长窗口的内存。
    const layout = Object.fromEntries(keys.map(k=>[k,null]));
    // 复用已显示的前缀时，OBV 的累计起点可能早于本次窗口。
    let shift = 0;
    for (let i=startIndex-1; i>=0; i--) {
      const saved = data.klines[i].obv, computed = values.obv[i+seed.length];
      if (Number.isFinite(saved) && Number.isFinite(computed)) { shift = saved-computed; break; }
    }
    data.klines = data.klines.map((bar,i)=>{
      if (i<startIndex) return bar;
      const updated = {...layout,...bar};
      for (const k of keys) updated[k] = values[k][i+seed.length];
      if (shift) shiftObv([updated],shift,0);
      return updated;
    });
  }

  // 只接收服务端返回的接缝，价格不随翻页请求发回。容差与 _history_close_matches 一致。
  function checkSeam(page, anchor, previous) {
    const prior = !!page.anchor_row && previous;
    const date = prior ? page.previous_time : page.anchor_time;
    const close = prior ? page.previous_close : page.anchor_close;
    const local = prior || anchor;
    if (date !== (local.date || local.time) || !Number.isFinite(close) || !Number.isFinite(local.close)
        || Math.abs(close-local.close) > .0005 + .000001*Math.abs(local.close)) {
      throw Error('补页行情与当前图表无法对齐，请刷新后重试');
    }
  }

  const api = {sma, boll, priceWindow, isCustomMa, isCustomBoll, calculate, rebuild, shiftObv, checkSeam};
  if (typeof module !== 'undefined') module.exports = api;
  else root.ChartIndicators = api;
})(globalThis);
