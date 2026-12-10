import {test} from 'node:test';
import assert from 'node:assert/strict';
import {buildSync} from 'esbuild';
const result=buildSync({entryPoints:['src/dashboard/backend.ts'],bundle:true,format:'esm',platform:'node',write:false,define:{'import.meta.env':'{}'}});
const {loadBackend}=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));
const q={date:new Date().toISOString().slice(0,10),minutes:15};
const originalFetch=globalThis.fetch;
function fixture(people=8) {
 const p='/api/v1/cameras/camera-1';
 const resources={
  '/api/v1/cameras':[{id:'camera-1',name:'Camera',status:'online',location:null}],
  '/health':{status:'ok'},'/api/v1/info':{synthetic:false},'/api/v1/workers':[],
  [p+'/zones']:[{id:'roi',name:'ROI',type:'polygon',enabled:true,points:[]}],
  [p+'/telemetry']:{inference_fps:12,active_objects:{person:99}},
  [p+'/visibility']:{status:'healthy'},[p+'/media']:{archive:'/media/camera-1/processed.mp4'},
  [p+'/zones/roi/geometry']:{area_m2:20,polygon:[],version:1},
  [p+'/zones/roi/analytics']:{people_count:people,density_per_m2:people===null?null:0.4,
   flow_per_min:2,occupancy_score:3,data_quality:people===null?'unavailable':'valid'},
 };
 return async input => {
  if(String(input).includes('/dashboard?')) return new Response(JSON.stringify({resources,metrics:{mean_density_per_m2:.4},cache:{age_ms:0}}));
  return new Response('{}');
 };
}
test('consumes aggregate API and uses weighted server density',async()=>{globalThis.fetch=fixture();try{
 const {data}=await loadBackend(q,new AbortController().signal);
 assert.equal(data.cameras[0].people,8);assert.equal(data.summary.averageDensity,.4);
 assert.equal(data.cameras[0].streamUrl,'/media/camera-1/processed.mp4');
 assert.equal(data.sectors.length,0);assert.equal(data.synthetic,false);
}finally{globalThis.fetch=originalFetch;}});
test('unknown occupancy remains null',async()=>{globalThis.fetch=fixture(null);try{
 const {data}=await loadBackend(q,new AbortController().signal);
 assert.equal(data.cameras[0].people,null);assert.equal(data.cameras[0].density,null);
}finally{globalThis.fetch=originalFetch;}});
test('dashboard API failure rejects without demo fallback',async()=>{globalThis.fetch=async()=>new Response('{}',{status:503});try{
 await assert.rejects(loadBackend(q,new AbortController().signal),/HTTP 503/);
}finally{globalThis.fetch=originalFetch;}});
