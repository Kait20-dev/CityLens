import { moscowDayStart, moscowToday } from "../moscowTime";
import {
  emptyDashboard,
  type Dashboard,
  type DashboardCamera,
  type Query,
  type Sector,
  type Sample,
} from "./model";
import { apiJSON, ApiError, mediaUrl } from "./client";
type Obj = Record<string, unknown>;
const obj = (v: unknown): Obj =>
  v !== null && typeof v === "object" && !Array.isArray(v) ? (v as Obj) : {};
const num = (v: unknown) =>
  typeof v === "number" && Number.isFinite(v) ? v : null;
const list = (v: unknown) => (Array.isArray(v) ? v : []);
export async function loadBackend(
  q: Query,
  signal: AbortSignal,
): Promise<{ data: Dashboard; warning: string | null }> {
  const warnings = new Set<string>();
  const day = moscowDayStart(q.date);
  let until = Math.min(day + 86400000, Math.floor(Date.now() / 5000) * 5000);
  // MOCK freezes its clock at startup; its historical Dashboard rejects later intervals.
  let sourceInfo: unknown = null;
  try { sourceInfo = await apiJSON("/api/v1/info", { signal }); } catch { /* Older servers may omit info. */ }
  if (obj(sourceInfo).synthetic === true) {
    const sources = await apiJSON("/api/v1/cameras", { signal });
    const first = obj(list(sources)[0]);
    if (typeof first.id === "string") {
      const telemetry = obj(await apiJSON("/api/v1/cameras/" + encodeURIComponent(first.id) + "/telemetry", { signal }));
      const stamp = typeof telemetry.timestamp === "string" ? Date.parse(telemetry.timestamp) : NaN;
      if (Number.isFinite(stamp)) { until = Math.min(until, stamp); warnings.add("MOCK: интервал ограничен временем синтетического набора, а не текущими часами."); }
    }
  }
  const since = Math.max(day, until - q.minutes * 60000);
  if (!Number.isFinite(since) || until - since < 60000) throw new Error("Выберите завершённый интервал не короче минуты");
  let batch: Obj | null = null;
  try {
    batch = obj(await apiJSON("/api/v1/dashboard?interval_start=" + encodeURIComponent(new Date(since).toISOString()) + "&interval_end=" + encodeURIComponent(new Date(until).toISOString()), { signal }));
    if (!batch.resources || typeof batch.resources !== "object") throw new Error("Некорректный Dashboard API");
  } catch (error) {
    // Older actual backend versions have no batch route. Never hide 401/5xx.
    if (!(error instanceof ApiError) || ![404, 405].includes(error.status)) throw error;
    warnings.add("Пакетный Dashboard API отсутствует; используются существующие REST-маршруты.");
  }
  const resources = obj(batch?.resources);
  async function get(path: string, required = false, direct = false): Promise<unknown> {
    try {
      const key = decodeURIComponent(path.split("?")[0]);
      if (!direct && Object.prototype.hasOwnProperty.call(resources, key)) return resources[key];
      if (batch && !direct && /\/(geometry|visibility|telemetry)$/.test(key)) return null;
      return await apiJSON(path, { signal });
    } catch (e) {
      if (signal.aborted || required) throw e;
      warnings.add(path.split("?")[0] + " недоступен");
      return null;
    }
  }
  const [raw, health, workers, info] = await Promise.all([
    get("/api/v1/cameras", true),
    get("/health"),
    get("/api/v1/workers"),
    sourceInfo ? Promise.resolve(sourceInfo) : get("/api/v1/info"),
  ]);
  if (!Array.isArray(raw)) throw new Error("PublicCamera: ожидался массив");
  const dayStart = day,
    now = until;
  const endMs = Math.min(dayStart + 86400000, now),
    startMs = Math.max(dayStart, endMs - q.minutes * 60000);
  if (endMs <= startMs) throw new Error("Выберите текущую или прошедшую дату");
  const end = new Date(endMs).toISOString(),
    start = new Date(startMs).toISOString(),
    interval =
      "?interval_start=" +
      encodeURIComponent(start) +
      "&interval_end=" +
      encodeURIComponent(end);
  const sectors: Sector[] = [];
  const series = list(batch?.history).map(obj);
  const history: Sample[] = series.map(s => ({
    timestamp: String(s.timestamp), people: num(s.people), density: num(s.density),
    flow: num(s.flow), congestion: num(s.congestion), crossings: num(s.crossings),
  }));
  const events: Dashboard["events"] = list(batch?.events).map((value, index) => {
    const event = obj(value);
    const zones = list(resources["/api/v1/cameras/" + event.camera_id + "/zones"]).map(obj);
    const line = zones.find(zone => zone.id === event.zone_id);
    const direction = event.direction === "forward" ? "Прямое направление" :
      event.direction === "backward" ? "Обратное направление" : "Направление не определено";
    return { id: [event.camera_id, event.timestamp, index].join(":"), cameraId: String(event.camera_id),
      timestamp: String(event.timestamp), type: "Пересечение линии", severity: "info",
      message: String(line?.name ?? event.zone_id) + " · " + direction };
  });
  const cameras = await Promise.all(
    raw.map(async (value) => {
      const c = obj(value);
      if (typeof c.id !== "string" || typeof c.name !== "string")
        throw new Error("Некорректный PublicCamera");
      const path = "/api/v1/cameras/" + encodeURIComponent(c.id);
      const detail = q.cameraId === c.id || (!q.cameraId && raw[0] === value);
      const [t, z, v, stats, media] = await Promise.all([
        get(path + "/telemetry"),
        get(path + "/zones"),
        get(path + "/visibility"),
        detail ? get(
          path +
            "/stats?interval_start=" +
            encodeURIComponent(new Date(dayStart).toISOString()) +
            "&interval_end=" +
            encodeURIComponent(end),
        ) : Promise.resolve([]),
        get(path + "/media"),
      ]);
      const telemetry = obj(t),
        visibility = obj(v ?? telemetry.visibility);
      const zones = list(z)
        .map(obj)
        .filter((z) => z.type === "polygon" && z.enabled === true);
      const selectedZone = (detail && zones.find(zone => zone.id === q.zoneId)) || zones[0];
      const readings = await Promise.all(
        zones.map(async (zone) => {
          const zp = path + "/zones/" + encodeURIComponent(String(zone.id));
          const [a, g, current] = await Promise.all([
            get(zp + "/analytics" + interval, false, detail && zone === selectedZone),
            get(zp + "/geometry"),
            detail && zone === selectedZone && q.date === moscowToday() ? get(zp + "/analytics", false, true) : Promise.resolve(null),
          ]);
          const geometry = { ...obj(g) };
          const analytics = obj(a);
          if (analytics.geometry_version != null && geometry.version !== analytics.geometry_version) {
            geometry.data_quality = "unavailable";
            warnings.add("Метрическая версия интервала не совпадает с текущей геометрией; размеры скрыты.");
          }
          return { zone, analytics, geometry, current: obj(current), path: zp };
        }),
      );
      for (const r of readings) {
        const geo = list(r.geometry.geo_polygon).map(obj);
        if (geo.length < 3) continue;
        const ring = geo.map((p) => [num(p.longitude), num(p.latitude)]);
        if (ring.some((p) => p.some((n) => n === null))) continue;
        const coords = ring as number[][];
        if (
          coords[0][0] !== coords.at(-1)![0] ||
          coords[0][1] !== coords.at(-1)![1]
        )
          coords.push([...coords[0]]);
        const usable =
          r.geometry.data_quality !== "unavailable" &&
          r.analytics.data_quality !== "unavailable";
        sectors.push({
          id: c.id + ":" + String(r.zone.id),
          name: String(r.zone.name),
          coordinates: [coords],
          density: usable ? num(r.analytics.density_per_m2) : null,
          flow: usable ? num(r.analytics.flow_per_min) : null,
          congestion: usable ? num(r.analytics.occupancy_score) : null,
          timestamp:
            typeof r.analytics.interval_end === "string"
              ? r.analytics.interval_end
              : end,
        });
      }
      const r = readings.find(reading => reading.zone === selectedZone);
      const a = r?.analytics ?? {},
        g = r?.geometry ?? {},
        zone = r?.zone;
      const history: Sample[] = [];
      if (r && (q.cameraId === c.id || (!q.cameraId && raw[0] === value))) {
        const bucketCount = 12;
        const batches = Array.from({ length: bucketCount }, (_, i) => ({
          from: startMs + ((endMs - startMs) * i) / bucketCount,
          to: startMs + ((endMs - startMs) * (i + 1)) / bucketCount,
        }));
        for (let offset = 0; offset < batches.length; offset += 4) {
          const part = await Promise.all(
            batches.slice(offset, offset + 4).map(async (w) => {
              const query =
                "?interval_start=" +
                encodeURIComponent(new Date(w.from).toISOString()) +
                "&interval_end=" +
                encodeURIComponent(new Date(w.to).toISOString());
              const value = obj(await get(r.path + "/analytics" + query, false, true));
              const bucket = series.find(s => s.timestamp === new Date(w.to).toISOString());
              return {
                timestamp: new Date(w.to).toISOString(),
                people: num(value.people_count),
                crossings: num(obj(bucket?.camera_crossings)[String(c.id)]),
                density: num(value.mean_density_per_m2),
                flow: num(value.flow_per_min),
                congestion: num(value.occupancy_score),
              };
            }),
          );
          history.push(...part);
        }
      }
      const loc = obj(c.location);
      const latitude = num(loc.latitude),
        longitude = num(loc.longitude);
      const usable = a.data_quality !== "unavailable";
      const current = r?.current ?? {};
      const currentDay = q.date === moscowToday();
      const currentPeople = detail && currentDay ? num(current.people_count) : usable ? num(a.people_count) : null;
      const currentDensity = detail && currentDay ? num(current.density_per_m2) : usable ? num(a.density_per_m2) : null;
      const m = obj(media);
      const mediaValue = { preview: mediaUrl(m.preview), live: mediaUrl(m.live), archive: mediaUrl(m.archive), processed: true };
      const normalizedPoints = (value: unknown) => list(value).map(obj).filter(p => num(p.x) !== null && num(p.y) !== null && Number(p.x) >= 0 && Number(p.x) <= 1 && Number(p.y) >= 0 && Number(p.y) <= 1).map(p => ({x: Number(p.x), y: Number(p.y)}));
      const uncertainty = obj(g.uncertainty);
      return {
        id: c.id,
        diagnostics: { telemetry, visibility, statistics: list(stats) },
        name: c.name,
        address: "Адрес не указан",
        location:
          latitude !== null && longitude !== null
            ? { latitude, longitude }
            : null,
        status:
          c.status === "online"
            ? "online"
            : c.status === "offline" || c.status === "disabled"
              ? "offline"
              : "unknown",
        previewUrl: mediaValue.preview,
        streamUrl: mediaValue.live ?? mediaValue.archive,
        media: mediaValue,
        peopleContext: detail && currentDay ? (currentPeople === null ? "unavailable" : "current") : detail || !batch ? "interval" : "mean",
        specificFlow: usable ? num(a.flow_per_min_per_m) : null,
        observedSeconds: num(a.observed_duration_sec),
        lines: list(z).map(obj).filter(line => line.type === "line" && line.enabled === true).map(line => ({id: String(line.id), name: String(line.name), points: normalizedPoints(line.points)})),
        observation: { coverage: num(visibility.coverage), status: typeof visibility.status === "string" ? visibility.status : "unknown", issues: Array.isArray(visibility.issues) ? visibility.issues.filter((issue): issue is string => typeof issue === "string") : null, blindZones: list(visibility.blind_zones).map(normalizedPoints).filter(points => points.length >= 3) },
        performance: { sourceFps: num(telemetry.source_fps), inferenceFps: num(telemetry.inference_fps), latencyMs: num(telemetry.processing_latency_ms), droppedFrames: num(telemetry.dropped_frames), mode: typeof telemetry.mode === "string" ? telemetry.mode : null, provider: typeof telemetry.execution_provider === "string" ? telemetry.execution_provider : null },
        fps: num(telemetry.inference_fps),
        people: currentPeople,
        density: currentDensity,
        flow: usable ? num(a.flow_per_min) : null,
        entries: num(obj(resources[path + "/directions"]).forward),
        exits: num(obj(resources[path + "/directions"]).backward),
        zones: zones.map(zone => ({ id: String(zone.id), name: String(zone.name) })),
        crossings: num(a.crossings),
        quality: null,
        dataQuality:
          typeof a.data_quality === "string" ? a.data_quality : "unavailable",
        visibilityStatus:
          typeof visibility.status === "string" ? visibility.status : "unknown",
        congestion: usable ? num(a.occupancy_score) : null,
        zone: zone
          ? {
              id: String(zone.id),
              version: num(g.version),
              method: typeof g.method === "string" ? g.method : "Нет данных",
              dataQuality: typeof g.data_quality === "string" ? g.data_quality : "unavailable",
              uncertainty: num(uncertainty.relative_min) !== null && num(uncertainty.relative_max) !== null ? {relativeMin: Number(uncertainty.relative_min), relativeMax: Number(uncertainty.relative_max)} : null,
              name: String(zone.name),
              points: normalizedPoints(g.polygon ?? zone.points),
              length: g.data_quality === "unavailable" ? null : num(g.length_m),
              width: g.data_quality === "unavailable" ? null : num(g.width_m),
              area: g.data_quality === "unavailable" ? null : num(g.area_m2),
              confidence: num(g.confidence),
            }
          : null,
        history,
      } satisfies DashboardCamera;
    }),
  );
  warnings.add(
    "Исходное видео и метрическая сетка недоступны. Пересечения считаются по событиям на линиях.",
  );
  if (!sectors.length)
    warnings.add(
      "Географические секторы отсутствуют: geometry.geo_polygon не заполнен; экранные полигоны не проецируются на карту.",
    );
  const densities = cameras
    .map((c) => c.density)
    .filter((v): v is number => v !== null);
  const services: Dashboard["services"] = [
    {
      name: "Backend",
      status: obj(health).status === "ok" ? "online" : "unknown",
    },
    ...list(workers).map((v) => {
      const w = obj(v);
      return {
        name: String(w.worker_id) + " · " + String(w.execution_provider),
        status: (w.status === "online"
          ? "online"
          : w.status === "offline"
            ? "offline"
            : "unknown") as "online" | "offline" | "unknown",
      };
    }),
  ];
  const peak = obj(batch?.peak);
  const place = cameras.find(c => c.id === peak.camera_id);
  const zone = place?.zones?.find(z => z.id === peak.zone_id);
  return {
    data: {
      ...emptyDashboard,
      timestamp: typeof batch?.timestamp === "string" ? batch.timestamp : end,
      cameras,
      sectors,
      events,
      history,
      summary: {
        peopleToday: null,
        peak: typeof peak.timestamp === "string" && typeof peak.camera_id === "string" && typeof peak.zone_id === "string"
          ? { timestamp: peak.timestamp, camera: place?.name ?? peak.camera_id, zone: zone?.name ?? peak.zone_id } : undefined,
        peakPeople: num(obj(batch?.metrics).peak_occupancy_people),
        averageDensity: batch ? num(obj(batch.metrics).mean_density_per_m2) : densities.length
          ? densities.reduce((a, b) => a + b, 0) / densities.length
          : null,
      },
      services,
      synthetic: obj(info).synthetic === true,
    },
    warning: [...warnings].join(" "),
  };
}
