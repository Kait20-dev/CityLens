import {test} from 'node:test';
import assert from 'node:assert/strict';
import {buildSync} from 'esbuild';
const result=buildSync({stdin:{contents:'export * from "./src/timeline/model"; export * from "./src/timeline/source"; export * from "./src/timeline/demo";',resolveDir:process.cwd(),loader:'ts'},bundle:true,format:'esm',platform:'node',write:false,define:{'import.meta.env':'{}'}});
const t=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));
const originalFetch=globalThis.fetch;
const DATE='2026-12-09', PAST=Date.parse('2026-12-11T00:00:00Z');
const sectors=[{id:'cam-1:zone-a',name:'A',coordinates:[[[37.6,55.7],[37.7,55.7],[37.7,55.8],[37.6,55.7]]],density:1,flow:100,congestion:5,timestamp:'2026-12-09T00:00:00Z'},{id:'cam-2:zone-b',name:'B',coordinates:[[[37.6,55.7],[37.7,55.7],[37.7,55.8],[37.6,55.7]]],density:null,flow:null,congestion:null,timestamp:'2026-12-09T00:00:00Z'}];
const request={date:DATE,stepMinutes:60,sectors,cameraIds:['cam-1','cam-2','cam-3'],nowMs:PAST};
const json=body=>new Response(JSON.stringify(body),{status:200,headers:{'Content-Type':'application/json'}});
const analytics=(score,quality='valid')=>({occupancy_score:score,density_per_m2:score/10,flow_per_min:score*20,data_quality:quality});
async function withFetch(handler,run){const calls=[];globalThis.fetch=async input=>{const url=new URL(String(input),'http://localhost');calls.push(url.pathname);return handler(url);};try{return await run(calls);}finally{globalThis.fetch=originalFetch;}}

