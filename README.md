# CityLens

«Больше данных. Меньше затрат. Те же камеры».

CityLens — проект команды колледжа для DriveHack 5.0 Московского транспорта. Цель проекта — оценивать пешеходные и транспортные потоки по видео с существующих городских камер. Каркас включает интерфейсы C++, HTTP-проверку доступности на Rust, страницу React, контракты и синтетический режим. Решения предварительные до получения полного кейса.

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

- [Архитектура и режимы](docs/ARCHITECTURE.md)
- [CityLens Protocol v1](docs/PROTOCOL.md)
- [Ответственность команды](docs/TEAM.md)
- [Дорожная карта](docs/ROADMAP.md)
- [Предварительные решения](docs/DECISIONS.md)


## Демонстрационный интерфейс карты

Интерактивная карта и камеры запускаются без backend: `npm --prefix frontend run dev`. Настройка подложки, модель камер, подключение реальных источников и ограничения описаны в [frontend/README.md](frontend/README.md).
