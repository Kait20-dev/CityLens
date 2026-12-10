# Проверки

| Модуль | Команда | Что проверяется |
| --- | --- | --- |
| Engine | `make check-engine` | C++20, Ninja и CTest, компиляция заголовков и абстрактность интерфейсов |
| Backend | `make check-backend` | rustfmt, Clippy, SQLite WAL и миграции, HTTP API, конкурирующий ingest, аналитика, heartbeat и изоляция MOCK |
| Frontend | `npm ci --prefix frontend`, затем `make check-frontend` | ESLint, TypeScript, сборка Vite |
| Контракты | `make check-contracts PYTHON=.venv/bin/python` | Draft 2020-12, UTC-формат, пары схем и примеров, ссылки между сущностями и структура OpenAPI |

Для проверки контрактов установите зависимости через `.venv/bin/python -m pip install -r scripts/requirements.txt`. Синтетический набор используется без файлов видео, камер и сервисных токенов. Клиентскую интеграцию можно проверять через экран MOCK, backend — через тесты маршрутизатора, C++ интерфейсы — отдельно через CTest. Сейчас измерения качества моделей и производительности не выполняются.
