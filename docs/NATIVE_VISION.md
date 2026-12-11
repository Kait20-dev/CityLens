# Нативный Vision Engine

Основной Engine поддерживает `detector.adapter: "advanced"` с явным
`device: "cpu"` или `device: "cuda"` и `camera.tracker: "bytetrack_dt"`. Путь к YOLOX-M или
YOLOX-X задаётся в `detector.model`. Для тайлинга используйте
`inference_view: "tile"` с полигоном ROI. Настройки `tile_size`,
`tile_overlap` и `full_frame_pass` находятся в секции детектора.
Контрольные линии, зоны, Adaptive FPS, OpenCvVisibility и публикацию
аналитики обслуживает основной Engine. ByteTrackDt отдаёт сопоставленные
детекции текущего кадра. Скорость в метрах не рассчитывается.

Сборка и тестирование на Linux

```sh
cmake -S . -B build/native -DCMAKE_BUILD_TYPE=Release -DCITYLENS_BUILD_VISION=ON -DONNXRUNTIME_ROOT=/path/to/ort
cmake --build build/native -j2
ctest --test-dir build/native --output-on-failure
```

Повторный запуск локального окна Rutube через Python LIVE-worker в PowerShell

```powershell
$env:CITYLENS_MODELS_DIR = (Resolve-Path dataset.local/models).Path
dataset.local/venv-gpu/Scripts/python workers/live_stream/run_live.py --config workers/live_stream/configs/rutube-live-01.example.json --no-backend --window
```

Окно требует GUI-сборку OpenCV. Клавиши 1, 2, 4, 5 переключают детекции,
траектории, видимость и исходный кадр. Esc завершает сеанс.
На RTX 4060 с ONNX Runtime 1.22.0 проверен CUDA FP32. Прогрев C++ и Python
выполнил по 258 операций на CUDA. На одинаковых кадрах с YOLOX-M, входом
640, тайлами 640 с перекрытием 25% и полнокадровым проходом совпали 84/84
детекции Сибуи и 58/58 Акихабары при минимальном IoU 0,9999.

В окне LIVE используются Python YOLOX-M/ByteTrackDt и CUDA. Если установлен
локальный Mapillary, три исходных кадра запускают сегментацию в дочернем
процессе. Слои кешируются в каталоге камеры внутри `work_dir` и включаются
клавишей 3. После изменения ракурса нужен новый кеш.

Фоновая калибровка использует реальные треки и перспективные линии на исходных
кадрах. Область оценки задаёт пересечение ручной зоны тротуара с автоматической
маской. Отчёт и сравнение зон сохраняются в каталоге сеанса. HUD показывает
метрики при подтверждённом масштабе. Клавиша T открывает кешированную проекцию
с сеткой 1 м при успешной проверке геометрии.

Нативный Engine прочитал 60 кадров публичного Rutube на RTX 4060. В этом
коротком тесте OpenCV декодировал накопленный HLS буфер быстрее реального
времени, поэтому при ограничении 5 Гц Engine выполнил только один инференс.
Полноценная проверка стабильности нативного LIVE и переключение движка
в окне остаются открытыми.
