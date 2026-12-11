import { localCameraMedia } from './localCameraMedia';
import { publicCamera } from './cameraCatalog';
import type { DashboardCamera } from './model';
import { Popup, type GeoJSONSource, type Map as LibreMap } from 'maplibre-gl';
import type { Point } from 'geojson';

export const CODD_LAYERS = ['codd-clusters', 'codd-points', 'codd-counts'];
// Public infrastructure stays separate from cameras registered in CityLens API.
export function addCoddCameras(map: LibreMap, onOpenCamera?: (camera: DashboardCamera) => void) {
  if (!map.getSource('codd-cameras')) map.addSource('codd-cameras', {
    type: 'geojson', data: '/data/codd-cameras.geojson', promoteId: 'id', cluster: true,
    clusterMaxZoom: 15, clusterRadius: 40,
  });
  map.addLayer({ id: CODD_LAYERS[0], type: 'circle', source: 'codd-cameras', filter: ['has', 'point_count'], paint: {
    'circle-color': '#555555', 'circle-stroke-color': '#ffffff', 'circle-stroke-width': 1.5,
    'circle-radius': ['step', ['get', 'point_count'], 9, 20, 13, 100, 18],
  } });
  map.addLayer({ id: CODD_LAYERS[1], type: 'circle', source: 'codd-cameras', filter: ['!', ['has', 'point_count']], paint: {
    'circle-color': '#555555', 'circle-stroke-color': '#ffffff', 'circle-stroke-width': 1.5, 'circle-radius': 5,
  } });
  // Render count sprites locally: no remote glyph server or extra DOM markers.
  const countImage = ({id}: {id:string}) => {
    if (!/^codd-count-[1-9]\d*$/.test(id) || map.hasImage(id)) return;
    const canvas = document.createElement('canvas'); canvas.width = 80; canvas.height = 40;
    const context = canvas.getContext('2d'); if (!context) return;
    context.fillStyle = '#ffffff'; context.font = '600 24px sans-serif';
    context.textAlign = 'center'; context.textBaseline = 'middle';
    context.fillText(id.slice('codd-count-'.length), 40, 21, 64);
    map.addImage(id, context.getImageData(0,0,80,40), {pixelRatio:2});
  };
  map.on('styleimagemissing', countImage);
  map.addLayer({id:CODD_LAYERS[2],type:'symbol',source:'codd-cameras',filter:['has','point_count'],layout:{
    'icon-image':['concat','codd-count-',['to-string',['get','point_count']]],
    'icon-allow-overlap':true,'icon-ignore-placement':true,
  }});
  let popup: Popup | null = null, disposed = false;
  const enter = () => { map.getCanvas().style.cursor = 'pointer'; };
  const leave = () => { map.getCanvas().style.cursor = ''; };
  const pointClick = (event: import('maplibre-gl').MapLayerMouseEvent) => {
    const feature = event.features?.[0]; if (!feature) return;
    const [lon, lat] = (feature.geometry as Point).coordinates;
    const card = document.createElement('div');
    const title = document.createElement('strong'); title.textContent = 'Камера ФВФ ЦОДД №' + String(feature.properties.id);
    const identity = document.createElement('p'); identity.textContent = 'ID: CODD-' + String(feature.properties.id);
    const coordinates = document.createElement('p'); coordinates.textContent = `${lat}° N, ${lon}° E`;
    const note = document.createElement('p'); note.textContent = 'Публичная точка инфраструктуры. Видео, статус и аналитика не предоставлены CityLens.';
    const link = document.createElement('a'); link.href = 'https://gucodd.mos.ru/infrastructure'; link.textContent = 'Источник: ЦОДД'; link.target = '_blank'; link.rel = 'noopener noreferrer';
    const localMedia = localCameraMedia['CODD-' + String(feature.properties.id)];
    if (localMedia) {
      note.textContent = localMedia.label;
      const video = document.createElement('video');
      video.src = localMedia.src; video.muted = true; video.loop = true; video.autoplay = true; video.playsInline = true; video.controls = false;
      video.style.cssText = 'width:100%;aspect-ratio:16/9;object-fit:contain;background:#000';
      card.append(video);
      const open = document.createElement('button'); open.textContent = 'Открыть просмотр'; open.type = 'button';
      open.onclick = () => { onOpenCamera?.(publicCamera(Number(feature.properties.id),lon,lat)); popup?.remove(); };
      if (onOpenCamera) card.append(open);
    }
    card.append(title, identity, coordinates, note, link); popup?.remove();
    popup = new Popup({maxWidth:'320px'}).setLngLat([lon,lat]).setDOMContent(card).addTo(map);
    popup.on('close', () => { const video = card.querySelector('video'); if(video){video.pause();video.removeAttribute('src');video.load();} });
  };
  const clusterClick = async (event: import('maplibre-gl').MapLayerMouseEvent) => {
    const feature = event.features?.[0]; if (!feature) return;
    try {
      const zoom = await (map.getSource('codd-cameras') as GeoJSONSource).getClusterExpansionZoom(Number(feature.properties.cluster_id));
      if (!disposed) map.easeTo({center:(feature.geometry as Point).coordinates as [number,number],zoom});
    } catch { /* A style change can dispose the source during expansion. */ }
  };
  map.on('click', CODD_LAYERS[0], clusterClick); map.on('click', CODD_LAYERS[1], pointClick);
  for (const layer of CODD_LAYERS) {map.on('mouseenter',layer,enter);map.on('mouseleave',layer,leave);}
  return () => {
    disposed = true; popup?.remove();
    map.off('styleimagemissing', countImage);
    map.off('click',CODD_LAYERS[0],clusterClick);map.off('click',CODD_LAYERS[1],pointClick);
    for (const layer of CODD_LAYERS) {map.off('mouseenter',layer,enter);map.off('mouseleave',layer,leave);}
  };
}
