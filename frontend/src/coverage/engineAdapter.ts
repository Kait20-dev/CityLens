import type { Feature, Geometry } from 'geojson';
import { emptyCollection, type CoverageCamera, type CoverageCollection, type CoverageDataset, type CoverageMetrics, type CoverageProperties, type CoverageScenario, type LayerId } from './model';

type Json = Record<string, unknown>;
function record(value: unknown, path: string): Json {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Неверный экспорт Coverage Engine: ' + path);
  return value as Json;
}
function list(value: unknown, path: string): unknown[] {
  if (!Array.isArray(value)) throw new Error('Неверный экспорт Coverage Engine: ' + path);
  return value;
}
function text(value: unknown, path: string): string {
  if (typeof value !== 'string' || !value) throw new Error('Неверный экспорт Coverage Engine: ' + path);
  return value;
}
function number(value: unknown): number | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== 'number' || !Number.isFinite(value)) throw new Error('Неверное число Coverage Engine');
  return value;
}
function features(value: unknown, path: string): Feature<Geometry, Json>[] {
  const collection = record(value, path);
  if (collection.type !== 'FeatureCollection') throw new Error('Ожидалась FeatureCollection: ' + path);
  return list(collection.features, path + '.features').map(item => {
    const feature = record(item, path + '.feature');
    if (feature.type !== 'Feature') throw new Error('Ожидался Feature');
    record(feature.properties, path + '.properties'); record(feature.geometry, path + '.geometry');
    return feature as unknown as Feature<Geometry, Json>;
  });
}
// Adapt identifiers and properties only. Geometry (including holes) stays untouched.
function mapped(feature: Feature<Geometry, Json>, render?: CoverageProperties['render']): Feature<Geometry, CoverageProperties> {
  const layer = text(feature.properties.layer ?? feature.properties.kind, 'feature.layer');
  const id = text(feature.id ?? feature.properties.id, 'feature.id');
  const camera = feature.properties.camera_id;
  return { ...feature, properties: { ...feature.properties, id, name: String(feature.properties.name ?? feature.properties.label ?? id), engine_layer: layer, ...(typeof camera === 'string' ? { camera_ids: [camera] } : {}), ...(render ? { render } : {}) } };
}
function collect(items: Feature<Geometry, CoverageProperties>[]): CoverageCollection { return { type: 'FeatureCollection', features: items }; }
function geometryByLayer(raw: Feature<Geometry, Json>[], layer: string, render?: CoverageProperties['render']) { return raw.filter(feature => feature.properties.layer === layer).map(feature => mapped(feature, render)); }
function statistics(payload: Json): Json { return record(record(payload.analysis, 'analysis').totals, 'analysis.totals'); }
function metrics(payload: Json): CoverageMetrics {
  const totals = statistics(payload), statuses = record(totals.cameras_by_status, 'cameras_by_status');
  const redundant = features(payload.layers, 'layers').find(feature => feature.properties.layer === 'redundant');
  const online = number(statuses.online) ?? 0, degraded = number(statuses.degraded) ?? 0;
  return {
    coverage_pct: number(totals.k_min_pct), covered_area_m2: number(totals.confirmed_m2), blind_area_m2: number(totals.blind_m2),
    // share_pct is exported by Rust; an omitted empty geometry has zero area.
    redundant_pct: redundant ? number(redundant.properties.share_pct) : number(totals.redundant_m2) === 0 ? 0 : null,
    unknown_area_m2: number(totals.unknown_m2), working_cameras: online + degraded, degraded_cameras: degraded,
  };
}
function cameraRows(payload: Json, configs: Map<string, Json>, points: Map<string, Feature<Geometry, Json>>): CoverageCamera[] {
  const study = number(statistics(payload).study_area_m2);
  return list(record(payload.analysis, 'analysis').cameras, 'analysis.cameras').map(raw => {
    const stats = record(raw, 'camera stats'), id = text(stats.id, 'camera.id');
    const config = configs.get(id); if (!config) throw new Error('Нет конфигурации камеры ' + id);
    const point = points.get(id)?.geometry;
    const loss = number(stats.unique_m2);
    const status = text(stats.status, 'camera.status');
    if (!['online', 'offline', 'degraded', 'unknown'].includes(status)) throw new Error('Неизвестный статус камеры ' + id);
    return {
      id, name: String(stats.label ?? config.label ?? id), status: status as CoverageCamera['status'],
      // Config position is in local metres. Only exported GeoJSON supplies WGS84.
      position: point?.type === 'Point' ? point.coordinates as [number, number] : null,
      height_m: number(config.height_m), azimuth_deg: number(config.azimuth_deg), tilt_deg: number(config.tilt_deg),
      horizontal_fov_deg: number(config.hfov_deg), vertical_fov_deg: number(config.vfov_deg), useful_range_m: number(config.max_range_m),
      nominal_area_m2: number(stats.nominal_m2), actual_area_m2: number(stats.actual_m2), unique_area_m2: loss,
      redundant_area_m2: number(stats.reserved_m2), potential_loss_m2: loss,
      // Scalar unit conversion, never a polygon or visibility computation.
      potential_loss_pp: study && loss !== null ? 100 * loss / study : null,
      has_redundancy: Array.isArray(stats.backups) ? stats.backups.length > 0 : null,
    };
  });
}
function coverageLayers(payload: Json, infrastructure: Feature<Geometry, Json>[], nominal: Feature<Geometry, Json>[]): Partial<Record<LayerId, CoverageCollection>> {
  const raw = features(payload.layers, 'layers'), cameras = features(payload.camera_layers, 'camera_layers');
  const infrastructureLayer = (kinds: string[], layers?: string[]) => collect(infrastructure.filter(feature => kinds.includes(String(feature.properties.kind)) && (!layers || layers.includes(String(feature.properties.layer)))).map(feature => mapped(feature)));
  // Category polygons are mutually exclusive. Thematic geometry adds outlines,
  // while per-camera geometry is used only for selection highlighting.
  return {
    buildings: infrastructureLayer(['building']), streets: infrastructureLayer(['carriageway', 'street']),
    sidewalks: infrastructureLayer(['sidewalk', 'intersection', 'plaza', 'park_path', 'courtyard', 'yard'], ['zone', 'basemap']),
    crossings: infrastructureLayer(['crosswalk']), stops: infrastructureLayer(['transit_stop', 'shelter']),
    obstacles: collect(infrastructure.filter(feature => feature.properties.layer === 'obstacle' && feature.properties.kind !== 'building').map(feature => mapped(feature))),
    nominal: collect([...geometryByLayer(raw, 'nominal_min', 'outline'), ...geometryByLayer(nominal, 'camera_fov', 'outline')]),
    actual: collect([...geometryByLayer(raw, 'single'), ...geometryByLayer(raw, 'confirmed', 'outline'), ...geometryByLayer(cameras, 'camera_actual', 'selection')]),
    overlap: collect([...geometryByLayer(raw, 'double'), ...geometryByLayer(raw, 'triple_plus'), ...geometryByLayer(raw, 'redundant', 'outline')]),
    static_blind: collect([...geometryByLayer(raw, 'blind'), ...geometryByLayer(raw, 'static_blind', 'outline')]),
    dynamic_blind: collect(geometryByLayer(raw, 'dynamic_blind', 'outline')),
    degraded: collect(geometryByLayer(raw, 'degraded_only')), unknown: collect(geometryByLayer(raw, 'unknown')),
  };
}
function scenarioKind(events: Json[]): CoverageScenario['kind'] {
  const failures = events.filter(event => event.type === 'camera_offline');
  if (failures.length > 1) return 'mass_failure';
  if (failures.length === 1) return 'camera_off';
  return events.some(event => event.type === 'glare') ? 'glare' : 'infrastructure';
}
export function adaptEngineExport(index: unknown, camerasDocument: unknown, infrastructureDocument: unknown, geometryDocument: unknown, payloads: unknown[]): CoverageDataset {
  const root = record(index, 'index'), metadata = record(root.metadata, 'metadata');
  if (metadata.format !== 'citylens-coverage/1' || typeof metadata.synthetic !== 'boolean') throw new Error('Неподдерживаемый формат Coverage Engine');
  const infrastructure = features(infrastructureDocument, 'infrastructure'), nominal = features(geometryDocument, 'camera_geometry');
  const configs = new Map(list(record(camerasDocument, 'cameras document').cameras, 'cameras').map(item => { const config = record(item, 'camera config'); return [text(config.id, 'camera.id'), config]; }));
  const points = new Map(infrastructure.filter(feature => feature.properties.layer === 'camera').map(feature => [text(feature.properties.camera_id, 'camera_id'), feature]));
  const documents = payloads.map(item => record(item, 'scenario document'));
  const baselineId = text(record(list(root.scenarios, 'scenarios')[0], 'baseline index').id, 'baseline id');
  const baseline = documents.find(payload => record(payload.scenario, 'scenario').id === baselineId);
  if (!baseline) throw new Error('Отсутствует исходный сценарий Coverage Engine');
  for (const payload of documents) {
    const meta = record(payload.metadata, 'scenario.metadata');
    if (meta.format !== metadata.format || meta.district_id !== metadata.district_id || meta.seed !== metadata.seed || payload.synthetic !== metadata.synthetic) throw new Error('Смешаны экспорты разных районов или версий');
  }
  const boundary = infrastructure.find(feature => feature.properties.layer === 'district_boundary');
  if (!boundary || boundary.geometry.type !== 'MultiPolygon' && boundary.geometry.type !== 'Polygon') throw new Error('Нет экспортированной границы района');
  const vertices = boundary.geometry.type === 'Polygon' ? boundary.geometry.coordinates.flat() : boundary.geometry.coordinates.flat(2);
  // Bounding box is only used to frame the map, never for analytics.
  const bounds: [number, number, number, number] = [Math.min(...vertices.map(p => p[0])), Math.min(...vertices.map(p => p[1])), Math.max(...vertices.map(p => p[0])), Math.max(...vertices.map(p => p[1]))];
  const scenarios = documents.filter(payload => payload !== baseline).map(payload => {
    const info = record(payload.scenario, 'scenario'), events = list(info.events, 'events').map(event => record(event, 'event'));
    const comparison = record(payload.comparison, 'comparison'), delta = record(comparison.delta, 'comparison.delta');
    return {
      id: text(info.id, 'scenario.id'), name: text(info.title, 'scenario.title'), description: text(info.description, 'scenario.description'), kind: scenarioKind(events),
      camera_ids: [...new Set(events.filter(event => event.type !== 'heartbeat').map(event => text(event.camera_id, 'event.camera_id')))],
      metrics: metrics(payload), camera_overrides: cameraRows(payload, configs, points), layers: coverageLayers(payload, infrastructure, nominal),
      changes: collect(features(payload.changes ?? emptyCollection(), 'changes').map(feature => mapped(feature, 'outline'))),
      comparison: { covered_area_delta_m2: number(delta.confirmed_m2), coverage_delta_pp: number(delta.k_min_pp) },
    };
  });
  return { version: 1, synthetic: metadata.synthetic, name: text(metadata.district_name, 'district_name'), generated_at: null, bounds,
    engine: { format: 'citylens-coverage/1', seed: number(metadata.seed), baseline_id: baselineId, notice: String(metadata.synthetic_notice ?? '') },
    cameras: cameraRows(baseline, configs, points), metrics: metrics(baseline), layers: coverageLayers(baseline, infrastructure, nominal), scenarios };
}
export async function loadEngineExport(index: unknown, indexUrl: string, signal?: AbortSignal): Promise<CoverageDataset> {
  const root = record(index, 'index');
  const base = new URL(indexUrl, typeof window === 'undefined' ? 'http://localhost/' : window.location.href);
  const fetchDocument = async (path: string) => {
    // Only relative export paths in the same directory may be supplied by an index.
    if (!/^(?:scenarios\/[a-zA-Z0-9_-]+\.json|cameras\.json|infrastructure\.geojson|camera_geometry\.geojson)$/.test(path)) throw new Error('Недопустимый путь экспорта ' + path);
    const response = await fetch(new URL(path, base), { signal: AbortSignal.any([...(signal ? [signal] : []), AbortSignal.timeout(30000)]), headers: { Accept: 'application/json' } });
    if (!response.ok) throw new Error(`Coverage Engine: ${path}, HTTP ${response.status}`);
    return response.json() as Promise<unknown>;
  };
  const entries = list(root.scenarios, 'index.scenarios').map(item => record(item, 'scenario entry'));
  if (entries.length === 0 || entries.length > 100) throw new Error('Некорректное количество сценариев');
  const [cameras, infrastructure, geometry] = await Promise.all(['cameras.json', 'infrastructure.geojson', 'camera_geometry.geojson'].map(fetchDocument));
  const payloads: unknown[] = [];
  for (let offset = 0; offset < entries.length; offset += 3) payloads.push(...await Promise.all(entries.slice(offset, offset + 3).map(entry => fetchDocument(text(entry.file, 'scenario.file')))));
  return adaptEngineExport(index, cameras, infrastructure, geometry, payloads);
}
