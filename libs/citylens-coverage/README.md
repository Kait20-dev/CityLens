# citylens-coverage — Geospatial Coverage Engine

Самостоятельная Rust-библиотека CityLens, которая по описанию камер, зданий и
пешеходных зон вычисляет покрытие территории наблюдением, слепые зоны,
резервирование, неопределённость и критичность камер. В комплекте:
синтетический район, CLI, локальный HTTP-стенд на MapLibre GL JS и тесты.

> **Все данные в этом модуле синтетические.** Район, камеры и события
> сгенерированы детерминированно (seed `20261210`), привязка к местности
> фиктивная (точка в Северном море, 55° с. ш., 3° в. д.). Результаты вычислены
> алгоритмически и не являются измерениями. Реальные позиции камер не
> используются.

Модуль не меняет Backend, Frontend, `contracts/`, Vision и метрическую
калибровку. Интеграция описана в [docs/integration.md](docs/integration.md),
модель и результаты для защиты — в [docs/defense.md](docs/defense.md).

## Быстрый старт

Нужен Rust stable (проверено на `stable-x86_64-pc-windows-gnu`, rustc 1.100.1).

```powershell
cd libs/citylens-coverage
cargo test                      # 56 тестов: модульные, аналитический пример, инварианты
cargo build --release
./target/release/citylens-coverage summary          # сводка по демонстрационному району
./target/release/citylens-coverage serve            # стенд: http://127.0.0.1:8765/
```

Команды CLI (`citylens-coverage <команда>`):

| Команда | Что делает |
|---|---|
| `summary [--zones]` | Показатели района, кварталов и камер в консоли |
| `serve [--port 8765] [--demo DIR]` | Локальный стенд (только 127.0.0.1) с живым пересчётом |
| `export [DIR]` | Все документы стенда в файлы (по умолчанию `demo/data`, ≈ 8 МБ) |
| `bench [--quick] [--out FILE]` | Замер времени и памяти для 10/50/100/1000 камер |
| `raster` | Сравнение точного векторного расчёта с растровой агрегацией |
| `optimize` | Жадная расстановка дополнительных камер из набора кандидатов |
| `profile-tiles [--n 50]` | Самые медленные плитки расчёта (диагностика) |

Стенд работает и без сервера: после `export` каталог `demo/` можно отдать любым
статическим HTTP-сервером, тогда кнопки пересчёта отключаются. Открывать
`index.html` как файл нельзя: MapLibre загружает веб-воркер только по HTTP.

Скриншоты (`docs/screenshots/`) снимаются скриптом без зависимостей
(Node.js ≥ 22 и установленный Chrome или Edge):

```powershell
node demo/tools/screenshots.mjs        # при запущенном serve
```

## Как устроено

```
src/
  geom.rs        булевы операции над мультиполигонами (geo / i_overlay), привязка к сетке 0,1 мм
  crs.rs         локальная касательная плоскость ENU ↔ WGS84
  projection.rs  гомографии и подобия для масок кадра
  camera.rs      модель камеры-обскуры: поле зрения на земле F, полосы пригодности для CV
  obstacles.rs   2.5D-препятствия, тени по линии визирования, R-дерево
  engine.rs      огибающие камер (точная / приближённая / только место / место неизвестно),
                 фактические области с учётом статуса и масок, кеш
  tiles.rs       плитки 100 м: точные уровни кратности L_k и все слои
  analysis.rs    сборка результата: итоги, кварталы, зоны, камеры, инкрементальность
  state.rs       состояние инфраструктуры (статусы, маски, телеметрия)
  events.rs      события, адаптер отчётов Visibility Engine
  criticality.rs N−1, групповые отказы, сравнение «до/после»
  optimize.rs    жадный Maximum Coverage
  raster.rs      растровая агрегация для сравнения точности
  export.rs      GeoJSON (RFC 7946, WGS84) и JSON статистики
  synthetic/     генератор района, камер, сценариев и хронологии
  bin/citylens-coverage/  CLI, HTTP-стенд, бенчмарк
demo/            index.html, app.js, style.css, tools/screenshots.mjs,
                 vendor/maplibre-gl (6.22.0, BSD-3-Clause)
docs/            defense.md, integration.md, bench-results.json, screenshots/
tests/           analytic.rs, invariants.rs
```

Пример использования из Rust:

```rust
use citylens_coverage::{evaluate, CoverageEngine, ModelParams};
use citylens_coverage::criticality::compare;
use citylens_coverage::synthetic::{demo_district, DEMO_SEED};

let engine = CoverageEngine::new(demo_district(DEMO_SEED), ModelParams::default())?;
let base = evaluate(&engine, &engine.initial_state(), None)?;
println!("K_min = {:.1} %", base.totals.k_min_pct);
let state = engine.initial_state().with_offline(&["CAM-01"]);
let after = evaluate(&engine, &state, Some(&base))?; // пересчёт только затронутых плиток
println!("потеряно {:.0} м²", compare(&base, &after).lost_confirmed_m2);
```

## Зависимости

| Крейт | Зачем | Лицензия |
|---|---|---|
| `geo 0.34` | булевы операции и метрики полигонов (движок `i_overlay`) | MIT / Apache-2.0 |
| `rstar 0.14` | R-дерево препятствий | MIT / Apache-2.0 |
| `serde`, `serde_json` | входные и выходные JSON | MIT / Apache-2.0 |
| `thiserror 2` | типы ошибок | MIT / Apache-2.0 |
| MapLibre GL JS 6.22.0 | карта стенда; скопирована в `demo/vendor`, чтобы стенд работал без сети | BSD-3-Clause |

HTTP-сервер стенда написан на `std::net`, чтобы не тянуть веб-фреймворк в
библиотеку; для Backend предлагается axum, который там уже используется
(см. интеграцию).

## Известные ограничения

Подробно — в [docs/defense.md](docs/defense.md#11-ограничения). Коротко:
камера-обскура без дисторсии и крена; препятствия — призмы (2.5D), рельеф
плоский; приближённая поза оценивается конечным набором вариантов;
жадная оптимизация не гарантирует глобальный оптимум; растровое сравнение
агрегирует уже вычисленные точные области и не моделирует видимость на растре;
HTTP-стенд учебный (без TLS и авторизации, только loopback).
