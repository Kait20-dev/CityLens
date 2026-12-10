import { Popup, type GeoJSONSource, type Map as LibreMap } from 'maplibre-gl';
import type { Point } from 'geojson';

export const CODD_LAYERS = ['codd-clusters', 'codd-points'];
// Public infrastructure stays separate from cameras registered in CityLens API.
export function addCoddCameras(map: LibreMap) {
  if (!map.getSource('codd-cameras')) map.addSource('codd-cameras', {
    type: 'geojson', data: '/data/codd-cameras.geojson', cluster: true,
    clusterMaxZoom: 15, clusterRadius: 40,
  });
  map.addLayer({ id: CODD_LAYERS[0], type: 'circle', source: 'codd-cameras', filter: ['has', 'point_count'], paint: {
    'circle-color': '#555555', 'circle-stroke-color': '#ffffff', 'circle-stroke-width': 1.5,
    'circle-radius': ['step', ['get', 'point_count'], 9, 20, 13, 100, 18],
  } });
  map.addLayer({ id: CODD_LAYERS[1], type: 'circle', source: 'codd-cameras', filter: ['!', ['has', 'point_count']], paint: {
    'circle-color': '#555555', 'circle-stroke-color': '#ffffff', 'circle-stroke-width': 1.5, 'circle-radius': 5,
  } });
  let popup: Popup | null = null, disposed = false;
  const enter = () => { map.getCanvas().style.cursor = 'pointer'; };
  const leave = () => { map.getCanvas().style.cursor = ''; };
  const pointClick = (event: import('maplibre-gl').MapLayerMouseEvent) => {
    const feature = event.features?.[0]; if (!feature) return;
    const [lon, lat] = (feature.geometry as Point).coordinates;
    const card = document.createElement('div');
    const title = document.createElement('strong'); title.textContent = 'Камера ФВФ ЦОДД №' + String(feature.properties.id);
    const coordinates = document.createElement('p'); coordinates.textContent = `${lat}° N, ${lon}° E`;
    const note = document.createElement('p'); note.textContent = 'Публичная точка инфраструктуры. Видео, статус и аналитика не предоставлены CityLens.';
    const link = document.createElement('a'); link.href = 'https://gucodd.mos.ru/infrastructure'; link.textContent = 'Источник: ЦОДД'; link.target = '_blank'; link.rel = 'noopener noreferrer';
    card.append(title, coordinates, note, link); popup?.remove();
    popup = new Popup({maxWidth:'280px'}).setLngLat([lon,lat]).setDOMContent(card).addTo(map);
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
    map.off('click',CODD_LAYERS[0],clusterClick);map.off('click',CODD_LAYERS[1],pointClick);
    for (const layer of CODD_LAYERS) {map.off('mouseenter',layer,enter);map.off('mouseleave',layer,leave);}
  };
}
