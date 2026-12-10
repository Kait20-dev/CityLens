import type { FeatureCollection, Geometry } from 'geojson';

export const layerDefinitions = [
  { id: 'buildings', name: 'Здания', color: '#888888', minzoom: 0 },
  { id: 'streets', name: 'Улицы', color: '#707070', minzoom: 0 },
  { id: 'sidewalks', name: 'Тротуары', color: '#b2b2b2', minzoom: 15 },
  { id: 'crossings', name: 'Пешеходные переходы', color: '#eeeeee', minzoom: 16 },
  { id: 'stops', name: 'Остановки', color: '#a5a5a5', minzoom: 15 },
  { id: 'obstacles', name: 'Препятствия', color: '#555555', minzoom: 16 },
  { id: 'cameras', name: 'Камеры', color: '#ffffff', minzoom: 0 },
  { id: 'nominal', name: 'Номинальные поля зрения', color: '#b8c5c6', minzoom: 16 },
  { id: 'actual', name: 'Фактическое покрытие', color: '#38be83', minzoom: 0 },
  { id: 'static_blind', name: 'Статические слепые зоны', color: '#ed6868', minzoom: 0 },
  { id: 'dynamic_blind', name: 'Динамические слепые зоны', color: '#b886e5', minzoom: 0 },
  { id: 'degraded', name: 'Ухудшенная видимость', color: '#e8c35c', minzoom: 0 },
  { id: 'unknown', name: 'Неизвестное покрытие', color: '#9b9b9b', minzoom: 0 },
  { id: 'overlap', name: 'Перекрытия наблюдения', color: '#38c4c6', minzoom: 0 },
] as const;
export type LayerId = typeof layerDefinitions[number]['id'];
export type CoverageProperties = { id: string; name: string; camera_ids?: string[]; render?: 'outline' | 'selection'; engine_layer?: string };
export type CoverageCollection = FeatureCollection<Geometry, CoverageProperties>;
export type CameraStatus = 'online' | 'offline' | 'degraded' | 'unknown';
export interface CoverageCamera {
  id: string;
  name: string;
  status: CameraStatus;
  position: [number, number] | null;
  height_m: number | null;
  azimuth_deg: number | null;
  tilt_deg: number | null;
  horizontal_fov_deg: number | null;
  vertical_fov_deg: number | null;
  useful_range_m: number | null;
  nominal_area_m2: number | null;
  actual_area_m2: number | null;
  unique_area_m2: number | null;
  redundant_area_m2: number | null;
  potential_loss_m2: number | null;
  potential_loss_pp: number | null;
  has_redundancy: boolean | null;
}
export interface CoverageMetrics {
  coverage_pct: number | null;
  covered_area_m2: number | null;
  blind_area_m2: number | null;
  redundant_pct: number | null;
  unknown_area_m2: number | null;
  working_cameras: number | null;
  degraded_cameras: number | null;
}
export interface CoverageScenario {
  id: string;
  name: string;
  description: string;
  kind: 'camera_off' | 'glare' | 'mass_failure' | 'infrastructure';
  camera_ids: string[];
  metrics: CoverageMetrics;
  camera_overrides: CoverageCamera[];
  layers: Partial<Record<LayerId, CoverageCollection>>;
  changes?: CoverageCollection;
  comparison: { covered_area_delta_m2: number | null; coverage_delta_pp: number | null };
}
export interface CoverageDataset {
  version: 1;
  synthetic: boolean;
  name: string;
  generated_at: string | null;
  engine?: { format: string; seed: number | null; baseline_id: string; notice: string };
  bounds: [number, number, number, number];
  cameras: CoverageCamera[];
  metrics: CoverageMetrics;
  layers: Partial<Record<LayerId, CoverageCollection>>;
  scenarios: CoverageScenario[];
}
export interface CoverageSnapshot {
  changes?: CoverageCollection;
  cameras: CoverageCamera[];
  metrics: CoverageMetrics;
  layers: Partial<Record<LayerId, CoverageCollection>>;
}
export function snapshotFor(data: CoverageDataset, scenarioId: string): CoverageSnapshot {
  const scenario = data.scenarios.find(item => item.id === scenarioId);
  return scenario ? {
    cameras: data.cameras.map(camera => scenario.camera_overrides.find(item => item.id === camera.id) ?? camera),
    metrics: scenario.metrics,
    layers: { ...data.layers, ...scenario.layers },
    changes: scenario.changes,
  } : data;
}
export const emptyCollection = (): CoverageCollection => ({ type: 'FeatureCollection', features: [] });
export function formatValue(value: number | null, unit = '', digits = 1): string {
  return value == null ? 'Нет данных' : `${value.toLocaleString('ru-RU', { maximumFractionDigits: digits })}${unit ? ' ' + unit : ''}`;
}
