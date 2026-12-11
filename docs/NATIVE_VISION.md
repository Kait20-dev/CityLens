# Нативный Vision Engine

Основной Engine поддерживает `detector.adapter: "advanced"` с явным
`device: "cpu"` и `camera.tracker: "bytetrack_dt"`. Путь к YOLOX-M или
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
Нативный адаптер пока проверяется на CPU. В окне LIVE пока используются
Python YOLOX-M/ByteTrackDt и CUDA. Mapillary, переключение профилей и
метрическая калибровка LIVE пока недоступны.
