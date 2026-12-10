# Развёртывание

Целевой сервер для backend и frontend — Linux, 1 vCPU, 2 ГБ RAM, 20 ГБ SSD. Инференс может выполняться на отдельном устройстве. Для сборки образов можно использовать машину разработки или отдельный runner.

```sh
docker compose --env-file .env.example config
CITYLENS_MODE=MOCK docker compose up --build
```

В LOCAL и DISTRIBUTED задайте `CITYLENS_SERVICE_TOKEN`. SQLite хранится в томе `citylens-data`, а MOCK использует отдельную базу в памяти. Настройка узлов приведена в [Backend MVP](BACKEND_MVP.md).

Порты привязаны к loopback. Backend доступен на `127.0.0.1:8080`, frontend — на `127.0.0.1:5173`. В MOCK откройте `http://127.0.0.1:5173/?mode=mock`. `BACKEND_PORT` и `FRONTEND_PORT` меняют опубликованные порты. Локальный `.env` при необходимости создаётся из `.env.example`. Compose читает его для подстановки переменных. Для запуска через Cargo переменные передаются через окружение.

Пайплайн Mos.Hub в `.gitlab-ci.yml` рассчитан на runner с контейнерным executor и доступом к пакетным реестрам. Четыре задания запускают проверки C++, Rust, TypeScript и контрактов. Пайплайн не содержит этапа развёртывания. Настройка runner и защиты веток выполняется владельцем проекта в Mos.Hub.
