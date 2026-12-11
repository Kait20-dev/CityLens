#!/usr/bin/env bash
set -euo pipefail
umask 077
root=${1:-$HOME/citylens-final}
backend=$2
dashboard=$3
live=$4
action=$5
shift 5
die() { echo "CityLens: $*" >&2; exit 1; }
[[ $root =~ ^/[a-zA-Z0-9_./-]+$ && $root != / ]] || die 'Укажите абсолютный DEPLOY_ROOT без пробелов.'
root=$(realpath -m "$root")
[[ $root != / && $root != "$HOME" ]] || die 'Нужен отдельный каталог для CityLens.'
for port in "$backend" "$dashboard"; do
    [[ $port =~ ^[1-9][0-9]{3,4}$ ]] && (( port <= 65535 && port >= 1024 )) || die "Некорректный порт: $port"
done
[[ $backend != "$dashboard" ]] || die 'Нужны два разных порта.'
[[ $live == off || $live == native || $live == python ]] || die 'DEPLOY_LIVE должен быть off, native или python.'
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
export PATH="$PATH:/usr/sbin:/sbin"
set_id=$(printf '%s' "$root" | sha256sum)
name=citylens-final-${set_id:0:12}
services=("$name-backend.service" "$name-nginx.service")
live_unit=$name-live.service
unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
conf=$root/config
db=$root/state/citylens.db
current=$root/current
previous=$root/previous
api=http://127.0.0.1:$backend
site=http://127.0.0.1:$dashboard
mkdir -p "$root"
exec 9>"$root/deploy.lock"
flock -n 9 || die 'Другая операция уже выполняется.'
if [[ -f $conf/ports && $(cat "$conf/ports") != "$backend $dashboard" ]]; then
    die 'Для смены портов используйте отдельный DEPLOY_ROOT.'
