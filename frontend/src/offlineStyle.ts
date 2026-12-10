import type { StyleSpecification } from 'maplibre-gl';
// No tiles, glyphs or sprites: exported district geometry is the basemap.
export function offlineStyle(light: boolean): StyleSpecification {
  return { version: 8, sources: {}, layers: [{ id: 'offline-background', type: 'background', paint: { 'background-color': light ? '#ececec' : '#151515' } }] };
}
