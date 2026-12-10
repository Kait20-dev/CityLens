import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createHash} from 'node:crypto';
test('public CODD snapshot preserves 3879 unique WGS84 points and its source checksum',()=>{
 const raw=readFileSync('public/data/codd-cameras.geojson');
 const data=JSON.parse(raw),provenance=JSON.parse(readFileSync('public/data/codd-cameras.provenance.json','utf8'));
 assert.equal(createHash('sha256').update(raw).digest('hex'),provenance.sha256);
 assert.equal(data.type,'FeatureCollection');assert.equal(data.features.length,3879);assert.equal(provenance.count,3879);
 assert.equal(new Set(data.features.map(f=>f.properties.id)).size,3879);
 for(const f of data.features){assert.equal(f.geometry.type,'Point');const [lon,lat]=f.geometry.coordinates;assert.ok(lon>35&&lon<40&&lat>54&&lat<58);}
 assert.deepEqual(data.features.find(f=>f.properties.id===1012).geometry.coordinates,[37.624315,55.751769]);
});
