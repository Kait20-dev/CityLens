# Запуск комплекса CityLens с чистого клона

Для демонстрационной ветки `release/rc1` используйте [единую инструкцию RC1](RC1_RUN.md): подготовленный приватный bundle, проверенные геометрии, автономный Coverage и команды start/replay/report/stop. Ниже сохранены общие команды интеграционной основы.

## Требования

Docker Engine с Compose v2 и доступ к сети для первой сборки. Для нативной проверки нужны Rust 1.96, Node.js 22, Python 3.11+, CMake и зависимости OpenCV/ONNX Runtime из docs/VISION_ENGINE.md. Процесс Backend имеет отдельную SQLite БД. Frontend в Compose собирается в API-режиме с автономной картой.

```sh
git clone https://github.com/Kait20-dev/CityLens.git
cd CityLens
git checkout feat/integration
cp .env.example .env
mkdir -p media.local
```

В .env задайте CITYLENS_SERVICE_TOKEN и отдельный CITYLENS_OPERATOR_PASSWORD от 16 символов. Значения генерируйте локально. В VITE-переменные секреты не помещаются.

## MOCK

```sh
CITYLENS_MODE=MOCK docker compose up --build
```

Откройте http://localhost:5173. /health должен вернуть ok, /api/v1/info — synthetic=true. Синтетические данные Backend изолированы во временной БД. После перезапуска они пересоздаются. Автономная карта содержит фон и слои камер, внешней картографической подложки у неё нет.

## LOCAL и DISTRIBUTED

```sh
CITYLENS_MODE=LOCAL docker compose up --build
# либо
CITYLENS_MODE=DISTRIBUTED docker compose up --build
```

Оба режима используют SQLite в томе citylens-data. В /api/v1/info synthetic=false. Сначала зарегистрируйте worker, камеры и зоны через доверенный API-клиент с Bearer-токеном, затем запустите Engine с приватной конфигурацией по docs/VISION_ENGINE.md. DISTRIBUTED допускает отдельные машины Engine, которым требуется сетевой доступ к Backend через доверенный TLS-шлюз. Compose публикует порты только на loopback.

Во вкладке Reports войдите с отдельным паролем оператора. Cookie HttpOnly, SameSite=Strict, с серверным сроком один час. Logout отзывает её. Ограничение входа — пять попыток за минуту на процесс, включая успешные. Это общий лимит, поэтому возможна временная блокировка входа для всех операторов. Сессии хранятся в памяти и сбрасываются после рестарта.

Для HTTPS установите CITYLENS_OPERATOR_HTTPS=true и завершайте TLS на доверенном reverse proxy. Сохраняйте внешний Host. Backend проверяет полный Origin со схемой. Cookie получает Secure. Внутренние backend/media-access маршруты не дают доступ без сессии или сервисного Bearer-токена.

## Обработанное видео

Публикуйте только обработанные файлы в media.local/{camera_id}/. Поддержаны processed.mp4 (H.264/yuv420p), preview.jpg, index.m3u8 и сегменты с именами из латинских букв, цифр, дефиса и подчёркивания и расширением .ts. Плейлист содержит относительные имена сегментов. Симлинки запрещены. Публикация атомарным переименованием предотвращает чтение частичных файлов.

GET /api/v1/cameras/{id}/media возвращает ссылки. Браузер воспроизводит HLS через локально поставляемый hls.js. Все файлы и сегменты проходят auth_request. До входа возможен ответ 401, после входа обновите просмотр камеры. Backend не запускает кодировщики. Обработанный архив создаётся отдельным запуском Engine с debug_output. Для браузера при необходимости перекодируйте MPEG-4 debug_output в H.264 через FFmpeg.

## Проверки

```sh
cargo test --manifest-path backend/Cargo.toml --locked
cargo clippy --manifest-path backend/Cargo.toml --all-targets --locked -- -D warnings
npm ci --prefix frontend
npm --prefix frontend run lint
npm --prefix frontend run typecheck
npm --prefix frontend test
npm --prefix frontend run build
python3 -m venv .venv
.venv/bin/pip install -r scripts/requirements.txt
.venv/bin/python scripts/validate_contracts.py
python3 scripts/integration/query_plans.py
```

CMake и CTest выполняются по docs/VISION_ENGINE.md. Скрипт scripts/integration/verify.py предназначен для локального приёмочного стенда на портах 18180/18181 с Nginx и собранным Backend. Он требует Selenium, Chromium/ChromeDriver, API-сборку Frontend и короткие опубликованные материалы synthetic-camera-01. Его временная БД и секреты создаются на время проверки. Результаты записываются только в dataset.local/integration-final/.

Кеш Dashboard живёт пять секунд, ограничен 16 запросами и очищается после успешных записей API. Возраст выдаётся в cache.age_ms. Изменения БД сторонним процессом станут видны после TTL. История загружается отдельно. Dashboard и Reports используют один расчёт взвешенных показателей. Физические значения для окна, пересекающего смену геометрии, остаются null. Подробные определения находятся в docs/REPORTS.md.
