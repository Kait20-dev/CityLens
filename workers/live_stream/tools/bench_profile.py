"""Detection latency of a profile on one still frame (no stream, no tracker).

    python workers/live_stream/tools/bench_profile.py frame.jpg \
        --profile workers/live_stream/configs/live_cuda.json \
        --scene workers/live_stream/configs/scene_rutube_live_01.json --models-dir <models>
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from citylens_live import gpu  # noqa: E402  (also puts the engine on sys.path)
from citylens_vision.pipeline import FrameProcessor, load_profile, load_scene  # noqa: E402
from citylens_vision.types import CLASS_NAMES  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("frame")
    ap.add_argument("--profile", action="append", required=True)
    ap.add_argument("--scene")
    ap.add_argument("--models-dir", required=True)
    ap.add_argument("--runs", type=int, default=30)
    ap.add_argument("--work-dir", default="dataset.local/live-stream")
    ap.add_argument("--profile-cpu", action="store_true", help="print the top Python hotspots")
    a = ap.parse_args()
    img = cv2.imread(a.frame)
    if img is None:
        raise SystemExit(f"cannot read {a.frame}")
    h, w = img.shape[:2]
    scene = load_scene(a.scene, w, h)
    for prof_path in a.profile:
        prof = load_profile(prof_path)
        spec = prof["detector"]
        gpu.prepare(spec.get("device", "cpu"), Path(a.work_dir) / "trt-cache")
        fp = FrameProcessor(prof, a.models_dir, w, h, scene)
        if spec.get("device") == "tensorrt":
            gpu.attach_trt_cache(fp.detector, Path(a.models_dir) / spec["file"], Path(a.work_dir) / "trt-cache",
                                 int(spec.get("max_batch") or len(fp.windows)), fp.detector.info.input_size)
        for _ in range(5):
            fp.detect(img)
        ts = []
        for _ in range(a.runs):
            t = time.perf_counter()
            d = fp.detect(img)
            ts.append(time.perf_counter() - t)
        counts = np.bincount(d.classes, minlength=len(CLASS_NAMES))
        found = ", ".join(f"{CLASS_NAMES[i]} {n}" for i, n in enumerate(counts) if n)
        print(f"{prof['name']}: {len(fp.windows)} windows, detect p50 {np.percentile(ts, 50) * 1e3:.1f} ms, "
              f"p95 {np.percentile(ts, 95) * 1e3:.1f} ms; {found}", flush=True)
        if a.profile_cpu:
            import cProfile
            import pstats
            pr = cProfile.Profile()
            pr.enable()
            for _ in range(10):
                fp.detect(img)
            pr.disable()
            pstats.Stats(pr).sort_stats("tottime").print_stats(10)


if __name__ == "__main__":
    main()
