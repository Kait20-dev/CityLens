# CityLens LIVE Streaming Worker

## RC2: надёжность

LIVE-worker учитывает `observed_duration_sec` только по обработанным кадрам;
длительный обрыв источника не добавляется к времени наблюдения. При статусе
`blind`/`offline` пересечения не создаются, история сторон контрольных линий
сбрасывается, чтобы после восстановления не соединять точки через слепой
интервал. События до отправки сохраняются в SQLite outbox внутри `work_dir`:
переполнение очереди телеметрии не удаляет их, а после перезапуска отправка
продолжается с теми же `event_id`. Фактический CUDA/TensorRT provider
подтверждается профилем операций после прогрева; наличие provider в списке
ONNX Runtime не считается доказательством вычисления на GPU. Для профиля CUDA
достаточно `requirements.txt`; TensorRT ставится отдельно через
`requirements-trt.txt`.

Независимый worker подключает одну публичную прямую трансляцию к CityLens: получает поток через штатный API проигрывателя Rutube, обрабатывает кадры собственным движком компьютерного зрения в реальном времени, публикует обработанный HLS в `media.local/{camera_id}/` и отправляет в Backend данные по существующему REST API (`contracts/openapi.yaml`). Backend и Frontend не изменялись.

```
Rutube player API -> FFmpeg (-re, PTS из showinfo) -> слот «последний кадр» -> детектор (поток 1)
                                                                                 | очередь на 1 элемент
media.local/rutube-live-01/ <- FFmpeg NVENC HLS <- трекер, линии, зоны, оверлей (поток 2)
index.m3u8, segment-*.ts, preview.jpg                 |
                        REST: workers, heartbeat, events, occupancy, visibility, telemetry
```

## Движок

Используется движок `research/advanced_vision/citylens_vision` из ветки `feat/advanced-vision` (тот, что показан на демонстрации) без изменений: YOLOX-M (Apache-2.0), тайлы, ByteTrackDt с реальным `dt`, контрольные линии с гистерезисом, зоны по точке контакта с землёй, `Renderer`. Файлы движка перенесены в эту ветку как есть, чтобы её можно было запустить отдельно.

Worker добавляет только то, чего нет у офлайн-движка:

| Модуль | Назначение |
| --- | --- |
| `citylens_live/rutube.py` | Разрешение embed-адреса через `/api/play/options/{id}/`; отказ при DRM, закрытом ACL, не-live видео или отсутствии HLS. Подписанные URL не логируются и не сохраняются |
| `citylens_live/capture.py` | FFmpeg читает HLS в собственном темпе (`-re`), начиная с последнего сегмента; PTS каждого кадра из `showinfo` идёт в трекер. Хранится только последний кадр, вытесненные считаются как dropped. Переподключение с новым разрешением URL, сторож зависания 12 с, экспоненциальная пауза 1–30 с |
| `citylens_live/worker.py` | Два потока: детектор берёт самый свежий кадр, трекер/подсчёт/оверлей обрабатывают предыдущий; между ними очередь на один элемент. После переподключения начинается новая сессия с новым трекером: треки через разрыв не склеиваются |
| `citylens_live/hls.py` | CFR-выход: тикер подаёт в FFmpeg последний обработанный кадр с постоянной частотой; H.264 (NVENC, иначе libx264), yuv420p, ключевой кадр на каждый сегмент, `hls_time 2`, `hls_list_size 6`, `delete_segments`, `temp_file` (атомарная запись плейлиста), относительные имена `segment-NNNNNN.ts`, `preview.jpg` через временный файл и `os.replace` |
| `citylens_live/visibility.py` | `VisibilityDebug` движка (темнота, пересвет, окклюзия, размытие) плюс freeze-frame и потеря сигнала; покрытие считается только по пешеходным зонам |
| `citylens_live/backend.py`, `payloads.py` | REST-клиент с ограниченной очередью и повторами; payload строго по `contracts/schemas` |
| `citylens_live/gpu.py` | Загрузка CUDA/cuDNN/TensorRT из pip-пакетов; кэш TensorRT-движка (собирается один раз, около минуты) |

### Профили

| Профиль | Исполнение | Окна | Детекция, p50 | Назначение |
| --- | --- | --- | --- | --- |
| `configs/live_trt.json` | TensorRT FP16 | 10 (полный кадр + тайлы 480/640 по ROI улицы) | 78–90 мс | **основной** |
| `configs/live_cuda.json` | CUDA FP32, как на демонстрации | 10 | 196–216 мс | эталон и запасной вариант без TensorRT (около 4 fps) |

Модель, пороги, план тайлов и трекер в обоих профилях одинаковы и взяты из `research/advanced_vision/configs/extreme_cuda.json`; отличается только исполнитель. Согласие FP16 с FP32 на 40 живых кадрах трансляции (`tools/compare_profiles.py`, score ≥ 0,25, IoU ≥ 0,5): люди — 97 из 98 боксов FP32 (98,98 %), транспорт — 135 из 135, средний IoU совпавших 0,998, лишних боксов у FP16 нет.

