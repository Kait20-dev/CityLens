import {
  emptyDashboard,
  type Dashboard,
  type DashboardCamera,
  type Query,
  type Sector,
  type Sample,
} from "./model";
const base = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/$/, "");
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
  const day = Date.parse(q.date + "T00:00:00Z");
  const until = Math.min(day + 86400000, Math.floor(Date.now() / 5000) * 5000);
  const since = Math.max(day, until - q.minutes * 60000);
  const batchResponse = await fetch(base + "/api/v1/dashboard?interval_start=" +
    encodeURIComponent(new Date(since).toISOString()) + "&interval_end=" +
    encodeURIComponent(new Date(until).toISOString()), { signal, credentials: "same-origin" });
  if (!batchResponse.ok) throw new Error("Dashboard HTTP " + batchResponse.status);
  const batch = obj(await batchResponse.json());
  const resources = obj(batch.resources);

  async function get(path: string, required = false): Promise<unknown> {
    try {
      const key = decodeURIComponent(path.split("?")[0]);
      if (key in resources) return resources[key];
      if (!path.includes("?")) return null;
      const r = await fetch(base + path, {
        signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      if (!r.ok) throw new Error(`HTTP ${r.status}: ${path}`);
      return await r.json();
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
    get("/api/v1/info"),
  ]);
  if (!Array.isArray(raw)) throw new Error("PublicCamera: ожидался массив");
  const dayStart = Date.parse(q.date + "T00:00:00Z"),
    now = Date.now();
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
  const cameras = await Promise.all(
    raw.map(async (value) => {
      const c = obj(value);
      if (typeof c.id !== "string" || typeof c.name !== "string")
        throw new Error("Некорректный PublicCamera");
      const path = "/api/v1/cameras/" + encodeURIComponent(c.id);
      const [t, z, v, stats] = await Promise.all([
        get(path + "/telemetry"),
        get(path + "/zones"),
        get(path + "/visibility"),
        get(
          path +
            "/stats?interval_start=" +
            encodeURIComponent(new Date(dayStart).toISOString()) +
            "&interval_end=" +
            encodeURIComponent(end),
        ),
      ]);
      const telemetry = obj(t),
        visibility = obj(v);
      const zones = list(z)
        .map(obj)
        .filter((z) => z.type === "polygon" && z.enabled === true);
      const readings = await Promise.all(
        zones.map(async (zone) => {
          const zp = path + "/zones/" + encodeURIComponent(String(zone.id));
          const [a, g] = await Promise.all([
            get(zp + "/analytics" + interval),
            get(zp + "/geometry"),
          ]);
          return { zone, analytics: obj(a), geometry: obj(g), path: zp };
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
      const r = readings[0];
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
              const value = obj(await get(r.path + "/analytics" + query));
              return {
                timestamp: new Date(w.to).toISOString(),
                people: num(value.people_count),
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
        previewUrl: typeof obj(resources[path + "/media"]).preview === "string" ? obj(resources[path + "/media"]).preview as string : null,
        streamUrl: typeof obj(resources[path + "/media"]).live === "string" ? obj(resources[path + "/media"]).live as string :
          typeof obj(resources[path + "/media"]).archive === "string" ? obj(resources[path + "/media"]).archive as string : null,
        fps: num(telemetry.inference_fps),
        people: usable ? num(a.people_count) : null,
        density: usable ? num(a.density_per_m2) : null,
        flow: usable ? num(a.flow_per_min) : null,
        entries: null,
        exits: null,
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
              method:
                typeof g.method === "string" ? g.method : "Не предоставлена",
              name: String(zone.name),
              points: list(g.polygon ?? zone.points).map((p) => ({
                x: Number(obj(p).x),
                y: Number(obj(p).y),
              })),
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
    "Backend не предоставляет: медиапревью/трансляцию, адрес, раздельные вход/выход, журнал событий, уникальных людей за день и историю городских сводок.",
  );
  if (!sectors.length)
    warnings.add(
      "Географические секторы отсутствуют: geometry.geo_polygon не заполнен; экранные полигоны не проецируются на карту.",
    );
  if (Number(obj(batch.cache).age_ms) > 0) warnings.add("Срез из кеша, возраст " + String(obj(batch.cache).age_ms) + " мс");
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
  return {
    data: {
      ...emptyDashboard,
      timestamp: end,
      cameras,
      sectors,
      summary: {
        peopleToday: null,
        averageDensity: num(obj(batch.metrics).mean_density_per_m2),
      },
      services,
      synthetic: obj(info).synthetic === true,
    },
    warning: [...warnings].join(" "),
  };
}
