# CityLens RC1: единая инструкция демонстрации

Ветка `release/rc1`. Все адреса ниже доступны только на локальной машине. Основной интерфейс работает в **API-режиме LOCAL**, Coverage показывает отдельно обозначенный **синтетический район**. Подмена реальных камер демо-данными не выполняется.

## Подготовка один раз, с доступом к зависимостям

Нужны Docker Engine + Compose v2, Python 3.11+, Rust stable, Node.js 22 для сборки/проверок. Нужен доступ пользователя к Docker; скрипт использует `sg docker`. Для браузерной приёмки нужны Chromium, ChromeDriver и Selenium (проверено 4.31.1). Для C++ — зависимости и SDK ONNX Runtime из [VISION_ENGINE.md](VISION_ENGINE.md). CUDA не нужна.

```sh
git clone https://github.com/Kait20-dev/CityLens.git
cd CityLens
git checkout release/rc1
cargo build --release --locked --manifest-path libs/citylens-coverage/Cargo.toml
./libs/citylens-coverage/target/release/citylens-coverage export libs/citylens-coverage/demo/data
# C++ собирается по VISION_ENGINE.md в build/intelligent.
docker compose -p citylens-rc1 -f compose.yaml -f compose.rc1.yaml build
```

Coverage уже включён в Frontend как готовые проверенные экспорты коммита `165a344`. Его повторная генерация нужна для резервного standalone-стенда, а не для загрузки страницы.

Для приватной подготовки нужны существующие локальные материалы организаторов: `dataset.local/manifest.json`, `accuracy/debug-plan.json`, masks, обработанные MP4, проверенные payload сцены 2 из Calibration Data Recovery и сцены 7 из Geometry Final. Скрипт откажется работать при отсутствии файлов; закрытые записи из Git не загружаются. Для первого запуска на другой машине используйте переданный закрытым способом **подготовленный RC1 bundle**, а не вымышленные замены этих материалов.

На подготовленной рабочей машине:

```sh
python3 scripts/release/rc1.py prepare \
  --model /absolute/path/to/yolox_tiny.onnx \
  --sdk /absolute/path/to/onnxruntime-linux-x64-1.22.0
python3 scripts/release/rc1.py check
```

`prepare` копирует модель, бинарники C++ и Coverage, runtime-библиотеки SDK, резервный Coverage demo с данными, геометрию, маски и диагностические материалы в `dataset.local/rc1/`. Из организаторских записей извлекаются **два 12-секундных фрагмента**: сцена 2 с позиции 620 с и сцена 7 с начала. Сначала переиспользуются существующие обработанные видео; `replay` создаёт новые короткие MP4 через настоящий Engine. Перекодирование двух архивов выполняется один раз на прогон, постоянных кодировщиков на камеру нет.

Требуются четыре уже подготовленных Docker-образа:

- `citylens-rc1-backend:local`;
- `citylens-rc1-frontend:local`;
- `citylens-vision-toolchain:latest` — CPU runtime с OpenCV и библиотеками;
- `citylens-intelligent-stress:latest` — существующий образ с FFmpeg.

Последние два образа — локальные инструменты команды, они не скачиваются автоматически с публичного registry. Для переноса сохраните их вместе с двумя образами приложения:

```sh
docker save -o dataset.local/rc1/docker-images.tar \
  citylens-rc1-backend:local citylens-rc1-frontend:local \
  citylens-vision-toolchain:latest citylens-intelligent-stress:latest
```

Архив четырёх образов уже создан на этой машине: около **1,8 GiB**. `offline-inventory.json` содержит ID образов и SHA-256 локальных материалов; provenance экспорта Coverage проверяется отдельно. Архив, модели, частные конфигурации, видеозаписи и отчёты остаются вне Git.

## Запуск без интернета

На машине с подготовленными образами и bundle:

```sh
# Только при переносе: восстановить образы из приватного архива.
docker load -i dataset.local/rc1/docker-images.tar
python3 scripts/release/rc1.py check
python3 scripts/release/rc1.py start
python3 scripts/release/rc1.py replay
python3 scripts/release/rc1.py report
```

`start` использует `--no-build --pull never`, запускает Backend/Frontend и резервный Rust Coverage server. Во время обычного запуска Cargo/npm/download не вызываются. Модель и SDK для runtime берутся из bundle, `/tmp` после подготовки больше не нужен. Релиз проверен на Linux x86_64; перенос бинарников на другую архитектуру требует предварительной сборки.

Адреса:

| Назначение | Адрес |
|---|---|
| LOCAL Frontend | http://127.0.0.1:15173 |
| Coverage в основном Frontend | http://127.0.0.1:15173/?page=coverage |
| Backend health | http://127.0.0.1:18080/health |
| Резервный standalone Coverage | http://127.0.0.1:18765 |

Только первые две камеры с архивами — `drivehack-02` и `drivehack-07` — обрабатываются в коротком демонстрационном запуске. Все 10 камер зарегистрированы, но отсутствие наблюдений остальных восьми не заполняется нулями или синтетикой. Метрические значения для остальных сцен — null. Архивный worker заканчивает работу после фрагментов; это не подключение к LIVE-камере. Его тайм-аут в демонстрационной конфигурации — 3600 с, поэтому статус «онлайн» не доказывает непрерывный живой поток. В имени источника указано `archive`.

