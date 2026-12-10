// CityLens Coverage — демонстрационный стенд.
//
// Все площади, проценты, разности и рейтинги вычисляет ядро на Rust
// (документы data/*.json или ответ POST /api/evaluate). Здесь только
// отображение: стили слоёв, форматирование чисел и выбор, что показать.
// Единственная геометрия в браузере — ограничивающие прямоугольники для
// перемещения карты и точки привязки подписей.

import * as maplibregl from './vendor/maplibre-gl/maplibre-gl.mjs';

const DATA = 'data/';
const params = new URLSearchParams(location.search);

const CATEGORY = {
  triple_plus: { label: 'Резервировано ≥ 3 камерами', color: '#3b82f6' },
  double: { label: 'Резервировано 2 камерами', color: '#1fc7b6' },
  single: { label: 'Подтверждено одной камерой', color: '#34c77b' },
  degraded_only: { label: 'Только ухудшенное наблюдение', color: '#f2c94c' },
  unknown: { label: 'Неизвестно: нет достоверных сведений', color: '#8f99a8' },
  blind: { label: 'Подтверждённо слепая зона', color: '#ef5350' },
};
const CATEGORY_ORDER = ['triple_plus', 'double', 'single', 'degraded_only', 'unknown', 'blind'];

const PROFILE = {
  good: 'хорошее покрытие',
  redundant: 'избыточное покрытие',
  insufficient: 'недостаточное покрытие',
  partial_occlusion: 'частичное перекрытие зданиями',
  critical_single_camera: 'зависимость от одной камеры',
  insufficient_data: 'недостаточно сведений',
};
const STATUS = { online: 'в работе', degraded: 'ухудшена', offline: 'отключена', unknown: 'неизвестно' };
const ENVELOPE = {
  exact: 'поза измерена',
  approximate: 'поза приближённая',
  position_only: 'известно только место',
  unlocated: 'место неизвестно',
};
const MOUNT = { pole: 'опора', facade: 'фасад', mast: 'мачта', traffic_light: 'светофор' };
const ZONE_KIND = {
  sidewalk: 'тротуар', crosswalk: 'переход', plaza: 'площадь', park_path: 'дорожка сквера',
  transit_stop: 'остановка', courtyard: 'двор', passage: 'проход', yard: 'двор', intersection: 'перекрёсток',
};

const ui = {
  live: false,
  index: null,
  infra: null,
  camGeom: null,
  cameraProps: new Map(),
  scenarioId: null, // выбранный сценарий или кадр хронологии
  current: null, // показываемый документ
  before: null, // документ «до» для сравнения
  view: 'after',
  camera: null,
  pending: [],
  playing: false,
  timer: null,
  visibleCats: new Set(CATEGORY_ORDER),
  busy: false,
};
const cache = new Map();

// ---------- утилиты ----------

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
const nf0 = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 0 });
const nf1 = new Intl.NumberFormat('ru-RU', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const zero = (v, eps) => (Math.abs(v) < eps ? 0 : v);
const m2 = (v) => `${nf0.format(zero(v, 0.5))} м²`;
const pct = (v) => `${nf1.format(zero(v, 0.05))} %`;
const signed = (v, f, eps) => { const x = zero(v, eps); return `${x > 0 ? '+' : ''}${f(x)}`; };
const dm2 = (v) => `${signed(v, nf0.format, 0.5)} м²`;
const dpp = (v) => `${signed(v, nf1.format, 0.05)} п.п.`;
const cls = (v, eps = 0.05) => (v < -eps ? 'neg' : v > eps ? 'pos' : 'muted');

async function getJSON(path) {
  if (cache.has(path)) return cache.get(path);
  const p = fetch(DATA + path).then((r) => {
    if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
    return r.json();
  });
  cache.set(path, p);
  try {
    return await p;
  } catch (e) {
    cache.delete(path);
    throw e;
  }
}

function bboxOf(geometry) {
  const b = [Infinity, Infinity, -Infinity, -Infinity];
  const walk = (c) => {
    if (typeof c[0] === 'number') {
      b[0] = Math.min(b[0], c[0]); b[1] = Math.min(b[1], c[1]);
      b[2] = Math.max(b[2], c[0]); b[3] = Math.max(b[3], c[1]);
    } else c.forEach(walk);
  };
  walk(geometry.coordinates);
  return [[b[0], b[1]], [b[2], b[3]]];
}
const center = (bb) => [(bb[0][0] + bb[1][0]) / 2, (bb[0][1] + bb[1][1]) / 2];

// Точка подписи квартала: центр тяжести внешнего кольца наибольшего полигона
// (только для размещения текста; на малом участке градусы можно считать плоскими).
function labelPoint(geometry) {
  const polys = geometry.type === 'MultiPolygon' ? geometry.coordinates : [geometry.coordinates];
  let best = null;
  for (const poly of polys) {
    const ring = poly[0];
    let a = 0; let cx = 0; let cy = 0;
    for (let i = 0; i < ring.length - 1; i++) {
      const [x0, y0] = ring[i];
      const [x1, y1] = ring[i + 1];
      const k = x0 * y1 - x1 * y0;
      a += k; cx += (x0 + x1) * k; cy += (y0 + y1) * k;
    }
    if (a !== 0 && (!best || Math.abs(a) > best.a)) best = { a: Math.abs(a), p: [cx / (3 * a), cy / (3 * a)] };
  }
  return best ? best.p : center(bboxOf(geometry));
}
const emptyFC = () => ({ type: 'FeatureCollection', features: [] });

function setMode(text, kind) {
  const el = $('mode');
  el.textContent = text;
  el.className = `mode ${kind}`;
}

// ---------- карта ----------

const map = new maplibregl.Map({
  container: 'map',
  style: { version: 8, sources: {}, layers: [{ id: 'bg', type: 'background', paint: { 'background-color': '#0b0f15' } }] },
  center: [3, 55],
  zoom: 15,
  attributionControl: false,
  preserveDrawingBuffer: true,
  maxPitch: 70,
});
// Событие load срабатывает один раз; подписка сразу после создания карты,
// чтобы не пропустить его, пока загружаются данные.
const mapLoaded = new Promise((resolve) => map.once('load', resolve));
// Для отладки и автоматических скриншотов.
window.citylens = { map, ui };
map.addControl(new maplibregl.AttributionControl({ compact: true, customAttribution: 'Синтетическая подложка CityLens · MapLibre GL JS' }));
map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), 'top-right');
map.addControl(new maplibregl.ScaleControl({ unit: 'metric' }), 'bottom-left');

