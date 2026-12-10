# Восстановление точности CityLens

Стабильная база — `53dbc0c`. Результаты экспериментов, координаты, ручные рамки, отладочные изображения и видео сохраняются в `dataset.local/accuracy/`. Стандартные настройки Production Engine сохраняют прежний режим полного кадра. Подтверждённые в эксперименте параметры включаются конфигурацией.

## Детекция и трекинг

`inference_view` в объекте камеры принимает `full`, `roi` или `tile`. ROI покрывает настроенные полигоны с полями. Tiling использует четыре перекрывающихся окна. Детекции переводятся в координаты исходного кадра до общего NMS по классам и до трекера. Контрольная линия считается конечным отрезком: изменение стороны за его концом не даёт событие. `trace_output` сохраняет локальный JSONL с временем кадра, bbox, классом, confidence, session-local ID и интерполированным событием линии.

Для сравнительного теста подготовьте неизменяемый локальный список кадров. `prepare_frames.py` сохраняет кадры и пронумерованные crops для ручной проверки. В `frames.json` добавьте `label_status: "reviewed"`, `boxes_xyxy` в пикселях исходного кадра и при необходимости `ignore_xyxy` для непроверяемых объектов. Человек относится к ROI по нижней центральной точке рамки. Пустой проверенный кадр указывается пустым массивом. Непроверенные кадры учитываются только при измерении времени. Precision, recall и F1 считаются по одинаковым кадрам при IoU 0,3 и 0,5 с однократным сопоставлением.

```sh
.venv/bin/python research/accuracy/detections.py "$LOCAL_FRAME_INDEX" dataset.local/accuracy/vision \
  --variant tiny-full full "$YOLOX_TINY" --variant tiny-roi roi "$YOLOX_TINY" \
  --variant tiny-tile tile "$YOLOX_TINY" --variant s640-full full "$YOLOX_S" \
  --variant m640-full full "$YOLOX_M"
.venv/bin/python research/accuracy/tracking.py "$LOCAL_TRACK_PLAN" dataset.local/accuracy/tracking \
  --engine ./build/vision/engine/citylens_vision --model "$YOLOX_TINY"
```

План трекинга содержит записи `{scene, split, config, runs}`. `config` — конфигурация C++ камеры, каждый элемент `runs` содержит `name` и поля `config`, переопределяющие базу. Для оценки событий укажите `manual_review_seconds` и `manual_events` с полями `zone`, `time_s` относительно начала клипа и `forward`. Событие может совпасть только с одной ручной отметкой того же направления и линии. Допуск 0,55 с учитывает точность этой ручной проверки. Интервалы, которые нельзя однозначно проверить по видео, исключаются. Число ID, одиночные ID, повторные появления и остаток интерполяции стоп оценивают поведение трекера. Для ID-switch rate нужна покадровая разметка траекторий. Решение о переходе на ByteTrack отложено до такой проверки.

