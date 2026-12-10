# Geometry / Visibility: воспроизведение и интеграция

Рабочая база `a096431`, ветка `feat/geometry-final`. Общий запуск продукта: [RUN_COMPLEX.md](RUN_COMPLEX.md). Эта работа не изменяет Frontend, модели, сервисы или общие DTO. Отчёты: [Geometry](GEOMETRY_FINAL_REPORT.md), [Visibility](VISIBILITY_FINAL_REPORT.md).

## Воспроизведение на CPU

Из корня репозитория, после установки системных зависимостей [Vision Engine](VISION_ENGINE.md):

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r research/calibration/requirements.txt
cmake -S . -B build/recovery -DCITYLENS_BUILD_VISION=ON \
  -DONNXRUNTIME_ROOT=/absolute/path/to/onnxruntime-sdk
cmake --build build/recovery -j 4
ctest --test-dir build/recovery --output-on-failure
.venv/bin/python -m pytest research/recovery/test_area.py research/calibration/tests -q
```

CUDA не требуется. Новый диагностический executable собирается вместе с существующим runtime, поэтому SDK ONNX Runtime нужен для линковки, хотя утилита Visibility не создаёт сессию модели и не запускает inference. SciPy — существующая зависимость calibration, новых production-зависимостей нет.

Приватные исходные данные должны уже находиться локально. `dataset.local/manifest.json` содержит `root` и `scenes` с `id`, `camera_id`, `video` и `reference`; `dataset.local/accuracy/debug-plan.json` — существующие конфигурации зон и масок. Восстановление опирается на прежние traces из `debug-videos/scene-XX-debug-5s/` и `full-05`, `full-07`; точные шаблоны заданы в `research/recovery/diagnose.py`. Это не команда загрузки закрытого датасета из чистого клона. Отсутствующие исходники нельзя заменить вымышленными наблюдениями.

```sh
.venv/bin/python research/recovery/diagnose.py
# Сначала изучить diagnostics.json; запускать только перспективные сцены.
.venv/bin/python research/recovery/calibrate_scene.py 5
.venv/bin/python research/recovery/calibrate_scene.py 7
.venv/bin/python research/recovery/calibrate_scene.py 9
.venv/bin/python research/recovery/calibrate_scene.py 7 --mask-mode automatic
.venv/bin/python research/recovery/visibility_plan.py
./build/recovery/engine/citylens_visibility \
  dataset.local/geometry-final/visibility/plan.json \
  dataset.local/geometry-final/visibility/results-final.jsonl