function hatch(color, background, size = 8, width = 1.6) {
  const c = document.createElement('canvas');
  c.width = c.height = size;
  const g = c.getContext('2d');
  if (background) {
    g.fillStyle = background;
    g.fillRect(0, 0, size, size);
  }
  g.strokeStyle = color;
  g.lineWidth = width;
  g.beginPath();
  for (const o of [-size, 0, size]) {
    g.moveTo(o, size);
    g.lineTo(o + size, 0);
  }
  g.stroke();
  return g.getImageData(0, 0, size, size);
}

const statusColor = ['match', ['coalesce', ['feature-state', 'status'], ['get', 'configured_status']],
  'online', '#e8f1ff', 'degraded', '#f2c94c', 'offline', '#ef5350', 'unknown', '#8f99a8', '#e8f1ff'];

function addLayers() {
  map.addImage('hatch-gray', hatch('rgba(175,184,198,0.95)', 'rgba(143,153,168,0.14)'));
  map.addImage('hatch-violet', hatch('rgba(184,124,255,0.95)', 'rgba(160,102,232,0.18)', 8, 2));
  map.addImage('hatch-orange', hatch('rgba(255,159,28,0.7)', null, 10, 1.2));
  map.addImage('hatch-dark', hatch('rgba(0,0,0,0.55)', 'rgba(20,24,32,0.35)', 6, 1.5));

  map.addSource('infra', { type: 'geojson', data: ui.infra });
  map.addSource('cameras', {
    type: 'geojson',
    promoteId: 'camera_id',
    data: { type: 'FeatureCollection', features: ui.infra.features.filter((f) => f.properties.layer === 'camera') },
  });
  map.addSource('coverage', { type: 'geojson', data: emptyFC() });
  map.addSource('changes', { type: 'geojson', data: emptyFC() });
  map.addSource('camgeom', { type: 'geojson', data: ui.camGeom });
  map.addSource('camdyn', { type: 'geojson', data: emptyFC() });

  const L = (layer) => map.addLayer(layer);
  const inf = (name, extra = []) => ['all', ['==', ['get', 'layer'], name], ...extra];

  // Подложка.
  const basemap = { carriageway: '#1a202b', median: '#232c39', lawn: '#13241a', water: '#0c1f33', tram_track: '#2a2e38' };
  for (const [kind, color] of Object.entries(basemap)) {
    L({ id: `base-${kind}`, type: 'fill', source: 'infra', filter: inf('basemap', [['==', ['get', 'kind'], kind]]), paint: { 'fill-color': color } });
  }
  L({ id: 'district', type: 'line', source: 'infra', filter: inf('district_boundary'), paint: { 'line-color': '#3a4a60', 'line-width': 1.2, 'line-dasharray': [4, 3] } });
  L({ id: 'blocks-line', type: 'line', source: 'infra', filter: inf('block'), paint: { 'line-color': '#2e3d55', 'line-width': 1 } });
  L({ id: 'zones-fill', type: 'fill', source: 'infra', filter: inf('zone'), paint: { 'fill-color': '#1b2534', 'fill-opacity': 0.9 } });

  // Покрытие: взаимоисключающие категории.
  const catColor = ['match', ['get', 'layer'], ...CATEGORY_ORDER.flatMap((k) => [k, CATEGORY[k].color]), '#000'];
  L({
    id: 'cov-cat', type: 'fill', source: 'coverage', filter: catFilter(),
    paint: { 'fill-color': catColor, 'fill-opacity': ['match', ['get', 'layer'], 'unknown', 0.22, 0.62] },
  });
  L({ id: 'cov-unknown', type: 'fill', source: 'coverage', filter: ['==', ['get', 'layer'], 'unknown'], paint: { 'fill-pattern': 'hatch-gray' } });
  L({ id: 'cov-dynamic', type: 'fill', source: 'coverage', filter: ['==', ['get', 'layer'], 'dynamic_blind'], paint: { 'fill-pattern': 'hatch-violet' } });
  L({ id: 'cov-dynamic-line', type: 'line', source: 'coverage', filter: ['==', ['get', 'layer'], 'dynamic_blind'], paint: { 'line-color': '#b87cff', 'line-width': 1.4 } });
  L({ id: 'cov-static-line', type: 'line', source: 'coverage', filter: ['==', ['get', 'layer'], 'static_blind'], layout: { visibility: 'none' }, paint: { 'line-color': '#ff8a80', 'line-width': 1, 'line-dasharray': [2, 2] } });
  L({ id: 'cov-possible-line', type: 'line', source: 'coverage', filter: ['==', ['get', 'layer'], 'possible'], layout: { visibility: 'none' }, paint: { 'line-color': '#dfe7f2', 'line-width': 1, 'line-dasharray': [3, 2] } });
  L({ id: 'cov-redundant-line', type: 'line', source: 'coverage', filter: ['==', ['get', 'layer'], 'redundant'], layout: { visibility: 'none' }, paint: { 'line-color': '#1fc7b6', 'line-width': 1.4 } });
  L({ id: 'zones-line', type: 'line', source: 'infra', filter: inf('zone'), paint: { 'line-color': '#4a5b74', 'line-width': 0.6, 'line-opacity': 0.8 } });

  // Изменения «до/после».
  L({ id: 'chg-lost', type: 'fill', source: 'changes', filter: ['==', ['get', 'layer'], 'lost_confirmed'], layout: { visibility: 'none' }, paint: { 'fill-color': '#ff3b30', 'fill-opacity': 0.75 } });
  L({ id: 'chg-gained', type: 'fill', source: 'changes', filter: ['==', ['get', 'layer'], 'gained_confirmed'], layout: { visibility: 'none' }, paint: { 'fill-color': '#34c77b', 'fill-opacity': 0.8 } });
  L({ id: 'chg-unknown', type: 'fill', source: 'changes', filter: ['==', ['get', 'layer'], 'newly_unknown'], layout: { visibility: 'none' }, paint: { 'fill-pattern': 'hatch-gray' } });
  L({ id: 'chg-blind', type: 'line', source: 'changes', filter: ['==', ['get', 'layer'], 'newly_blind'], layout: { visibility: 'none' }, paint: { 'line-color': '#ffd0cc', 'line-width': 1.6 } });

  // Препятствия.
  const obstacleColor = ['match', ['get', 'kind'], 'tree_canopy', '#1f5135', 'arch', '#36404f', 'wall', '#56606f', 'fence', '#56606f', '#2a3342'];
  L({
    id: 'obstacles', type: 'fill', source: 'infra', filter: inf('obstacle'),
    paint: { 'fill-color': obstacleColor, 'fill-opacity': ['match', ['get', 'kind'], 'tree_canopy', 0.45, 'arch', 0.55, 0.95] },
  });
  L({ id: 'obstacles-line', type: 'line', source: 'infra', filter: inf('obstacle', [['!=', ['get', 'kind'], 'tree_canopy']]), paint: { 'line-color': '#4a566a', 'line-width': 0.7 } });
  L({
    id: 'obstacles-3d', type: 'fill-extrusion', source: 'infra', filter: inf('obstacle', [['!=', ['get', 'kind'], 'tree_canopy']]),
    layout: { visibility: 'none' },
    paint: { 'fill-extrusion-color': '#3a4557', 'fill-extrusion-base': ['get', 'base_m'], 'fill-extrusion-height': ['get', 'top_m'], 'fill-extrusion-opacity': 0.75 },
  });

  // Неполнота сведений.
  L({ id: 'gaps', type: 'fill', source: 'infra', filter: inf('registry_gap'), paint: { 'fill-pattern': 'hatch-orange' } });
  L({ id: 'gaps-line', type: 'line', source: 'infra', filter: ['any', inf('registry_gap'), inf('unlocated_scope')], paint: { 'line-color': '#ff9f1c', 'line-width': 1.2, 'line-dasharray': [3, 2] } });

  // Геометрия камер.
  L({ id: 'fov-all', type: 'line', source: 'camgeom', filter: ['==', ['get', 'layer'], 'camera_fov'], layout: { visibility: 'none' }, paint: { 'line-color': '#4fb3ff', 'line-width': 0.6, 'line-opacity': 0.45 } });
  const sel = (layer) => ['all', ['==', ['get', 'layer'], layer], ['==', ['get', 'camera_id'], '']];
  L({ id: 'sel-occluded', type: 'fill', source: 'camgeom', filter: sel('camera_occluded'), paint: { 'fill-pattern': 'hatch-dark' } });
  L({ id: 'sel-unique', type: 'fill', source: 'camdyn', filter: sel('camera_unique'), paint: { 'fill-color': '#4fb3ff', 'fill-opacity': 0.45 } });
  L({ id: 'sel-fov', type: 'line', source: 'camgeom', filter: sel('camera_fov'), paint: { 'line-color': '#e8f1ff', 'line-width': 1.4, 'line-dasharray': [3, 2] } });
  L({ id: 'sel-envelope', type: 'line', source: 'camgeom', filter: sel('camera_envelope_max'), paint: { 'line-color': '#ff9f1c', 'line-width': 1.2, 'line-dasharray': [1, 2] } });
  L({ id: 'sel-actual', type: 'line', source: 'camdyn', filter: sel('camera_actual'), paint: { 'line-color': '#7dffb0', 'line-width': 2 } });

  // Камеры.
  L({
    id: 'cameras', type: 'circle', source: 'cameras',
    paint: {
      'circle-radius': ['interpolate', ['linear'], ['zoom'], 14, 3, 17, 5.5, 19, 8],
      'circle-color': statusColor,
      'circle-stroke-color': ['case', ['boolean', ['feature-state', 'selected'], false], '#4fb3ff', '#0b0f15'],
      'circle-stroke-width': ['case', ['boolean', ['feature-state', 'selected'], false], 3, 1.5],
    },
  });
}