YOLOX-Tiny, YOLOX-S и YOLOX-M в эксперименте — официальные COCO-экспорты Apache-2.0. S и M имеют вход 640×640. Для запуска их в C++ задайте обе стороны входа 640. [Модели и форматы](https://github.com/Megvii-BaseDetection/YOLOX/blob/main/demo/ONNXRuntime/README.md), [лицензия](https://github.com/Megvii-BaseDetection/YOLOX/blob/main/LICENSE)

## Геометрия и достоверность

`recover_geometry.py` сохраняет результаты контрольного участка и геометрию без разметки отдельно. Автоматический режим использует голосование семантической модели по кадрам, границу дороги, статические препятствия и поддержку траекторий для ранжирования компонент. Полосы зебры определяются как кандидаты и сохраняются отдельной маской. PNG пригодного пространства сохраняет отдельные компоненты и отверстия. Для существующего формата C++ зоны можно явно передать `mask_path`; runtime выбирает occupancy по этой маске в нормализованных координатах кадра. Метрическая площадь при успешной калибровке суммирует ячейки этой же маски.

```sh
.venv/bin/python research/accuracy/recover_geometry.py dataset.local/manifest.json dataset.local \
  dataset.local/accuracy/geometry --segmentation-model "$SEGMENTATION_XML" \
  --notes dataset.local/scene-notes.json --tracks dataset.local/accuracy/tracking
.venv/bin/python research/accuracy/recover_geometry.py "$MANIFEST_WITHOUT_ANNOTATIONS" dataset.local \
  dataset.local/accuracy/geometry-no-annotations --segmentation-model "$SEGMENTATION_XML" --automatic-only
```

| Метод | Опора и условие выдачи результата |
| --- | --- |
| A | Устойчивые точки схода из нескольких кадров, направлений дорожных границ и длинных прямых участков треков. Проверяются чувствительность при исключении линии, согласованность ортогональных направлений, геометрия камеры и шкала по разным track ID. Диапазон основан на росте людей 1,55–1,90 м и разбросе опор, высота автомобилей используется отдельно для проверки |
| B | Масштаб **вертикального** размера в изображении по нескольким трекам в каждой полосе глубины. Наклон видимого размера внутри траектории оценивается по изменениям координаты стоп. В отсутствие наземной проекции физические длина, ширина и площадь остаются `null` |
| C | Полосы и другие структуры описываются в координатах кадра. Известная оператору независимо измеренная ширина конкретного контрольного сечения может дать частичный результат `assisted` после проверки маски |
| D | `assisted` по минимум четырём наземным контрольным точкам и двум отдельным проверочным точкам. Проверяются геометрическое покрытие маски, согласие проекции и ошибка на контрольных точках |

В `--operator-evidence` ключ сцены может содержать объект `structure` с `kind: "measured_control_section_width"`, `section_xy_px`, `width_range_m`, `measurement_source`. Для `operator` нужны `fit_image_xy_px`, `fit_ground_xy_m`, `check_image_xy_px`, `check_ground_xy_m` и `measurement_source`. Координаты изображения относятся к кадру обследования шириной 960 пикселей. Наземные координаты выводятся из независимых замеров, например расстояний между опорными точками. Ориентиры Excel не являются такими замерами. Ошибка проверки и чувствительность к опорам доступны в отчёте. Диапазоны показывают чувствительность к выбранным предположениям, без интерпретации как статистические доверительные интервалы.

Эксперимент с баллом запускает настоящий Backend на временной SQLite с синтетическими occupancy и событиями. Скрипт проверяет `N/S`, `C/T`, `Q/W` и формулу балла на API. Варьируются ширина, площадь, occupancy и пересечения, по отдельности и вместе. Балл используется как внутренняя сравнительная эвристика, без нормативной интерпретации.

```sh
cargo build --manifest-path backend/Cargo.toml --locked
.venv/bin/python research/accuracy/sensitivity.py backend/target/debug/citylens-backend \
  dataset.local/accuracy/sensitivity.json
```

## Строгий запуск на RTX 4060

Установите драйвер и совместимую сборку ONNX Runtime GPU с зависимостями CUDA/cuDNN согласно версии SDK. Сначала подтвердите доступ к GPU в той среде, где работает процесс. [Требования CUDA EP](https://onnxruntime.ai/docs/execution-providers/CUDA-ExecutionProvider.html)

```sh
nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv
cmake -S . -B build/vision-cuda -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DCITYLENS_BUILD_VISION=ON -DONNXRUNTIME_ROOT="$ORT_GPU_ROOT"
cmake --build build/vision-cuda
ctest --test-dir build/vision-cuda --output-on-failure
.venv/bin/python research/dataset/benchmark.py dataset.local/manifest.json dataset.local \
  dataset.local/accuracy/cuda-preview --engine ./build/vision-cuda/engine/citylens_vision \
  --model "$YOLOX_TINY" --device cuda --no-fallback-cpu --duration 45 --fps 2 --inference-view roi
```

Для C++ самостоятельного запуска задайте `detector.device: "cuda"` и `detector.fallback_cpu: false`. Телеметрия содержит выбранный EP. Чтобы подтвердить именно выполнение операторов на CUDA, выполните независимую проверку тем же экспортом в окружении с `onnxruntime-gpu`. Она проверяет события выполнения узлов в профиле. Одна лишь доступность провайдера не засчитывается. Для smoke можно использовать только публичный видеопример и экспорт модели, без копирования закрытых материалов.

```sh
.venv-gpu/bin/python research/accuracy/detections.py "$LOCAL_FRAME_INDEX" dataset.local/accuracy/cuda-proof \
  --provider CUDAExecutionProvider --profile --variant tiny-roi roi "$YOLOX_TINY"
```
