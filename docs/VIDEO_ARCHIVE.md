# Загрузка видео, GPU-обработка и архив

Полный цикл: оператор загружает видео → Backend ставит задачу в очередь → GPU-worker обрабатывает её существующим Engine → Backend считает статистику → результат появляется в разделе «Архив» и открывается автоматически.

## Состав

| Часть | Где | Что делает |
|---|---|---|
| Backend | `backend/src/videos/` | Приём и проверка загрузки, очередь в SQLite, аренда задач, артефакты, статистика, архив, импорт |
| GPU-worker | `workers/video_archive/citylens_video/` | Нормализация видео, детекция и ByteTrackDt, автозоны, калибровка, рендер, отчёт в Backend |
| Frontend | `frontend/src/dashboard/VideoUpload.tsx`, `VideoArchive.tsx`, `videos.ts` | Загрузка с прогрессом, карточка результата, раздел «Архив», ручная разметка |
| Контракт | `contracts/openapi.yaml`, пути `/api/v1/videos*` | API и схемы `VideoJob`, `VideoLayout`, `VideoAnalysis` |

## API

Операторские маршруты требуют сессию оператора или service token. Чтение (GET) принимает cookie сессии `SameSite=Strict`, изменения дополнительно требуют same-origin. В MOCK всё, кроме чтения, запрещено.

- `POST /api/v1/videos/upload` — multipart, поле `file`. Ответ 202 с `job_id`.
- `GET /api/v1/videos/jobs/{id}` — статус `queued | processing | completed | failed`, этап, прогресс, причина ожидания.
- `GET /api/v1/videos` — архив (загрузки и импорт), новые сверху.
- `GET /api/v1/videos/{id}` — итоговая статистика, разметка и временной ряд.
- `PUT /api/v1/videos/{id}/layout` — ручные зоны и линии; пересчёт по сохранённым трекам без повторного инференса.
- `/api/v1/videos/worker/*` и `/api/v1/videos/imports` — только service token.

### Проверки загрузки

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `CITYLENS_VIDEO_ROOT` | `videos.local` | Исходники и закрытые артефакты (треки, маска) |
| `CITYLENS_MEDIA_ROOT` | `media.local` | `processed.mp4` и `preview.jpg`, раздаются Nginx за `auth_request` |
| `CITYLENS_VIDEO_MAX_UPLOAD_BYTES` | 2 GiB | Лимит загрузки (Nginx пропускает до 2049 MiB) |
| `CITYLENS_VIDEO_MAX_ARTIFACT_BYTES` | 8 GiB | Лимит артефакта от worker |
| `CITYLENS_VIDEO_MAX_DURATION_SEC` | 1800 | Длительность от 1 с до лимита |
| `CITYLENS_VIDEO_MIN_FREE_BYTES` | 2 GiB | Запас свободного места после загрузки |
| `CITYLENS_FFPROBE` | `ffprobe` | Проверка контейнера, видеодорожки, разрешения 16–7680 px и длительности |
| `CITYLENS_VIDEO_LEASE_SECS` | 180 | Аренда задачи; без heartbeat задача возвращается в очередь |
| `CITYLENS_VIDEO_WORKER_STALE_SECS` | 60 | После этого worker считается отключённым |
| `CITYLENS_VIDEO_MAX_ATTEMPTS` | 3 | Повторы после временных ошибок |

Имя файла клиента не используется как путь, а только очищается для заголовка. Исходник хранится как `source.media` в каталоге задачи. Допустимы MP4, MOV, MKV, WebM и AVI. Проверка свободного места работает на Linux (statvfs), на Windows пропускается.

## Очередь и GPU

- Активной может быть только одна задача: выдача атомарна (`UPDATE … WHERE NOT EXISTS processing`).
- Задача выдаётся только worker со свежим heartbeat и `gpu_available=true`. Worker считает GPU занятым, если свободно меньше `--min-free-mib` (по умолчанию 2500 MiB). Так задача не стартует рядом с процессом, который уже занял GPU, например с LIVE.
- Пока GPU недоступен, задача остаётся `queued` с понятной причиной: `gpu_worker_offline`, `gpu_unavailable`, `gpu_busy`, `queued_behind`, `waiting_claim`.
- Если worker пропал, аренда истекает и задача возвращается в очередь. После `MAX_ATTEMPTS` она получает статус `failed`.

## Обработка (GPU-worker)

1. Видео нормализуется в H.264 без обрезки, с учётом поворота. Уменьшается только кадр с длинной стороной больше `--max-side` (1920). Жёсткий crop из `render_native_extreme.py` не используется.
2. Детекция и трекинг:
   - `--engine native` — существующий C++ Engine (`engine/vision`, CUDA, ByteTrackDt, OpenCV Visibility) на всём кадре. Конфигурация та же, что в `render_native_extreme.py`.
   - `--engine python` — тот же ByteTrackDt из `research/advanced_vision` (профиль `extreme_cuda.json`, ONNX Runtime CUDA). Подходит для узла без собранного C++ Engine. Выполнение на CUDA подтверждается профилем операторов ONNX Runtime.
