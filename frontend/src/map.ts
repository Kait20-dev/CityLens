import maplibregl, { type StyleSpecification } from "maplibre-gl";
import { canPatchStyle, changedPaint } from "./mapTheme";
import { offlineStyle } from "./offlineStyle";
const styles = new Map<string, Promise<StyleSpecification>>();
function styleUrl() {
  return document.documentElement.dataset.theme === "light"
    ? import.meta.env.VITE_MAP_STYLE_LIGHT_URL || "/map-style-light.json"
    : import.meta.env.VITE_MAP_STYLE_URL || "/map-style.json";
}
function loadStyle(url: string) {
  let pending = styles.get(url);
  if (!pending) {
    pending = fetch(url)
      .then(async (response) => {
        if (!response.ok) throw new Error("Map style HTTP " + response.status);
        return (await response.json()) as StyleSpecification;
      })
      .catch((error) => {
        styles.delete(url);
        throw error;
      });
    styles.set(url, pending);
  }
  return pending;
}
export function createMap(container: HTMLDivElement, options: { offline?: boolean; onFallback?: () => void } = {}) {
  const offline = options.offline ?? import.meta.env.VITE_OFFLINE_MAP === "true";
  const localStyle = () => offlineStyle(document.documentElement.dataset.theme === "light");
  let local = offline;
  const map = new maplibregl.Map({
    container,
    center: [37.56, 55.76],
    zoom: 10.3,
    style: offline ? localStyle() : undefined,
    attributionControl: { compact: true },
  });
  let removed = false,
    version = 0;
  if (!offline) {
    void loadStyle(styleUrl()).then(style => {
      if (!removed) map.setStyle(style);
    }).catch(error => {
      if (removed) return;
      console.warn("Не удалось загрузить подложку карты", error);
      local = true;
      options.onFallback?.();
      map.setStyle(localStyle());
    });
  }
  let pendingUrl: string | null = null;
  async function updateStyle() {
    const request = ++version,
      url = styleUrl();
    try {
      const target = local ? localStyle() : await loadStyle(url);
      if (removed || request !== version) return;
      if (!map.getStyle() || !map.isStyleLoaded()) {
        pendingUrl = url;
        return;
      }
      const current = map.getStyle();
      if (canPatchStyle(current, target)) {
        for (const change of changedPaint(current, target))
          map.setPaintProperty(change.id, change.property, change.value);
      } else {
        map.setStyle(target, { diff: false });
      }
    } catch (error) {
      if (!removed) console.warn("Не удалось сменить стиль карты", error);
    }
  }
  map.on("idle", () => {
    if (pendingUrl) {
      pendingUrl = null;
      void updateStyle();
    }
  });
  // Warm both palettes once. Later toggles need no network requests.
  if (!offline) for (const url of [
    import.meta.env.VITE_MAP_STYLE_URL || "/map-style.json",
    import.meta.env.VITE_MAP_STYLE_LIGHT_URL || "/map-style-light.json",
  ])
    void loadStyle(url).catch(() => {});
  const changeTheme = () => void updateStyle();
  window.addEventListener("citylens-theme", changeTheme);
  map.once("remove", () => {
    removed = true;
    version++;
    window.removeEventListener("citylens-theme", changeTheme);
  });
  return map;
}