test('frame windows cover only complete intervals of the selected Moscow day',()=>{
 const day=t.frameWindows(DATE,30,PAST);
 assert.equal(day.length,48);
 assert.equal(day[0].start,'2026-12-08T21:00:00.000Z');
 assert.equal(day.at(-1).end,'2026-12-09T21:00:00.000Z');
 for(let i=1;i<day.length;i++)assert.equal(day[i].start,day[i-1].end);
 const today=t.frameWindows(DATE,15,Date.parse('2026-12-09T07:07:00Z'));
 assert.equal(today.length,40);assert.equal(today.at(-1).end,'2026-12-09T07:00:00.000Z');
 assert.deepEqual(t.frameWindows('2026-12-12',30,PAST),[]);
 assert.deepEqual(t.frameWindows('not-a-date',30,PAST),[]);
});
test('missing measurements stay null instead of becoming zero',()=>{
 assert.equal(t.metricScore('congestion',{density:null,flow:null,congestion:null}),null);
 assert.equal(t.metricScore('density',{density:3,flow:null,congestion:null}),10);
 assert.equal(t.metricScore('flow',{density:null,flow:400,congestion:null}),2);
 assert.deepEqual(t.aggregate([{density:null,flow:2,congestion:4},{density:null,flow:null,congestion:8}]),{density:null,flow:2,congestion:6});
 assert.equal(t.loadLevel(null),null);assert.equal(t.loadLevel(0),0);assert.equal(t.loadLevel(10),4);
});
test('applyFrame keeps geometry, replaces readings and does not mutate input',()=>{
 const frame={start:'2026-12-09T07:00:00.000Z',end:'2026-12-09T11:00:00.000Z',sectors:{'cam-1:zone-a':{density:.2,flow:30,congestion:2}},cameras:{}};
 const before=JSON.stringify(sectors);
 const applied=t.applyFrame(sectors,frame);
 assert.equal(JSON.stringify(sectors),before);
 assert.equal(applied[0].congestion,2);assert.equal(applied[0].coordinates,sectors[0].coordinates);assert.equal(applied[0].timestamp,frame.end);
 assert.equal(applied[1].congestion,null);
 assert.deepEqual(t.cameraScores({...frame,cameras:{'cam-1':{density:null,flow:null,congestion:7}}},['cam-1','cam-9'],'congestion'),{'cam-1':7,'cam-9':null});
});
test('camera load is the mean of its own zones only',()=>{
 const cams=t.camerasFromSectors({'cam-1:a':{density:null,flow:null,congestion:2},'cam-1:b':{density:null,flow:null,congestion:6},'cam-10:a':{density:null,flow:null,congestion:9}},['cam-1','cam-2']);
 assert.equal(cams['cam-1'].congestion,4);assert.equal(cams['cam-2'],undefined);
});
test('demo timeline is deterministic, bounded and labelled synthetic',async()=>{
 const a=await t.loadTimeline(request,new AbortController().signal,'demo');
 const b=await t.loadTimeline(request,new AbortController().signal,'demo');
 assert.equal(a.synthetic,true);assert.equal(a.source,'demo');assert.equal(a.frames.length,24);
 assert.deepEqual(a,b);
 for(const f of a.frames)for(const v of [...Object.values(f.sectors),...Object.values(f.cameras)])assert.ok(v.congestion>=0&&v.congestion<=10);
 const night=a.frames[2].sectors['cam-1:zone-a'].congestion, day=a.frames[15].sectors['cam-1:zone-a'].congestion;
 assert.ok(day>night);
});
test('uses Timeline API when the backend provides it',async()=>{
 await withFetch(url=>url.pathname==='/api/v1/timeline'?json({synthetic:true,frames:[{interval_start:'2026-12-09T00:00:00Z',interval_end:'2026-12-09T01:00:00Z',zones:[{camera_id:'cam-1',zone_id:'zone-a',...analytics(6)}]}]}):new Response('{}',{status:500}),async calls=>{
  const data=await t.loadTimeline(request,new AbortController().signal,'api');
  assert.equal(data.source,'timeline');assert.equal(data.synthetic,true);assert.equal(data.frames.length,24);
  assert.equal(data.frames[3].sectors['cam-1:zone-a'].congestion,6);assert.equal(data.frames[3].cameras['cam-1'].congestion,6);
  assert.deepEqual(calls,['/api/v1/timeline']);
 });
});
test('falls back to batch Dashboard per interval and hides unavailable data',async()=>{
 await withFetch(url=>{
  if(url.pathname==='/api/v1/timeline')return new Response('{}',{status:404});
  if(url.pathname==='/api/v1/dashboard'){const hour=new Date(url.searchParams.get('interval_start')).getUTCHours();return json({synthetic:true,resources:{'/api/v1/cameras':[],'/api/v1/cameras/cam-1/zones/zone-a/analytics':analytics(hour%10),'/api/v1/cameras/cam-2/zones/zone-b/analytics':analytics(9,'unavailable')}});}
  throw new Error('Unexpected '+url.pathname);
 },async calls=>{
  const data=await t.loadTimeline(request,new AbortController().signal,'api');
  assert.equal(data.source,'batch');assert.equal(data.synthetic,true);assert.equal(data.frames.length,24);
  assert.equal(data.frames[3].sectors['cam-1:zone-a'].congestion,0);
  assert.equal(data.frames[3].sectors['cam-2:zone-b'].congestion,null);
  assert.equal(data.frames[3].cameras['cam-2'].congestion,null);
  assert.equal(calls.filter(p=>p==='/api/v1/dashboard').length,24);
 });
});
test('falls back to per-zone analytics when batch Dashboard is missing',async()=>{
 await withFetch(url=>{
  if(url.pathname==='/api/v1/timeline'||url.pathname==='/api/v1/dashboard')return new Response('{}',{status:405});
  if(url.pathname.endsWith('/analytics'))return json(analytics(4));
  throw new Error('Unexpected '+url.pathname);
 },async()=>{
  const data=await t.loadTimeline({...request,nowMs:Date.parse('2026-12-09T03:00:00Z')},new AbortController().signal,'api');
  assert.equal(data.source,'zones');assert.equal(data.frames.length,6);
  assert.equal(data.frames[0].sectors['cam-1:zone-a'].congestion,4);
  assert.match(data.warning,/отдельных зон/);
 });
});
test('a failed interval is marked, the rest is kept; all failing rejects',async()=>{
 await withFetch(url=>{
  if(url.pathname==='/api/v1/timeline')return new Response('{}',{status:404});
  const hour=new Date(url.searchParams.get('interval_start')).getUTCHours();
  return hour===5?new Response('{}',{status:503}):json({resources:{'/api/v1/cameras/cam-1/zones/zone-a/analytics':analytics(5)}});
 },async()=>{
  const data=await t.loadTimeline(request,new AbortController().signal,'api');
  assert.equal(data.frames[8].failed,true);assert.deepEqual(data.frames[8].sectors,{});
  assert.equal(data.frames[9].sectors['cam-1:zone-a'].congestion,5);
  assert.match(data.warning,/1 из 24/);
 });
 await withFetch(url=>url.pathname==='/api/v1/timeline'?new Response('{}',{status:404}):new Response('{}',{status:503}),async()=>{
  await assert.rejects(t.loadTimeline(request,new AbortController().signal,'api'),/HTTP 503/);
 });
});
test('authorization errors are not hidden as missing frames',async()=>{
 await withFetch(()=>new Response('{}',{status:401}),async()=>{
  await assert.rejects(t.loadTimeline(request,new AbortController().signal,'api'),/вход оператора/);
 });
});
test('static snapshot mode reports that the timeline needs the backend',async()=>{
 await assert.rejects(t.loadTimeline(request,new AbortController().signal,'api','/snapshot.json'),/Backend API/);
});
