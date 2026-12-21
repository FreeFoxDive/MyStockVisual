'use strict';
const assert = require('node:assert/strict');
const t = Date.parse('2007-06-14T09:31Z') / 1000;
function sample() {
  const file = Buffer.alloc(12 + 2 * (28+64));
  file.writeInt32LE(-33);
  file.writeUInt32LE(257,4);
  file.writeUInt32LE(2,8);
  for (const [i,code] of ['SZ000001','SH000001'].entries()) {
    const h = 12 + i * 92;
    file.write(code,h);
    file.writeUInt32LE(2,h+24);
    for(let j=0;j<2;j++) {
      const p = h + 28 + 32*j;
      file.writeUInt32LE(t + 86400*j,p);
      [2+i,4,1,3,123,50].forEach((v,k)=>file.writeFloatLE(v,p+4+k*4));
    }
  }
  return new Blob([file]);
}

let messages, parts;
global.self = {postMessage({kind,value}) {
  if (kind === 'part') {
    parts.push(value);
    setImmediate(()=>self.onmessage({data:{kind:'ack'}}));
  } else if (kind !== 'progress') messages.push([kind,value]);
}};
require('../static/js/review-history-worker.js');
async function send(data, kind) {
  messages = [];
  parts = [];
  await self.onmessage({data});
  assert.equal(messages.length,1);
  assert.equal(messages[0][0],kind);
  return messages[0][1];
}
(async () => {
  const file = sample();
  await send({kind:'catalog',files:[file.slice(0,-1)]},'error');
  const catalog = await send({kind:'catalog',files:[file]},'catalog');
  assert.equal(catalog.length,2);
  const opts = {symbol:'000001.SH', start:'2007-06-14',end:'2007-06-14'};
  assert.equal(await send({kind:'extract',...opts},'done'),1);
  assert.equal(parts[0].byteLength,32);
  assert.equal(new DataView(parts[0]).getFloat32(4,true),3);
  const report = await send({kind:'scan',days:['2007-06-14','2007-06-15','2007-06-18']},'report');
  assert.deepEqual(report.missing,['2007-06-18']);
  assert.equal(report.items.length,2);
  assert.equal(report.covered,2);
  assert.deepEqual(report.daily,[['2007-06-14',2,0,1,0],['2007-06-15',2,0,1,0],['2007-06-18',0,0,0,0]]);
  const indexed=await send({kind:'index',file},'index');
  assert.ok(indexed.every(item=>!item.file));
  const fromIndex=await send({kind:'catalog',files:[file],indexes:[indexed]},'catalog');
  assert.deepEqual(fromIndex,catalog);
  assert.equal(await send({kind:'extract',...opts},'done'),1);
  const stale=indexed.map(item=>({...item,offset:indexed[0].offset}));
  await send({kind:'catalog',files:[file],indexes:[stale]},'catalog');
  assert.match(await send({kind:'extract',...opts},'error'),/索引不一致/);
  const cross=Buffer.from(await file.arrayBuffer());
  cross.writeUInt32LE(Date.parse('2008-01-02T09:31Z') / 1000,12+92+28+32);
  await send({kind:'catalog',files:[new Blob([cross])]},'catalog');
  assert.equal(await send({kind:'extract',...opts,end:'2008-01-02'},'done'),2);
  assert.deepEqual(parts.map(x=>x.byteLength),[32,32]);
  const text = '20070614,0931,2,3,1,2,123,1000\n20070614,0932,2,3,1,2,234,2000\n';
  await send({kind:'text',...opts,files:[new Blob([text])],columns:'1,2,3,4,5,6,7,8',cumulative:true},'done');
  assert.deepEqual(JSON.parse(Buffer.from(parts[0]).toString())[1],[t+60,2,3,1,2,111,1000]);
  // Missing volume and amount break only their own differences. Keep the
  // baseline across files and start a new one on the next trading day.
  const files = [
    new Blob(['20070614,0931,2,3,1,2,100,1000\n20070614,0932,2,3,1,2,,1100\n']),
    new Blob(['20070614,0933,2,3,1,2,130,\n20070614,0934,2,3,1,2,135,1200\n' +
      '20070614,0935,2,3,1,2,140,1230\n20070615,0931,2,3,1,2,2,50\n'])
  ];
  const gaps = {kind:'text',...opts,end:'2007-06-15',files,columns:'1,2,3,4,5,6,7,8'};
  const amounts = () => JSON.parse(Buffer.from(parts[0]).toString()).map(row=>row.slice(5));
  await send({...gaps,cumulative:true},'done');
  assert.deepEqual(amounts(),[[100,1000],[null,100],[null,null],[5,null],[5,30],[2,50]]);
  await send({...gaps,cumulative:false},'done');
  assert.deepEqual(amounts(),[[100,1000],[null,1100],[130,null],[135,1200],[140,1230],[2,50]]);
  if (process.argv[2]) {
    const fs = require('node:fs');
    const path = require('node:path');
    const files = await Promise.all(['2007上半年.QM1','2007下半年.QM1'].map(async name => {
      const file = await fs.openAsBlob(path.join(process.argv[2],name));
      file.name = name;
      return file;
    }));
    const days = JSON.parse(fs.readFileSync(0,'utf8'));
    const catalog = await send({kind:'catalog',files},'catalog');
    assert.equal(catalog.length,1644);
    const count = await send({kind:'extract',...opts,end:'2007-06-21'},'done');
    assert.equal(count,1440);
    assert.equal(parts.reduce((sum,p)=>sum+p.byteLength,0),46080);
    const real = await send({kind:'scan',days},'report');
    assert.equal(real.items.filter(x=>x.type==='A 股').length,1516);
    assert.equal(real.rows,80424240);
    assert.equal(real.covered,236);
    assert.deepEqual(real.missing,['2007-04-02','2007-04-03','2007-04-04','2007-04-05','2007-04-06','2007-04-13']);
    console.log('Worker maxRSS (KiB):',process.resourceUsage().maxRSS);
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