fi
health() {
    local response
    systemctl --user is-active --quiet "${services[0]}" &&
        systemctl --user is-active --quiet "${services[1]}" &&
        response=$(curl -fsS --max-time 3 "$api/health") &&
        python3 -c 'import json,sys; sys.exit(json.load(sys.stdin).get("status") != "ok")' <<< "$response" &&
        curl -fsS --max-time 3 "$site/health" >/dev/null &&
        curl -fsS --max-time 3 "$site/" | grep '<div id="root"' >/dev/null
}
backup() {
    [[ -f $db ]] || return 0
    local snapshot
    snapshot=$(mktemp "$root/backups/citylens-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
    if ! python3 - "$db" "$snapshot" <<'PYTHON'
import sqlite3
import sys
from contextlib import closing

with closing(sqlite3.connect(sys.argv[1], timeout=5)) as source, \
     closing(sqlite3.connect(sys.argv[2])) as destination:
    source.backup(destination)
    if destination.execute("PRAGMA quick_check").fetchone() != ("ok",):
        raise SystemExit("Повреждена резервная копия SQLite")
PYTHON
    then
        rm -f -- "$snapshot"
        die 'Проверка резервной копии SQLite завершилась ошибкой.'
    fi
    echo "$snapshot"
}
ports_free() {
    python3 - "$backend" "$dashboard" <<'PYTHON'
import socket
import sys

for port in map(int, sys.argv[1:]):
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError as error:
            sys.exit(f"Порт {port} занят: {error}")
PYTHON
}
stop() {
    systemctl --user stop "$live_unit" "${services[@]}" && ports_free
}
start() {
    [[ -L $current ]] || return 1
    nginx -t -q -c "$conf/nginx.conf" || return 1
    systemctl --user start "${services[@]}" || return 1
    local attempt
    for attempt in {1..20}; do
        if health 2>/dev/null; then
            if [[ $live == off ]]; then
                systemctl --user stop "$live_unit" || return 1
            else
                systemctl --user start "$live_unit" || return 1
            fi
            echo "Dashboard: $site"
            return 0
        fi
        sleep 1
    done
    return 1
}
link_release() {
    ln -sfn -- "$1" "$2.next"
    mv -Tf -- "$2.next" "$2"
}
activate() {
    local target=$1 old=
    [[ -x $target/bin/citylens-backend && -f $target/frontend/dist/index.html ]] ||
        die 'Релиз не содержит Backend или Frontend.'
    configuration "$target"
    if [[ -L $current ]]; then old=$(readlink "$current"); fi
    if [[ $old == "$target" ]] && health; then
        start || die 'Сервисы не запустились.'
        return
    fi
    backup
    stop || die 'Не удалось остановить сервисы этого каталога. Переключение отменено.'
    link_release "$target" "$current"
    if start; then
        if [[ -n $old && $old != "$target" ]]; then link_release "$old" "$previous"; fi
        return
    fi
    stop || die 'Сбой остановки после обновления. Проверьте права systemd в Incus.'
    if [[ -n $old ]]; then
        link_release "$old" "$current"
        configuration "$old"
        start || die 'Предыдущий релиз тоже не запустился. Сохранены база и её копия.'
    else
        rm -f -- "$current"
    fi
    die 'Приёмка запуска не пройдена.'
}
configuration() {
    local tree=$1 unit
    sed -e "s|/opt/citylens/current|$current|g" -e "s|/var/lib/citylens|$root|g" \
        -e "s|127.0.0.1:8080|127.0.0.1:$backend|g" -e "s|127.0.0.1:8081|127.0.0.1:$dashboard|g" \
        "$tree/deploy/rc2-native/nginx.conf" > "$conf/nginx-site.conf"
    cat > "$conf/nginx.conf" <<CONFIG
worker_processes 1;
pid $root/state/nginx.pid;
error_log stderr warn;
events { worker_connections 512; }
http {
    include /etc/nginx/mime.types;
    access_log off;
    client_body_temp_path $root/state/nginx-body;
    proxy_temp_path $root/state/nginx-proxy;
    fastcgi_temp_path $root/state/nginx-fastcgi;
    uwsgi_temp_path $root/state/nginx-uwsgi;
    scgi_temp_path $root/state/nginx-scgi;
    include $conf/nginx-site.conf;
}
CONFIG
    for unit in backend nginx live; do
        {
            printf '[Unit]\nDescription=CityLens %s (%s)\n' "$unit" "$name"
            if [[ $unit != backend ]]; then
                printf 'After=%s-backend.service\nRequires=%s-backend.service\n' "$name" "$name"
            fi
            printf '[Service]\nWorkingDirectory=%s\nEnvironmentFile=%s/backend.env\nUMask=0077\nRestart=on-failure\nRestartSec=5\nTimeoutStopSec=15\n' "$current" "$conf"
            case $unit in
                backend) printf 'ExecStart=%s/bin/citylens-backend\n' "$current" ;;
                nginx) printf 'ExecStart=%s -c %s/nginx.conf -g "daemon off;"\n' "$(command -v nginx)" "$conf" ;;
                live)
                    printf 'ExecStart=/bin/bash %s/deploy/final-native/live.sh %s %s\n' "$current" "$root" "$live"
                    if [[ $live == python ]]; then printf 'Nice=10\nCPUQuota=100%%\n'; fi
                    ;;
            esac
            printf '[Install]\nWantedBy=default.target\n'
        } > "$unit_dir/$name-$unit.service"
    done
    systemctl --user daemon-reload
}
install_instance() {
    local tool
    for tool in curl nginx openssl python3 sha256sum tar flock; do
        command -v "$tool" >/dev/null || die "Не найдена зависимость: $tool."
    done
    systemctl --user show-environment >/dev/null || die 'Недоступен systemd --user.'
    [[ $(df -Pk "$root" | awk 'END {print $4}') -ge 524288 ]] || die 'Нужно минимум 512 МиБ свободного места.'
    mkdir -p "$conf" "$root"/{incoming,releases,backups,state,media,live,models,runtime,imports,videos} "$unit_dir"
    if [[ ! -e $conf/backend.env ]]; then
        {
            printf 'CITYLENS_MODE=LOCAL\nCITYLENS_BIND=127.0.0.1:%s\nCITYLENS_DATABASE_URL=sqlite://%s\n' "$backend" "$db"
            printf 'CITYLENS_MEDIA_ROOT=%s/media\nCITYLENS_REPORT_PROVIDER=deterministic\nCITYLENS_OPERATOR_HTTPS=false\n' "$root"
            printf 'CITYLENS_SERVICE_TOKEN=%s\nCITYLENS_OPERATOR_PASSWORD=%s\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 24)"
        } > "$conf/.backend.env"
        mv -T "$conf/.backend.env" "$conf/backend.env"
    fi
    # Video archive (added later): keep uploads next to the database, outside releases.
    grep -q '^CITYLENS_VIDEO_ROOT=' "$conf/backend.env" ||
        printf 'CITYLENS_VIDEO_ROOT=%s/videos\n' "$root" >> "$conf/backend.env"
    printf '%s %s\n' "$backend" "$dashboard" > "$conf/ports"
}
unpack() {
    local payload=$root/incoming/$1-$2.tar
    [[ $2 =~ ^[a-f0-9]{64}$ ]] || die 'Некорректный SHA-256.'
    printf '%s  %s\n' "$2" "$payload" | sha256sum -c --status || die 'Контрольная сумма не совпала.'
    tar --no-same-owner --no-same-permissions -xf "$payload" -C "$3"
}
release_path() {
    [[ $1 =~ ^[a-f0-9]{40}$ ]] || die 'Некорректный идентификатор релиза.'
    target=$root/releases/$1
}
case $action in
    install) install_instance ;;
    release-exists) release_path "$1"; [[ -x $target/bin/citylens-backend ]] ;;
    activate) release_path "$1"; activate "$target" ;;
    release)
        release_path "$2"
        if [[ ! -d $target ]]; then
            stage=$(mktemp -d "$root/releases/.stage.XXXXXXXX")
            trap 'rm -rf -- "$stage"' EXIT
            unpack release "$1" "$stage"
            mv -T "$stage" "$target"
        fi
        activate "$target"
        rm -f -- "$root/incoming/release-$1.tar"
        ;;
    start) configuration "$current"; start || die 'Сервисы не запустились.' ;;
    stop) stop ;;
    restart) stop && configuration "$current" && start || die 'Сервисы не перезапустились.' ;;
    status)
        echo "Релиз: $(readlink "$current" || echo отсутствует)"
        systemctl --user --no-pager status "${services[@]}" "$live_unit" || true
        df -h "$root"
        free -m
        if command -v nvidia-smi >/dev/null; then nvidia-smi --query-gpu=name,memory.total,memory.used --format=csv; fi
        ;;
    logs) journalctl --user --no-pager -n 80 -u "${services[0]}" -u "${services[1]}" -u "$live_unit" ;;
    health) health || die 'Проверка Backend/Nginx не пройдена.'; echo "Backend и Dashboard доступны: $site" ;;
    backup) backup ;;
    rollback) [[ -L $previous ]] || die 'Предыдущий релиз отсутствует.'; activate "$(readlink "$previous")" ;;
    import-data)
        health || die 'Перед импортом запустите комплекс.'
        stage=$(mktemp -d "$root/imports/.stage.XXXXXXXX")
        trap 'rm -rf -- "$stage"' EXIT
        unpack import-data "$1" "$stage"
        set -a
        source "$conf/backend.env"
        set +a
        python3 "$current/deploy/final-native/import_data.py" "$stage" "$root" "$api"
        rm -f -- "$root/incoming/import-data-$1.tar"
        ;;
    *) die "Неизвестная команда: $action" ;;
esac
