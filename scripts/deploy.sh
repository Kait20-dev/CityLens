#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "${BASH_SOURCE[0]}")/.."
repo=$PWD
env_file=${CITYLENS_DEPLOY_ENV:-deploy.local.env}
[[ ! -f $env_file ]] || source "$env_file"
host=${DEPLOY_HOST:-}
while [[ ${1:-} == --* ]]; do
    case $1 in
        --host) host=${2:?Укажите SSH-адрес}; shift 2 ;;
        --local) host=; shift ;;
        *) echo "Неизвестный параметр: $1" >&2; exit 2 ;;
    esac
done
action=${1:-help}
case $action in
    install|deploy|update|start|stop|restart|status|logs|health|backup|rollback|import-data) ;;
    *) echo 'deploy.sh [--host HOST | --local] {install|deploy|update|start|stop|restart|status|logs|health|backup|rollback|import-data}'; exit 2 ;;
esac
remote() {
    local command
    printf -v command '%q ' "$@"
    local options=(-o BatchMode=yes -o ConnectTimeout=8)
    if [[ -n ${DEPLOY_SSH_SOCKET:-} ]]; then options+=(-S "$DEPLOY_SSH_SOCKET"); fi
    if [[ -n ${DEPLOY_SSH_CONFIG:-} ]]; then
        (cd "$(dirname "$DEPLOY_SSH_CONFIG")" && ssh -F "./$(basename "$DEPLOY_SSH_CONFIG")" "${options[@]}" -- "$host" "$command")
    else
        ssh "${options[@]}" -- "$host" "$command"
    fi
}
run() {
    local args=(bash -s -- "${DEPLOY_ROOT:-}" "${DEPLOY_BACKEND_PORT:-18880}"
        "${DEPLOY_DASHBOARD_PORT:-18881}" "${DEPLOY_LIVE:-off}" "$@")
    if [[ -z $host ]]; then
        "${args[@]}"
    else
        remote "${args[@]}"
    fi
}
manage() {
    run "$@" < "$repo/deploy/final-native/manage.sh"
}
transfer() {
    local sha
    sha=$(sha256sum "$1")
    local args=(bash -c "$upload" bash "${DEPLOY_ROOT:-}" "$2" "${sha%% *}")
    if [[ -z $host ]]; then
        "${args[@]}" < "$1"
    else
        remote "${args[@]}" < "$1"
    fi
    manage "$2" "${sha%% *}" "${3:-}"
}
upload='set -eu; umask 077; root=${1:-$HOME/citylens-final}; mkdir -p "$root/incoming"; temp=$(mktemp "$root/incoming/.upload.XXXXXXXX"); trap '\''rm -f -- "$temp"'\'' EXIT; cat > "$temp"; printf "%s  %s\n" "$3" "$temp" | sha256sum -c --status; mv -fT "$temp" "$root/incoming/$2-$3.tar"'
case $action in
    deploy|update)
        manage install
        commit=$(git rev-parse HEAD)
        if [[ -n $(git status --porcelain --untracked-files=no) ]]; then
            echo 'Перед сборкой зафиксируйте изменения в Git.' >&2; exit 1
        fi
        if manage release-exists "$commit"; then
            manage activate "$commit"
            exit
        fi
        temp=$(mktemp -d)
        trap 'rm -rf -- "$temp"' EXIT
        mkdir "$temp/tree"
        git archive "$commit" | tar -xf - -C "$temp/tree"
        mkdir -p "$temp/tree/bin"
        if [[ -z ${DEPLOY_BACKEND_BIN:-} ]]; then
            cargo build --manifest-path backend/Cargo.toml --release --locked -j 2
        fi
        install -m 755 "${DEPLOY_BACKEND_BIN:-backend/target/release/citylens-backend}" "$temp/tree/bin/citylens-backend"
        if [[ -z ${DEPLOY_FRONTEND_DIST:-} ]]; then
            npm --prefix frontend ci --no-audit --no-fund
            VITE_DATA_MODE=api VITE_API_BASE_URL= VITE_DASHBOARD_URL= \
                VITE_OFFLINE_MAP="${DEPLOY_OFFLINE_MAP:-false}" \
                VITE_SHIBUYA_CAMERA_ID=shibuya VITE_AKIHABARA_CAMERA_ID=akihabara \
                VITE_VIDEO_UPLOAD_PATH=/api/v1/videos/upload \
                npm --prefix frontend run build
        fi
        cp -a "${DEPLOY_FRONTEND_DIST:-frontend/dist}" "$temp/tree/frontend/dist"
        tar -cf "$temp/release.tar" -C "$temp/tree" .
        transfer "$temp/release.tar" release "$commit"
        ;;
    import-data)
        data=${2:-${DEPLOY_DATA_DIR:-}}
        [[ -d $data && -f $data/records.json ]] || { echo 'Укажите каталог импорта с records.json.' >&2; exit 2; }
        temp=$(mktemp -d)
        trap 'rm -rf -- "$temp"' EXIT
        tar -cf "$temp/data.tar" -C "$data" .
        transfer "$temp/data.tar" import-data
        ;;
    *) manage "$action" ;;
esac
