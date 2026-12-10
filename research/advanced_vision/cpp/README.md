# C++ adapter для CityLens Engine

Эталонная реализация того, что Engine должен делать вокруг ONNX Runtime. Внешних зависимостей, кроме ONNX Runtime, нет; OpenCV не нужен.

| Файл | Что делает | Python-эталон |
| --- | --- | --- |
| `include/citylens/vision_adapter.hpp`, `src/vision_adapter.cpp` | препроцессинг YOLOX из RGB8 (`FrameView`), декод головы, план окон (полный кадр / ROI / тайлы с полосами), NMS, слияние дублей на стыках тайлов | `detectors.py`, `tiling.py`, `boxes.py` |
| `include/citylens/bytetrack_dt.hpp`, `src/bytetrack_dt.cpp` | трекер ByteTrackDt на реальных временных метках, Венгерский алгоритм без сторонних библиотек | `tracker.py` |
| `tools/detect_frame.cpp`, `tools/track_sequence.cpp` | CLI для проверки паритета | `tools/compare_cpp.py`, `tools/compare_cpp_tracker.py` |

## Сборка

```sh
curl -LO https://github.com/microsoft/onnxruntime/releases/download/v1.29.0/onnxruntime-linux-x64-1.29.0.tgz
tar xzf onnxruntime-linux-x64-1.29.0.tgz
cmake -S research/advanced_vision/cpp -B build/vision -G Ninja -DCMAKE_BUILD_TYPE=Release \
      -DONNXRUNTIME_ROOT=$PWD/onnxruntime-linux-x64-1.29.0
ninja -C build/vision          # собирается с -Wall -Wextra -Wpedantic -Wconversion без предупреждений
```

## Проверка паритета с Python

```sh
python research/advanced_vision/tools/compare_cpp.py --bin build/vision/detect_frame \
  --model models/yolox_s_dyn.onnx --image frame.png --tile 640 --full-pass 1
python research/advanced_vision/tools/compare_cpp_tracker.py --bin build/vision/track_sequence \
  --cache cache/tiny_roi__video7.npz
```

Измерено 2026-12-10 (ORT 1.29.0, x86-64):

- детекция, кадр Shibuya 1920×1080, YOLOX-S, тайлы 640 (8 окон) и тайлы 640 + полнокадровый проход (9 окон): 50/50 и 52/52 детекций, IoU = 1,0, |Δscore| ≤ 5·10⁻⁶;
- тайлы 480 с увеличением до 640: 32 из 35 совпадают, 3 расходятся на пороге уверенности. Причина в округлении: OpenCV считает билинейную интерполяцию в 11-битной фиксированной точке, адаптер — в double. Если Engine делает ресайз через `cv::resize`, совпадение точное;
- трекер на двух реальных последовательностях (видео 7: 2250 кадров, 8064 выхода, 354 трека; видео 5: 2250 кадров, 30184 выхода, 634 трека): ноль кадров с расхождением боксов или ID, отображение ID взаимно однозначное. Проверена конфигурация по умолчанию; параметр `max_reach_gap_s` (EXTREME) реализован в обоих местах одинаково, отдельным прогоном паритета не проверялся.

## Как подключить к Engine

1. **Детекция и трекинг → `citylens::Tracker`** (`engine/vision/tracker.hpp`). Реализация `track(FrameView)`:
   - `ImageView{frame.pixels.data(), frame.width, frame.height, frame.row_stride}` — без копирования; RGB→BGR адаптер делает сам;
   - время: `frame.source_time_ms`, если есть, иначе `frame.timestamp`, в секундах. Трекеру нужны неубывающие метки внутри сессии;
   - `run_plan(...)` → `ByteTrackDt::update(...)` → `TrackedObject{track_id = session_prefix + id, object_class = static_cast<ObjectClass>(cls), confidence, bbox нормированный, speed_mps = std::nullopt}`. Порядок классов в `ClassId` совпадает с `ObjectClass`.
2. **Adaptive FPS → `citylens::InferenceScheduler`**. `MotionGate` (`scheduler.py`) — это `decide()`: `run_inference=false`, если в ROI нет движения, нет живых треков и с последнего инференса прошло меньше `max_skip_s`. Режимы `eco / normal / boost` естественно отображаются на профили: `eco` — только ROI (LIVE), `normal` — ROI + грубый полный кадр (LIVE+VIS), `boost` — тайлы (EXTREME).
3. **Статистика.** Контрольные линии и зоны считаются по точке контакта с землёй (низ бокса). Логика в `counting.py` короткая; её стоит портировать вместе с трекером, тесты в `tests/test_core.py` задают поведение.
4. **Сборка.** `engine/` в этой ветке не изменён: по AGENTS.md подключение ONNX Runtime к движку согласуется с владельцем Engine. Технически это `add_subdirectory(research/advanced_vision/cpp)` или перенос двух `.cpp` в `engine/vision/`.

## Что не портировано

- прокси зонтов (`umbrella.py`) — выключен по умолчанию, выгоды не показал;
- DETR-адаптер (D-FINE) — модель не экспортирована, см. `MODELS.md`;
- предобработка (CLAHE и др.) — ни один метод не прошёл проверочную выборку, в профилях выключена.