function catFilter() {
  return ['all', ['==', ['get', 'role'], 'category'], ['in', ['get', 'layer'], ['literal', [...ui.visibleCats]]]];
}

const vis = (id, on) => map.getLayer(id) && map.setLayoutProperty(id, 'visibility', on ? 'visible' : 'none');

// ---------- подписи ----------

const camLabels = [];
function addLabels() {
  for (const f of ui.infra.features) {
    const p = f.properties;
    let el = null;
    if (p.layer === 'block') {
      el = document.createElement('div');
      el.className = 'lbl-block';
      el.innerHTML = `${esc(p.block_id)} · ${esc(p.name)}<small>${esc(PROFILE[p.profile] ?? p.profile)}</small>`;
      new maplibregl.Marker({ element: el }).setLngLat(labelPoint(f.geometry)).addTo(map);
    } else if (p.layer === 'landmark' && p.kind === 'street') {
      el = document.createElement('div');
      el.className = 'lbl-street';
      el.textContent = p.name;
      new maplibregl.Marker({ element: el }).setLngLat(f.geometry.coordinates).addTo(map);
    } else if (p.layer === 'camera') {
      el = document.createElement('div');
      el.className = 'lbl-cam';
      el.textContent = p.camera_id;
      camLabels.push(el);
      new maplibregl.Marker({ element: el }).setLngLat(f.geometry.coordinates).addTo(map);
    }
  }
  const sync = () => {
    const show = ui.layerOn.camLabels && map.getZoom() >= 16.6;
    camLabels.forEach((el) => { el.style.display = show ? 'block' : 'none'; });
  };
  map.on('zoom', sync);
  ui.syncCamLabels = sync;
  sync();
}

// ---------- слои и легенда ----------

