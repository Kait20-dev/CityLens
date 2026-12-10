# Карта покрытия и Rust Coverage Engine

Страница `/?page=coverage` по умолчанию использует экспорт настоящего модуля `libs/citylens-coverage` из ветки `feat/coverage-engine`, коммит `165a3446c4d6e1cc803d005bb3968aea80410094`.

В исходном модуле JSON не хранится в Git. Данные в `frontend/public/coverage/engine/` созданы командой `citylens-coverage export DIR` из этой версии Rust-кода. Они скопированы без изменения содержимого. Происхождение, seed и SHA-256 каждого файла записаны в `provenance.json`.

## Что подключено

- 47 камер, включая камеру с неизвестным местоположением. Точки WGS84 берутся только из `infrastructure.geojson`, а не из локальных метрических координат `cameras.json`.
- Характеристики камер из `cameras.json`, состояние и показатели из `analysis.cameras` каждого снимка.
- Здания, улицы, тротуары, переходы, остановки и препятствия из GeoJSON инфраструктуры.
- Точные Polygon/MultiPolygon с отверстиями из `layers` и `camera_layers`. Номинальные поля зрения из `camera_geometry.geojson`.
- Все шесть экспортированных состояний: исходное, отказ CAM-01, полностью резервируемый отказ CAM-09, засветка CAM-19, групповой отказ и неполные сведения.
- Общие показатели из `analysis.totals`, резервируемая доля из экспортированного слоя `redundant.share_pct`, сравнение из `comparison.delta`.

Все данные Rust-района синтетические. Они вычислены алгоритмически и не являются измерениями, а район не описывает реальный город. Постоянная маркировка MOCK сохранена. Старый вручную подготовленный район из четырёх камер перенесён в `tests/fixtures/coverage-ui-fixture.json` и используется только регрессионными тестами.

## Запуск без интернета

```sh
npm ci --prefix frontend
VITE_DATA_MODE=demo VITE_OFFLINE_MAP=true npm --prefix frontend run dev
```

Откройте `http://localhost:5173/?page=coverage`. Для просмотра уже включённого экспорта Rust, сборки движка и запущенного backend не требуется. После установки npm-зависимостей данные, подложка и значки загружаются с локального HTTP-сервера. Service Worker и запуск через `file://` не поддерживаются.

## Обновление экспорта

В отдельном checkout ветки `feat/coverage-engine`:

```sh
cargo run --release --locked --manifest-path libs/citylens-coverage/Cargo.toml -- export /tmp/citylens-export
```

В checkout frontend:

```sh
python3 frontend/scripts/import-coverage-export.py /tmp/citylens-export --source-commit FULL_RUST_COMMIT_SHA
```

Скрипт копирует индекс, конфигурации камер, геометрию инфраструктуры, номинальные области и все документы `index.scenarios[].file`. Он не вычисляет и не преобразует геометрию. Пишет SHA-256 и сведения об источнике. Хронология, оптимизация и растровое сравнение в текущей странице не используются и не копируются.

## Живой стенд

Сам Rust-модуль реализует маршруты `/data/index.json`, `/data/scenarios/{id}.json`, `/data/cameras.json`, `/data/infrastructure.geojson`, `/data/camera_geometry.geojson`. Это маршруты его учебного стенда, не Backend API CityLens.

```sh
cargo run --release --locked --manifest-path libs/citylens-coverage/Cargo.toml -- serve --port 8765
CITYLENS_COVERAGE_PROXY=http://127.0.0.1:8765 npm --prefix frontend run dev
```

На странице выберите `Coverage Engine`, введите `/coverage-engine/data/index.json` и нажмите «Загрузить». Vite proxy направит запросы в уже существующий Rust-стенд. Сам стенд не выставляет CORS-заголовки, поэтому прямой cross-origin URL обычно не подойдёт. В production для живого режима нужен reverse proxy; просмотр включённого экспорта работает без него.

При ошибке загрузки любого документа источник отклоняется целиком. Подмена на старые fixtures не выполняется. Новый endpoint Backend не добавлен. `POST /api/evaluate` стенда не вызывается: кнопки применяют только существующие экспортированные сценарии. Отключение доступно для CAM-01 и CAM-09, засветка для CAM-19; для остальных камер отдельные сценарии не придумываются. Массовый отказ и неполные сведения выбираются в существующем списке. «Восстановить» возвращает `s1-normal`.

## Адаптер и единицы

`engineAdapter.ts` распознаёт `metadata.format = citylens-coverage/1`, загружает связанные файлы из каталога индекса и преобразует их в существующую модель страницы. Поддержка прежнего нормализованного JSON v1 для импорта сохранена в `adapter.ts`.

Геометрия передаётся MapLibre без разбиения на гексагоны, пересечений, объединения, вычисления площади или изменения координат. Категории `single`, `double`, `triple_plus`, `degraded_only`, `unknown`, `blind` заливаются один раз; тематические `confirmed`, `redundant`, `nominal_min`, `static_blind`, `dynamic_blind` добавляют контуры и штриховку. Геометрия `camera_actual` используется для выделения выбранной камеры и не накладывается общей заливкой поверх категорий.

Frontend выполняет только скалярное приведение единиц и сортировку: число работающих камер равно сумме экспортированных статусов `online` и `degraded`, а потеря в процентных пунктах равна `100 × unique_m2 / study_area_m2`. Эти площади получены в Rust. Резервирование определяется по готовому списку `backups`. Граница обзора карты определяется по вершинам экспортированного `district_boundary`. Это не расчёт покрытия.

Rust не передаёт календарную дату измерения, поэтому `generated_at` остаётся `null`; интерфейс подписывает источник «экспорт Coverage Engine». Отсутствующие параметры остаются `null` и отображаются как «Нет данных». Динамический статус `unknown` не превращается в `offline`.

Экземпляр MapLibre не пересоздаётся при выборе камеры или сценария. GeoJSON обновляется через `setData`, фильтры и visibility. Существующий paint-only механизм переключения тем сохранён. CSS, расположение и размеры элементов не менялись.

## Проверки

```sh
npm --prefix frontend run typecheck
npm --prefix frontend run lint
npm --prefix frontend test
npm --prefix frontend run build
```

`coverage-engine.test.mjs` проверяет фактические документы экспорта, точность значений, сохранение отверстий и MultiPolygon, различие локальных и географических координат, все сценарии, полностью резервируемый отказ без потери и отсутствие fallback при сбое одного документа.

Backend, Engine и `contracts/` не изменены. Ветки не объединялись. Формат и реальные маршруты проверены по `libs/citylens-coverage/docs/integration.md` и Rust-коду, а не по предложенным там будущим `/api/v1/coverage/*`.
