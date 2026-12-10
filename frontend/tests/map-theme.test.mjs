import {test} from 'node:test';
import assert from 'node:assert/strict';
import {buildSync} from 'esbuild';
const result=buildSync({entryPoints:['src/mapTheme.ts'],bundle:true,format:'esm',write:false});
const {canPatchStyle,changedPaint}=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));
const base={version:8,sources:{basemap:{type:'vector',url:'https://example.test/tiles'}},layers:[{id:'land',type:'background',paint:{'background-color':'#111111'}}]};
test('theme only patches base paint and preserves colored sectors',()=>{const current=structuredClone(base);current.sources.sectors={type:'geojson',data:{type:'FeatureCollection',features:[]}};current.layers.push({id:'sector-fill',type:'fill',source:'sectors',paint:{'fill-color':'#ff0000'}});const target=structuredClone(base);target.layers[0].paint['background-color']='#ffffff';assert.equal(canPatchStyle(current,target),true);assert.deepEqual(changedPaint(current,target),[{id:'land',property:'background-color',value:'#ffffff'}]);assert.equal(current.layers[1].paint['fill-color'],'#ff0000');});
test('a different provider requires replacing the base style',()=>{const target=structuredClone(base);target.sources.basemap.url='https://other.test/tiles';assert.equal(canPatchStyle(base,target),false);});
test('object key order does not trigger a style reload',()=>{const target={sources:base.sources,layers:[{paint:{'background-color':'#111111'},type:'background',id:'land'}],version:8};assert.equal(canPatchStyle(base,target),true);assert.deepEqual(changedPaint(base,target),[]);});