ui.layerOn = { camLabels: true };
function renderLayerControls() {
  const groups = [
    ['Покрытие (разбиение S)', CATEGORY_ORDER.map((k) => ({ id: `cat:${k}`, label: CATEGORY[k].label, on: true }))],
    ['Тематические слои', [
      { id: 'dyn', label: 'Динамические слепые зоны', on: true, layers: ['cov-dynamic', 'cov-dynamic-line'] },
      { id: 'static', label: 'Статические слепые зоны (контур)', on: false, layers: ['cov-static-line'] },
      { id: 'possible', label: 'Возможное покрытие C_max (контур)', on: false, layers: ['cov-possible-line'] },
      { id: 'redundant', label: 'Резервируемое (контур)', on: false, layers: ['cov-redundant-line'] },
    ]],
    ['Инфраструктура', [
      { id: 'obst', label: 'Здания и препятствия', on: true, layers: ['obstacles', 'obstacles-line'] },
      { id: '3d', label: '2.5D: высоты препятствий', on: false, layers: ['obstacles-3d'], onToggle: (on) => map.easeTo({ pitch: on ? 55 : 0 }) },
      { id: 'zones', label: 'Пешеходные зоны S (контур)', on: true, layers: ['zones-line'] },
      { id: 'gaps', label: 'Неполный реестр, неизвестное место', on: true, layers: ['gaps', 'gaps-line'] },
      { id: 'cams', label: 'Камеры', on: true, layers: ['cameras'] },
      { id: 'camlbl', label: 'Подписи камер (крупный масштаб)', on: true, onToggle: (on) => { ui.layerOn.camLabels = on; ui.syncCamLabels(); } },
      { id: 'fov', label: 'Поля зрения всех камер (F)', on: params.get('layers')?.includes('fov') ?? false, layers: ['fov-all'] },
    ]],
  ];
  const root = $('layers');
  root.innerHTML = '';
  for (const [title, items] of groups) {
    const g = document.createElement('div');
    g.className = 'layer-group';
    g.innerHTML = `<div class="g">${esc(title)}</div>`;
    for (const it of items) {
      const row = document.createElement('label');
      row.className = 'layer-row';
      row.innerHTML = `<input type="checkbox" ${it.on ? 'checked' : ''}> <span>${esc(it.label)}</span>`;
      const input = row.querySelector('input');
      const apply = (on) => {
        if (it.id.startsWith('cat:')) {
          const k = it.id.slice(4);
          on ? ui.visibleCats.add(k) : ui.visibleCats.delete(k);
          map.setFilter('cov-cat', catFilter());
          if (k === 'unknown') vis('cov-unknown', on);
        }
        (it.layers ?? []).forEach((id) => vis(id, on));
        it.onToggle?.(on);
      };
      input.addEventListener('change', () => apply(input.checked));
      if (it.on && it.layers) apply(true);
      g.appendChild(row);
    }
    root.appendChild(g);
  }
}

function renderLegend() {
  const rows = CATEGORY_ORDER.map((k) => {
    const swc = k === 'unknown' ? 'sw hatch-gray' : 'sw';
    const style = k === 'unknown' ? '' : `background:${CATEGORY[k].color}`;
    return `<div class="legend-row"><span class="${swc}" style="${style}"></span>${esc(CATEGORY[k].label)}</div>`;
  });
  rows.push('<div class="legend-row"><span class="sw hatch-violet"></span>Динамическая слепая зона (засветка, перекрытие)</div>');
  rows.push('<div class="legend-row"><span class="sw" style="background:#ff3b30"></span>Потеряно подтверждённое покрытие (режим «Изменения»)</div>');
  rows.push('<div class="legend-row"><span class="sw outline" style="border-color:#ff9f1c;border-style:dashed"></span>Реестр неполон / место камеры неизвестно</div>');
  rows.push('<div class="legend-row"><span class="sw" style="background:#2a3342"></span>Здания и препятствия (не входят в S)</div>');
  rows.push('<div class="legend-row"><span class="sw dot" style="background:#e8f1ff"></span>Камера: в работе</div>');
  rows.push('<div class="legend-row"><span class="sw dot" style="background:#f2c94c"></span>ухудшена · <span class="sw dot" style="background:#ef5350;margin-left:4px"></span>отключена · <span class="sw dot" style="background:#8f99a8;margin-left:4px"></span>неизвестно</div>');
  rows.push('<div class="note">Проезжая часть и здания не закрашиваются: исследуемая территория S — только пешеходные зоны.</div>');
  $('legend').innerHTML = rows.join('');
}

// ---------- сценарии и хронология ----------

function renderScenarios() {
  const root = $('scenarios');
  root.innerHTML = '';
  for (const s of ui.index.scenarios) {
    const c = document.createElement('div');
    c.className = `card${s.id === ui.scenarioId ? ' active' : ''}`;
    c.dataset.id = s.id;
    const delta = s.id === ui.index.scenarios[0].id
      ? '<span class="muted">базовый</span>'
      : `<span class="${cls(s.delta_k_min_pp)}">${dpp(s.delta_k_min_pp)}</span><span class="muted">потеряно ${m2(s.lost_confirmed_m2)}</span>`;
    c.innerHTML = `<div class="t">${esc(s.title)}</div><div class="d">${esc(s.description)}</div>
      <div class="k"><span>K<sub>min</sub> ${pct(s.k_min_pct)}</span>${delta}</div>`;
    c.addEventListener('click', () => { stopPlay(); selectScenario(s.id); });
    root.appendChild(c);
  }
}

function timelineIndex(id) {
  return ui.index.timeline.findIndex((f) => f.id === id);
}

function renderTimeline() {
  const frames = ui.index.timeline;
  const slider = $('tl-slider');
  slider.max = String(frames.length - 1);
  const i = timelineIndex(ui.scenarioId);
  if (i >= 0) slider.value = String(i);
  const f = frames[i >= 0 ? i : Number(slider.value)];
  $('tl-time').textContent = i >= 0 ? `t = ${nf0.format(f.eval_time_s)} с` : '—';
  $('tl-events').innerHTML = i >= 0
    ? `${esc(f.description || 'без событий')} · K<sub>min</sub> ${pct(f.k_min_pct)} <span class="${cls(f.delta_k_min_pp)}">${dpp(f.delta_k_min_pp)}</span>`
    : '<span class="muted">Выберите момент или нажмите ▶</span>';
}

function stopPlay() {
  ui.playing = false;
  clearTimeout(ui.timer);
  $('tl-play').textContent = '▶';
}

async function playStep() {
  if (!ui.playing) return;
  const frames = ui.index.timeline;
  const i = timelineIndex(ui.scenarioId);
  const next = i < 0 ? 0 : i + 1;
  if (next >= frames.length) return stopPlay();
  await selectScenario(frames[next].id, { keepView: true });
  if (frames[next + 1]) getJSON(frames[next + 1].file).catch(() => {});
  ui.timer = setTimeout(playStep, 1400);
}

// ---------- выбор сценария и отображение ----------

function fileOf(id) {
  const s = [...ui.index.scenarios, ...ui.index.timeline].find((x) => x.id === id);
  if (!s) throw new Error(`неизвестный сценарий ${id}`);
  return s.file;
}

async function selectScenario(id, { keepView = false } = {}) {
  ui.scenarioId = id;
  ui.pending = [];
  const doc = await getJSON(fileOf(id));
  const baseId = ui.index.scenarios[0].id;
  ui.before = id === baseId ? null : await getJSON(fileOf(baseId));
  show(doc, keepView ? ui.view : 'after');
  renderScenarios();
  renderTimeline();
  renderPending();
}

