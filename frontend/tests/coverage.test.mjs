import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { buildSync } from 'esbuild';
const result = buildSync({ stdin: { contents: 'export * from "./src/coverage/adapter"; export * from "./src/coverage/model"; export * from "./src/mapTheme"; export * from "./src/offlineStyle";', resolveDir: process.cwd() }, bundle: true, format: 'esm', write: false });
const { parseCoverage, fetchCoverage, snapshotFor, formatValue, offlineStyle, canPatchStyle, changedPaint } = await import('data:text/javascript;base64,' + Buffer.from(result.outputFiles[0].text).toString('base64'));
const fixture = JSON.parse(readFileSync('tests/fixtures/coverage-ui-fixture.json','utf8'));
test('export preserves Polygon holes and MultiPolygon geometry exactly', () => {
 const data = parseCoverage(structuredClone(fixture));
 assert.equal(data.synthetic,true);
 assert.deepEqual(data.layers.actual, fixture.layers.actual);
 assert.equal(data.layers.actual.features[0].geometry.coordinates.length,2);
 assert.equal(data.layers.actual.features[1].geometry.type,'MultiPolygon');
});
test('prepared scenario replaces layers and metrics without mutating baseline', () => {
 const data = parseCoverage(structuredClone(fixture));
 const before = JSON.stringify(data);
 const scenario = data.scenarios.find(s=>s.id==='off-C-02');
 const after = snapshotFor(data,scenario.id);
 assert.equal(after.metrics.coverage_pct,61.6);
 assert.equal(after.cameras.find(c=>c.id==='C-02').status,'offline');
 assert.deepEqual(after.layers.actual,scenario.layers.actual);
 assert.equal(after.layers.buildings,data.layers.buildings);
 assert.equal(snapshotFor(data,'baseline'),data);
 assert.equal(JSON.stringify(data),before);
 for(const item of data.scenarios) assert.equal(snapshotFor(data,item.id).metrics,item.metrics);
});
test('unknown readings remain null and empty exports are valid',()=>{
 const empty=JSON.parse(readFileSync('tests/fixtures/coverage-empty.json','utf8'));
 assert.equal(parseCoverage(empty).metrics.coverage_pct,null);
 assert.equal(formatValue(null,'м²'),'Нет данных');
 assert.equal(formatValue(0,'м²'),'0 м²');
 assert.equal(fixture.cameras.find(c=>c.id==='C-04').height_m,null);
});
test('rejects malformed rings, invalid coordinates and unknown camera references',()=>{
 const ring=structuredClone(fixture);ring.layers.actual.features[0].geometry.coordinates[1].pop();
 assert.throws(()=>parseCoverage(ring),/Неверный формат/);
 const coordinate=structuredClone(fixture);coordinate.cameras[0].position=[NaN,0];
 assert.throws(()=>parseCoverage(coordinate),/position/);
 const reference=structuredClone(fixture);reference.layers.actual.features[0].properties.camera_ids=['missing'];
 assert.throws(()=>parseCoverage(reference),/camera_ids/);
 const duplicate=structuredClone(fixture);duplicate.scenarios.push(duplicate.scenarios[0]);
 assert.throws(()=>parseCoverage(duplicate),/scenario/);
 const metric=structuredClone(fixture);delete metric.metrics.coverage_pct;
 assert.throws(()=>parseCoverage(metric),/metrics.coverage_pct/);
});
test('failed engine fetch is an error with no mock fallback',async()=>{
 const original=globalThis.fetch;let calls=0;
 globalThis.fetch=async()=>{calls++;return new Response('',{status:503});};
 try {await assert.rejects(fetchCoverage('https://engine.test/export.json'),/503/);assert.equal(calls,1);} finally {globalThis.fetch=original;}
});
test('offline palettes need no remote assets and preserve coverage sources',()=>{
 const dark=offlineStyle(false),light=offlineStyle(true);
 assert.deepEqual(dark.sources,{});assert.equal(dark.glyphs,undefined);assert.equal(dark.sprite,undefined);
 const active=structuredClone(dark);active.sources['coverage-actual']={type:'geojson',data:fixture.layers.actual};
 active.layers.push({id:'coverage-actual-fill',type:'fill',source:'coverage-actual',paint:{'fill-color':'#38be83'}});
 assert.equal(canPatchStyle(active,light),true);
 assert.deepEqual(changedPaint(active,light),[{id:'offline-background',property:'background-color',value:'#ececec'}]);
});
