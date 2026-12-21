// 看盘、分时与逐根复盘共用读数。格式化只作用于文本，不改变图线或分析输入。
(function (root, create) {
  if (typeof module === 'object' && module.exports) module.exports = create();
  else root.BarReadouts = create();
})(globalThis, function () {
  'use strict';
  const labels = {
    macd_dif:'DIF', macd_dea:'DEA', macd_hist:'柱', kdj_k:'K', kdj_d:'D', kdj_j:'J',
    dmi_pdi:'+DI', dmi_mdi:'-DI', dmi_adx:'ADX', boll_up:'BOLL上', boll_mid:'BOLL中', boll_low:'BOLL下',
    volume:'成交量', amount:'成交额', premium:'溢价率',
  };
  function label(key) {
    return labels[key] || key.toUpperCase().replace(/^VOL_MA/, 'VOL MA');
  }
  function num(v, digits, unit = '') {
    if (!Number.isFinite(v)) return '—';
    const rounded = v.toFixed(digits);
    const text = Number(rounded) === 0 ? (0).toFixed(digits) : rounded;
    return text.replace(/^(-?\d+)/, s => s.replace(/\B(?=(\d{3})+(?!\d))/g, ',')) + unit;
  }
  function price(v) {
    return num(v, 3).replace(/0$/, '');
  }
  function compact(v) {
    if (!Number.isFinite(v)) return '—';
    const units = ['', '万', '亿', '万亿'];
    // 按将要显示的两位小数进位，避免出现「10,000万」。
    let i = 0;
    while (i < units.length - 1 && Number(Math.abs(v).toFixed(2)) >= 1e4) {
      i++;
      v /= 1e4;
    }
    return num(v, 2).replace(/\.?0+$/, '') + units[i];
  }
  function macd(v, peer) {
    if (!Number.isFinite(v)) return '—';
    // 信号线交叉和柱的正负不能被三位小数抹掉。只有确有需要时才增加小数位。
    const differs = Number.isFinite(peer) && v !== peer;
    let digits = 3;
    if (differs && num(v, digits) === num(peer, digits)) {
      while (digits <= 9 && num(v, digits) === num(peer, digits)) digits++;
      if (digits <= 8) digits++; // 保留一位额外精度，避免两数只差一个末位。
    }
    if (v && Math.abs(v) < 0.0005) digits = Math.max(digits, 1 - Math.floor(Math.log10(Math.abs(v))));
    return digits > 9 ? String(v) : num(v, digits);
  }
  function change(v, prev) {
    if (!Number.isFinite(v) || !Number.isFinite(prev) || prev <= 0) return '';
    const pct = (v - prev) / prev * 100;
    return (pct >= 0.005 ? '+' : '') + num(pct, 2, '%');
  }
  function value(key, v, peer) {
    if (!Number.isFinite(v)) return '—';
    if (key.startsWith('macd_')) return macd(v, peer);
    if (/^(amount|volume|vol_ma\d+|obv|maobv)$/.test(key)) return compact(v);
    if (/^(bias\d+|premium)$/.test(key)) return (key === 'premium' && v >= 0.005 ? '+' : '') + num(v, 2, '%');
    if (/^(rsi|cci|dmi)/.test(key)) return num(v, 1);
    if (/^(kdj_|wr)/.test(key)) return num(v, 2);
    if (/^atr/.test(key)) return num(v, 3);
    return price(v);
  }
  function period(key) {
    return ({ '1d':'日线', '1w':'周线', '1M':'月线', intraday:'分时' })[key]
      || (/^\d+m$/.test(key) ? key.slice(0, -1) + '分钟' : '');
  }
  return { label, num, price, compact, macd, change, value, period };
});
