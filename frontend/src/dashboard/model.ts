export type Metric = "density" | "flow" | "congestion";
export interface Sample {
  timestamp: string;
  people: number | null;
  density: number | null;
  flow: number | null;
  congestion: number | null;
}
export interface Zone {
  version?: number | null;
  method?: string;
  id: string;
  name: string;
  points: { x: number; y: number }[];
  length: number | null;
  width: number | null;
  area: number | null;
  confidence: number | null;
}
export interface DashboardCamera {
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
  summary: { peopleToday: number | null; averageDensity: number | null };
  services: { name: string; status: "online" | "offline" | "unknown" }[];
}
export interface Query {
  date: string;
  minutes: number;
  cameraId?: string;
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
    ? "—"
    : value.toLocaleString("ru-RU", { maximumFractionDigits: digits });
}