### Сцена

`configs/scene_rutube_live_01.json` — ручная приблизительная разметка по одному кадру: тротуар у камеры, два пешеходных перехода, три контрольные линии (сечение тротуара, середина перехода, сечение проезжей части). Это не калибровка: площади, ширина, плотность и скорость не рассчитываются, `speed_mps` и геометрия в Backend не отправляются. Для отправки геометрии нужна подтверждённая калибровка камеры.

## Данные в Backend

| Запрос | Частота | Содержимое |
| --- | --- | --- |
| `POST /workers`, `POST/PATCH /cameras`, `PUT /cameras/{id}/zones` | при старте | регистрация узла, камера `rutube-live-01` с `worker_id`, 3 полигона и 3 линии |
| `POST /workers/{id}/heartbeat` | 10 с | провайдер исполнения и фактический FPS инференса |
| `POST /ingest/events` | при пересечении | `line_crossing`, направление, класс, анонимный `track_id` в пределах сессии, `data_quality` по видимости, идемпотентный `event_id` |
| `POST /ingest/occupancy` | 5 с | среднее за интервал число людей в каждой зоне (по точке контакта с землёй), `observed_duration_sec`, покрытие |
| `POST /ingest/visibility` | 1 с | статус, покрытие зон, проблемы, слепые области |
| `POST /ingest/telemetry` | 2 с | FPS источника (по PTS) и инференса, задержка обработки, dropped/processed, активные объекты, CPU/RAM/GPU |

`timestamp` — UTC момента получения кадра worker'ом, `source_time_ms` — позиция в потоке текущей сессии. Трекер получает PTS потока, а не время прихода кадра. Идентификаторы треков анонимны и действуют только внутри сессии; распознавания лиц и признаков внешности нет.

## Установка (Windows, NVIDIA)

```powershell
py install 3.12
py -V:3.12 -m venv ..\CityLens-live-env
..\CityLens-live-env\Scripts\python -m pip install -r workers\live_stream\requirements.txt
winget install --id Gyan.FFmpeg -e
```

Веса (Apache-2.0, в Git не хранятся), проверка SHA-256 по `research/advanced_vision/models.sha256`:

```powershell
$m = "C:\path\to\models"; New-Item -ItemType Directory -Force $m
curl.exe -L -o "$m\yolox_m.onnx" https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_m.onnx
..\CityLens-live-env\Scripts\python research\advanced_vision\tools\make_dynamic_yolox.py "$m\yolox_m.onnx" "$m\yolox_m_dyn.onnx"
```

## Запуск

```powershell
$env:CITYLENS_MODELS_DIR = "C:\path\to\models"
$env:CITYLENS_SERVICE_TOKEN = "<сервисный токен Backend>"   # только в окружении, не в конфиге
..\CityLens-live-env\Scripts\python workers\live_stream\run_live.py --config workers\live_stream\configs\rutube-live-01.example.json
```

В примере конфигурации стоит профиль `live_cuda.json`, чтобы запуск работал и без TensorRT. Для рабочего режима укажите `"profile": "workers/live_stream/configs/live_trt.json"`. Первый запуск с TensorRT собирает движок около минуты, затем он берётся из `dataset.local/live-stream/trt-cache`.

Параметры: `--no-backend` — только HLS; `--duration N` — остановка через N с; `--simulate-drop-at N` — тест обрыва источника; `--metrics file.jsonl` — локальный журнал телеметрии и событий. Код возврата 3 означает, что источник не является разрешённой прямой трансляцией (DRM, закрытый доступ, не live): worker ничего не обходит и останавливается.

Backend должен смотреть на тот же каталог: `CITYLENS_MEDIA_ROOT=<корень CityLens>/media.local`. Тогда `GET /api/v1/cameras/rutube-live-01/media` вернёт ссылки `live` и `preview`.

## Тесты

```powershell
..\CityLens-live-env\Scripts\python -m pytest -q workers\live_stream\tests
```

Тесты не требуют сети, GPU и весов. Они проверяют отказ при DRM/ACL/не-live, выбор варианта HLS, скрытие токенов, параметры FFmpeg, атомарный preview, валидность всех payload по `contracts/schemas`, отсутствие метрических полей и visibility.

Результаты испытаний на трансляции — [TEST_REPORT.md](TEST_REPORT.md).

## Ограничения

- Трансляция Rutube отстаёт от часов в кадре камеры примерно на 49 с уже на самом свежем сегменте. На стороне worker эту задержку уменьшить нельзя.
- Разметка зон и линий ручная и приблизительная; пороги транспорта предварительные.
- `cpu_percent` — доля всех логических ядер, занятая worker и его FFmpeg. `gpu_percent` и VRAM — по всему GPU (NVML), а не только по процессу.
- VRAM в контракте телеметрии нет, поэтому она пишется только в локальный журнал `--metrics`.
- Visibility считается по зонам наблюдения: тёмное ночное небо не ухудшает статус.
- Проверена одна трансляция на одной GPU ноутбука; несколько трансляций одновременно не проверялись.
