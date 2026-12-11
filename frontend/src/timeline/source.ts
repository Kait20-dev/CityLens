import type { Sector } from "../dashboard/model";
import { apiJSON, ApiError } from "../dashboard/client";
import { demoTimeline } from "./demo";
import {
  camerasFromSectors,
  frameWindows,
  type LoadValues,
  type TimeWindow,
  type TimelineData,
  type TimelineFrame,
} from "./model";

export interface TimelineRequest {
  date: string;
  stepMinutes: number;
  sectors: Sector[];
  cameraIds: string[];
  nowMs?: number;
}
type Obj = Record<string, unknown>;
const CONCURRENCY = 4;
const obj = (v: unknown): Obj => (v !== null && typeof v === "object" && !Array.isArray(v) ? (v as Obj) : {});
const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);
const missingRoute = (e: unknown) => e instanceof ApiError && (e.status === 404 || e.status === 405);
const authError = (e: unknown) => e instanceof ApiError && (e.status === 401 || e.status === 403);
const ANALYTICS_KEY = /^\/api\/v1\/cameras\/([^/]+)\/zones\/([^/]+)\/analytics$/;

// Zone analytics → load. Data the backend marks unavailable is hidden, as in backend.ts.
export function analyticsLoad(value: unknown): LoadValues {
  const a = obj(value);
  if (a.data_quality === "unavailable") return { density: null, flow: null, congestion: null };
  return { density: num(a.density_per_m2), flow: num(a.flow_per_min), congestion: num(a.occupancy_score) };
}

const interval = (w: TimeWindow) =>
  "interval_start=" + encodeURIComponent(w.start) + "&interval_end=" + encodeURIComponent(w.end);

async function mapLimit<T, R>(items: T[], fn: (item: T) => Promise<R>): Promise<R[]> {
  const results = new Array<R>(items.length);
  let next = 0;
  const worker = async () => {
    while (next < items.length) {
      const index = next++;
      results[index] = await fn(items[index]);
    }
  };
  await Promise.all(Array.from({ length: Math.min(CONCURRENCY, items.length) }, worker));
  return results;
}

// Proposed contract (not yet in contracts/openapi.yaml): one response with every frame.
// GET /api/v1/timeline?interval_start&interval_end&step_sec →
// { synthetic, frames: [{ interval_start, interval_end, zones: [{ camera_id, zone_id, ...zone analytics }] }] }
export function parseTimelineResponse(value: unknown, cameraIds: string[]): { frames: TimelineFrame[]; synthetic: boolean } {
  const body = obj(value);
  if (!Array.isArray(body.frames)) throw new Error("Некорректный Timeline API: нет frames");
  const frames = body.frames.map((raw) => {
    const f = obj(raw);
    if (typeof f.interval_start !== "string" || typeof f.interval_end !== "string" || !Array.isArray(f.zones))
      throw new Error("Некорректный кадр Timeline API");
    const sectors: Record<string, LoadValues> = {};
    for (const zone of f.zones.map(obj))
      if (typeof zone.camera_id === "string" && typeof zone.zone_id === "string")
        sectors[zone.camera_id + ":" + zone.zone_id] = analyticsLoad(zone);
    return { start: f.interval_start, end: f.interval_end, sectors, cameras: camerasFromSectors(sectors, cameraIds) };
  });
  return { frames, synthetic: body.synthetic === true };
}

// Batch Dashboard keys zone analytics by REST path; sector ids are `${camera}:${zone}`.
export function sectorsFromBatch(value: unknown): Record<string, LoadValues> {
  const resources = obj(obj(value).resources);
  const sectors: Record<string, LoadValues> = {};
  for (const [key, reading] of Object.entries(resources)) {
    const match = ANALYTICS_KEY.exec(key);
    if (match) sectors[decodeURIComponent(match[1]) + ":" + decodeURIComponent(match[2])] = analyticsLoad(reading);
  }
  return sectors;
}