3. Пешеходные зоны:
   - Mapillary-слой (`tools/cache_mapillary.py`), если на узле есть модель (`--mapillary-model`).
   - Иначе зоны строятся по плотности траекторий людей.
   - Контрольная линия проводится через центр зоны поперёк основного направления движения.
   - Метод записывается в разметку. Оператор может уточнить зоны и линии в карточке.
4. Модуль `research/calibration` вызывается для каждой зоны. Метрика используется только при `data_quality = valid`.
5. Считаются посекундные выборки: люди в зоне (среднее и максимум по кадрам), пересечения линии с гистерезисом (`ControlLine`, один раз на трек и направление) и видимость. Число выданных ID не используется как число людей.
6. Рендер `processed.mp4` (H.264, yuv420p, faststart) с зонами, линиями и рамками. Сохраняется `preview.jpg`. Воспроизводимость проверяется ffmpeg.
7. Загрузка артефактов: MP4 и превью публикуются в media, `trace.jsonl.gz` и `mask.png` остаются закрытыми. Затем вызывается `complete`.

## Статистика

Backend (`backend/src/videos/stats.rs`) считает по выборкам:
- людей в зоне: среднее по времени и максимум;
- пересечения по направлениям;
- интенсивность (чел/мин и чел/мин/м);
- площадь, длину и ширину;
- плотность: среднюю и максимальную;
- реально наблюдаемую длительность;
- качество видимости;
- оценку 1–10 по существующей формуле `analytics::score`.

Временной ряд (окно 60 с) хранится для синхронизации с воспроизведением. Без калибровки площадь, плотность, удельная интенсивность и оценка равны `null` и показываются как N/A.

## Запуск worker

```bash
cd workers/video_archive
export CITYLENS_SERVICE_TOKEN=…          # из backend.env стенда, не хранить в Git
python -m citylens_video --backend https://<стенд> --engine native \
    --engine-binary ../../engine/vision/build/citylens_vision --model <models>/yolox_m_dyn.onnx
```

Для постоянной работы используйте `deploy/final-native/citylens-video-worker.example.service`. Если узел без собранного C++ Engine, задайте `--engine python --models-dir <models>`.

## Импорт готовых материалов

```bash
python -m citylens_video.importer --manifest import.json --media-root /var/lib/citylens/media --dry-run
python -m citylens_video.importer --manifest import.json --media-root /var/lib/citylens/media
```

- Манифест перечисляет только записи, которые разрешено показывать операторам. Формат описан в `citylens_video/importer.py`.
- Видео должно уже лежать в `media/<media_key>/processed.mp4`.
- Если указаны совместимые трек и разметка, статистика считается так же, как для загрузок. Иначе запись получает N/A.
- Инференс не запускается, файлы никуда не копируются. Повторный импорт идемпотентен.

## Развёртывание

- `scripts/deploy.sh` собирает Frontend с `VITE_VIDEO_UPLOAD_PATH=/api/v1/videos/upload`.
- `deploy/rc2-native/nginx.conf` получает отдельные location: загрузка (до 2049 MiB, без буферизации) и маршруты worker (до 8193 MiB).
- `manage.sh install` создаёт каталог `videos` и добавляет `CITYLENS_VIDEO_ROOT` в существующий `backend.env`.
- Миграция `0003_videos.sql` применяется при старте Backend.

## Проверено

Проверка на ноутбуке 11.12.2026 (RTX 5070 Laptop, Windows; `--engine python`; Backend release-сборка; Nginx заменён локальным прокси с той же схемой `/media` и `auth_request`):
- Загрузка через браузер, прогресс, обработка на GPU и автооткрытие карточки с видео и KPI. 15-секундный ролик 1920×1080 обработан за 55 с.
- Видео воспроизводится в браузере.
- Ручная разметка зоны и линии запускает пересчёт без инференса (6 с) и даёт новые итоги.
- Архив сохраняется после перезапуска Backend.
- Файл, который не является видео, отклоняется (422) с понятным сообщением, следов в архиве не остаётся.
- Без worker задача ждёт со статусом «GPU-worker не подключён». После запуска worker она обработана.
- Импорт готового ролика без инференса работает, повторный импорт не создаёт дубликат.
- Тесты: `cargo test` (включая сквозной тест цикла с перезапуском) и `pytest workers/video_archive/tests`.

## Ограничения

- Режим `--engine native` не запускался на ноутбуке: C++ Engine там не собран. Конфигурация повторяет рабочий `render_native_extreme.py`, а формат trace проверен по `engine/vision/runtime.cpp`. Проверка на DriveHack обязательна.
- Mapillary на ноутбуке недоступен (нет torch и модели), поэтому использовался запасной метод по траекториям.
- Калибровка честно возвращает `unavailable`, если треков недостаточно. Тогда метрики и оценка равны N/A.
- Для проверки использовался демо-ролик `frontend/public/demo-media/shibuya.mp4`. Это уже отрендеренный ночной ролик с наложенной разметкой, поэтому детекций на нём мало. Цифры по нему не являются измерением качества.
- Сцены организаторов и Akihabara хранятся на закрытом хранилище DriveHack. Они импортируются только на стенде по манифесту разрешённых записей.