Время архивных наблюдений переносится на текущую демонстрационную UTC-шкалу; `source_time_ms` относится к подготовленному фрагменту. Исходные календарные подписи на видео не переименовываются. `replay` — новый показ фрагмента, а не накопление новых уникальных людей. Повторять его без необходимости не нужно. Каждый прогон сохраняет отдельные raw MP4; прежние результаты не удаляются. Неизменившаяся геометрия повторно не версионируется; при реальном изменении создаётся следующая версия.

Отчёт использует интервал не короче минуты, включающий наблюдения коротких фрагментов; ненаблюдавшееся время не считается наблюдением. Provider `deterministic`, Ollama и внешняя LLM не требуются.

## Авторизация и сценарий показа

Пароль оператора и сервисный токен генерируются локально в `dataset.local/rc1/env.local` с правами 0600. Откройте файл локально и скопируйте только `CITYLENS_OPERATOR_PASSWORD` для входа во вкладке **Отчёты**. Не передавайте сервисный токен браузеру. Каталог bundle — приватный, 0700. При переносе материалов обновите секреты перед совместным использованием. Публичный доступ этой конфигурацией не предусмотрен.

1. Откройте LOCAL Frontend. Проверьте «API подключён». Отсутствие координат у организаторских камер ожидаемо: реальные geo_polygon не придумывались.
2. В **Отчёты** войдите с паролем оператора. Нажмите **Сформировать**, дождитесь готовности и покажите JSON/CSV/Markdown/HTML экспорт.
3. В **Камеры** выберите сцену 7. Штатный компонент воспроизводит обработанный архив/HLS. Кнопка play может потребоваться браузеру. Сцена 2 имеет только частичную длину; плотность без площади должна оставаться неизвестной.
4. Покажите `dataset.local/rc1/materials/scene-07-grid-1m.jpg`: экспериментальная сетка контрольного участка. Затем `visibility-glare.jpg`, `visibility-blur.jpg`, `visibility-occlusion.jpg`. Это **контролируемые искажения**, не измерения реального отказа камеры.
5. Покажите [таблицу Adaptive FPS](RC1_ADAPTIVE_RESULTS.csv) и локальный `materials/adaptive-fps.json`. На пустой синтетической сцене — ECO, на загруженных — BOOST. Экономия не гарантирована: на сцене 7 Adaptive сделал 179 вызовов против Fixed 120.
6. Откройте **Карта покрытия**. Постоянная маркировка MOCK означает вымышленный район. Доступны 47 камер, исходное состояние и подготовленные сценарии отключения, засветки, группового отказа и неполных сведений. Страница читает готовые Rust-экспорты, а не генерирует измерения реальных камер.
7. При проблеме основной страницы используйте standalone на 18765. Его исходники и vendor MapLibre сохранены без удаления; runtime-копия находится в `dataset.local/rc1/runtime/coverage-demo/`.

Резервный статический просмотр при недоступном Rust server:

```sh
# Сначала остановить Rust server через общий stop, чтобы освободить порт.
python3 -m http.server 18765 --bind 127.0.0.1 \
  --directory dataset.local/rc1/runtime/coverage-demo
```

Статический режим читает рассчитанные документы, живые кнопки пересчёта могут быть недоступны. Открывать MapLibre через `file://` не нужно.

## Остановка и повторный запуск

```sh
python3 scripts/release/rc1.py status
python3 scripts/release/rc1.py stop
# Позже: только start, если достаточно сохранённых результатов.
python3 scripts/release/rc1.py start
```

`stop` останавливает standalone и выполняет Compose down **без удаления тома**. Камеры, наблюдения, геометрия и сохранённые отчёты остаются в `citylens-rc1_citylens-data`. Материалы MP4/HLS сохраняются в `media.local/drivehack-02` и `drivehack-07`. После рестарта оператор входит заново: сессии намеренно не сохраняются.

Не используйте `down -v` для основного проекта, если нужны результаты демонстрации. Проверочный MOCK запускается отдельным проектом и томом, не в LOCAL-хранилище.

## Воспроизведение приёмки

```sh
cargo test --locked --manifest-path backend/Cargo.toml
cargo clippy --locked --manifest-path backend/Cargo.toml --all-targets -- -D warnings
cargo test --locked --manifest-path libs/citylens-coverage/Cargo.toml
cargo clippy --locked --manifest-path libs/citylens-coverage/Cargo.toml --all-targets -- -D warnings
npm --prefix frontend run lint
npm --prefix frontend run typecheck
npm --prefix frontend test
VITE_DATA_MODE=api VITE_OFFLINE_MAP=true npm --prefix frontend run build
ctest --test-dir build/intelligent --output-on-failure
.venv/bin/python -m pytest research/recovery/test_area.py \
  research/recovery/test_selection.py research/recovery/test_support_screen.py \
  research/calibration/tests -q
.venv/bin/python scripts/validate_contracts.py
python3 scripts/release/acceptance.py
```

Последний скрипт требует установленного системного Selenium/Chromium/ChromeDriver, подготовленного `replay` и `report`. Он проверяет API, **реальные компоненты** ReportsPanel/ProcessedVideo, отсутствие внешних ресурсов Coverage, standalone и рестарт. На время теста MP4 он временно скрывает HLS-плейлист, ждёт TTL Dashboard и восстанавливает его в finally. Не запускать одновременно с показом материалов аудитории.

Журналы и screenshots — `dataset.local/rc1/logs/`, отчёт — `materials/report.json`. Старые auth/MOCK regression-проверки описаны в [INTEGRATION_ACCEPTANCE.md](INTEGRATION_ACCEPTANCE.md); результаты RC1 — в [RELEASE_NOTES.md](../RELEASE_NOTES.md).