function show(doc, view) {
  ui.current = doc;
  setView(ui.before ? view : 'after');
  $('compare-bar').classList.toggle('hidden', !ui.before);
  renderSummary();
  renderComparison();
  renderBlocks();
  renderCriticality();
  renderSelection();
}

function setView(view) {
  ui.view = view;
  const doc = view === 'before' && ui.before ? ui.before : ui.current;
  map.getSource('coverage').setData(doc.layers);
  map.getSource('camdyn').setData(doc.camera_layers);
  map.getSource('changes').setData(view === 'changes' && ui.current.changes ? ui.current.changes : emptyFC());
  for (const id of ['chg-lost', 'chg-gained', 'chg-unknown', 'chg-blind']) vis(id, view === 'changes');
  map.setPaintProperty('cov-cat', 'fill-opacity', view === 'changes'
    ? ['match', ['get', 'layer'], 'unknown', 0.1, 0.22]
    : ['match', ['get', 'layer'], 'unknown', 0.22, 0.62]);
  for (const c of doc.analysis.cameras) {
    map.setFeatureState({ source: 'cameras', id: c.id }, { status: c.status });
  }
  document.querySelectorAll('#compare-bar .seg').forEach((b) => b.classList.toggle('active', b.dataset.view === view));
  if (ui.current) renderSummary();
}

function renderSummary() {
  const shown = ui.view === 'before' && ui.before;
  const doc = shown ? ui.before : ui.current;
  const t = doc.analysis.totals;
  const st = t.cameras_by_status;
  const tm = doc.analysis.timing;
  const env = t.cameras_by_envelope;
  $('summary').innerHTML = `
    <h2>${shown ? 'До: ' : ''}${esc(doc.scenario.title)}</h2>
    <div class="note" style="margin:-2px 0 8px">${esc(doc.scenario.description)}</div>
    <div class="kpis">
      <div class="kpi c-ok"><div class="v">${pct(t.k_min_pct)}</div><div class="l">K<sub>min</sub>: подтверждённое покрытие S</div></div>
      <div class="kpi c-gray"><div class="v">${pct(t.k_max_pct)}</div><div class="l">K<sub>max</sub>: возможное покрытие S</div></div>
      <div class="kpi"><div class="v">${pct(t.weighted_k_min_pct)}</div><div class="l">K<sub>min</sub> с весами приоритета</div></div>
      <div class="kpi"><div class="v">${m2(t.study_area_m2)}</div><div class="l">S: пешеходные зоны</div></div>
      <div class="kpi c-bad"><div class="v">${m2(t.blind_m2)}</div><div class="l">слепые зоны</div></div>
      <div class="kpi c-gray"><div class="v">${m2(t.unknown_m2)}</div><div class="l">неизвестно (не слепое)</div></div>
      <div class="kpi c-teal"><div class="v">${m2(t.redundant_m2)}</div><div class="l">резервируемое ≥ 2</div></div>
      <div class="kpi"><div class="v" style="color:#b87cff">${m2(t.dynamic_blind_m2)}</div><div class="l">динамические слепые</div></div>
    </div>
    <div class="note">Камер ${t.cameras_total}: в работе ${st.online ?? 0}, ухудшены ${st.degraded ?? 0}, отключены ${st.offline ?? 0}, неизвестно ${st.unknown ?? 0}.
      Геометрия: измерена ${env.exact ?? 0}, приближённая ${env.approximate ?? 0}, только место ${env.position_only ?? 0}, место неизвестно ${env.unlocated ?? 0}.
      Реестр ${t.registry_declared_complete ? 'объявлен полным' : `неполон (${m2(t.registry_gap_m2)} без сведений)`}.</div>
    <div class="note mono">Расчёт ядра: ${nf1.format(tm.total_ms)} мс · плиток пересчитано ${tm.tiles_recomputed} из ${tm.tiles_total} · t = ${nf0.format(doc.analysis.time_s)} с</div>`;
}

function renderComparison() {
  const el = $('comparison');
  const c = ui.current.comparison;
  if (!c) { el.classList.add('hidden'); return; }
  el.classList.remove('hidden');
  const zones = [...c.zones].sort((a, b) => a.weighted_change - b.weighted_change).filter((z) => z.weighted_change < -0.5).slice(0, 6);
  const name = (id) => ui.zoneNames.get(id) ?? id;
  const blocks = c.blocks.filter((b) => Math.abs(b.after_k_min_pct - b.before_k_min_pct) > 0.05);
  el.innerHTML = `
    <h2>Сравнение: ${esc(c.before_label)} → ${esc(c.after_label)}</h2>
    <div class="kv">
      <span class="k">Δ K<sub>min</sub></span><span class="${cls(c.delta.k_min_pp)}">${dpp(c.delta.k_min_pp)}</span>
      <span class="k">Δ K<sub>max</sub></span><span class="${cls(c.delta.k_max_pp)}">${dpp(c.delta.k_max_pp)}</span>
      <span class="k">Потеряно подтверждённого</span><span class="${c.lost_confirmed_m2 > 0.5 ? 'neg' : 'muted'}">${m2(c.lost_confirmed_m2)}</span>
      <span class="k">Получено подтверждённого</span><span class="${c.gained_confirmed_m2 > 0.5 ? 'pos' : 'muted'}">${m2(c.gained_confirmed_m2)}</span>
      <span class="k">Новые слепые зоны</span><span class="${c.newly_blind_m2 > 0.5 ? 'neg' : 'muted'}">${m2(c.newly_blind_m2)}</span>
      <span class="k">Новая неизвестность</span><span>${m2(c.newly_unknown_m2)}</span>
    </div>
    ${blocks.length ? `<table style="margin-top:8px"><tr><th>Квартал</th><th class="num">K<sub>min</sub> до</th><th class="num">после</th></tr>
      ${blocks.map((b) => `<tr><td>${esc(b.block_id)}</td><td class="num">${pct(b.before_k_min_pct)}</td><td class="num ${cls(b.after_k_min_pct - b.before_k_min_pct)}">${pct(b.after_k_min_pct)}</td></tr>`).join('')}</table>` : ''}
    ${zones.length ? `<table style="margin-top:8px"><tr><th>Зона (наибольший ущерб)</th><th class="num">подтв. до</th><th class="num">после</th></tr>
      ${zones.map((z) => `<tr class="click" data-zone="${esc(z.zone_id)}"><td>${esc(name(z.zone_id))}</td><td class="num">${m2(z.before_confirmed_m2)}</td><td class="num neg">${m2(z.after_confirmed_m2)}</td></tr>`).join('')}</table>` : ''}`;
  el.querySelectorAll('tr[data-zone]').forEach((tr) => tr.addEventListener('click', () => flyToFeature('zone', tr.dataset.zone)));
}

