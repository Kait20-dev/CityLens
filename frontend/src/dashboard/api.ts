import { moscowDayStart } from "../moscowTime";
import { loadBackend } from "./backend";
import { type Dashboard, type DashboardCamera, type Query } from "./model";
import { demoDashboard } from "./demo";
export const mode = import.meta.env.VITE_DATA_MODE === "api" ? "api" : "demo";
async function get(path: string, signal: AbortSignal): Promise<unknown> {
  const r = await fetch(path, {
    signal,
    headers: { Accept: "application/json" },
    credentials: "same-origin",
  });
  if (!r.ok)
    throw new Error(
      `HTTP ${r.status}: ${new URL(path, location.href).pathname}`,
    );
  return r.json();
}
function object(v: unknown): v is Record<string, unknown> {
  return !!v && typeof v === "object" && !Array.isArray(v);
}
function validNumber(v: unknown) {
  return v === null || (typeof v === "number" && Number.isFinite(v));
}
export function validateSnapshot(v: unknown): asserts v is Dashboard {
  if (
    !object(v) ||
    typeof v.timestamp !== "string" ||
    !Number.isFinite(Date.parse(v.timestamp))
  )
    throw new Error("Некорректная дата snapshot");
  for (const field of ["cameras", "sectors", "events", "history", "services"])
    if (!Array.isArray(v[field])) throw new Error("Некорректное поле " + field);
  if (
    !object(v.summary) ||
    !validNumber(v.summary.peopleToday) ||
    !validNumber(v.summary.averageDensity)
  )
    throw new Error("Некорректная сводка");
  for (const c of v.cameras as unknown[]) {
    if (
      !object(c) ||
      typeof c.id !== "string" ||
      typeof c.name !== "string" ||
      typeof c.address !== "string" ||
      !["online", "offline", "unknown"].includes(String(c.status)) ||
      !Array.isArray(c.history)
    )
      throw new Error("Некорректная камера");
    for (const k of [
      "fps",
      "people",
      "density",
      "flow",
      "entries",
      "exits",
      "quality",
    ])
      if (!validNumber(c[k]))
        throw new Error("Некорректная метрика камеры: " + k);
    if (c.media !== undefined && (!object(c.media) || typeof c.media.processed !== "boolean" || ["preview", "live", "archive"].some(key => c.media && object(c.media) && c.media[key] !== null && (typeof c.media[key] !== "string" || !/^https?:|^\/(?!\/)/.test(c.media[key] as string))))) throw new Error("Некорректные данные Media API");
    if (c.observation !== undefined) {
      if (!object(c.observation) || !validNumber(c.observation.coverage) || typeof c.observation.status !== "string" || c.observation.issues !== null && (!Array.isArray(c.observation.issues) || c.observation.issues.some(issue => typeof issue !== "string")) || !Array.isArray(c.observation.blindZones)) throw new Error("Некорректная видимость");
      for (const polygon of c.observation.blindZones) if (!Array.isArray(polygon) || polygon.some(p => !object(p) || typeof p.x !== "number" || typeof p.y !== "number" || p.x < 0 || p.x > 1 || p.y < 0 || p.y > 1)) throw new Error("Некорректные области видимости");
    }
    if (c.performance !== undefined && (!object(c.performance) || ["sourceFps", "inferenceFps", "latencyMs", "droppedFrames"].some(key => !object(c.performance) || !validNumber(c.performance[key])))) throw new Error("Некорректная телеметрия");
    if (object(c.performance)) for (const key of ["mode", "provider"]) if (c.performance[key] !== null && typeof c.performance[key] !== "string") throw new Error("Некорректный режим обработки");
    if (c.lines !== undefined && (!Array.isArray(c.lines) || c.lines.some(line => !object(line) || typeof line.id !== "string" || typeof line.name !== "string" || !Array.isArray(line.points) || line.points.some(p => !object(p) || typeof p.x !== "number" || typeof p.y !== "number" || !Number.isFinite(p.x) || !Number.isFinite(p.y) || p.x < 0 || p.x > 1 || p.y < 0 || p.y > 1)))) throw new Error("Некорректные контрольные линии");
    if (object(c.zone) && c.zone.uncertainty != null && (!object(c.zone.uncertainty) || !validNumber(c.zone.uncertainty.relativeMin) || c.zone.uncertainty.relativeMin === null || !validNumber(c.zone.uncertainty.relativeMax) || c.zone.uncertainty.relativeMax === null)) throw new Error("Некорректная погрешность калибровки");

    if (
      c.location !== null &&
      (!object(c.location) ||
        typeof c.location.latitude !== "number" ||
        typeof c.location.longitude !== "number" ||
        Math.abs(c.location.latitude) > 90 ||
        Math.abs(c.location.longitude) > 180)
    )
      throw new Error("Некорректные координаты камеры");
    for (const k of ["previewUrl", "streamUrl"])
      if (
        c[k] !== null &&
        (typeof c[k] !== "string" || !/^https?:|^\//.test(c[k] as string))
      )
        throw new Error("Некорректный URL");
    if (
      c.zone !== null &&
      (!object(c.zone) ||
        !Array.isArray(c.zone.points) ||
        c.zone.points.some(
          (p) =>
            !object(p) ||
            typeof p.x !== "number" ||
            typeof p.y !== "number" ||
            p.x < 0 ||
            p.x > 1 ||
            p.y < 0 ||
            p.y > 1,
        ))
    )
      throw new Error("Некорректная зона");
  }
  for (const s of v.sectors as unknown[]) {
    if (
      !object(s) ||
      typeof s.id !== "string" ||
      typeof s.name !== "string" ||
      !Array.isArray(s.coordinates) ||
      !s.coordinates.length
    )
      throw new Error("Некорректный сектор");
    for (const k of ["density", "flow", "congestion"])
      if (!validNumber(s[k])) throw new Error("Некорректная нагрузка");
    if (
      s.congestion !== null &&
      ((s.congestion as number) < 0 || (s.congestion as number) > 10)
    )
      throw new Error("congestion вне диапазона 0–10");
    for (const ring of s.coordinates) {
      if (
        !Array.isArray(ring) ||
        ring.length < 4 ||
        ring.some(
          (p) =>
            !Array.isArray(p) ||
            p.length < 2 ||
            !Number.isFinite(p[0]) ||
            !Number.isFinite(p[1]) ||
            Math.abs(p[0]) > 180 ||
            Math.abs(p[1]) > 90,
        ) ||
        JSON.stringify(ring[0]) !== JSON.stringify(ring[ring.length - 1])
      )
        throw new Error("Некорректный WGS84 Polygon");
    }
  }
  for (const list of [
    v.history,
    ...(v.cameras as DashboardCamera[]).map((c) => c.history),
  ] as unknown[][])
    for (const p of list) {
      if (
        !object(p) ||
        typeof p.timestamp !== "string" ||
        !Number.isFinite(Date.parse(p.timestamp)) ||
        ["people", "density", "flow", "congestion"].some(
          (k) => !validNumber(p[k]),
        )
      )
        throw new Error("Некорректная история");
    }
  for (const e of v.events as unknown[])
    if (
      !object(e) ||
      typeof e.id !== "string" ||
      typeof e.cameraId !== "string" ||
      typeof e.timestamp !== "string" ||
      typeof e.type !== "string" ||
      typeof e.message !== "string" ||
      !["info", "warning", "critical"].includes(String(e.severity))
    )
      throw new Error("Некорректное событие");
  for (const s of v.services as unknown[])
    if (
      !object(s) ||
      typeof s.name !== "string" ||
      !["online", "offline", "unknown"].includes(String(s.status))
    )
      throw new Error("Некорректный сервис");
}
export async function loadDashboard(
  q: Query,
  signal: AbortSignal,
): Promise<{ data: Dashboard; warning: string | null }> {
  if (mode === "demo") return { data: demoDashboard(q), warning: null };
  const snapshot = import.meta.env.VITE_DASHBOARD_URL;
  const start = new Date(moscowDayStart(q.date)).toISOString(),
    end = new Date(Date.parse(start) + 86400000).toISOString();
  if (snapshot) {
    const url = new URL(snapshot, location.origin);
    url.searchParams.set("interval_start", start);
    url.searchParams.set("interval_end", end);
    url.searchParams.set("window_minutes", String(q.minutes));
    const data = await get(url.toString(), signal);
    validateSnapshot(data);
    return { data, warning: null };
  }
  return loadBackend(q, signal);
}
