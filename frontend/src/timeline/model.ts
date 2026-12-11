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
  forecast?: boolean;
  interpolated?: boolean;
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

// Moscow civil day, represented by UTC timestamps for existing Backend APIs.
export function dayWindows(date: string, stepMinutes: number): TimeWindow[] {
  const start = Date.parse(date + "T00:00:00+03:00"), step = stepMinutes * 60000;
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date) || !Number.isFinite(start) || !(step > 0) || DAY_MS % step !== 0 || step < 60000 || new Date(start + 10800000).toISOString().slice(0,10) !== date) return [];
  return Array.from({length:DAY_MS / step},(_,i)=>({start:new Date(start+i*step).toISOString(),end:new Date(start+(i+1)*step).toISOString()}));
}
export function frameWindows(date: string, stepMinutes: number, nowMs = Date.now()): TimeWindow[] {
  return dayWindows(date,stepMinutes).filter(window=>Date.parse(window.end)<=nowMs);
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
    predicted: frame.forecast === true,
    interpolated: frame.interpolated === true,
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
  return new Date(iso).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit", timeZone: "Europe/Moscow" });
}
