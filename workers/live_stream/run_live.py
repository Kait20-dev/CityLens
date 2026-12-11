"""CityLens LIVE streaming worker.

    python workers/live_stream/run_live.py --config workers/live_stream/configs/rutube-live-01.example.json

See workers/live_stream/README.md.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from citylens_live import rutube  # noqa: E402
from citylens_live.worker import LiveWorker  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True, help="worker config JSON (no secrets inside)")
    ap.add_argument("--no-backend", action="store_true", help="do not call the CityLens REST API")
    ap.add_argument("--window", action="store_true", help="show current live inference in an OpenCV window")
    ap.add_argument("--duration", type=float, help="stop after N seconds (tests)")
    ap.add_argument("--simulate-drop-at", type=float, action="append", default=[],
                    help="test: kill the source connection N seconds after start (repeatable)")
    ap.add_argument("--metrics", type=Path, help="append telemetry/events JSONL here (local measurements)")
    ap.add_argument("--log-level", default="INFO")
    a = ap.parse_args()
    logging.basicConfig(level=a.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = json.loads(Path(a.config).read_text(encoding="utf-8-sig"))  # tolerate a BOM from Windows editors
    os.environ.setdefault("CITYLENS_CUDA_PROOF_DIR",
                          str(Path(cfg.get("work_dir", "dataset.local/live-stream")) / "cuda-proof"))
    try:
        worker = LiveWorker(cfg, no_backend=a.no_backend, duration_s=a.duration, window=a.window,
                            drop_at_s=a.simulate_drop_at, metrics_path=a.metrics)
    except rutube.SourceRefused as e:
        logging.error("source is not an allowed live stream: %s", e)
        return 3
    signal.signal(signal.SIGTERM, lambda *_: worker.stop_flag.set())
    return worker.run()


if __name__ == "__main__":
    sys.exit(main())
