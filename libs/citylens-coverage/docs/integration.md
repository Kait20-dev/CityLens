# Интеграция citylens-coverage с Backend и Frontend

> Все примеры ниже получены от локального стенда (`citylens-coverage serve`)
> на синтетическом районе (seed `20261210`). В ответах всегда есть
> `"synthetic": true` и `metadata.synthetic_notice`; фронтенд обязан показывать
> маркировку синтетического режима, пока этот флаг установлен.

Модуль ничего не меняет в `backend/`, `frontend/` и `contracts/`. Ниже —
предложение, как подключить его, когда владельцы этих модулей согласуют
изменения (AGENTS.md, пп. 2–3).

## 1. Подключение библиотеки к Backend

Backend уже на Rust (axum 0.8, tokio), поэтому библиотека подключается как
путь-зависимость без отдельного сервиса:

```toml
# backend/Cargo.toml (предложение)
citylens-coverage = { path = "../libs/citylens-coverage" }
```

Расчёт синхронный и занимает 10–60 мс на район, поэтому в обработчике axum
его стоит выполнять через `tokio::task::spawn_blocking`. `CoverageEngine`
держит кеш огибающих камер и создаётся один раз на район (`Arc<CoverageEngine>`
в состоянии приложения). Для инкрементального пересчёта храните последний
`Analysis` и передавайте его как `prev`.

```rust
use citylens_coverage::{evaluate, CoverageEngine, ModelParams};
use citylens_coverage::events::{apply_event, apply_visibility_report, Event, VisibilityReport};

let engine = CoverageEngine::new(district, ModelParams::default())?; // district: serde из JSON
let mut state = engine.initial_state();
let base = evaluate(&engine, &state, None)?;
// при новом событии или отчёте Visibility Engine:
apply_event(&engine, &mut state, &event)?;
let outcome = apply_visibility_report(&engine, &mut state, &report, now_s)?;
let next = evaluate(&engine, &state, Some(&base))?; // считаются только затронутые плитки
```

Для хронологии есть `events::state_at(&engine, &base_state, &events, t)`.

Отчёты Visibility Engine (`contracts/schemas/visibility.schema.json`)
принимаются как есть через `events::VisibilityReport` и адаптер
`events::apply_visibility_report`; маски `blind_zones` в нормализованных
координатах кадра переносятся на землю гомографией камеры. Если перенести
нельзя, область камеры становится неизвестной (`outcome: "uncertain"`), а не
слепой.

| Статус Visibility | Как учитывается |
|---|---|
| `healthy` | камера в сети, динамические маски снимаются |
| `degraded` | `blind_zones` становятся слепыми масками; `low_light` или `blur` без масок — весь кадр «ухудшенное» |
| `blind` | кадр перекрыт полностью, камера в сети |
| `offline` | отключена (подтверждённый отказ) |
| `unknown` | состояние неизвестно, покрытие уходит в неизвестность |

## 2. Предлагаемые маршруты

Стенд уже реализует три маршрута; для Backend предлагаются те же формы под
префиксом `/api/v1/coverage` (в `contracts/openapi.yaml` их пока нет —
добавлять по согласованию с владельцем контрактов).

| Стенд | Предложение для Backend | Что возвращает |
|---|---|---|
| `GET /api/health` | — | `{"ok":true,"live":true,"synthetic":true}` |
| `GET /data/index.json` | `GET /api/v1/coverage/scenarios` | список сценариев и кадров хронологии с итогами |
| `GET /data/scenarios/{id}.json` | `GET /api/v1/coverage/scenarios/{id}` | полный документ сценария (см. п. 3) |
| `GET /data/timeline/{id}.json` | `GET /api/v1/coverage/timeline/{t}` | то же для кадра хронологии |
| `GET /data/infrastructure.geojson` | `GET /api/v1/coverage/infrastructure` | кварталы, зоны, препятствия, камеры, подписи |
| `GET /data/camera_geometry.geojson` | `GET /api/v1/coverage/cameras/geometry` | поле зрения, пригодная для CV область, тени, видимое |
| `GET /data/criticality.json` | `GET /api/v1/coverage/criticality` | N−1, пары, групповые отказы |
| `GET /data/optimization.json` | `GET /api/v1/coverage/optimization` | жадная расстановка кандидатов |
| `POST /api/evaluate` | `POST /api/v1/coverage/evaluate` | пересчёт сценария с изменениями |

Ошибки — JSON `{"error": "..."}` с кодом 400 (неверное тело, неизвестный
сценарий или камера, больше допустимого числа изменений), 404, 405, 413.

### POST /api/evaluate

Запрос: базовый сценарий и список изменений. Изменение — то же событие, что
в хронологии, без `id` и `time_s` (поле `type` выбирает вид):

```json
{
  "scenario": "s1-normal",
  "changes": [
    { "camera_id": "CAM-16", "type": "camera_offline" },
    { "camera_id": "CAM-19", "type": "glare", "severity": "full",
      "mask": { "space": "image", "polygons": [[[0,0.55],[1,0.55],[1,1],[0,1]]] } }
  ]
}
```

Виды `type`: `camera_offline`, `camera_restored`, `glare` (`mask`,
`severity`: `partial` | `full`), `partial_occlusion` (`mask`),
`full_occlusion`, `visibility_cleared`, `degraded`, `view_change`
(`azimuth_deg`, `tilt_deg`, `confirmed`), `heartbeat` (`status`),
`telemetry_lost`, `config_change` (`config`). Маска задаётся в кадре
(`"space":"image"`, координаты 0…1, начало в левом верхнем углу) или сразу на
земле (`"space":"ground"`, кольца в локальных метрах).