function renderBlocks() {
  const rows = ui.current.analysis.blocks.map((b) => `
    <tr class="click" data-block="${esc(b.id)}">
      <td>${esc(b.id)}</td><td>${esc(PROFILE[b.profile] ?? b.profile)}</td>
      <td class="num">${pct(b.k_min_pct)}</td><td class="num">${pct(b.k_max_pct)}</td>
      <td>${b.dominant_camera ? `${esc(b.dominant_camera)} <span class="muted">${nf0.format(b.dominant_share_pct)} %</span>` : '—'}</td>
    </tr>`).join('');
  $('blocks').innerHTML = `<h2>Кварталы</h2>
    <table><tr><th></th><th>профиль</th><th class="num">K<sub>min</sub></th><th class="num">K<sub>max</sub></th><th>главная камера</th></tr>${rows}</table>
    <div class="note">«Главная камера» — камера, при отказе которой квартал теряет наибольшую долю подтверждённого покрытия.</div>`;
  $('blocks').querySelectorAll('tr[data-block]').forEach((tr) => tr.addEventListener('click', () => flyToFeature('block', tr.dataset.block)));
}

function renderCriticality() {
  const rows = ui.current.criticality.slice(0, 10).map((r, i) => `
    <tr class="click" data-cam="${esc(r.camera_id)}">
      <td>${i + 1}</td><td>${esc(r.camera_id)}</td>
      <td class="num">${m2(r.unique_m2)}</td><td class="num">${nf0.format(r.weighted_loss)}</td><td class="num">${r.sole_source_zones}</td>
    </tr>`).join('');
  $('criticality').innerHTML = `<h2>Критичность (отказ одной камеры, N−1)</h2>
    <table><tr><th>#</th><th>камера</th><th class="num">U<sub>i</sub></th><th class="num">взвеш. потеря</th><th class="num">зон без резерва</th></tr>${rows}</table>
    <div class="note">U<sub>i</sub> — площадь S, которую видит только эта камера; взвешенная потеря учитывает приоритеты зон (переходы, остановки, перекрёстки).</div>`;
  $('criticality').querySelectorAll('tr[data-cam]').forEach((tr) => tr.addEventListener('click', () => selectCamera(tr.dataset.cam, true)));
}

// ---------- выбор камеры и зоны ----------

function selectCamera(id, fly = false) {
  if (ui.camera) map.setFeatureState({ source: 'cameras', id: ui.camera }, { selected: false });
  ui.camera = id;
  ui.zone = null;
  if (id) map.setFeatureState({ source: 'cameras', id }, { selected: true });
  for (const [layer, kind] of [['sel-occluded', 'camera_occluded'], ['sel-unique', 'camera_unique'], ['sel-fov', 'camera_fov'], ['sel-envelope', 'camera_envelope_max'], ['sel-actual', 'camera_actual']]) {
    map.setFilter(layer, ['all', ['==', ['get', 'layer'], kind], ['==', ['get', 'camera_id'], id ?? '']]);
  }
  renderSelection();
  if (fly && id) {
    const f = ui.camGeom.features.find((x) => x.properties.camera_id === id && x.properties.layer === 'camera_fov')
      ?? ui.camGeom.features.find((x) => x.properties.camera_id === id);
    const p = ui.cameraProps.get(id);
    if (f) map.fitBounds(bboxOf(f.geometry), { padding: 90, maxZoom: 18.5, duration: 700 });
    else if (p) map.flyTo({ center: p.coordinates, zoom: 18 });
  }
}

function renderSelection() {
  const el = $('selection');
  if (ui.zone) return renderZone(el);
  if (!ui.camera) {
    el.innerHTML = '<h2>Выбор</h2><div class="note">Нажмите на камеру или пешеходную зону на карте.</div>';
    return;
  }
  const doc = ui.view === 'before' && ui.before ? ui.before : ui.current;
  const c = doc.analysis.cameras.find((x) => x.id === ui.camera);
  const p = ui.cameraProps.get(ui.camera)?.props ?? {};
  if (!c) { el.innerHTML = `<h2>${esc(ui.camera)}</h2><div class="note">Нет данных о камере.</div>`; return; }
  const rank = doc.criticality.findIndex((r) => r.camera_id === c.id);
  const backups = c.backups.slice(0, 4).map((b) => `${esc(b.camera_id)} (${m2(b.overlap_m2)})`).join(', ');
  const live = ui.live;
  el.innerHTML = `
    <h2>Камера</h2>
    <h3>${esc(c.id)} <span class="tag ${esc(c.status)}">${esc(STATUS[c.status] ?? c.status)}</span></h3>
    <div class="note" style="margin:0 0 6px">${esc(c.label)}</div>
    <div class="kv">
      <span class="k">Установка</span><span>${esc(MOUNT[p.mount] ?? p.mount ?? '—')}, ${p.height_m != null ? `${nf1.format(p.height_m)} м` : 'высота неизвестна'}</span>
      <span class="k">Азимут / наклон</span><span>${p.azimuth_deg != null ? `${nf0.format(p.azimuth_deg)}° / ${nf0.format(p.tilt_deg)}°` : 'неизвестны'}</span>
      <span class="k">Угол обзора</span><span>${p.hfov_deg != null ? `${nf0.format(p.hfov_deg)}° × ${nf0.format(p.vfov_deg)}°` : '—'}, ${p.resolution ? `${p.resolution[0]}×${p.resolution[1]}` : ''}</span>
      <span class="k">Геометрия</span><span>${esc(ENVELOPE[c.envelope] ?? c.envelope)}</span>
      <span class="k">Поле зрения F</span><span>${c.fov_m2 != null ? m2(c.fov_m2) : '—'}</span>
      <span class="k">Закрыто препятствиями</span><span>${c.occluded_m2 != null ? m2(c.occluded_m2) : '—'}</span>
      <span class="k">Фактически в S</span><span>${m2(c.actual_m2)} <span class="muted">(надёжно ${m2(c.reliable_m2)})</span></span>
      <span class="k">Возможно в S</span><span>${m2(c.possible_m2)}</span>
      <span class="k">Уникальный вклад U</span><span><b>${m2(c.unique_m2)}</b>${c.unique_uncertain ? ` <span class="muted">[${m2(c.unique_min_m2)}…${m2(c.unique_max_m2)}]</span>` : ''}</span>
      <span class="k">Резервируется другими</span><span>${m2(c.reserved_m2)}</span>
      <span class="k">Взвешенная потеря</span><span>${nf0.format(c.weighted_loss)}${rank >= 0 ? ` <span class="muted">(место ${rank + 1} из ${doc.criticality.length})</span>` : ''}</span>
      <span class="k">Единственный источник</span><span>${c.sole_source_zones.length ? esc(c.sole_source_zones.join(', ')) : 'нет зон'}</span>
      <span class="k">Резервирующие камеры</span><span>${backups || 'нет'}</span>
      ${c.group ? `<span class="k">Группа питания</span><span>${esc(c.group)}</span>` : ''}
    </div>
    ${c.notes.length ? `<div class="note">${c.notes.map(esc).join('<br>')}</div>` : ''}
    <div class="actions">
      <button class="btn danger" data-act="camera_offline" ${live ? '' : 'disabled'}>Отключить</button>
      <button class="btn" data-act="camera_restored" ${live ? '' : 'disabled'}>Включить</button>
      <button class="btn" data-act="glare" ${live ? '' : 'disabled'}>Засветка низа кадра</button>
      <button class="btn" data-act="degraded" ${live ? '' : 'disabled'}>Ухудшение видимости</button>
      <button class="btn" data-act="telemetry_lost" ${live ? '' : 'disabled'}>Потеря телеметрии</button>
    </div>
    ${live ? '' : '<div class="note">Пересчёт по действиям доступен при запуске стенда командой <span class="mono">citylens-coverage serve</span>.</div>'}`;
  el.querySelectorAll('button[data-act]').forEach((b) => b.addEventListener('click', () => addChange(c.id, b.dataset.act)));
}

