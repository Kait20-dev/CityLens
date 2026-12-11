import {test} from 'node:test';
import assert from 'node:assert/strict';
import {buildSync} from 'esbuild';
const result=buildSync({stdin:{contents:'export * from "./src/timeline/model";export * from "./src/timeline/clock";export * from "./src/dashboard/cameraCatalog";',resolveDir:process.cwd()},bundle:true,format:'esm',platform:'node',write:false});
const m=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));
test('Moscow day has full 00–00 axis while requests exclude unfinished and future intervals',()=>{
 const full=m.dayWindows('2026-12-11',30),available=m.frameWindows('2026-12-11',30,Date.parse('2026-12-11T07:25:00Z'));
 assert.equal(full.length,48);assert.equal(available.length,20);
 assert.equal(full[0].start,'2026-12-10T21:00:00.000Z');assert.equal(full.at(-1).end,'2026-12-11T21:00:00.000Z');
 assert.equal(m.timeLabel(full[0].start),'00:00');assert.equal(m.timeLabel(full.at(-1).end),'00:00');
 assert.equal(available.at(-1).end,'2026-12-11T07:00:00.000Z');assert.deepEqual(m.dayWindows('2026-02-31',30),[]);
 assert.deepEqual(m.frameWindows('2026-12-12',30,Date.parse('2026-12-11T07:25:00Z')),[]);
});
test('network time determines Moscow date without trusting the laptop wall clock',()=>{
 const original=Date.now;Date.now=()=>Date.parse('2040-01-01T00:00:00Z');
 try{
 const primary=m.parseNetworkTime({timeZone:'Europe/Moscow',dateTime:'2026-12-11T00:05:00.1234567'});
 assert.equal(new Date(primary).toISOString(),'2026-12-10T21:05:00.123Z');assert.equal(m.moscowDate(primary),'2026-12-11');
 assert.equal(m.parseNetworkTime({timezone:'Europe/Moscow',utc_datetime:'2026-12-10T21:05:00.123Z'}),primary);
 assert.throws(()=>m.parseNetworkTime({timeZone:'Europe/Berlin',dateTime:'2026-12-11T00:05:00'}));
 assert.throws(()=>m.parseNetworkTime({timeZone:'Europe/Moscow',dateTime:'not-a-time'}));
 }finally{Date.now=original;}
});
test('ID search supports source IDs and stable CODD IDs without fabricating camera measurements',()=>{
 const c=m.publicCamera(6969,37.625965,55.75246),other=m.publicCamera(7989,37.6,55.7);
 assert.deepEqual(m.searchCameraIds([c,other],'  codd-6969 '),[c]);assert.deepEqual(m.searchCameraIds([c,other],'6969'),[c]);assert.deepEqual(m.searchCameraIds([c,other],'999999'),[]);
 assert.equal(c.id,'CODD-6969');assert.equal(c.people,null);assert.equal(c.zone,null);assert.equal(c.streamUrl,null);assert.equal(c.status,'unknown');assert.equal(m.normalizeCameraId('к-01'),'K-01');
});