async function fromZones(w: TimeWindow, sectors: Sector[], signal: AbortSignal) {
  const result: Record<string, LoadValues> = {};
  // Zones of one frame are requested sequentially; frames already run in parallel.
  for (const sector of sectors) {
    const split = sector.id.indexOf(":");
    if (split < 0) continue;
    const path = "/api/v1/cameras/" + encodeURIComponent(sector.id.slice(0, split)) + "/zones/" +
      encodeURIComponent(sector.id.slice(split + 1)) + "/analytics?" + interval(w);
    result[sector.id] = analyticsLoad(await apiJSON(path, { signal }));
  }
  return result;
}

async function loadFrames(request: TimelineRequest, windows: TimeWindow[], signal: AbortSignal): Promise<TimelineData> {
  let source: "batch" | "zones" = "batch";
  let synthetic = false;
  const fetchSectors = async (w: TimeWindow) => {
    if (source === "zones") return fromZones(w, request.sectors, signal);
    const batch = await apiJSON("/api/v1/dashboard?" + interval(w), { signal });
    if (obj(batch).synthetic === true) synthetic = true;
    return sectorsFromBatch(batch);
  };
  const failures: unknown[] = [];
  const frame = async (w: TimeWindow): Promise<TimelineFrame> => {
    try {
      const sectors = await fetchSectors(w);
      return { ...w, sectors, cameras: camerasFromSectors(sectors, request.cameraIds) };
    } catch (error) {
      // Auth and cancellation stop the whole load; other failures mark only this frame.
      if (signal.aborted || authError(error)) throw error;
      failures.push(error);
      return { ...w, sectors: {}, cameras: {}, failed: true };
    }
  };
  // Probe the first window to choose a route before fanning out.
  let first: TimelineFrame;
  try {
    const sectors = await fetchSectors(windows[0]);
    first = { ...windows[0], sectors, cameras: camerasFromSectors(sectors, request.cameraIds) };
  } catch (error) {
    if (!missingRoute(error)) throw error;
    source = "zones";
    first = await frame(windows[0]);
  }
  const frames = [first, ...(await mapLimit(windows.slice(1), frame))];
  if (frames.every((f) => f.failed)) throw failures[0] instanceof Error ? failures[0] : new Error("Не удалось загрузить таймлайн");
  const notes = [
    source === "zones" ? "Пакетный Dashboard API отсутствует; кадры собраны из аналитики отдельных зон." : null,
    failures.length ? `Не загружено кадров: ${failures.length} из ${frames.length}.` : null,
  ].filter(Boolean);
  return { frames, stepMinutes: request.stepMinutes, synthetic, source, warning: notes.join(" ") || null };
}

export async function loadTimeline(
  request: TimelineRequest,
  signal: AbortSignal,
  mode: "demo" | "api",
  snapshotUrl?: string,
): Promise<TimelineData> {
  if (mode === "demo")
    return demoTimeline(request.date, request.stepMinutes, request.sectors, request.cameraIds, request.nowMs);
  if (snapshotUrl) throw new Error("Таймлайн недоступен для статического snapshot: нужен Backend API");
  const windows = frameWindows(request.date, request.stepMinutes, request.nowMs);
  if (!windows.length)
    return { frames: [], stepMinutes: request.stepMinutes, synthetic: false, source: "batch", warning: null };
  const range = { start: windows[0].start, end: windows.at(-1)!.end };
  try {
    const body = await apiJSON("/api/v1/timeline?" + interval(range) + "&step_sec=" + request.stepMinutes * 60, { signal });
    const parsed = parseTimelineResponse(body, request.cameraIds);
    const frames = windows.map(window => parsed.frames.find(frame => Date.parse(frame.start) === Date.parse(window.start) && Date.parse(frame.end) === Date.parse(window.end)) ?? { ...window, sectors: {}, cameras: {} });
    return { frames, synthetic: parsed.synthetic, stepMinutes: request.stepMinutes, source: "timeline", warning: null };
  } catch (error) {
    if (!missingRoute(error)) throw error;
  }
  return loadFrames(request, windows, signal);
}
