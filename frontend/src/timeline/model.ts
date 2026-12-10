import type { Metric, Sector } from "../dashboard/model";

// One measured (or missing) load reading. null always means "no measurement", never zero.
export interface LoadValues {
  density: number | null;
  flow: number | null;
  congestion: number | null;
}
export interface TimeWindow {
  start: string;
  end: string;
}
export interface TimelineFrame extends TimeWindow {
  // Keys follow Dashboard sector ids: `${cameraId}:${zoneId}`.
  sectors: Record<string, LoadValues>;
  cameras: Record<string, LoadValues>;
  // The request for this frame failed; its values are unknown, not empty.
  failed?: boolean;
}
export type TimelineSourceKind = "demo" | "timeline" | "batch" | "zones";
export interface TimelineData {
  frames: TimelineFrame[];
  stepMinutes: number;
  synthetic: boolean;
  source: TimelineSourceKind;
  warning: string | null;
}

export const STEP_OPTIONS = [15, 30, 60] as const;
export const DEFAULT_STEP_MINUTES = 30;
export const SPEED_OPTIONS = [1, 2, 4] as const;
export const EMPTY_LOAD: LoadValues = { density: null, flow: null, congestion: null };
const DAY_MS = 86_400_000;
const MAX_SCORE = 10;

// Windows of the selected UTC day, like the rest of the dashboard. Only complete windows
// are returned: an unfinished interval would mix measured and future time.
export function frameWindows(date: string, stepMinutes: number, nowMs = Date.now()): TimeWindow[] {
  const dayStart = Date.parse(date + "T00:00:00Z");
  const stepMs = stepMinutes * 60_000;
  if (!Number.isFinite(dayStart) || !(stepMs > 0)) return [];
  const limit = Math.min(dayStart + DAY_MS, Math.floor(nowMs / stepMs) * stepMs);
  const windows: TimeWindow[] = [];
  for (let from = dayStart; from + stepMs <= limit; from += stepMs)
    windows.push({ start: new Date(from).toISOString(), end: new Date(from + stepMs).toISOString() });
  return windows;
}

// Same 0–10 scale as the sector fill in CityMap, so bars and map colours agree.
export function metricScore(metric: Metric, values: LoadValues | undefined): number | null {
  const value = values?.[metric];
  if (value == null) return null;
  const score = metric === "density" ? value * 5 : metric === "flow" ? value / 200 : value;
  return Math.max(0, Math.min(MAX_SCORE, score));
}

function mean(values: (number | null)[]): number | null {
  const known = values.filter((v): v is number => v !== null);
  return known.length ? known.reduce((a, b) => a + b, 0) / known.length : null;
}

export function aggregate(values: LoadValues[]): LoadValues {
  return {
    density: mean(values.map((v) => v.density)),
    flow: mean(values.map((v) => v.flow)),
    congestion: mean(values.map((v) => v.congestion)),
  };
}

// A camera's load is the mean of its own zones; cameras without zones stay unmeasured.
export function camerasFromSectors(
  sectors: Record<string, LoadValues>,
  cameraIds: string[],
): Record<string, LoadValues> {
  const result: Record<string, LoadValues> = {};
  for (const id of cameraIds) {
    const own = Object.entries(sectors)
      .filter(([key]) => key.startsWith(id + ":"))
      .map(([, value]) => value);
    if (own.length) result[id] = aggregate(own);
  }
  return result;
}

export function cityScore(frame: TimelineFrame, metric: Metric): number | null {
  return mean(Object.values(frame.sectors).map((v) => metricScore(metric, v)));
}

// Sector geometry comes from the live dashboard; only readings are taken from the frame.
export function applyFrame(sectors: Sector[], frame: TimelineFrame): Sector[] {
  return sectors.map((sector) => ({
    ...sector,
    ...(frame.sectors[sector.id] ?? EMPTY_LOAD),
    timestamp: frame.end,
  }));
}

export function cameraScores(frame: TimelineFrame, cameraIds: string[], metric: Metric): Record<string, number | null> {
  return Object.fromEntries(cameraIds.map((id) => [id, metricScore(metric, frame.cameras[id])]));
}

// Five colour steps matching the map spectrum; null is drawn as "no data".
export function loadLevel(score: number | null): number | null {
  return score === null ? null : Math.min(4, Math.floor(score / 2.5));
}

export function timeLabel(iso: string): string {
  return new Date(iso).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
}
