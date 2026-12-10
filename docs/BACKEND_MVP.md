# Backend MVP

Rust-сервис принимает аналитику от C++ Engine, хранит её в SQLite и отдаёт результаты через REST. Структуры запросов опубликованы в [OpenAPI](../contracts/openapi.yaml), [схемах](../contracts/schemas/) и [синтетических примерах](../contracts/examples/).

## Запуск и проверка

```sh
make check-backend
make check-contracts PYTHON=.venv/bin/python
CITYLENS_MODE=MOCK cargo run --locked --manifest-path backend/Cargo.toml
# Или оба приложения через Compose
CITYLENS_MODE=MOCK docker compose up --build
```

`GET /health` отвечает после выполнения миграций. Backend слушает `127.0.0.1:8080` по умолчанию. В Compose backend и frontend доступны на портах 8080 и 5173. Для настоящего локального запуска задайте `CITYLENS_MODE=LOCAL`, `CITYLENS_SERVICE_TOKEN` и при необходимости `CITYLENS_DATABASE_URL=sqlite://citylens.db`. Compose сохраняет реальную базу в томе `citylens-data`. Переменные приведены в [.env.example](../.env.example).

MOCK содержит пять камер и пять узлов. Он запускается с отдельной базой в памяти и фиксированным временем снимка. `GET /api/v1/info` возвращает `{"synthetic":true}`. Все операции записи в MOCK отвечают 403. Можно переключать режим перезапуском backend с другим значением `CITYLENS_MODE`. В Compose примените новое окружение командой `docker compose up -d --force-recreate`, чтобы nginx обновил соединение с backend.

## REST

Все пути в таблице начинаются с `/api/v1`. Для всех операций записи и приватной конфигурации передавайте `Authorization: Bearer <service-token>`. Публичные ответы камер исключают URI и калибровку.

| Метод и путь | Назначение |
| --- | --- |
| GET `/info` | Флаг синтетических данных |
| GET, POST `/cameras` | Список, регистрация камеры. ID можно указать или получить сгенерированный UUID |
| GET, PATCH, DELETE `/cameras/{id}` | Чтение, изменение, в том числе `enabled` и `worker_id`, удаление вместе с данными камеры |
| GET, PUT `/cameras/{id}/zones` | Чтение и атомарная замена списка зон. Удалённая из списка зона сохраняется для истории |
| GET `/engine/cameras/{id}/config` | Закрытая конфигурация камеры и её зон |
| GET, POST `/workers` | Статус узлов, регистрация или повторная регистрация узла |
| POST `/workers/{id}/heartbeat` | Обновление heartbeat, провайдера и фактического FPS |
| POST `/ingest/events`, `/ingest/occupancy` | Пересечения и снимки числа людей в зоне |
| POST `/ingest/telemetry`, `/ingest/visibility`, `/ingest/geometry` | Производительность, видимость и версии геометрии |
| GET `/cameras/{id}/telemetry`, `/cameras/{id}/visibility` | Последние данные, включая `received_at`. Состояние offline учитывает heartbeat |
| GET `/cameras/{id}/stats` | События по классам, покрытие и длительность наблюдения. Принимает `interval_start`, `interval_end`, опционально `zone_id` |
| GET `/cameras/{id}/zones/{zone}/geometry` | Последняя версия геометрии |
| GET `/cameras/{id}/zones/{zone}/analytics` | Загруженность за текущее окно или заданный интервал |

## Подключение Engine

Каждый экземпляр Engine получает свой стабильный `worker_id` и список камер из конфигурации. Зарегистрируйте узел, назначьте его камерам через POST или PATCH, затем получите конфигурацию каждой камеры по её ID. Отправляйте heartbeat, например каждые 10 секунд при тайм-ауте 30 секунд. FPS и execution provider сообщает Engine. Повторная регистрация с тем же ID восстанавливает соединение после перезапуска. В распределённом режиме задайте узлам адрес одного backend через закрытую сеть или TLS-прокси. Встроенный сервер слушает HTTP.

Ниже пример для **отдельной локальной демонстрационной базы** с заданным токеном и запущенным реальным режимом. Команды выполняются из корня проекта и используют `curl` и `jq`.

