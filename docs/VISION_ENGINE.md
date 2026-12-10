# Vision Engine MVP

`citylens_vision` читает MP4, выполняет инференс YOLOX-Tiny, связывает детекции между кадрами и рассчитывает occupancy и пересечения. Одна сессия ONNX Runtime обслуживает камеры процесса. Декодирование и трекинг независимы для каждой камеры, вызовы ONNX `Run` сериализуются. ID трека действует только внутри камеры и сессии.

## Модель и зависимости

Используется официальный экспорт YOLOX-Tiny 416×416 из релиза Megvii YOLOX 0.1.1rc0, обученный на COCO. Лицензия YOLOX и опубликованного экспорта — Apache-2.0. SHA-256 проверенных весов `427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7`. [Релиз и формат экспорта](https://github.com/Megvii-BaseDetection/YOLOX/blob/main/demo/ONNXRuntime/README.md), [лицензия YOLOX](https://github.com/Megvii-BaseDetection/YOLOX/blob/main/LICENSE), [карточка весов](https://huggingface.co/inference4j/yolox-tiny)

Детектор использует BGR float32 и letterbox с заполнением 114. Для сырого выхода `[1, 3549, 85]` при входе 416×416 декодирует сетки stride 8, 16 и 32, умножает objectness на confidence класса и применяет NMS отдельно по классам. Координаты возвращаются относительно исходного кадра. Поддержаны классы `person`, `car`, `bus`, `truck`, `bicycle`, `motorcycle`. Размер входа, confidence и NMS заданы конфигурацией. Вход и выход проверяются при загрузке модели.

Проверенная сборка использует OpenCV 4.6 с FFmpeg, ONNX Runtime 1.22.0, libcurl 7.88 и nlohmann/json 3.11. OpenCV 4.5+ распространяется по Apache-2.0, ONNX Runtime и nlohmann/json по MIT, libcurl по curl license. Лицензия FFmpeg зависит от конкретной сборки и кодеков. [OpenCV](https://opencv.org/license/), [ONNX Runtime](https://github.com/microsoft/onnxruntime/blob/v1.22.0/LICENSE), [libcurl](https://curl.se/docs/copyright.html), [nlohmann/json](https://github.com/nlohmann/json/blob/v3.11.2/LICENSE.MIT), [FFmpeg](https://ffmpeg.org/legal.html)

## Сборка и запуск

Нужны C++20, CMake, Ninja, pkg-config и SDK ONNX Runtime для целевой платформы. На Debian зависимости для сборки можно установить из пакетов `build-essential cmake ninja-build pkg-config libopencv-dev libcurl4-openssl-dev nlohmann-json3-dev`. Веса загружаются отдельно. CMake по умолчанию собирает только тесты без OpenCV и SDK.

```sh
curl -fL -o yolox_tiny.onnx \
  https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_tiny.onnx
printf '%s\n' '427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7  yolox_tiny.onnx' | sha256sum -c -

cmake -S . -B build/vision -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DCITYLENS_BUILD_VISION=ON -DONNXRUNTIME_ROOT=/path/to/onnxruntime-sdk
cmake --build build/vision
ctest --test-dir build/vision --output-on-failure
cp engine/vision/camera.example.json vision.local.json
# Задайте путь к MP4 в vision.local.json.
./build/vision/engine/citylens_vision vision.local.json
```

[Пример конфигурации](../engine/vision/camera.example.json) задаёт тестовый полигон и контрольную линию. Пути разрешаются относительно рабочего каталога. Параметр `realtime: true` воспроизводит локальный архив с исходным темпом. В ускоренном режиме scheduler использует шкалу времени записи. Если известен UTC-старт записи, укажите `recording_start_unix_ms`. Иначе отсчёт UTC начинается при открытии файла, а `source_time_ms` сохраняет позицию внутри записи. Для сетевых источников `source_time_ms` равен `null`, timestamp отражает время приёма движком. `debug_output` задаёт путь к новому MP4 с наложениями. Пустое значение отключает отрисовку и запись.

Параметр `device` принимает `auto`, `cpu`, `cuda` и `coreml`. `auto` проверяет доступные GPU-провайдеры, затем выбирает CPU по правилам `fallback_cpu`. Явно запрошенный недоступный провайдер вызывает предупреждение перед fallback. При `fallback_cpu: false` для явного GPU запуск завершается ошибкой. Для CUDA нужен GPU-вариант SDK и совместимые библиотеки CUDA/cuDNN, для CoreML — SDK со включённым провайдером. В телеметрии отражается активный EP сессии. ONNX Runtime может разместить отдельные операции на CPU. [CUDA EP](https://onnxruntime.ai/docs/execution-providers/CUDA-ExecutionProvider.html), [CoreML EP](https://onnxruntime.ai/docs/execution-providers/CoreML-ExecutionProvider.html)

## Подключение Backend

Запустите Backend MVP в LOCAL или DISTRIBUTED. Для нового узла зарегистрируйте `worker_id`, создайте камеру с этим назначением и сохраните зоны. Пример команд использует первый элемент `cameras` и уже заданный сервисный токен.

```sh
export CITYLENS_BACKEND_URL=http://127.0.0.1:8080
send() {
  path="$1"
  method="${2:-POST}"
  curl -fsS -X "$method" "$CITYLENS_BACKEND_URL/api/v1/$path" \
    -H "Authorization: Bearer $CITYLENS_SERVICE_TOKEN" \
    -H 'Content-Type: application/json' --data-binary @-
}
jq '{worker_id:.worker.id,execution_provider:"CPU",inference_fps:null}' vision.local.json |
  send workers
jq '.worker.id as $worker | .cameras[0] |
  {id,name:.id,source,target_fps,enabled:true,adaptive_fps:false,location:null,worker_id:$worker}' vision.local.json |
  send cameras
camera_id=$(jq -r '.cameras[0].id' vision.local.json)
jq '.cameras[0] | .id as $camera | .zones |
  map(. + {name:.id,camera_id:$camera,enabled:true})' vision.local.json |
  send "cameras/$camera_id/zones" PUT
./build/vision/engine/citylens_vision vision.local.json
```

Без `CITYLENS_BACKEND_URL` или `worker.backend_url` движок работает локально. При наличии Backend движок регистрирует узел, проверяет назначение и включённость камер через приватный config endpoint. Если список зон камеры пуст, он берёт зоны из Backend. События, occupancy и телеметрия отправляются по REST. Heartbeat идёт независимо от очереди. При её заполнении обработчики ждут освобождения места. Сетевые ошибки, HTTP 408, 429 и 5xx повторяются с задержкой, до пяти попыток с неизменным телом запроса. При постоянном сбое процесс сообщает о неполучивших подтверждение сообщениях и завершает запуск с ошибкой. Очередь в памяти, поэтому перезапуск процесса не восстанавливает её.

Для нескольких камер добавьте элементы `cameras` и зарегистрируйте их в Backend. Для запуска на разных серверах задайте каждому процессу свой стабильный `worker.id` и назначьте ему камеры. Параметры камеры и выбор устройства хранятся на стороне Engine. Backend получает только JSON. Чтобы Backend вычислял интенсивность потока для полигона, у его записи Geometry должны быть указаны связанные `counting_zone_ids`. Подробности и маршруты есть в [Backend MVP](BACKEND_MVP.md).

## Подключение модулей Engine

- **Geometry.** `Hooks::geometry` получает `FrameView` и треки с классом, confidence, bbox и траекторией до 32 точек. Для положения на земле используется нижний центр bbox. Кадр можно скопировать в колбэке для дальнейшего анализа. `Hooks::zones` может вернуть новый набор полигонов и линий. При обновлении закрывается предыдущее окно наблюдения и сбрасывается состояние пересечений. Метрические значения поступают из Geometry и остаются `null` в её отсутствие.
- **Visibility.** Включите встроенный анализ через `analyze_visibility` или передайте экземпляр `VisibilityAnalyzer` на камеру через `Hooks::visibility`. Пересечение проблемного полигона с ROI делает occupancy недоступным. Если маска пересекает контрольную линию, состояние линии сбрасывается до восстановления наблюдения. При `blind`, `offline` или `unknown` по умолчанию count равен `null`. Пример включает `allow_unknown_visibility` для тестового ROI, поэтому эти наблюдения помечаются `degraded`.
- **Adaptive FPS.** Через `Hooks::scheduler` передайте свой `InferenceScheduler`. Декодирование отделено от отбора кадров, а трекер использует время обработанных кадров. CLI по умолчанию использует FIXED. Встроенный [Adaptive FPS](INTELLIGENT_PROCESSING.md) включается конфигурацией камеры. Скачок между детекциями свыше допустимого окна не засчитывается как непрерывное наблюдение. `dropped_frames` отражает кадры, пропущенные scheduler.

Трекер использует IoU, расстояние и модель постоянной скорости. Низкая уверенность допустима при продолжении существующего трека. История и число активных треков ограничены. Occupancy — снимок числа видимых людей в полигоне, без суммирования по кадрам. Пересечение засчитывается, когда подтверждённые точки меняют сторону конечного отрезка за пределами полосы гистерезиса. Направление задаётся порядком точек линии. Event timestamp интерполируется между опорными точками.

## Проверка и измерения

Датасет организаторов не был доступен в рабочем пространстве. Для проверки использован [публичный пример OpenCV vtest.avi](https://github.com/opencv/opencv/blob/4.12.0/samples/data/vtest.avi). Исходник — AVI с MSMPEG4v3, 768×576, 10 FPS, 795 кадров, 79,5 с. Это общий наклонный ракурс пешеходных дорожек. Разметки для расчёта ошибки не было. 25-секундный фрагмент преобразован в H.264 MP4. Отдельный чёрный MP4 служил синтетической проверкой пустого кадра.

| Прогон | Результат |
| --- | --- |
| CMake Release и CTest | 2 из 2. Проверены интерфейсы, восстановление ID после короткого пропуска, независимость трекеров, ROI, оба направления, гистерезис, маска и различие между нулём и отсутствием наблюдения |
| Один MP4, CPU, без записи видео и HTTP | 250 из 250 кадров, максимум 8 человек одновременно, 3 пересечения forward и 2 backward |
| Два источника и Rust Backend | Два независимых session ID. Обработано 160 и 80 кадров из 160 на входе каждой камеры при target 10 и 5 FPS. SQLite сохранила по два события на камеру, occupancy и телеметрию |
| Сбой после принятия события | Тестовый HTTP-прокси вернул 503 после записи события. Повтор содержал идентичное тело и тот же `event_id`. В SQLite осталась одна запись с этим ID |
| Пустой кадр, выбор EP и отладка | 10 чёрных кадров без детекций и пересечений. Явный CUDA с fallback перешёл на CPU с предупреждением. Без fallback запуск завершился ошибкой. Во втором потоке записан MP4 с наложениями |

Одиночный прогон на Intel Core Ultra 5 125H, ONNX Runtime CPU, 2 intra-op потока, без debug и Backend. Source FPS **10**, скорость обработки **14,88 кадра/с**, средний ONNX Run **65,11 мс**, стена **16,80 с**. CPU процесса **11,40%** от суммарной мощности 18 логических CPU, RSS на выходе **197,1 МиБ**. RSS — снимок, а не пиковое потребление. GPU-метрики и ошибка против ручной разметки отсутствуют. В многокамерном режиме `processing_latency_ms` включает ожидание общего ONNX Run. Отладочное видео записывается для кадров с инференсом, поэтому является диагностическим просмотром.

RTSP и HTTP/HLS используют OpenCV/FFmpeg с ограниченными тайм-аутами и попытками переподключения. Сетевые источники, GPU-инференс и оценка качества на данных организаторов требуют проверки на целевом окружении. Для тесных перекрытий жадная ассоциация может менять ID. Хранение очереди на диске и автоматическая метрическая калибровка остаются за пределами MVP.