Ответ (сокращён; пример для отключения CAM-16):

```json
{
  "synthetic": true,
  "metadata": {
    "format": "citylens-coverage/1",
    "crs": "EPSG:4326 (RFC 7946, долгота/широта)",
    "computation_crs": "локальная касательная плоскость ENU, метры; площади в м²",
    "seed": 20261210,
    "synthetic": true,
    "synthetic_notice": "СИНТЕТИЧЕСКИЕ ДАННЫЕ: ..."
  },
  "scenario": { "id": "s1-normal+ui", "title": "...", "eval_time_s": 0, "events": [] },
  "analysis": {
    "totals": { "k_min_pct": 27.17, "k_max_pct": 45.46, "confirmed_m2": 25191.5,
                "blind_m2": 50567.7, "unknown_m2": 16959.4, "dynamic_blind_m2": 855.3,
                "cameras_by_status": { "offline": 1, "online": 45, "unknown": 1 } },
    "timing": { "total_ms": 9.98, "tiles_recomputed": 4, "tiles_total": 88 },
    "blocks": [], "zones": [], "cameras": []
  },
  "comparison_base": "s1-normal",
  "comparison": { "lost_confirmed_m2": 855.3, "gained_confirmed_m2": 0,
                  "newly_blind_m2": 855.3, "newly_unknown_m2": 0,
                  "delta": { "k_min_pp": -0.92 }, "blocks": [], "zones": [], "cameras": [] },
  "criticality": [ { "camera_id": "CAM-01", "unique_m2": 830.7, "weighted_loss": 2136.2,
                     "sole_source_zones": ["XW-01","XW-02","XW-04","IX-01"] } ],
  "layers":        { "type": "FeatureCollection", "features": [] },
  "camera_layers": { "type": "FeatureCollection", "features": [] },
  "changes":       { "type": "FeatureCollection", "features": [] }
}
```

## 3. Слои для карты

Все геометрии — GeoJSON (RFC 7946), WGS84, `MultiPolygon` с дырами.
У каждого объекта есть `properties.layer` и `area_m2`.

**`layers`** — покрытие района, по одному объекту на слой:

| `layer` | `role` | Смысл | Цвет на стенде |
|---|---|---|---|
| `triple_plus` | category | видят ≥ 3 камеры | синий `#3b82f6` |
| `double` | category | видят 2 камеры | бирюзовый `#1fc7b6` |
| `single` | category | видит одна камера | зелёный `#34c77b` |
| `degraded_only` | category | только ухудшенное наблюдение | жёлтый `#f2c94c` |
| `unknown` | category | неизвестно | серый `#8f99a8` + штриховка |
| `blind` | category | слепая зона | красный `#ef5350` |
| `confirmed`, `possible`, `redundant` | thematic | C_min, C_max, R | контуры |
| `static_blind`, `dynamic_blind` | thematic | слепые всегда / сейчас | фиолетовая штриховка для динамических |
| `nominal_min`, `nominal_max` | thematic | покрытие при исправной инфраструктуре | — |

Категории (`role: "category"`) не пересекаются и вместе дают всю территорию S,
поэтому для заливки берите только их, а тематические слои рисуйте контурами
поверх. Не заливайте здания и проезжую часть: они не входят в S.

**`camera_layers`** — по камере: `camera_actual` (фактическая область),
`camera_possible`, `camera_unique` (уникальный вклад U_i); свойства
`camera_id`, `status`.

**`changes`** — области изменений относительно `comparison_base`:
`lost_confirmed`, `gained_confirmed`, `newly_blind`, `newly_unknown`.

**`camera_geometry.geojson`** — постоянная геометрия камер: `camera_fov`,
`camera_cv_usable`, `camera_occluded`, `camera_visible`,
`camera_envelope_max`; свойства `camera_id`, `envelope`
(`exact` | `approximate` | `positiononly` | `unlocated`).

**`infrastructure.geojson`** — подложка: свойство `kind` (`building`,
`arch`, `wall`, `fence`, `kiosk`, `shelter`, `billboard`, `tree_canopy`,
`carriageway`, `sidewalk`, `crosswalk`, `intersection`, `plaza`,
`park_path`, `transit_stop`, `courtyard`, `yard`, `lawn`, `water`, `street`
и др.); у препятствий есть `base_m` и `top_m` для объёмного отображения.

## 4. Рекомендации фронтенду

* Пример полной реализации без сборки — `demo/app.js` (MapLibre GL JS 6.22,
  без других зависимостей). Математику в JavaScript не дублировать: все
  площади и проценты берутся из ответа.
* Камеры красить по `status` через `feature-state`, а не пересоздавать
  источник: при живом пересчёте меняется только `setData` трёх коллекций.
* Неизвестное отображать отдельно от слепого и подписывать «неизвестно (не
  слепое)»; оператор не должен принимать неизвестность за отказ.
* Плашку синтетического режима показывать постоянно, пока
  `synthetic == true`.
* Сравнение «до/после»: `comparison.before` и `comparison.after` — итоги,
  `changes` — геометрия изменений, `comparison.zones` и `comparison.blocks` —
  таблицы с наибольшим ущербом.
* Время ответа в демо-районе 10–50 мс; дебаунс 150–300 мс на серию кликов
  достаточен.

## 5. Ограничения стенда

HTTP-сервер стенда — учебный: слушает только 127.0.0.1, без TLS и
авторизации, тело запроса ограничено, число изменений в одном запросе
ограничено. Для эксплуатации маршруты нужно перенести в Backend с его
авторизацией и журналированием.
