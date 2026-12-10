import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { buildSync } from 'esbuild';
const result = buildSync({stdin:{contents:'export * from "./src/coverage/engineAdapter"; export * from "./src/coverage/adapter"; export * from "./src/coverage/model";',resolveDir:process.cwd()},bundle:true,format:'esm',write:false});
const {adaptEngineExport,parseCoverage,fetchCoverage,snapshotFor}=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));
const root='public/coverage/engine/';
const read=path=>JSON.parse(readFileSync(root+path,'utf8'));
const index=read('index.json'),configs=read('cameras.json'),infra=read('infrastructure.geojson'),geometry=read('camera_geometry.geojson');
const payloads=index.scenarios.map(s=>read(s.file));
const adapted=()=>parseCoverage(adaptEngineExport(index,configs,infra,geometry,payloads));
test('loads the actual Rust export: 47 cameras and all six engine states',()=>{
 const data=adapted();
 assert.equal(data.cameras.length,47);assert.equal(data.scenarios.length,5);
 assert.equal(data.engine.format,'citylens-coverage/1');assert.equal(data.engine.seed,20261210);
 assert.equal(data.metrics.coverage_pct,payloads[0].analysis.totals.k_min_pct);
 assert.equal(data.metrics.covered_area_m2,payloads[0].analysis.totals.confirmed_m2);
 assert.equal(data.generated_at,null);
 assert.deepEqual(data.bounds,[3,55.0009861,3.0218814,55.0079947]);
});
test('takes WGS84 positions from exported points and preserves the unlocated camera',()=>{
 const data=adapted();
 const point=infra.features.find(f=>f.properties.camera_id==='CAM-01');
 assert.deepEqual(data.cameras.find(c=>c.id==='CAM-01').position,point.geometry.coordinates);
 const missing=configs.cameras.find(c=>c.position===null);
 assert.equal(data.cameras.find(c=>c.id===missing.id).position,null);
 assert.notDeepEqual(data.cameras.find(c=>c.id==='CAM-01').position,configs.cameras.find(c=>c.id==='CAM-01').position);
});
test('preserves exact MultiPolygons and holes, with no duplicated category fills',()=>{
 const data=adapted();
 const single=payloads[0].layers.features.find(f=>f.properties.layer==='single');
 assert.deepEqual(data.layers.actual.features.find(f=>f.properties.id==='single').geometry,single.geometry);
 assert.ok(data.layers.actual.features.some(f=>f.geometry.coordinates.some(polygon=>polygon.length>1)));
 assert.equal(data.layers.actual.features.find(f=>f.properties.id==='confirmed').properties.render,'outline');
 const detail=data.layers.actual.features.find(f=>f.properties.id==='CAM-01:camera_actual');
 assert.equal(detail.properties.render,'selection');assert.deepEqual(detail.properties.camera_ids,['CAM-01']);
});
test('maps failures, glare, full redundancy and unknown infrastructure using engine results',()=>{
 const data=adapted();
 for (const payload of payloads.slice(1)) {
   const state=snapshotFor(data,payload.scenario.id), expected=payload.analysis.totals;
   assert.equal(state.metrics.coverage_pct,expected.k_min_pct);
   assert.equal(state.metrics.unknown_area_m2,expected.unknown_m2);
   const scenario=data.scenarios.find(s=>s.id===payload.scenario.id);
   assert.equal(scenario.comparison.covered_area_delta_m2,payload.comparison.delta.confirmed_m2);
   assert.equal(scenario.comparison.coverage_delta_pp,payload.comparison.delta.k_min_pp);
 }
 assert.equal(snapshotFor(data,'s2-unique-offline').cameras.find(c=>c.id==='CAM-01').status,'offline');
 assert.equal(data.scenarios.find(s=>s.id==='s3-redundant-offline').comparison.coverage_delta_pp,0);
 assert.equal(data.scenarios.find(s=>s.id==='s4-glare').kind,'glare');
 assert.deepEqual(data.scenarios.find(s=>s.id==='s4-glare').camera_ids,['CAM-19']);
 assert.equal(data.scenarios.find(s=>s.id==='s5-group-failure').kind,'mass_failure');
 assert.equal(data.scenarios.find(s=>s.id==='s6-incomplete').kind,'infrastructure');
});
test('rejects mixed district documents and failing scenario requests without fixtures',async()=>{
 const different=structuredClone(payloads);different[1].metadata.seed=1;
 assert.throws(()=>adaptEngineExport(index,configs,infra,geometry,different),/Смешаны/);
 const original=globalThis.fetch;const requested=[];
 globalThis.fetch=async input=>{const path=new URL(String(input),'http://localhost').pathname;requested.push(path);return path.endsWith('s4-glare.json')?new Response('',{status:503}):new Response(readFileSync('public'+path,'utf8'),{status:200});};
 try {await assert.rejects(fetchCoverage('/coverage/engine/index.json'),/s4-glare.json, HTTP 503/);assert.ok(!requested.some(path=>path.includes('fixture')));}finally{globalThis.fetch=original;}
});
test('fetches the engine index and referenced files end to end',async()=>{
 const original=globalThis.fetch;
 globalThis.fetch=async input=>new Response(readFileSync('public'+new URL(String(input),'http://localhost').pathname,'utf8'),{status:200});
 try {const data=await fetchCoverage('/coverage/engine/index.json');assert.equal(data.cameras.length,47);assert.equal(data.scenarios.length,5);}finally{globalThis.fetch=original;}
});
test('comparison highlights use the exact exported lost-coverage geometry',()=>{
 const data=adapted(),state=snapshotFor(data,'s2-unique-offline');
 const expected=payloads.find(p=>p.scenario.id==='s2-unique-offline').changes.features.find(f=>f.properties.layer==='lost_confirmed');
 assert.deepEqual(state.changes.features.find(f=>f.properties.engine_layer==='lost_confirmed').geometry,expected.geometry);
 assert.equal(snapshotFor(data,'baseline').changes,undefined);
});
