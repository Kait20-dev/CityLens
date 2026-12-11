import {test} from 'node:test';
import assert from 'node:assert/strict';
import {buildSync} from 'esbuild';
const result=buildSync({stdin:{contents:'export * from "./src/timeline/model";export * from "./src/timeline/forecast";',resolveDir:process.cwd()},bundle:true,format:'esm',platform:'node',write:false});
const m=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));
const date='2026-12-11',slots=m.dayWindows(date,30),now=Date.parse(slots[5].end)+300000;
const history=values=>values.map((value,i)=>({...slots[i],sectors:{'cam:zone':{density:value===null?null:value/5,flow:value===null?null:value*100,congestion:value}},cameras:{cam:{density:null,flow:null,congestion:value}}}));
test('forecast fills only remaining Moscow slots, labels estimates and preserves observed data',()=>{
 const observed=history([2,3,4,5,6,7]),before=JSON.stringify(observed),forecast=m.forecastFrames(observed,date,30,now);
 assert.equal(forecast.length,42);assert.equal(forecast[0].start,observed.at(-1).end);assert.equal(forecast.at(-1).end,slots.at(-1).end);
 assert.equal(JSON.stringify(observed),before);assert.ok(observed.every(f=>!f.forecast));
 for(const frame of forecast){assert.equal(frame.forecast,true);const v=frame.sectors['cam:zone'];assert.ok(v.congestion>=0&&v.congestion<=10);assert.ok(v.density>=0&&v.flow>=0);assert.equal(frame.cameras.cam.density,null);}
 assert.ok(forecast[0].sectors['cam:zone'].congestion>7);
 const applied=m.applyFrame([{id:'cam:zone',coordinates:[],name:'zone',density:0,flow:0,congestion:0,timestamp:''}],forecast[0]);assert.equal(applied[0].predicted,true);
});
test('constant history stays constant and declining forecasts never become negative',()=>{
 const flat=m.forecastFrames(history([4,4,4,4,4,4]),date,30,now);assert.ok(flat.every(f=>f.sectors['cam:zone'].congestion===4));
 const down=m.forecastFrames(history([7,6,5,4,3,2]),date,30,now);assert.ok(down.every(f=>f.sectors['cam:zone'].congestion>=0&&f.sectors['cam:zone'].congestion<2));
});
test('no forecasts for insufficient, unavailable, stale or failed latest measurements',()=>{
 assert.deepEqual(m.forecastFrames(history([1,2]),date,30,Date.parse(slots[1].end)),[]);
 assert.deepEqual(m.forecastFrames(history([1,2,3,4,5,null]),date,30,now),[]);
 const failed=history([1,2,3,4,5,6]);failed[5].failed=true;assert.deepEqual(m.forecastFrames(failed,date,30,now),[]);
 assert.deepEqual(m.forecastFrames(history([1,2,3,4,5,6]),date,30,now+3600000),[]);
 assert.deepEqual(m.forecastFrames(history([1,2,3,4,5,6]),date,30,Date.parse(slots[5].end)-1),[]);
});
test('missing zones remain unmeasured instead of acquiring fabricated history',()=>{
 const observed=history([1,2,3,4,5,6]);observed[5].sectors.unknown={density:null,flow:null,congestion:null};
 const forecast=m.forecastFrames(observed,date,30,now);assert.ok(forecast.every(f=>Object.values(f.sectors.unknown).every(v=>v===null)));
});