function renderZone(el) {
  const doc = ui.view === 'before' && ui.before ? ui.before : ui.current;
  const z = doc.analysis.zones.find((x) => x.id === ui.zone);
  if (!z) { el.innerHTML = '<h2>Зона</h2><div class="note">Нет данных.</div>'; return; }
  const a = z.areas;
  el.innerHTML = `
    <h2>Пешеходная зона</h2>
    <h3>${esc(z.name || z.id)}</h3>
    <div class="kv">
      <span class="k">Вид / квартал</span><span>${esc(ZONE_KIND[z.kind] ?? z.kind)} · ${esc(z.block_id ?? 'улица')}</span>
      <span class="k">Площадь / вес</span><span>${m2(a.area_m2)} · ${nf1.format(z.weight)}</span>
      <span class="k">K<sub>min</sub> / K<sub>max</sub></span><span>${pct(z.k_min_pct)} / ${pct(z.k_max_pct)}</span>
      <span class="k">Подтверждено</span><span>${m2(a.confirmed_m2)} (одной ${m2(a.single_m2)}, двумя ${m2(a.double_m2)}, ≥3 ${m2(a.triple_plus_m2)})</span>
      <span class="k">Только ухудшенное</span><span>${m2(a.degraded_only_m2)}</span>
      <span class="k">Неизвестно</span><span>${m2(a.unknown_m2)}</span>
      <span class="k">Слепое</span><span>${m2(a.blind_m2)} <span class="muted">(динамич. ${m2(a.dynamic_blind_m2)})</span></span>
      <span class="k">Видят камеры</span><span>${z.observers.length ? z.observers.map((id) => `<a href="#" data-cam="${esc(id)}">${esc(id)}</a>`).join(', ') : 'нет'}</span>
      <span class="k">Единственная камера</span><span>${esc(z.sole_camera ?? '—')}</span>
    </div>`;
  el.querySelectorAll('a[data-cam]').forEach((a2) => a2.addEventListener('click', (e) => { e.preventDefault(); selectCamera(a2.dataset.cam, true); }));
}

function flyToFeature(layer, id) {
  const key = layer === 'block' ? 'block_id' : 'zone_id';
  const f = ui.infra.features.find((x) => x.properties.layer === layer && x.properties[key] === id);
  if (!f) return;
  map.fitBounds(bboxOf(f.geometry), { padding: 80, maxZoom: 18.5, duration: 700 });
  if (layer === 'zone') { ui.zone = id; renderSelection(); }
}

// ---------- живой пересчёт ----------

function changeOf(cameraId, act) {
  switch (act) {
    case 'glare':
      return { camera_id: cameraId, type: 'glare', severity: 'full', mask: { space: 'image', polygons: [[[0, 0.55], [1, 0.55], [1, 1], [0, 1]]] } };
    case 'camera_restored':
      return [{ camera_id: cameraId, type: 'camera_restored' }, { camera_id: cameraId, type: 'visibility_cleared' }];
    default:
      return { camera_id: cameraId, type: act };
  }
}

const ACT_LABEL = { camera_offline: 'отключение', camera_restored: 'восстановление', visibility_cleared: 'видимость восстановлена', glare: 'засветка', degraded: 'ухудшение видимости', telemetry_lost: 'потеря телеметрии' };

async function addChange(cameraId, act) {
  if (!ui.live || ui.busy) return;
  ui.pending.push(...[changeOf(cameraId, act)].flat());
  await recompute();
}

async function recompute() {
  const base = await getJSON(fileOf(ui.scenarioId));
  if (!ui.pending.length) {
    ui.before = ui.scenarioId === ui.index.scenarios[0].id ? null : await getJSON(fileOf(ui.index.scenarios[0].id));
    show(base, 'after');
    renderPending();
    return;
  }
  ui.busy = true;
  setMode('пересчёт…', 'live');
  try {
    const r = await fetch('api/evaluate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ scenario: ui.scenarioId, changes: ui.pending }),
    });
    const doc = await r.json();
    if (!r.ok) throw new Error(doc.error ?? `HTTP ${r.status}`);
    ui.before = base;
    show(doc, 'after');
    setMode(`живой пересчёт · ${nf1.format(doc.analysis.timing.total_ms)} мс`, 'live');
  } catch (e) {
    ui.pending.pop();
    setMode(`ошибка пересчёта: ${e.message}`, 'static');
  } finally {
    ui.busy = false;
    renderPending();
  }
}

