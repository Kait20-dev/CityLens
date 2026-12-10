import { layerDefinitions, type CoverageDataset } from './model';
import { loadEngineExport } from './engineAdapter';

const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);
function fail(path: string): never { throw new Error('Неверный формат Coverage Engine: ' + path); }
const numericFields = ['height_m', 'azimuth_deg', 'tilt_deg', 'horizontal_fov_deg', 'vertical_fov_deg', 'useful_range_m', 'nominal_area_m2', 'actual_area_m2', 'unique_area_m2', 'redundant_area_m2', 'potential_loss_m2', 'potential_loss_pp'];
const metricFields = ['coverage_pct', 'covered_area_m2', 'blind_area_m2', 'redundant_pct', 'unknown_area_m2', 'working_cameras', 'degraded_cameras'];
function numbers(value: unknown, fields: string[], path: string) {
  if (!object(value)) fail(path);
  for (const field of fields) if (value[field] !== null && (typeof value[field] !== 'number' || !Number.isFinite(value[field]))) fail(path + '.' + field);
}
function position(value: unknown): value is number[] {
  return Array.isArray(value) && value.length === 2 && value.every(n => typeof n === 'number' && Number.isFinite(n)) && Math.abs(value[0]) <= 180 && Math.abs(value[1]) <= 85;
}
function geometry(value: unknown, path: string) {
  if (!object(value)) fail(path);
  const c = value.coordinates;
  const ring = (r: unknown) => Array.isArray(r) && r.length >= 4 && r.every(position) && JSON.stringify(r[0]) === JSON.stringify(r[r.length - 1]);
  const polygon = (p: unknown) => Array.isArray(p) && p.length > 0 && p.every(ring);
  const valid = value.type === 'Polygon' ? polygon(c) : value.type === 'MultiPolygon' ? Array.isArray(c) && c.length > 0 && c.every(polygon) : value.type === 'Point' ? position(c) : value.type === 'LineString' ? Array.isArray(c) && c.length >= 2 && c.every(position) : false;
  if (!valid) fail(path);
}
function camera(value: unknown, path: string) {
  if (!object(value) || typeof value.id !== 'string' || !value.id || typeof value.name !== 'string' || !['online', 'offline', 'degraded', 'unknown'].includes(String(value.status))) fail(path);
  if (value.position !== null && !position(value.position)) fail(path + '.position');
  if (value.has_redundancy !== null && typeof value.has_redundancy !== 'boolean') fail(path + '.has_redundancy');
  numbers(value, numericFields, path);
}
function layers(value: unknown, cameraIds: Set<string>, path: string) {
  if (!object(value)) fail(path);
  for (const [id, collection] of Object.entries(value)) {
    if (!layerDefinitions.some(layer => layer.id === id) || !object(collection) || collection.type !== 'FeatureCollection' || !Array.isArray(collection.features)) fail(path + '.' + id);
    const ids = new Set<string>();
    for (const feature of collection.features) {
      if (!object(feature) || feature.type !== 'Feature' || !object(feature.properties)) fail(path + '.' + id);
      const p = feature.properties;
      if (typeof p.id !== 'string' || !p.id || ids.has(p.id) || typeof p.name !== 'string') fail(path + '.' + id + '.properties');
      ids.add(p.id);
      if (p.camera_ids !== undefined && (!Array.isArray(p.camera_ids) || !p.camera_ids.every(key => typeof key === 'string' && cameraIds.has(key)))) fail(path + '.' + id + '.camera_ids');
      geometry(feature.geometry, path + '.' + id + '.' + p.id);
      if (['nominal','actual','static_blind','dynamic_blind','degraded','unknown','overlap'].includes(id) && !['Polygon','MultiPolygon'].includes(String((feature.geometry as Record<string,unknown>).type))) fail(path + '.' + id + '.polygon');
    }
  }
}
export function parseCoverage(value: unknown): CoverageDataset {
  if (!object(value) || value.version !== 1 || typeof value.synthetic !== 'boolean' || typeof value.name !== 'string' || (value.generated_at !== null && (typeof value.generated_at !== 'string' || !Number.isFinite(Date.parse(value.generated_at))))) fail('metadata');
  if (!Array.isArray(value.bounds) || value.bounds.length !== 4 || !position(value.bounds.slice(0, 2)) || !position(value.bounds.slice(2)) || value.bounds[0] >= value.bounds[2] || value.bounds[1] >= value.bounds[3]) fail('bounds');
  if (!Array.isArray(value.cameras) || !Array.isArray(value.scenarios)) fail('collections');
  const ids = new Set<string>();
  for (const item of value.cameras) { camera(item, 'camera'); if (ids.has(item.id)) fail('duplicate camera'); ids.add(item.id); }
  numbers(value.metrics, metricFields, 'metrics');
  layers(value.layers, ids, 'layers');
  const scenarioIds = new Set<string>();
  for (const s of value.scenarios) {
    if (!object(s) || typeof s.id !== 'string' || !s.id || scenarioIds.has(s.id) || typeof s.name !== 'string' || typeof s.description !== 'string' || !['camera_off', 'glare', 'mass_failure', 'infrastructure'].includes(String(s.kind))) fail('scenario');
    scenarioIds.add(s.id);
    if (!Array.isArray(s.camera_ids) || !s.camera_ids.every(id => ids.has(id)) || !Array.isArray(s.camera_overrides)) fail('scenario.camera_ids');
    const overridden = new Set<string>();
    for (const item of s.camera_overrides) { camera(item, 'scenario.camera'); if (!ids.has(item.id) || overridden.has(item.id)) fail('scenario.camera.id'); overridden.add(item.id); }
    numbers(s.metrics, metricFields, 'scenario.metrics');
    numbers(s.comparison, ['covered_area_delta_m2', 'coverage_delta_pp'], 'scenario.comparison');
    layers(s.layers, ids, 'scenario.layers');
    if (s.changes !== undefined) layers({actual:s.changes}, ids, 'scenario.changes');
  }
  return value as unknown as CoverageDataset;
}
export async function fetchCoverage(url: string, signal?: AbortSignal): Promise<CoverageDataset> {
  const response = await fetch(url, { signal: AbortSignal.any([...(signal ? [signal] : []), AbortSignal.timeout(15000)]), headers: { Accept: 'application/json' } });
  if (!response.ok) throw new Error(`Источник покрытия недоступен: HTTP ${response.status}`);
  const value: unknown = await response.json();
  if (object(value) && object(value.metadata) && value.metadata.format === 'citylens-coverage/1') {
    return parseCoverage(await loadEngineExport(value, url, signal));
  }
  return parseCoverage(value);
}
