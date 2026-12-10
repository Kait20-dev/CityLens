import maplibregl from "maplibre-gl";
function mapStyle() {
  return document.documentElement.dataset.theme === "light"
    ? import.meta.env.VITE_MAP_STYLE_LIGHT_URL || "/map-style-light.json"
    : import.meta.env.VITE_MAP_STYLE_URL || "/map-style.json";
}
export function createMap(container: HTMLDivElement) {
  const map = new maplibregl.Map({
    container,
    center: [37.56, 55.76],
    zoom: 10.3,
    style: import.meta.env.VITE_OFFLINE_MAP === "true"
      ? { version: 8, sources: {}, layers: [{ id: "background", type: "background", paint: { "background-color": "#e6e9ed" } }] }
      : mapStyle(),
    attributionControl: { compact: true },
  });
  const changeTheme = () => { if (import.meta.env.VITE_OFFLINE_MAP !== "true") map.setStyle(mapStyle()); };
  window.addEventListener("citylens-theme", changeTheme);
  map.once("remove", () =>
    window.removeEventListener("citylens-theme", changeTheme),
  );
  return map;
}
