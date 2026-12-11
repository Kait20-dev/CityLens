export type Metric = "density" | "flow" | "congestion";
export interface Sample {
  crossings?: number | null;
  timestamp: string;
  people: number | null;
  density: number | null;
  flow: number | null;
  congestion: number | null;
}
export interface Zone {
  version?: number | null;
  method?: string;
  dataQuality?: string;
  uncertainty?: { relativeMin: number; relativeMax: number } | null;
  id: string;
  name: string;
  points: { x: number; y: number }[];
  length: number | null;
  width: number | null;
  area: number | null;
  confidence: number | null;
}
export interface CameraMedia {
  preview: string | null;
  live: string | null;
  archive: string | null;
  processed: boolean;
}
export interface DashboardCamera {
  zones?: {id: string; name: string}[];
  media?: CameraMedia;
  specificFlow?: number | null;
  observedSeconds?: number | null;
  peopleContext?: 'current' | 'interval' | 'mean' | 'unavailable';
  lines?: { id: string; name: string; points: { x: number; y: number }[] }[];
  observation?: { coverage: number | null; status: string; issues: string[] | null; blindZones: { x: number; y: number }[][] };
  performance?: { sourceFps: number | null; inferenceFps: number | null; mode: string | null; provider: string | null; latencyMs: number | null; droppedFrames: number | null };
  diagnostics?: {
    telemetry: Record<string, unknown>;
    visibility: Record<string, unknown>;
    statistics: unknown[];
  };
  crossings?: number | null;
  congestion?: number | null;
  dataQuality?: string;
  visibilityStatus?: string;
  id: string;
  name: string;
  address: string;
  location: { latitude: number; longitude: number } | null;
  status: "online" | "offline" | "unknown";
  previewUrl: string | null;
  streamUrl: string | null;
  fps: number | null;
  people: number | null;
  density: number | null;
  flow: number | null;
  entries: number | null;
  exits: number | null;
  quality: number | null;
  zone: Zone | null;
  history: Sample[];
}
export interface Sector {
  predicted?: boolean;
  interpolated?: boolean;
  id: string;
  name: string;
  coordinates: number[][][];
  density: number | null;
  flow: number | null;
  congestion: number | null;
  timestamp: string;
}
export interface CityEvent {
  id: string;
  cameraId: string;
  timestamp: string;
  type: string;
  message: string;
  severity: "info" | "warning" | "critical";
}
export interface Dashboard {
  synthetic?: boolean;
  timestamp: string;
  cameras: DashboardCamera[];
  sectors: Sector[];
  events: CityEvent[];
  history: Sample[];
  summary: { peopleToday: number | null; peakPeople?: number | null; peak?: { timestamp: string; camera: string; zone: string }; averageDensity: number | null };
  services: { name: string; status: "online" | "offline" | "unknown" }[];
}
export interface Query {
  date: string;
  minutes: number;
  cameraId?: string;
  zoneId?: string;
}
export const emptyDashboard: Dashboard = {
  timestamp: "",
  cameras: [],
  sectors: [],
  events: [],
  history: [],
  summary: { peopleToday: null, averageDensity: null },
  services: [],
};
export function display(value: number | null | undefined, digits = 0) {
  return value == null
    ? "Нет данных"
    : value.toLocaleString("ru-RU", { maximumFractionDigits: digits });
}
