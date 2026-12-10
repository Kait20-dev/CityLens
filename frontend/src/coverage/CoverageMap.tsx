import { useEffect, useRef, useState } from 'react';
import { NavigationControl, ScaleControl, type Map as LibreMap, type GeoJSONSource, type MapLayerMouseEvent, type FilterSpecification } from 'maplibre-gl';
import { createMap } from '../map';
import { emptyCollection, layerDefinitions, type CoverageDataset, type CoverageSnapshot, type LayerId } from './model';

type Selection = { kind: 'camera'; id: string } | { kind: 'area'; id: string; layer: LayerId } | null;
export type CoverageSelection = Selection;
const sourceId = (id: string) => 'coverage-' + id;
const layerId = (id: string) => sourceId(id) + '-fill';
const colors = Object.fromEntries(layerDefinitions.map(item => [item.id, item.color]));
const analytic = ['nominal', 'actual', 'static_blind', 'dynamic_blind', 'degraded', 'unknown', 'overlap'];
// Infrastructure remains legible over transparent analytical polygons.
const drawOrder = ['streets', 'sidewalks', 'nominal', 'actual', 'overlap', 'static_blind', 'dynamic_blind', 'degraded', 'unknown', 'buildings', 'crossings', 'stops', 'obstacles'] as LayerId[];
function fitDistrict(map: LibreMap, dataset: CoverageDataset) {
  const left = map.getContainer().clientWidth > 600 ? 238 : 32;
  map.fitBounds([[dataset.bounds[0], dataset.bounds[1]], [dataset.bounds[2], dataset.bounds[3]]], { padding: { left, right: 48, top: 72, bottom: 60 }, duration: 0, maxZoom: 17 });
}
export function CoverageMap({ dataset, snapshot, visible, selection, focus, onSelect, comparison = true }: {
  dataset: CoverageDataset; snapshot: CoverageSnapshot; visible: Set<LayerId>; selection: Selection;
  comparison?: boolean;
  focus: { id: string; nonce: number } | null; onSelect: (selection: Selection) => void;
}) {
  const host = useRef<HTMLDivElement>(null), map = useRef<LibreMap | null>(null);
  const current = useRef({ dataset, snapshot, visible, selection, onSelect });
  current.current = { dataset, snapshot, visible, selection, onSelect };
  const [revision, setRevision] = useState(0), [error, setError] = useState(false), [zoom, setZoom] = useState(15);
  useEffect(() => {
    if (!host.current) return;
    let m: LibreMap;
    try { m = createMap(host.current, { offline: true }); } catch { setError(true); return; }
    map.current = m;
    m.addControl(new NavigationControl({ showCompass: true }), 'top-right');
    m.addControl(new ScaleControl({ unit: 'metric' }), 'bottom-left');
    fitDistrict(m, current.current.dataset);
    const onArea = (event: MapLayerMouseEvent) => {
      const p = event.features?.[0]?.properties;
      if (p?.id) current.current.onSelect({ kind: 'area', id: p.id, layer: event.features![0].layer.source.replace('coverage-', '') as LayerId });
    };
    const onCamera = (event: MapLayerMouseEvent) => {
      const p = event.features?.[0]?.properties;
      if (p?.id) current.current.onSelect({ kind: 'camera', id: p.id });
    };
    const pointer = () => { m.getCanvas().style.cursor = 'pointer'; };
    const leave = () => { m.getCanvas().style.cursor = ''; };
    m.on('error', () => setError(true));
    m.on('zoomend', () => setZoom(m.getZoom()));
    m.on('style.load', () => {
      // Local hatch images are generated once per style, no external sprites.
      for (const [id, color] of [['unknown', '#858585'], ['dynamic_blind', '#b886e5']] as const) {
        const canvas = document.createElement('canvas'); canvas.width = canvas.height = 8;
        const ctx = canvas.getContext('2d');
        if (ctx) {
          ctx.strokeStyle = color; ctx.lineWidth = 1.5;
          ctx.beginPath(); ctx.moveTo(-2, 6); ctx.lineTo(6, -2); ctx.moveTo(2, 10); ctx.lineTo(10, 2); ctx.stroke();
          m.addImage('coverage-hatch-' + id, ctx.getImageData(0, 0, 8, 8));
        }
      }
      for (const id of drawOrder) {
        const def = layerDefinitions.find(item => item.id === id)!;
        const src = sourceId(id);
        m.addSource(src, { type: 'geojson', data: emptyCollection() });
        m.addLayer({ id: layerId(id), type: 'fill', source: src, minzoom: def.minzoom,
          filter: ['all', ['==', ['geometry-type'], 'Polygon'], ['!', ['has', 'render']]], paint: { 'fill-color': colors[id], 'fill-opacity': id === 'nominal' ? 0.06 : analytic.includes(id) ? 0.3 : id === 'buildings' ? 0.94 : 0.75 } });
        if (id === 'unknown' || id === 'dynamic_blind') m.addLayer({ id: src + '-hatch', type: 'fill', source: src, minzoom: def.minzoom, paint: { 'fill-pattern': 'coverage-hatch-' + id, 'fill-opacity': 0.6 } });
        m.addLayer({ id: src + '-outline', type: 'line', source: src, minzoom: def.minzoom, filter: ['!=', ['get', 'render'], 'selection'],
          paint: { 'line-color': colors[id], 'line-width': analytic.includes(id) ? 1.2 : 1, ...(id === 'nominal' || id === 'degraded' ? { 'line-dasharray': [3, 2] } : {}) } });
        m.addLayer({ id: src + '-points', type: 'circle', source: src, minzoom: def.minzoom, filter: ['==', '$type', 'Point'], paint: { 'circle-radius': 4, 'circle-color': colors[id], 'circle-stroke-width': 1, 'circle-stroke-color': '#444444' } });
        if (analytic.includes(id)) {
          m.addLayer({ id: src + '-selected', type: 'line', source: src, filter: ['==', ['get', 'id'], ''], paint: { 'line-color': '#ffffff', 'line-width': 3, 'line-dasharray': [2, 1] } });
          m.on('click', layerId(id), onArea);
          m.on('mouseenter', layerId(id), pointer); m.on('mouseleave', layerId(id), leave);
        }
      }
      m.addSource('coverage-changes', {type: 'geojson', data: emptyCollection()});
      m.addLayer({id:'coverage-lost-fill',type:'fill',source:'coverage-changes',filter:['==',['get','engine_layer'],'lost_confirmed'],paint:{'fill-color':'#ed6868','fill-opacity':0.12}});
      m.addLayer({id:'coverage-lost-outline',type:'line',source:'coverage-changes',filter:['==',['get','engine_layer'],'lost_confirmed'],paint:{'line-color':'#ed6868','line-width':2.5,'line-dasharray':[2,1]}});
      const arrow = document.createElement('canvas'); arrow.width = arrow.height = 32;
      const arrowContext = arrow.getContext('2d');
      if (arrowContext) {
        arrowContext.strokeStyle = '#eeeeee'; arrowContext.lineWidth = 2;
        arrowContext.beginPath(); arrowContext.moveTo(16, 16); arrowContext.lineTo(16, 1); arrowContext.lineTo(11, 6); arrowContext.moveTo(16, 1); arrowContext.lineTo(21, 6); arrowContext.stroke();
        m.addImage('coverage-direction', arrowContext.getImageData(0, 0, 32, 32));
      }
      m.addSource('coverage-cameras', { type: 'geojson', data: emptyCollection(), cluster: true, clusterRadius: 40, clusterMaxZoom: 14 });
      m.addLayer({ id: 'coverage-camera-groups', type: 'circle', source: 'coverage-cameras', filter: ['has', 'point_count'], paint: { 'circle-radius': ['step', ['get', 'point_count'], 15, 10, 21], 'circle-color': '#4b4b4b', 'circle-stroke-color': '#eeeeee', 'circle-stroke-width': 2 } });
      m.addLayer({ id: 'coverage-camera-markers', type: 'circle', source: 'coverage-cameras', filter: ['!', ['has', 'point_count']], paint: { 'circle-radius': 7, 'circle-color': ['match', ['get', 'status'], 'online', '#38be83', 'degraded', '#e8c35c', 'offline', '#ed6868', '#9b9b9b'], 'circle-stroke-color': '#f5f5f5', 'circle-stroke-width': 2 } });
      m.addLayer({ id: 'coverage-camera-selection', type: 'circle', source: 'coverage-cameras', filter: ['==', ['get', 'id'], ''], paint: { 'circle-radius': 13, 'circle-color': '#ffffff', 'circle-opacity': 0, 'circle-stroke-color': '#ffffff', 'circle-stroke-width': 3 } });
      if (m.hasImage('coverage-direction')) m.addLayer({ id: 'coverage-camera-direction', type: 'symbol', source: 'coverage-cameras', minzoom: 17, filter: ['all', ['!', ['has', 'point_count']], ['!=', ['get', 'azimuth'], null]], layout: { 'icon-image': 'coverage-direction', 'icon-rotate': ['get', 'azimuth'], 'icon-rotation-alignment': 'map', 'icon-allow-overlap': true } });
      m.on('click', 'coverage-camera-markers', onCamera);
      m.on('mouseenter', 'coverage-camera-markers', pointer); m.on('mouseleave', 'coverage-camera-markers', leave);
      m.on('click', 'coverage-camera-groups', async (event) => {
        const feature = event.features?.[0];
        if (!feature || feature.geometry.type !== 'Point') return;
        const source = m.getSource('coverage-cameras') as GeoJSONSource;
        try {
          const next = await source.getClusterExpansionZoom(feature.properties.cluster_id);
          if (map.current === m) m.easeTo({ center: feature.geometry.coordinates as [number, number], zoom: next, duration: 250 });
        } catch { /* A newer source snapshot can invalidate a pending cluster. */ }
      });
      setRevision(value => value + 1); setError(false); setZoom(m.getZoom());
    });
    const observer = new ResizeObserver(() => m.resize()); observer.observe(host.current);
    return () => { observer.disconnect(); map.current = null; m.remove(); };
  }, []);
  useEffect(() => {
    const m = map.current;
    if (!m || !revision) return;
    setError(false);
    (m.getSource('coverage-changes') as GeoJSONSource | undefined)?.setData(snapshot.changes ?? emptyCollection());
    for (const id of drawOrder) (m.getSource(sourceId(id)) as GeoJSONSource | undefined)?.setData(snapshot.layers[id] ?? emptyCollection());
    (m.getSource('coverage-cameras') as GeoJSONSource | undefined)?.setData({ type: 'FeatureCollection', features: snapshot.cameras.filter(camera => camera.position).map(camera => ({ type: 'Feature', properties: { id: camera.id, name: camera.name, status: camera.status, azimuth: camera.azimuth_deg }, geometry: { type: 'Point', coordinates: camera.position! } })) });
  }, [snapshot, revision]);
  useEffect(() => {
    const m = map.current;
    if (!m || !revision) return;
    for (const id of drawOrder) {
      const src = sourceId(id), show = visible.has(id) ? 'visible' : 'none';
      for (const suffix of ['-fill', '-outline', '-points', '-hatch', '-selected']) if (m.getLayer(src + suffix)) m.setLayoutProperty(src + suffix, 'visibility', show);
      if (m.getLayer(src + '-selected')) {
        const filter: FilterSpecification = selection?.kind === 'camera'
          ? ['in', selection.id, ['coalesce', ['get', 'camera_ids'], ['literal', []]]]
          : ['==', ['get', 'id'], selection?.kind === 'area' && selection.layer === id ? selection.id : ''];
        m.setFilter(src + '-selected', filter);
      }
    }
    for (const id of ['coverage-camera-groups', 'coverage-camera-markers', 'coverage-camera-selection', 'coverage-camera-direction']) if (m.getLayer(id)) m.setLayoutProperty(id, 'visibility', visible.has('cameras') ? 'visible' : 'none');
    m.setFilter('coverage-camera-selection', ['==', ['get', 'id'], selection?.kind === 'camera' ? selection.id : '']);
  }, [visible, selection, revision]);
  useEffect(() => {
    if (!revision || !map.current) return;
    for (const id of ['coverage-lost-fill','coverage-lost-outline']) map.current.setLayoutProperty(id,'visibility',comparison ? 'visible' : 'none');
  }, [comparison, revision]);
  useEffect(() => {
    if (!revision) return;
    if (map.current) fitDistrict(map.current, dataset);
  }, [dataset, revision]);
  useEffect(() => {
    if (!focus || !revision) return;
    const camera = current.current.snapshot.cameras.find(item => item.id === focus.id);
    if (camera?.position) map.current?.easeTo({ center: camera.position, zoom: 18, duration: matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 300 });
  }, [focus, revision]);
  return <div className="coverage-map" aria-label="Интерактивная карта покрытия">
    <div ref={host} className="coverage-map-canvas" />
    <div className="coverage-map-caption"><b>{zoom < 15 ? 'Район' : zoom < 17 ? 'Квартал' : 'Камера'}</b><span>Локальная схема · WGS84{dataset.synthetic ? ' · MOCK' : ''}</span></div>
    <button className="coverage-fit" onClick={() => { if (map.current) fitDistrict(map.current, current.current.dataset); }}>Показать район</button>
    {error && <div className="coverage-map-error" role="alert">Не удалось отобразить геометрию карты. Проверьте WebGL и данные.</div>}
    <div className="coverage-map-hint">Колесо — масштаб · Перетаскивание — перемещение · Нажмите на камеру или полигон</div>
  </div>;
}