function renderPending() {
  const el = $('pending');
  if (!ui.pending.length) { el.classList.add('hidden'); return; }
  el.classList.remove('hidden');
  el.innerHTML = `<h2>Изменения на стенде</h2>
    <div class="note" style="margin-top:0">${ui.pending.map((c) => `${esc(c.camera_id)}: ${esc(ACT_LABEL[c.type] ?? c.type)}`).join('<br>')}</div>
    <div class="actions"><button class="btn primary" id="reset">Сбросить изменения</button></div>`;
  $('reset').addEventListener('click', () => { ui.pending = []; recompute(); });
}

// ---------- взаимодействие с картой ----------

function bindMap() {
  const hover = $('hover');
  map.on('mousemove', (e) => {
    const feats = map.queryRenderedFeatures(e.point, { layers: ['cameras', 'zones-fill', 'cov-cat'] });
    const cam = feats.find((f) => f.layer.id === 'cameras');
    const zone = feats.find((f) => f.layer.id === 'zones-fill');
    const cat = feats.find((f) => f.layer.id === 'cov-cat');
    map.getCanvas().style.cursor = cam || zone ? 'pointer' : '';
    if (!cam && !zone) { hover.classList.add('hidden'); return; }
    const doc = ui.view === 'before' && ui.before ? ui.before : ui.current;
    let html = '';
    if (cam) {
      const c = doc.analysis.cameras.find((x) => x.id === cam.properties.camera_id);
      html = `<b>${esc(cam.properties.camera_id)}</b> · ${esc(STATUS[c?.status] ?? '')}<br>U = ${c ? m2(c.unique_m2) : '—'}, в S ${c ? m2(c.actual_m2) : '—'}`;
    } else {
      const z = doc.analysis.zones.find((x) => x.id === zone.properties.zone_id);
      html = `<b>${esc(zone.properties.name || zone.properties.zone_id)}</b><br>K<sub>min</sub> ${z ? pct(z.k_min_pct) : '—'} · камер ${z ? z.observers.length : '—'}`;
      if (cat) html += `<br><span class="muted">${esc(CATEGORY[cat.properties.layer]?.label ?? '')}</span>`;
    }
    hover.innerHTML = html;
    hover.style.left = `${e.point.x + 14}px`;
    hover.style.top = `${e.point.y + 14}px`;
    hover.classList.remove('hidden');
  });
  map.on('click', (e) => {
    const feats = map.queryRenderedFeatures(e.point, { layers: ['cameras', 'zones-fill'] });
    const cam = feats.find((f) => f.layer.id === 'cameras');
    const zone = feats.find((f) => f.layer.id === 'zones-fill');
    if (cam) selectCamera(cam.properties.camera_id);
    else if (zone) { selectCamera(null); ui.zone = zone.properties.zone_id; renderSelection(); }
    else { selectCamera(null); }
  });
  document.querySelectorAll('#compare-bar .seg').forEach((b) => b.addEventListener('click', () => { setView(b.dataset.view); renderSelection(); }));
  $('tl-slider').addEventListener('input', (e) => { stopPlay(); selectScenario(ui.index.timeline[Number(e.target.value)].id, { keepView: true }); });
  $('tl-play').addEventListener('click', () => {
    if (ui.playing) return stopPlay();
    ui.playing = true;
    $('tl-play').textContent = '❚❚';
    if (timelineIndex(ui.scenarioId) >= ui.index.timeline.length - 1) ui.scenarioId = null;
    playStep();
  });
}

// ---------- запуск ----------

function applyUrlView() {
  const district = ui.infra.features.find((f) => f.properties.layer === 'district_boundary');
  const view = params.get('view') ?? 'district';
  if (view.startsWith('zone:')) return flyToFeature('zone', view.slice(5));
  if (view.startsWith('block:')) return flyToFeature('block', view.slice(6));
  if (view === 'intersection') return flyToFeature('zone', params.get('zone') ?? 'IX-01');
  if (view === 'camera' && ui.camera) return selectCamera(ui.camera, true);
  map.fitBounds(bboxOf(district.geometry), { padding: 20, duration: 0 });
}

async function main() {
  try {
    const h = await fetch('api/health', { cache: 'no-store' });
    ui.live = h.ok && (await h.json()).live === true;
  } catch {
    ui.live = false;
  }
  setMode(ui.live ? 'живой пересчёт ядром Rust' : 'статические данные (export)', ui.live ? 'live' : 'static');
  if (params.get('panels') === '0') document.body.classList.add('no-panels');

  [ui.index, ui.infra, ui.camGeom] = await Promise.all([
    getJSON('index.json'), getJSON('infrastructure.geojson'), getJSON('camera_geometry.geojson'),
  ]);
  $('seed').textContent = ui.index.metadata.seed ?? '—';
  ui.zoneNames = new Map(ui.infra.features.filter((f) => f.properties.layer === 'zone').map((f) => [f.properties.zone_id, f.properties.name]));
  for (const f of ui.infra.features.filter((x) => x.properties.layer === 'camera')) {
    ui.cameraProps.set(f.properties.camera_id, { props: f.properties, coordinates: f.geometry.coordinates });
  }
  map.resize();
  await mapLoaded;
  addLayers();
  addLabels();
  renderLayerControls();
  renderLegend();
  bindMap();

  const scenario = params.get('scenario') ?? ui.index.scenarios[0].id;
  await selectScenario(scenario);
  // act=CAM-16:camera_offline,CAM-19:glare — изменения через живой пересчёт.
  const act = params.get('act');
  if (act && ui.live) {
    for (const part of act.split(',')) {
      const [cam, kind] = part.split(':');
      if (cam && kind) ui.pending.push(...[changeOf(cam, kind)].flat());
    }
    await recompute();
  }
  const cmp = params.get('cmp');
  if (cmp && ui.before) setView(cmp);
  const cam = params.get('camera');
  if (cam) selectCamera(cam);
  applyUrlView();
  // Признак готовности для автоматических скриншотов: первая полная отрисовка.
  map.once('idle', () => { document.body.dataset.ready = '1'; });
  map.triggerRepaint();
}

main().catch((e) => {
  console.error(e);
  setMode(`ошибка загрузки: ${e.message}. Выполните «citylens-coverage export» или «serve».`, 'static');
});
