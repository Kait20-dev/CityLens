# research/advanced_vision

Экспериментальный контур детекции, трекинга и подсчёта для CityLens. Отчёт с результатами — [docs/ADVANCED_VISION.md](../../docs/ADVANCED_VISION.md).

Всё, что попадает в продакшн, сводится к вызову ONNX Runtime и небольшим детерминированным процедурам (тайлинг, слияние, трекер, подсчёт). Их можно перенести в C++ Engine один к одному.

## Состав

```
citylens_vision/
  detectors.py   адаптеры ONNX: YOLOX (raw head, decode здесь) и DETR-семейство (D-FINE/RT-DETRv2)
  tiling.py      полный кадр, Crop ROI, перекрывающиеся тайлы с перспективными полосами, слияние тайлов
  boxes.py       IoU/IoS, class-aware NMS, non-maximum merging для дублей на стыках тайлов
  preprocess.py  CLAHE, auto-gamma, локальный контраст, шумоподавление (только классические методы)
  tracker.py     ByteTrackDt (реальный dt, Mahalanobis-гейтинг, OC-SORT-восстановление) и наивный IoU-трекер
  counting.py    контрольные линии с гистерезисом и однократным счётом, зоны по точке контакта с землёй
  scheduler.py   motion gate, совместимый с Adaptive FPS
  pipeline.py    сборка по профилю (configs/*.json)
  umbrella.py    опциональный прокси «зонт → человек» (по умолчанию выключен)
  export.py      TrackedObject строго по contracts/schemas/tracked_object.schema.json
  metrics.py     точечное и IoU-сопоставление, P/R/F1
  render.py      демо-оверлей
tools/
  run_video.py            обработка видео по профилю: JSONL треков, события линий, тайминги, демо-ролик
  bench_detect.py         бенчмарк детекции на размеченных фрагментах (каждый эксперимент в своём процессе)
  detect_cache.py         кэш детекций по клипу для офлайн-экспериментов с трекером
  eval_counts.py          подсчёт пешеходов за 15 минут против ручного счёта организаторов
  annotate_assist.py      полуручная разметка: модели предлагают, человек решает
  scene_from_screenshot.py  зона и «ворота» участка из скриншота организаторов (SIFT-регистрация)
  prepare_roi_clips.py    вырезка ROI из длинных записей
  make_dynamic_yolox.py   динамический батч и вход для официальных ONNX YOLOX
  export_dfine.py         экспорт D-FINE в ONNX (см. MODELS.md)
  bench_latency.py        задержка и память на свободной машине (батч/последовательно, потоки)
  compare_cpp*.py         паритет C++-адаптера с Python
  make_charts.py, report_tables.py  графики и таблицы отчёта из файлов результатов
configs/                  профили live / live_lite / live_eco / live_vis / extreme, матрицы экспериментов,
                          варианты трекера, разбиение tune/test
cpp/                      C++-адаптер для Engine (детектор + трекер), см. cpp/README.md
tests/                    юнит-тесты без весов моделей
```

## Установка

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r research/advanced_vision/requirements.txt
# веса и ONNX: research/advanced_vision/MODELS.md
export CITYLENS_MODELS_DIR=$PWD/models
pytest -q research/advanced_vision/tests
```

## Типовые команды

```sh
# демо-ролик и треки по профилю
python research/advanced_vision/tools/run_video.py input.mp4 \
  --profile research/advanced_vision/configs/live.json --scene scene.json \
  --out ~/CityLens-data/out/run1 --render --target-fps 10

# бенчмарк детекции на размеченных фрагментах (split: tune | test)
python research/advanced_vision/tools/bench_detect.py \
  --experiments research/advanced_vision/configs/experiments_models.json \
  --gt-root ~/CityLens-data/gt --split test --video shibuya_1080=path.mp4 \
  --models-dir models --out results/test.csv
```

## Правила данных

- Видео, кадры, разметка закрытых камер, сцены по скриншотам организаторов и локальные трассы хранятся вне репозитория, например в `~/CityLens-data/`. В Git попадают только код, конфиги, агрегированные метрики и графики.
- Внешние ролики (Shibuya, Akihabara) обрабатываются только для внутренней оценки. Публичная демонстрация требует разрешения правообладателя трансляции.
- Идентификаторы треков анонимны и действуют в пределах одной сессии одной камеры: случайный префикс плюс счётчик. Признаки внешности не извлекаются, лица не распознаются.
- Синтетические данные и чужие опубликованные метрики не выдаются за собственные измерения. Каждая таблица в отчёте ссылается на CSV, из которого она получена.
