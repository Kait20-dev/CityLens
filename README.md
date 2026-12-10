# CityLens

«Больше данных. Меньше затрат. Те же камеры».

CityLens — проект команды колледжа для DriveHack 5.0 Московского транспорта. Цель проекта — оценивать пешеходные и транспортные потоки по видео с существующих городских камер. Репозиторий включает Vision Engine на C++, Backend MVP на Rust и SQLite, страницу React, контракты и синтетический режим. Решения предварительные до получения полного кейса.

RC1: [запуск и остановка демонстрации](docs/RC1_RUN.md), [результаты приёмки и ограничения](RELEASE_NOTES.md).

## Быстрый старт

Для локальных проверок нужны C++20, CMake 3.20+, Ninja, Rust с rustfmt и Clippy, Node.js 22 с npm, Python 3.11+ и GNU Make.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r scripts/requirements.txt
npm ci --prefix frontend
make check PYTHON=.venv/bin/python
```

В двух терминалах запустите backend и frontend.

```sh
CITYLENS_MODE=MOCK cargo run --manifest-path backend/Cargo.toml --locked
npm --prefix frontend run dev
```

Backend отвечает на `http://127.0.0.1:8080/health`. На `http://localhost:5173/?mode=mock` frontend показывает синтетическую телеметрию, полученную из backend. Для обычной страницы откройте `http://localhost:5173/`.

Сборка контейнеров описана в [развёртывании](docs/DEPLOYMENT.md), независимые проверки — в [тестировании](docs/TESTING.md). Команда работает в Mos.Hub через Merge Request. [Правила участия](CONTRIBUTING.md)

## Документация

- [Диагностика точности, калибровка и GPU](docs/ACCURACY_RECOVERY.md)
- [Интеграция датасета и пакетный benchmark](docs/DATASET_INTEGRATION.md)
- [Vision Engine, сборка и измерения](docs/VISION_ENGINE.md)
- [Visibility, Adaptive FPS и стресс-тесты](docs/INTELLIGENT_PROCESSING.md)
- [Backend MVP и интеграция](docs/BACKEND_MVP.md)
- [Архитектура и режимы](docs/ARCHITECTURE.md)
- [CityLens Protocol v1](docs/PROTOCOL.md)
- [Ответственность команды](docs/TEAM.md)
- [Дорожная карта](docs/ROADMAP.md)
- [Предварительные решения](docs/DECISIONS.md)

[Аналитические отчёты и интеграция Frontend](docs/REPORTS.md)

## Демонстрационный интерфейс карты

Интерактивная карта и камеры запускаются без backend: `npm --prefix frontend run dev`. Настройка подложки, модель камер, подключение реальных источников и ограничения описаны в [frontend/README.md](frontend/README.md).

[Единая инструкция LOCAL, MOCK и DISTRIBUTED](docs/RUN_COMPLEX.md)
