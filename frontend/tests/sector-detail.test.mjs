import {test} from 'node:test';
import assert from 'node:assert/strict';
import {buildSync} from 'esbuild';
const result = buildSync({stdin:{contents:'export * from "./src/dashboard/sectorDetail"; export * from "./src/dashboard/hexGrid";',resolveDir:process.cwd()},bundle:true,format:'esm',write:false});
const {detailLevel,detailSectors,hexCell} = await import('data:text/javascript;base64,' + Buffer.from(result.outputFiles[0].text).toString('base64'));
const sector = {id:'measured',name:'Zone',coordinates:[hexCell(0,0)],density:1.2,flow:null,congestion:6,timestamp:'2026-12-10T00:00:00Z'};
const project = ([lng,lat]) => [6378137*lng*Math.PI/180,6378137*Math.log(Math.tan(Math.PI/4+lat*Math.PI/360))];
const inside = (ring,point) => {
 const polygon=ring.slice(0,-1).map(project), p=project(point);
 const turns=polygon.map((a,i)=>{const b=polygon[(i+1)%6];return (b[0]-a[0])*(p[1]-a[1])-(b[1]-a[1])*(p[0]-a[0]);});
 return turns.every(v=>v>=-0.01)||turns.every(v=>v<=0.01);
};
test('zoom thresholds create increasingly detailed cells',()=>{
 assert.deepEqual([9,10.99,11,12.99,13,20].map(detailLevel),[0,0,1,1,2,2]);
 assert.equal(detailSectors([sector],0)[0],sector);
 const first=detailSectors([sector],1), second=detailSectors([sector],2);
 assert.equal(first.length,7); assert.equal(second.length,49);
 for(const cell of second){assert.equal(cell.id,sector.id);assert.equal(cell.density,1.2);assert.equal(cell.flow,null);assert.deepEqual(cell.coordinates[0][0],cell.coordinates[0].at(-1));}
 for (const cell of second) {
   const ring=cell.coordinates[0];
   assert.equal(ring.length,7);
   assert.ok(ring.every(p=>inside(sector.coordinates[0],p)));
   assert.ok(first.some(parent=>ring.every(p=>inside(parent.coordinates[0],p))));
   const points=ring.slice(0,-1).map(project);
   const lengths=points.map((p,i)=>Math.hypot(p[0]-points[(i+1)%6][0],p[1]-points[(i+1)%6][1]));
   assert.ok(Math.max(...lengths)-Math.min(...lengths)<0.00001);
 }

});
test('holes and arbitrary polygons are preserved without fabricated coverage',()=>{
 const triangle={...sector,coordinates:[[[37,55],[38,55],[37,56],[37,55]]]};
 assert.equal(detailSectors([triangle],2)[0],triangle);
 const hole={...sector,coordinates:[...sector.coordinates,sector.coordinates[0]]};
 assert.equal(detailSectors([hole],2)[0],hole);
 assert.deepEqual(detailSectors([],2),[]);
});
