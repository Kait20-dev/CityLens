import {test} from 'node:test';
import assert from 'node:assert/strict';
import {buildSync} from 'esbuild';
const result=buildSync({stdin:{contents:'export * from "./src/dashboard/backend";export * from "./src/dashboard/client";export * from "./src/dashboard/media";',resolveDir:process.cwd()},bundle:true,format:'esm',platform:'node',write:false,define:{'import.meta.env':'{}'}});
const {loadBackend,mediaUrl,isHls,overlayBox}=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));
const date=new Date().toISOString().slice(0,10),p='/api/v1/cameras/camera-1',z=p+'/zones/zone-1';
const q={date,minutes:15,cameraId:'camera-1'};
function fixture({mismatch=false,currentMissing=false}={}){
 const resources={
 '/api/v1/cameras':[{id:'camera-1',name:'Synthetic camera',status:'online',location:null}],'/health':{status:'ok'},'/api/v1/info':{synthetic:true},'/api/v1/workers':[],
 [p+'/zones']:[{id:'zone-1',name:'Synthetic zone',type:'polygon',enabled:true,points:[{x:0,y:0},{x:1,y:0},{x:1,y:1}]},{id:'line-1',name:'Line',type:'line',enabled:true,points:[{x:.2,y:.5},{x:.8,y:.5}]}],
 [p+'/telemetry']:{source_fps:30,inference_fps:4,mode:'eco',execution_provider:'CPUExecutionProvider',processing_latency_ms:125,dropped_frames:7,active_objects:{person:99}},
 [p+'/visibility']:{status:'degraded',coverage:0,issues:['overexposure','low_light'],blind_zones:[[{x:0,y:0},{x:.3,y:0},{x:.3,y:.3}]]},
 [z+'/geometry']:{version:2,method:'reference-homography-validation-mask',data_quality:'degraded',length_m:20,width_m:3,area_m2:60,confidence:.7,uncertainty:{relative_min:.1,relative_max:.2}},
 [p+'/media']:{archive:'/media/camera-1/processed.mp4',preview:'/media/camera-1/preview.jpg',live:'/media/camera-1/index.m3u8'},
 [z+'/analytics']:{people_count:8,density_per_m2:.2,flow_per_min:15,crossings:41,data_quality:'valid'},
 };
 return async input=>{const url=new URL(String(input),'http://localhost');let body;
  if(url.pathname==='/api/v1/dashboard')body={timestamp:new Date().toISOString(),resources,metrics:{mean_density_per_m2:.37}};
  else if(url.pathname===z+'/analytics')body={people_count:currentMissing?null:3,density_per_m2:currentMissing?null:.05,mean_density_per_m2:.2,flow_per_min:15,flow_per_min_per_m:5,crossings:41,observed_duration_sec:120,geometry_version:mismatch?1:2,occupancy_score:6,data_quality:'valid'};
  else if(url.pathname===p+'/stats')body=[];
  else throw new Error('Unexpected non-batch request: '+url.pathname);
  return new Response(JSON.stringify(body),{status:200});
 };
}
test('uses Dashboard resources but never labels interval mean occupancy as current',async()=>{
 const original=globalThis.fetch;globalThis.fetch=fixture();
 try{const {data}=await loadBackend(q,new AbortController().signal),c=data.cameras[0];
 assert.equal(c.people,3);assert.equal(c.peopleContext,'current');assert.equal(c.crossings,41);assert.equal(c.entries,null);assert.equal(c.exits,null);assert.equal(c.specificFlow,5);assert.equal(c.observedSeconds,120);
 assert.equal(c.media.archive,'/media/camera-1/processed.mp4');assert.equal(c.media.processed,true);
 assert.equal(c.observation.coverage,0);assert.deepEqual(c.observation.issues,['overexposure','low_light']);
 assert.equal(c.performance.sourceFps,30);assert.equal(c.performance.inferenceFps,4);assert.equal(c.performance.mode,'eco');assert.equal(c.performance.latencyMs,125);assert.equal(c.performance.droppedFrames,7);
 assert.equal(c.zone.method,'reference-homography-validation-mask');assert.deepEqual(c.zone.uncertainty,{relativeMin:.1,relativeMax:.2});assert.equal(c.zone.dataQuality,'degraded');assert.equal(c.lines.length,1);assert.equal(data.summary.averageDensity,.37);
 }finally{globalThis.fetch=original;}
});
test('current null is never replaced by mean occupancy or telemetry count',async()=>{
 const original=globalThis.fetch;globalThis.fetch=fixture({currentMissing:true});
 try{const {data}=await loadBackend(q,new AbortController().signal);assert.equal(data.cameras[0].people,null);assert.equal(data.cameras[0].peopleContext,'unavailable');}finally{globalThis.fetch=original;}
});