```sh
api=http://127.0.0.1:8080/api/v1
send() {
  path="$1"
  method="${2:-POST}"
  curl -fsS -X "$method" "$api/$path" \
    -H "Authorization: Bearer $CITYLENS_SERVICE_TOKEN" \
    -H 'Content-Type: application/json' --data-binary @-
}
examples=contracts/examples
send workers < "$examples/synthetic-worker.json"
send workers/synthetic-worker-01/heartbeat < "$examples/synthetic-worker.json"
jq '.worker_id = "synthetic-worker-01"' "$examples/synthetic-camera.json" | send cameras
jq -s '.[0] as $line | .[1] as $g | [$line, {
  id: $g.zone_id, camera_id: $g.camera_id, name: "Synthetic sidewalk",
  type: "polygon", points: $g.polygon, enabled: true
}]' "$examples/synthetic-zone.json" "$examples/synthetic-geometry.json" |
  send cameras/synthetic-camera-01/zones PUT
send ingest/geometry < "$examples/synthetic-geometry.json"
jq '.timestamp = "2026-01-01T10:00:30Z" |
  .observed_duration_sec = 60 | .source_time_ms = 31000' \
  "$examples/synthetic-occupancy.json" | send ingest/occupancy
jq '.worker_id = "synthetic-worker-01"' "$examples/synthetic-event.json" |
  send ingest/events
jq '.worker_id = "synthetic-worker-01" |
  .execution_provider = "CPU" | .target_inference_fps = 5' \
  "$examples/synthetic-telemetry.json" | send ingest/telemetry
jq '.worker_id = "synthetic-worker-01"' "$examples/synthetic-visibility.json" |
  send ingest/visibility
curl -fsS "$api/cameras/synthetic-camera-01/zones/synthetic-polygon-01/analytics?interval_start=2026-01-01T10:00:00Z&interval_end=2026-01-01T10:01:00Z"
```

При назначении камеры отправитель указывает её `worker_id` в каждом ingest-запросе. Для камеры без назначения прежние сообщения без `worker_id` остаются допустимыми. Модель доверяет узлам с общим сервисным токеном. Для повторной отправки события используйте прежний `event_id` и неизменный JSON. Точный повтор вернёт 204, повтор с изменёнными данными — 409. Пары `session_id` и `sequence` применяются в пределах камеры. Для интервалов наблюдения одинаковый ключ `camera_id, zone_id, session_id, timestamp` оставляет первый принятый снимок.

## Подключение Frontend

Используйте относительные запросы `fetch('/api/v1/...')`. Vite и nginx проксируют их в backend. Сначала получите `/info` для подписи синтетического режима, затем `/cameras` и `/cameras/{id}/zones`. Для выбранной полигональной зоны опрашивайте `/geometry` и `/analytics`. Отдельно опрашивайте `/visibility`, `/telemetry` и `/workers`. Для истории передавайте обе границы в UTC. Отображайте `null` как отсутствие измерения. Сервисный токен остаётся на стороне доверенных клиентов. В React сохранён экран bootstrap с просмотром старого `/mock/telemetry`.

## Методика и ограничения

- `timestamp` — время наблюдения в UTC, `source_time_ms` — позиция в видео, `received_at` — независимое время получения сервером. SQLite индексирует время с точностью до миллисекунд.
- Интервалы полуоткрытые, до 24 часов на запрос. Снимок occupancy с длительностью `d` описывает `[timestamp - d, timestamp)`. Перекрытия объединяются. Снимок с `people_count: null` не добавляет наблюдаемое время.
- В `stats` учитываются события доступного качества по классам. В `analytics` учитываются пешеходные пересечения линий из `counting_zone_ids` выбранной геометрии. Для интенсивности пересечение должно попасть в наблюдаемый интервал своей сессии. При отсутствии наблюдений или настроенных линий интенсивность равна `null`.
- Плотность считается как `N / area_m2`, интенсивность — пересечения, делённые на минуты наблюдения, удельный поток — интенсивность на метр ширины. Для MVP используется версия геометрии, действующая на конец запрошенного интервала. Средняя плотность — арифметическое среднее по доступным снимкам. Максимум также считается по снимкам.
- Оценка 1–10 — предварительная эвристика. Для текущего окна берётся последняя плотность, для истории — средняя. Веса и опорные значения задаются `CITYLENS_*_WEIGHT` и `CITYLENS_*_REFERENCE`. При отсутствующей метрике с ненулевым весом оценка равна `null`. Visibility и оценка загруженности выдаются раздельно.
- SQLite использует WAL, тайм-аут блокировки 5 секунд и транзакции. Несколько Engine могут писать в один backend. Горизонтальное масштабирование самого backend, политики хранения и агрегации, покадровая калибровка, проверка сложных полигонов, индивидуальные токены узлов, WebSocket и интерфейс аналитики остаются следующими задачами.
