import maplibregl from 'maplibre-gl';
export function createMap(container: HTMLDivElement) {
 return new maplibregl.Map({container,center:[37.56,55.76],zoom:10.3,style:import.meta.env.VITE_MAP_STYLE_URL || '/map-style.json',attributionControl:{compact:true}});
}
