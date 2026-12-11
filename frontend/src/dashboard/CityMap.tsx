import { clockTime } from "../moscowTime";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  LngLatBounds,
  Marker,
  NavigationControl,
  ScaleControl,
  type GeoJSONSource,
  type Map as LibreMap,
} from "maplibre-gl";
import { createMap } from "../map";
import type { Metric, Sector, DashboardCamera } from "./model";
import { display } from "./model";
import { addCoddCameras, CODD_LAYERS } from "./coddCameras";
import { animateSectorLoads } from "./animateSectorLoads";
import { loadLevel } from "../timeline/model";
import { detailLevel, detailSectors } from "./sectorDetail";
function paintLoad(element: HTMLElement, name: string, score: number | null | undefined) {
  if (score === undefined) {
    delete element.dataset.load;
    element.title = name;
    return;
  }
  element.dataset.load = String(loadLevel(score) ?? "none");
  element.title = name + " · загрузка " + (score === null ? "нет измерения" : display(score, 1) + " / 10");
}
export function CityMap({
  cameras = [],
  onCamera,
  sectors,
  metric,
  mini = false,
  transitionMs = 180,
  onOpenCamera,
  cameraLoad,
  illustrative = false,
}: {
  cameras?: DashboardCamera[];
  onCamera?: (id: string) => void;
  sectors: Sector[];
  metric: Metric;
  mini?: boolean;
  transitionMs?: number;
  onOpenCamera?: (camera: DashboardCamera) => void;
  cameraLoad?: Record<string, number | null>;
  illustrative?: boolean;
}) {
  const callback = useRef(onCamera); callback.current = onCamera;
  const openCameraRef = useRef(onOpenCamera); openCameraRef.current = onOpenCamera;
  const host = useRef<HTMLDivElement>(null),
    map = useRef<LibreMap | null>(null);
  const [coddVisible, setCoddVisible] = useState(true);
  const [offline, setOffline] = useState(import.meta.env.VITE_OFFLINE_MAP === "true");
  const [ready, setReady] = useState(0),
    [error, setError] = useState(false),
    [hover, setHover] = useState<Sector | null>(null),
    [detail, setDetail] = useState(0);
  const shapeCache = useRef(sectors);
  if(shapeCache.current.length!==sectors.length||sectors.some((sector,i)=>shapeCache.current[i].id!==sector.id||shapeCache.current[i].coordinates!==sector.coordinates))shapeCache.current=sectors;
  const sectorGeometry=shapeCache.current;
  const detailedSectors = useMemo(() => detail === 0 ? [] : [
    ...detailSectors(sectorGeometry, 1).map(sector => ({ sector, level: 1 })),
    ...(detail > 1 ? detailSectors(sectors, 2).map(sector => ({ sector, level: 2 })) : []),
  ], [sectorGeometry, detail]);
  const geometry = useRef<Sector[]>([]);
  const drawnLoads = useRef(new Map<string,number|null>());
  const payload = useRef({ sectors });
  payload.current = { sectors };
  const markers = useRef(new Map<string, { element: HTMLElement; name: string }>()),
    load = useRef(cameraLoad);
  load.current = cameraLoad;
  const framed = useRef(false);
  useEffect(() => {
    if (!host.current) return;
    let m: LibreMap;
    try {
      m = createMap(host.current, { onFallback: () => setOffline(true) });
    } catch {
      setError(true);
      return;
    }
    map.current = m;
    m.setCenter([37.6, 55.75]);
    m.setZoom(mini ? 8.3 : 9.25);
    const updateDetail = () => setDetail(mini ? 0 : detailLevel(m.getZoom()));
    m.on("zoomend", updateDetail);
    if (!mini) {
      m.addControl(new NavigationControl({ showCompass: false }), "top-left");
      m.addControl(new ScaleControl({ unit: "metric" }), "bottom-left");
    }
    // A failed tile or sprite does not break the map; only a missing style does.
    m.on("error", event => {
      if (!m.getStyle()?.layers.length) setError(true);
      else if ("sourceId" in event) console.warn("Ошибка ресурса карты", event.error.message);
    });
    m.on("style.load", () => {
      geometry.current = []; drawnLoads.current.clear();
      m.addSource("sectors", {
        type: "geojson",
        generateId: true,
        data: { type: "FeatureCollection", features: [] },
      });
      m.addSource("sector-details", {
        type: "geojson",
        data: { type: "FeatureCollection", features: [] },
      });
      m.addLayer({
        id: "sector-fill",
        type: "fill",
        source: "sectors",
        paint: {
          "fill-color": [
            "case",
            ["!", ["coalesce", ["feature-state", "known"], false]],
            "#6f6f6f",
            [
              "interpolate",
              ["linear"],
              ["coalesce", ["feature-state", "value"], 0],
              0,
              "#1ed680",
              2.5,
              "#89df35",
              5,
              "#ffe43b",
              7.5,
              "#ff8b21",
              10,
              "#f32945",
            ],
          ],
          "fill-opacity": 0.61,
        },
      });
      m.addLayer({
        id: "sector-lines",
        type: "line",
        source: "sectors",
        paint: {
          "line-color": "#c7c7c7",
          "line-width": 0.5,
          "line-opacity": 0.25,
        },
      });
      // Only outlines subdivide. The measured parent always provides one
      // continuous fill, avoiding gaps and dark patches from stacked opacity.
      m.addLayer({
        id: "sector-detail-lines",
        type: "line",
        source: "sector-details",
        paint: {
          "line-color": "#c7c7c7",
          "line-width": ["case", ["==", ["get", "level"], 1], 0.7, 0.5],
          "line-opacity": ["case", ["==", ["get", "level"], 1], 0.32, 0.22],
        },
      });
      m.on("mousemove", "sector-fill", (e) => {
        m.getCanvas().style.cursor = "pointer";
        const id = e.features?.[0]?.properties?.id;
        setHover(payload.current.sectors.find((s) => s.id === id) ?? null);
      });
      m.on("mouseleave", "sector-fill", () => {
        m.getCanvas().style.cursor = "";
        setHover(null);
      });
      setReady((value) => value + 1);
      setError(false);
    });
    const observer = new ResizeObserver(([entry]) => {
      if (entry.contentRect.width > 0 && entry.contentRect.height > 0) m.resize();
    });
    observer.observe(host.current);
    return () => {
      observer.disconnect();
      m.remove();
      map.current = null;
    };
  }, [mini]);
  useEffect(() => {
    if (!ready || !map.current) return;
    const m=map.current,source=m.getSource("sectors") as GeoJSONSource|undefined;
    if(!source)return;
    const previous=geometry.current;
    if(previous.length!==sectors.length||sectors.some((sector,i)=>previous[i].id!==sector.id||previous[i].coordinates!==sector.coordinates)){
      m.removeFeatureState({source:'sectors'});drawnLoads.current.clear();geometry.current=sectors;
      source.setData({type:'FeatureCollection',features:sectors.map((sector,index)=>({type:'Feature',id:index,properties:{id:sector.id},geometry:{type:'Polygon',coordinates:sector.coordinates}}))});
    }
    const scores=new Map(sectors.map((sector,index)=>[String(index),sector[metric]===null?null:Math.max(0,Math.min(10,metric==='density'?sector.density!*5:metric==='flow'?sector.flow!/200:sector.congestion!))]));
    const reduced=window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    return animateSectorLoads(m,drawnLoads.current,scores,mini||reduced?0:transitionMs);
  }, [sectors,metric,ready,mini,transitionMs]);
  useEffect(() => {
    if (!ready || !map.current) return;
    const source = map.current.getSource("sector-details") as GeoJSONSource | undefined;
    source?.setData({
      type: "FeatureCollection",
      features: detailedSectors.map(({ sector, level }) => ({
        type: "Feature" as const,
        properties: { id: sector.id, level },
        geometry: { type: "Polygon" as const, coordinates: sector.coordinates },
      })),
    });
  }, [detailedSectors, ready]);
  useEffect(() => {
    if (!ready || !map.current || mini) return;
    const added = cameras
      .filter((c) => c.location)
      .map((c) => {
        const el = document.createElement("button");
        el.className = "map-camera " + c.status;
        el.type = "button";
        el.setAttribute("aria-label", c.name);
        el.innerHTML =
          '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="3" y="6" width="13" height="12" rx="2"/><path d="m16 10 5-3v10l-5-3"/><circle cx="9" cy="12" r="2"/></svg>';
        el.onclick = () => callback.current?.(c.id);
        markers.current.set(c.id, { element: el, name: c.name });
        paintLoad(el, c.name, load.current === undefined ? undefined : (load.current[c.id] ?? null));
        return new Marker({ element: el })
          .setLngLat([c.location!.longitude, c.location!.latitude])
          .addTo(map.current!);
      });
    const elements = markers.current;
    // Show located CityLens cameras once, e.g. a LIVE camera outside Moscow.
    const located = cameras.filter((c) => c.location);
    if (!illustrative && !framed.current && located.length) {
      framed.current = true;
      const bounds = new LngLatBounds();
      for (const c of located) bounds.extend([c.location!.longitude, c.location!.latitude]);
      const view = map.current.getBounds();
      if (!located.some((c) => view.contains([c.location!.longitude, c.location!.latitude])))
        map.current.fitBounds(bounds, { padding: 80, maxZoom: 14, duration: 0 });
    }
    return () => {
      added.forEach((m) => m.remove());
      elements.clear();
    };
  }, [cameras, ready, mini, illustrative]);
  useEffect(() => {
    if (ready && illustrative && !mini) map.current?.jumpTo({ center: [37.6, 55.75], zoom: 9.25 });
  }, [ready, illustrative, mini]);
  useEffect(() => {
    for (const [id, { element, name }] of markers.current)
      paintLoad(element, name, cameraLoad === undefined ? undefined : (cameraLoad[id] ?? null));
  }, [cameraLoad]);
  useEffect(() => {
    if (!ready || !map.current || mini) return;
    return addCoddCameras(map.current, camera => openCameraRef.current?.(camera));
  }, [ready, mini]);
  useEffect(() => {
    if (!ready || !map.current || mini) return;
    for (const id of CODD_LAYERS) if (map.current.getLayer(id)) map.current.setLayoutProperty(id, 'visibility', coddVisible ? 'visible' : 'none');
  }, [ready, mini, coddVisible]);
  return (
    <div className={"city-map " + (mini ? "mini" : "")}>
      <div ref={host} className="map-canvas" />
      {error && (
        <div className="map-notice">
          Не удалось загрузить карту. Проверьте подключение.
        </div>
      )}
      {!mini && (
        <>
          {sectors.some(sector=>sector.predicted) && <div className="map-forecast-label" role="status">Прогноз · не измерения</div>}
          <div className="codd-layer-toggle">
            {illustrative && <div className="map-places">
              <button onClick={() => map.current?.jumpTo({center:[37.6,55.75],zoom:9.25})}>Секторы Москвы · Демо</button>
              {cameras.some(c => c.location) && <button onClick={() => {
                const bounds = new LngLatBounds();
                for (const c of cameras) if (c.location) bounds.extend([c.location.longitude,c.location.latitude]);
                map.current?.fitBounds(bounds,{padding:48,maxZoom:14,duration:0});
              }}>К камерам</button>}
            </div>}
            <label><span><input type="checkbox" checked={coddVisible} onChange={event => setCoddVisible(event.target.checked)} /> ЦОДД · 3 879 камер ФВФ</span><small>Публичные точки · без аналитики CityLens</small></label>
          </div>
          {offline && <div className="map-offline-label">Локальная подложка · без внешних тайлов</div>}
          <div className="map-legend">
            <b>
              {metric === "density"
                ? "Плотность, чел./м²"
                : metric === "flow"
                  ? "Поток, чел./мин"
                  : "Загруженность, 1–10"}
            </b>
            <div className="spectrum" aria-hidden="true">
              {[0, 1, 2, 3, 4].map((level) => (
                <i key={level} />
              ))}
            </div>
            <div className="legend-values">
              <span>Низкая</span>
              <span>Высокая</span>
            </div>
          </div>
          {hover && (
            <div className="sector-tip">
              <b>{hover.name}</b>
              {hover.interpolated && <small>Промежуточный цвет · визуальный переход</small>}
              {hover.predicted && <small>Прогноз · оценка Frontend</small>}
              {detail > 0 && <small>Детализация сетки · измерение исходного сектора</small>}
              {illustrative ? <small>Демонстрационная сетка Москвы</small> : detail > 0 && <small>Детализация сетки · измерение исходного сектора</small>}
              <span>
                {display(hover[metric], 2)}{" "}
                {metric === "density"
                  ? "чел./м²"
                  : metric === "flow"
                    ? "чел./мин"
                    : "/ 10"}
              </span>
              <small>
                {illustrative ? "Демо" : hover[metric] === null
                  ? "Нет измерения"
                  : clockTime(hover.timestamp) + " МСК"}
              </small>
            </div>
          )}
          {sectors.length === 0 && (
            <div className="map-empty">Нет данных о секторах</div>
          )}
        </>
      )}
    </div>
  );
}
