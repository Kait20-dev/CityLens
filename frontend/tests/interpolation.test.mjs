import {test} from 'node:test';
import assert from 'node:assert/strict';
import {buildSync} from 'esbuild';
const result=buildSync({stdin:{contents:'export * from "./src/timeline/interpolation";export * from "./src/dashboard/animateSectorLoads";',resolveDir:process.cwd()},bundle:true,format:'esm',platform:'node',write:false});
const m=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));
const frame=value=>({start:'2026-12-11T00:00:00Z',end:'2026-12-11T00:30:00Z',sectors:{a:{density:value,flow:value*100,congestion:value}},cameras:{}});
test('fractional slider produces continuous intermediate loads without changing input frames',()=>{
 const frames=[frame(2),frame(8)],before=JSON.stringify(frames),middle=m.interpolateFrame(frames,.25);
 assert.equal(middle.sectors.a.congestion,3.5);assert.equal(middle.interpolated,true);assert.equal(JSON.stringify(frames),before);assert.equal(m.interpolateFrame(frames,0),frames[0]);assert.equal(m.interpolateFrame(frames,1),frames[1]);
 assert.ok(m.interpolateFrame(frames,.26).sectors.a.congestion>middle.sectors.a.congestion);assert.equal(m.interpolateFrame(frames,2),null);
});
test('missing measurements never turn into zero and transitions touching forecasts stay labelled',()=>{
 const a=frame(2),b=frame(8);b.forecast=true;b.sectors.a.flow=null;
 const mid=m.interpolateFrame([a,b],.5);assert.equal(mid.forecast,true);assert.equal(mid.sectors.a.flow,null);assert.equal(m.interpolateNumber(null,8,.5),null);
 assert.equal(m.interpolateFrame([a,{...b,failed:true}],.5).sectors.a.congestion,null);
});
test('renderer interpolates GPU feature states, supports retargeting and cancellation',()=>{
 const originalRaf=globalThis.requestAnimationFrame,originalCancel=globalThis.cancelAnimationFrame;
 const queue=new Map();let sequence=0;globalThis.requestAnimationFrame=cb=>{queue.set(++sequence,cb);return sequence;};globalThis.cancelAnimationFrame=id=>queue.delete(id);
 try{
 const states=[],current=new Map([['0',0]]),map={setFeatureState:(feature,state)=>states.push({feature,state})};
 const started=performance.now(),stop=m.animateSectorLoads(map,current,new Map([['0',10]]),1000);
 const entry=[...queue][0];queue.delete(entry[0]);entry[1](started+500);
 assert.ok(current.get('0')>0&&current.get('0')<10);assert.ok(states.every(s=>s.feature.source==='sectors'&&s.feature.id===0));const intermediate=current.get('0');stop();assert.equal(queue.size,0);
 const stopNext=m.animateSectorLoads(map,current,new Map([['0',2]]),1000);assert.equal(current.get('0'),intermediate);stopNext();assert.equal(queue.size,0);
 const stopInstant=m.animateSectorLoads(map,current,new Map([['0',null]]),0);assert.equal(current.get('0'),null);assert.equal(states.at(-1).state.known,false);stopInstant();
 }finally{globalThis.requestAnimationFrame=originalRaf;globalThis.cancelAnimationFrame=originalCancel;}
});