# Без --approved-scene все измерения остаются research-only.
# 7 одобрена только для рассмотренного контрольного участка в этом эксперименте.
.venv/bin/python research/recovery/summarize.py --approved-scene 7
.venv/bin/python research/recovery/materials.py
```

`diagnose.py` возобновляется с сохранённых диагностик. Для новой ревизии входных материалов используйте отдельную копию каталога или осознанно архивируйте прежний результат; кеш диагностики сам не обнаруживает изменение входов. Каждый calibration сохраняет отдельный результат после сцены. Повторный запуск solver заменяет его артефакты. Суммаризация откажется работать, пока все имена из Visibility plan не появились в итоговом JSONL. CSV `null` представлен пустой ячейкой, не нулём.

## Системы координат и маска

Калибровка: исходное изображение `W×H`, центры пикселей `(x_px,y_px)`; земля — локальная плоскость в метрах без географической привязки. Растровая площадь интегрируется по границам пикселей `±0,5`. Нормализованные точки зон используют `x_px/(W−1), y_px/(H−1)`.

Матрица Engine `image_to_ground` — девять чисел row-major:

```text
H_normalized_to_ground = H_pixel_to_ground × diag(W−1, H−1, 1)
```

Функция `normalized_to_ground` и синтетический тест проверяют, что одинаковая точка даёт одинаковые метры. Нельзя передать пиксельную H непосредственно в Visibility. Нельзя растягивать маску с bilinear-интерполяцией: применяется nearest-neighbor. Production Visibility оценивает сетку на уменьшенном изображении; диагностический postprocess проецирует исходную маску и её проблемную часть, поэтому его площадь точнее грубой маски production.

Маску из `scene-07/reference/occupancy-mask.png` следует использовать именно как `mask_path` соответствующей polygon-зоны Engine. Sidecar содержит SHA-256 этого файла; Backend area рассчитана по нему же. Polygon в DTO — внешняя граница для существующего контракта, он не передаёт отверстия и не заменяет occupancy-mask. Если маска изменилась, повторно измерить площадь и создать новую версию геометрии. Нельзя применять эту площадь к другой автоматической маске. Предложение на будущее: отдельное согласованное расширение provenance/mask hash в контрактах; сейчас они остаются sidecar-метаданными.

## Безопасное применение

`calibration.json`, `geometry.json` и `candidate-projection.local.json` — **исследовательские артефакты**, не очередь автоматического ingest. Для применения использовать только `backend-geometry.local.json` и проверенный фрагмент `camera-geometry.local.json`. У сцен 5/9 Backend payload имеет null-измерения, а фрагмент не содержит активной H; полностью автоматический участок сцены 7 также не активирован. `--approved-scene` — явное решение после внешней проверки, не автоматический порог, обученный на Excel.

1. Зарегистрировать камеру, polygon и исходные линии по инструкции Vision Engine. Не заменять реальные линии синтетическими точками тестового стенда.
2. Сверить camera_id, zone_id и counting_zone_ids с текущей конфигурацией. Сохранить привязки линий при замене метрической версии. `preserve_counting_lines` требует те же ID и увеличение версии.
3. Эксперимент использует версию 2; перед реальным ingest получить текущую геометрию и назначить строго следующую версию. Timestamp — UTC времени начала действия геометрии; он должен соответствовать шкале наблюдений. Не датировать новую калибровку началом старого архива ради перерасчёта истории.
4. Объединить проверенную H с объектом камеры локального Vision config, включить `analyze_visibility`, сохранить правильную occupancy-mask. Sidecar не является целым конфигом запуска. `coverage_basis`, status и provenance не заменяют матрицу.
5. Проверенный payload отправлять серверным процессом на `POST /api/v1/ingest/geometry` с Bearer-токеном из локального окружения. При необходимости добавить назначенный worker_id. Не передавать сервисный токен браузеру. Старую геометрию не перезаписывать: история выбирает версию по timestamp.

Асимметричные bootstrap-границы остаются в CSV и calibration report. У существующего Backend поля `uncertainty.relative_min/max` должны быть упорядочены. Для payload применена консервативная симметричная оболочка с обеими величинами, равными максимальному относительному отклонению; DTO не изменялся. Иначе допустимый schema export с большей нижней погрешностью отвергался бы обработчиком ingest.

Плотность — `N/S` только при обоснованной площади той же маски; поток — пересечения за фактически наблюдавшееся время. Пересечения не означают уникальных людей. Unknown/null не преобразуется в ноль. При сдвиге камеры старая H не даёт обоснованной площади видимости; диагностические метрические поля остаются null. `geo_polygon` без координатной привязки не создаётся.

## Проверка с настоящим Backend

```sh
cargo build --manifest-path backend/Cargo.toml --locked
.venv/bin/python research/recovery/check_exports.py \
  backend/target/debug/citylens-backend dataset.local/geometry-final
.venv/bin/python research/accuracy/sensitivity.py \
  backend/target/debug/citylens-backend dataset.local/geometry-final/sensitivity.json
cargo test --manifest-path backend/Cargo.toml --test http \
  analytics_distinguishes_unavailable_zero_and_metric_data
cargo test --manifest-path backend/Cargo.toml --test http \
  reports_do_not_apply_new_area_to_old_observations
cargo test --manifest-path backend/Cargo.toml --test http \
  reports_aggregate_zone_time_and_keep_missing_geometry_null
```

Первый скрипт запускает изолированный LOCAL Backend на loopback со случайным токеном и временной SQLite. Проверяет три реальных экспортируемых payload, но occupancy и регистрация источника/линий **синтетические**: восемь человек, 30 секунд наблюдения в 60-секундном интервале. Проверены принятие геометрии, `8/S`, null для двух карантинных сцен и фактические 30 секунд. Это не новый inference-прогон и не запись в рабочую БД. Второй скрипт проверил 13 синтетических вариаций на работающем Backend. Все три HTTP-теста также прошли.

Логи этой машины: `dataset.local/geometry-final/build-acceptance.log`, `tests-final.log`, `sensitivity.json`, `visibility/results-final.jsonl`. Изображения, matrices, частные конфигурации и traces находятся только локально. Агрегаты без кадров, bbox, track ID, полигонов и URI камер опубликованы в `research/recovery/results/`.

Итог финальной проверки: **33 Python-теста прошли за 403,80 с**, CMake/CTest **3/3**, три целевых HTTP-теста Backend, **13** сценариев sensitivity и **3** release payload прошли. Ruff и `git diff --check` без ошибок. Это CPU-проверки; отсутствие надёжной метрики для девяти сцен остаётся ограничением, а не исправляется подстановкой нулей.