test('uses measured dashboard history, events and directions and fetches each zone chart interval',async()=>{
 const original=globalThis.fetch,normal=fixture(),starts=new Set();
 globalThis.fetch=async input=>{
   const url=new URL(String(input),'http://localhost'),res=await normal(input);
   if(url.pathname===z+'/analytics' && url.search) starts.add(url.searchParams.get('interval_start'));
   if(url.pathname!=='/api/v1/dashboard')return res;
   const body=await res.json(),timestamp=body.timestamp;
   body.resources[p+'/directions']={forward:0,backward:4};
   body.metrics.peak_occupancy_people=12;
   body.history=[{timestamp,people:3,crossings:4,density:null}];
   body.events=[{timestamp,camera_id:'camera-1',zone_id:'line-1',direction:'backward'}];
   return Response.json(body);
 };
 try{
   const {data}=await loadBackend(q,new AbortController().signal),c=data.cameras[0];
   assert.equal(data.summary.peakPeople,12);assert.equal(data.history[0].crossings,4);assert.equal(data.history[0].density,null);
   assert.equal(data.events[0].cameraId,c.id);assert.equal(c.entries,0);assert.equal(c.exits,4);assert.equal(starts.size,12);
 }finally{globalThis.fetch=original;}
});
test('hides dimensions when the returned geometry version is not the analytics version',async()=>{
 const original=globalThis.fetch;globalThis.fetch=fixture({mismatch:true});
 try{const {data,warning}=await loadBackend(q,new AbortController().signal);assert.equal(data.cameras[0].zone.area,null);assert.equal(data.cameras[0].zone.width,null);assert.match(warning,/верси/);}finally{globalThis.fetch=original;}
});
test('does not silently fall back after Dashboard server failure',async()=>{
 const original=globalThis.fetch;let calls=0;globalThis.fetch=async input=>{if(String(input).startsWith('/api/v1/dashboard'))calls++;return new Response('{}',{status:503});};
 try{await assert.rejects(loadBackend(q,new AbortController().signal),/503/);assert.equal(calls,1);}finally{globalThis.fetch=original;}
});
test('recognizes authenticated HLS URLs and rejects non-media schemes',()=>{
 assert.equal(isHls('/media/a/index.m3u8?version=2#play'),true);assert.equal(isHls('/media/a/processed.mp4'),false);
 assert.equal(mediaUrl('javascript:alert(1)'),null);assert.equal(mediaUrl('//private.test/camera'),null);assert.equal(mediaUrl('/media/a/processed.mp4'),'/media/a/processed.mp4');
});
test('aligns overlays with letterboxed media rather than stretching image coordinates',()=>{
 assert.deepEqual(overlayBox({width:1920,height:1080},{width:800,height:600}),{width:800,height:450,left:0,top:75,right:'auto',bottom:'auto'});
 assert.deepEqual(overlayBox({width:640,height:480},{width:800,height:450}),{width:600,height:450,left:100,top:0,right:'auto',bottom:'auto'});
 assert.equal(overlayBox({width:0,height:0},{width:800,height:600}).width,0);
});
test('missing calibration confidence and dimensions remain null',async()=>{
 const original=globalThis.fetch,normal=fixture();
 globalThis.fetch=async input=>{const response=await normal(input);const body=await response.json();if(new URL(String(input),'http://localhost').pathname==='/api/v1/dashboard'){const g=body.resources[z+'/geometry'];g.length_m=null;g.width_m=null;g.area_m2=null;g.confidence=null;g.uncertainty=null;g.data_quality='unavailable';}return new Response(JSON.stringify(body),{status:200});};
 try{const {data}=await loadBackend(q,new AbortController().signal);assert.equal(data.cameras[0].zone.area,null);assert.equal(data.cameras[0].zone.confidence,null);assert.equal(data.cameras[0].zone.uncertainty,null);}finally{globalThis.fetch=original;}
});

test('pins a frozen MOCK dashboard interval to the provided telemetry clock',async()=>{
 const original=globalThis.fetch,normal=fixture(),stamp='2024-01-02T12:00:00.000Z';let dashboardEnd;
 globalThis.fetch=async input=>{const url=new URL(String(input),'http://localhost');if(url.pathname==='/api/v1/info')return Response.json({synthetic:true});if(url.pathname==='/api/v1/cameras')return Response.json([{id:'camera-1'}]);if(url.pathname===p+'/telemetry')return Response.json({timestamp:stamp});if(url.pathname==='/api/v1/dashboard')dashboardEnd=url.searchParams.get('interval_end');return normal(input);};
 try{const {warning}=await loadBackend({...q,date:stamp.slice(0,10)},new AbortController().signal);assert.equal(dashboardEnd,stamp);assert.match(warning,/MOCK/);}finally{globalThis.fetch=original;}
});
