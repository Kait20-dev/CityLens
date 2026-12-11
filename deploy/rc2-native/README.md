# RC2: нативное развёртывание без Docker

Цель: Ubuntu 24.04.5 в Incus/LXC с доступной RTX 4060. Все команды на сервере
выполняются из копии `release/rc2`; `release/rc1` не изменяется. Примеры ниже
не содержат токенов. Конфигурация Nginx слушает только `127.0.0.1:8081`:
для демонстрации используйте SSH-туннель или отдельно настроенный HTTPS proxy.

## Сборка вне сервера

На Linux x86_64 с совместимой glibc:

```bash
cargo test --manifest-path backend/Cargo.toml --locked
CARGO_BUILD_JOBS=2 cargo build --release --manifest-path backend/Cargo.toml --locked
npm ci --prefix frontend
npm --prefix frontend test
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

В релиз перенесите `target/release/citylens-backend` в `bin/`,
`frontend/dist/`, `backend/`, `contracts/`, `research/advanced_vision/`
и `workers/live_stream/`. Rust Backend должен собираться на Linux; Windows
MSVC-бинарник на Ubuntu не работает. Если отдельного Linux builder нет,
соберите на сервере с `CARGO_BUILD_JOBS=1` и низким приоритетом процесса.

## Установка

```bash
sudo apt update
sudo apt install -y nginx python3-venv ffmpeg
sudo useradd --system --home /var/lib/citylens --shell /usr/sbin/nologin citylens
sudo install -d -o citylens -g citylens -m 750 /var/lib/citylens/{state,media,live,models}
sudo install -d -o root -g citylens -m 750 /etc/citylens
sudo install -d -o root -g root -m 755 /opt/citylens/current
```

На проверенном Incus контейнере `nginx` установился, но его штатный postinstall
не смог перезапустить службу на порту 80 из-за `Permission denied` при отправке
сигналов процессам. Пакет был доведён до состояния `configured` с временной
локальной политикой `policy-rc.d` (запрет автозапуска на время
`dpkg --configure -a`); затем временный файл удалён. Нативный CityLens Nginx
использует собственную службу на loopback порту 8081 и не зависит от порта 80.

Скопируйте релиз в `/opt/citylens/current`, frontend build в
`frontend/dist`, а Linux бинарник в `bin/`; каталоги кода доступны для чтения
`citylens`, но недоступны на запись. Веса YOLOX разместите в
`/var/lib/citylens/models` и проверьте SHA-256 по
`research/advanced_vision/models.sha256`. LIVE-профилю нужен
`yolox_m_dyn.onnx`. Создайте `venv` в `/opt/citylens/current/venv` на этапе
подготовки релиза или отдельно на сервере:

```bash
python3 -m venv /opt/citylens/current/venv
/opt/citylens/current/venv/bin/pip install -r workers/live_stream/requirements.txt
```

Установите `backend.env` и `live.env` в `/etc/citylens` с режимом `640`,
владелец `root`, группа `citylens`. В обоих задайте одинаковый случайный
`CITYLENS_SERVICE_TOKEN`. Не коммитьте эти файлы и токен. Пример обязательных
переменных для `backend.env`:

```ini
CITYLENS_MODE=LOCAL
CITYLENS_BIND=127.0.0.1:8080
CITYLENS_DATABASE_URL=sqlite:///var/lib/citylens/state/citylens.db
CITYLENS_MEDIA_ROOT=/var/lib/citylens/media
CITYLENS_REPORT_PROVIDER=deterministic
CITYLENS_SERVICE_TOKEN=<секрет>
CITYLENS_OPERATOR_PASSWORD=<отдельный_пароль_не_короче_16_символов>
CITYLENS_OPERATOR_HTTPS=false
```

Для `live.env`: `CITYLENS_SERVICE_TOKEN=<тот_же_секрет>` и
`CITYLENS_MODELS_DIR=/var/lib/citylens/models`. Скопируйте `live.example.json`
в `/etc/citylens/live.json` и проверьте публичный источник и геометрию сцены.
Разметка в примере приблизительная, не метрическая. Локальный Nginx запускается
от имени `citylens`; ему достаточно права чтения на каталог `media`. Штатная
служба пакета Nginx не используется: в Incus контейнере её управление через
systemd может быть ограничено политикой контейнера.

```bash
sudo install -m 644 deploy/rc2-native/citylens-backend.service /etc/systemd/system/
sudo install -m 644 deploy/rc2-native/citylens-live.service /etc/systemd/system/
sudo install -m 644 deploy/rc2-native/citylens-nginx.service /etc/systemd/system/
sudo install -m 644 deploy/rc2-native/nginx.conf /etc/citylens/nginx-site.conf
sudo install -m 644 deploy/rc2-native/nginx-wrapper.conf /etc/citylens/nginx-wrapper.conf
sudo nginx -t -c /etc/citylens/nginx-wrapper.conf
sudo systemctl daemon-reload
sudo systemctl enable --now citylens-backend citylens-nginx
sudo systemctl enable --now citylens-live
```

## Проверка, остановка, обновление

```bash
nvidia-smi
curl -fsS http://127.0.0.1:8080/health
curl -fsS http://127.0.0.1:8081/health
curl -fsS http://127.0.0.1:8080/api/v1/workers
sudo systemctl status citylens-backend citylens-live citylens-nginx
sudo journalctl -u citylens-live -n 100 --no-pager
sudo systemctl stop citylens-live citylens-backend
```

Проверьте `/api/v1/cameras/<id>/media`, авторизацию оператора, HLS `index.m3u8`
и архивный `processed.mp4` через Nginx с действующей сессией. После тестовой
записи перезапустите Backend и убедитесь, что камеры, события и occupancy
сохранились в SQLite. При обновлении сначала остановите LIVE-worker, затем
Backend; сохраните копию SQLite через `sqlite3 ... '.backup ...'`, замените
только код и бинарник, запустите Backend, проверьте `/health`, затем LIVE-worker.
Логи доступны через `journalctl`, outbox событий находится в
`/var/lib/citylens/live/event-outbox.sqlite3` и не удаляется при обновлении.

Известное ограничение: операторские сессии хранятся в памяти Backend и после
его перезапуска требуют нового входа. Пример Nginx не включает TLS и потому
слушает только loopback. Успешная загрузка CUDA/TensorRT провайдера сама по
себе не считается подтверждением исполнения: worker проверяет профиль
фактически выполненных операций при прогреве.
