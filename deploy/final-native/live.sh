#!/usr/bin/env bash
set -euo pipefail
root=$1
mode=$2
[[ $mode != off ]] || exit 0
config=$root/config/live.json
python=$root/runtime/venv/bin/python
[[ -r $config && -x $python ]] || { echo 'Требуются config/live.json и runtime/venv'; exit 1; }
export PYTHONPATH=$PWD/research/advanced_vision
if [[ -f $root/config/live.env ]]; then
    set -a
    source "$root/config/live.env"
    set +a
fi
if [[ $mode == python ]]; then
    exec "$python" workers/live_stream/run_live.py --config "$config"
fi
camera=$("$python" -c 'import json,re,sys; c=json.load(open(sys.argv[1]))["camera"]["id"]; assert re.fullmatch(r"[a-zA-Z0-9_-]+", c); print(c)' "$config")
exec "$python" workers/live_stream/run_native_live.py --backend --config "$config" \
    --engine "$root/runtime/citylens_vision" --model "$root/models/yolox_m_dyn.onnx" \
    --out "$root/media/$camera"
