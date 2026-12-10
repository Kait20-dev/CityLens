# CityLens frontend

React 19, TypeScript, Vite, MapLibre. Обзор городской аналитики и страница камеры по двум новым референсам. Новая зависимость lucide-react нужна для единых векторных иконок интерфейса; esbuild. для запуска тестов TypeScript-адаптера через стандартный Node test runner.

## Запуск демонстрации

Node.js 22+:

```sh
npm ci --prefix frontend
npm --prefix frontend run dev
```

Открыть http://localhost:5173. По умолчанию автономный DEMO: синтетические камеры, графики и секторы из `src/dashboard/demo.ts`. Это не живые измерения. Превью камеры 1. статичный ресурс старого макета Figma; остальные камеры честно показывают отсутствие видео.

## Подключение backend из GitHub

Используйте актуальную ветку `feat/backend`, а не старый bootstrap из main. Для отдельного checkout backend (в авторизованном Git):

```sh
git clone --branch feat/backend https://github.com/Kait20-dev/CityLens.git ../CityLens-backend
cd ../CityLens-backend
CITYLENS_MODE=MOCK cargo run --manifest-path backend/Cargo.toml --locked
```

Нужны Rust и системный C-компилятор/линкер. MOCK. read-only, с пятью синтетическими камерами. Для LOCAL нужен CITYLENS_SERVICE_TOKEN на сервере; этот токен в frontend не передавать.

В `frontend/.env.local`:

```dotenv
VITE_DATA_MODE=api
VITE_API_BASE_URL=
CITYLENS_BACKEND_PROXY=http://127.0.0.1:8080
```

Перезапустите Vite. Same-origin `/api`, `/health`, `/mock` проксируются на backend. Для production настройте reverse proxy этих путей у вашего сервера (пример конфигурации. `nginx.example.conf`). Если используете отдельный origin, задайте VITE_API_BASE_URL и разрешите origin на backend. Публичный Vite URL не является местом для сервисных токенов.

При недоступном backend API-режим показывает ошибку, а не синтетические данные. Каждый запрос ограничен тайм-аутом. Частично недоступные маршруты перечисляются в предупреждении.

## Данные и расширение

- `src/dashboard/model.ts`. модель экранов.
- `src/dashboard/backend.ts`. существующий реальный REST-контракт feat/backend, запросы и преобразования.
- `src/dashboard/api.ts`. режим и опциональная нормализованная сводка.
- `src/dashboard/CityMap.tsx`. GeoJSON полигоны + нагрузка, маркеры и карта.
- `src/dashboard/demo.ts`. только демонстрация.
- `src/dashboard/Charts.tsx`. графики, разрывы при null.

Геосектор формируется только из geometry.geo_polygon. analytics.occupancy_score определяет цвет от зелёного к красному. Отсутствие geo_polygon в backend MOCK. ожидаемое ограничение, не ошибка UI. Не проектируйте points изображения на карту без пространственной калибровки.

`VITE_MAP_STYLE_URL` заменяет локальный JSON стиля OpenFreeMap; по умолчанию ключ не нужен. Сохраняйте атрибуцию OpenFreeMap/OpenMapTiles/OpenStreetMap. Если источник использует публичный ключ, ограничьте домены и разрешённые API у провайдера.

Экспорт сохраняет текущие измерения в JSON, включая исходную безопасную телеметрию/видимость/статистику в diagnostics камеры. Это экспорт данных, не генерация LLM-отчёта.

Полный разбор полей, недостающих маршрутов, сделанных проверок и ограничений. [INTEGRATION_REPORT.md](INTEGRATION_REPORT.md).

```sh
npm --prefix frontend run typecheck
npm --prefix frontend run lint
npm --prefix frontend test
npm --prefix frontend run build
```

Переключатель с солнцем/луной в шапке меняет тему интерфейса и карты. Выбор сохраняется в localStorage. По умолчанию используется тёмная тема. Для своего светлого стиля карты задайте VITE_MAP_STYLE_LIGHT_URL.
