# Интеграция продукта

Ветка основана на 0a15460 и объединяет Frontend c4cef9f и Calibration 6792445.

## Координаты Geometry

Calibration измеряет точки в пикселях исходного изображения. Visibility принимает нормализованные координаты. Адаптер citylens_calib.integration.normalized_to_ground преобразует H_px в H_normalized умножением справа на diag(width−1,height−1,1). Размер изображения обязан совпадать с кадром калибровки. Преобразование следует применять перед записью image_to_ground в Engine.

preserve_counting_lines сохраняет counting_zone_ids при обновлении той же camera_id/zone_id и требует увеличения version. timestamp должен описывать начало действия версии. Assisted и automatic результаты следует экспортировать отдельно. Измеренная площадь должна относиться к той же маске, которая передана occupancy через mask_path. geo_polygon допустим только при независимой географической привязке.

## Запуск

LOCAL и DISTRIBUTED запускаются через CITYLENS_MODE с обязательным CITYLENS_SERVICE_TOKEN. MOCK использует отдельную временную БД.

```sh
CITYLENS_MODE=MOCK cargo run --manifest-path backend/Cargo.toml --locked
VITE_DATA_MODE=api npm --prefix frontend run dev
CITYLENS_MODE=MOCK docker compose up --build
```

Docker Frontend собирается с VITE_DATA_MODE=api. Для автономной демонстрации задайте build argument VITE_DATA_MODE=demo. Nginx проксирует /api/, /health и /mock/. Для карты без сети установите VITE_OFFLINE_MAP=true во время сборки.

Операторские действия требуют серверного Bearer-токена. Для production рекомендуется same-origin шлюз с HttpOnly Secure SameSite cookie, CSRF-проверкой и серверной подстановкой сервисного токена. Клиенту сервисный токен не передаётся.

## Текущие ограничения интеграции

Медиа API, операторский шлюз, экран Reports и пакетный Dashboard endpoint ещё требуют реализации. Историческая аналитика Reports пока использует последнюю геометрию окна, поэтому при смене площади внутри окна метрические результаты требуют осторожной интерпретации. Coverage crate остаётся отдельной разработкой.

Сетевой Engine повторяет подключения без ограничения количества попыток с backoff до 30 секунд. Один отказ камеры обрабатывается её собственным потоком. Стоимость инференса в миллисекундах уже доступна в latency_ms трассы и может использоваться для будущего бюджета после измерения на целевом устройстве.
