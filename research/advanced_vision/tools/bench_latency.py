#!/usr/bin/env python3
"""Latency on a quiet machine: detect stage per frame for given configs, batch vs sequential,
thread counts. Each configuration runs in its own process (clean RSS).

  bench_latency.py --frame F.png --models-dir M --out latency.json
"""

from __future__ import annotations

import argparse
import json
import resource
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citylens_vision.detectors import load_detector  # noqa: E402
from citylens_vision.tiling import TilePlan, auto_input_size, run_plan  # noqa: E402

CASES = [
    # name, detector spec, tiling, crop (x,y,w,h) or None, batch (None=all), threads
    ("baseline tiny full 416", {"family": "yolox", "file": "yolox_tiny_dyn.onnx", "input_size": 416}, {"mode": "full"}, None, None, 2),
    ("LIVE s ROI 640x576 (auto)", {"family": "yolox", "file": "yolox_s_dyn.onnx", "input_size": "auto"}, {"mode": "full"}, (640, 300, 640, 576), None, 2),
    ("LIVE s ROI 640x576 (auto), 1 thread", {"family": "yolox", "file": "yolox_s_dyn.onnx", "input_size": "auto"}, {"mode": "full"}, (640, 300, 640, 576), None, 1),
    ("tiny ROI 640x576 (auto)", {"family": "yolox", "file": "yolox_tiny_dyn.onnx", "input_size": "auto"}, {"mode": "full"}, (640, 300, 640, 576), None, 2),
    ("s full 1080p native", {"family": "yolox", "file": "yolox_s_dyn.onnx", "input_size": [1088, 1920]}, {"mode": "full"}, None, None, 2),
    ("m full 1080p native", {"family": "yolox", "file": "yolox_m_dyn.onnx", "input_size": [1088, 1920]}, {"mode": "full"}, None, None, 2),
    ("EXTREME m tiles640 + full, batch 9", {"family": "yolox", "file": "yolox_m_dyn.onnx", "input_size": 640}, {"mode": "tiles", "bands": [{"y0": 0, "y1": 1, "tile": 640, "overlap": 0.25}], "full_frame_pass": True}, None, None, 2),
    ("EXTREME m tiles640 + full, sequential", {"family": "yolox", "file": "yolox_m_dyn.onnx", "input_size": 640}, {"mode": "tiles", "bands": [{"y0": 0, "y1": 1, "tile": 640, "overlap": 0.25}], "full_frame_pass": True}, None, 1, 2),
    ("x tiles640 + full, batch 9", {"family": "yolox", "file": "yolox_x_dyn.onnx", "input_size": 640}, {"mode": "tiles", "bands": [{"y0": 0, "y1": 1, "tile": 640, "overlap": 0.25}], "full_frame_pass": True}, None, None, 2),
]


def child(idx: int, frame_path: str, models_dir: str, repeats: int) -> dict:
    name, spec, tiling, crop, batch, threads = CASES[idx]
    frame = cv2.imread(frame_path)
    if crop:
        x, y, w, h = crop
        frame = np.ascontiguousarray(frame[y : y + h, x : x + w])
    spec = dict(spec)
    if spec["input_size"] == "auto":
        spec["input_size"] = auto_input_size(frame.shape[1], frame.shape[0], max_side=640)
    det = load_detector(spec, models_dir, threads)
    det.max_batch = batch
    plan = TilePlan.from_dict(tiling)
    wins = plan.windows(frame.shape[1], frame.shape[0], None)
    run_plan(det, frame, wins, plan, 0.1, 0.5)  # warm-up
    lat = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        run_plan(det, frame, wins, plan, 0.1, 0.5)
        lat.append(time.perf_counter() - t0)
    lat_ms = np.array(lat) * 1e3
    return {"case": name, "input": spec["input_size"], "windows": len(wins), "threads": threads, "batch": batch or len(wins),
            "mean_ms": round(float(lat_ms.mean()), 1), "p50_ms": round(float(np.percentile(lat_ms, 50)), 1),
            "p95_ms": round(float(np.percentile(lat_ms, 95)), 1), "fps": round(1000 / float(lat_ms.mean()), 2),
            "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1), "repeats": repeats}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frame", required=True)
    ap.add_argument("--models-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--repeats", type=int, default=20)
    ap.add_argument("--child", type=int)
    args = ap.parse_args()
    if args.child is not None:
        print(json.dumps(child(args.child, args.frame, args.models_dir, args.repeats)))
        return 0
    res = []
    for i, case in enumerate(CASES):
        reps = max(5, args.repeats // 4) if "x tiles" in case[0] or "EXTREME" in case[0] else args.repeats
        p = subprocess.run([sys.executable, __file__, "--frame", args.frame, "--models-dir", args.models_dir, "--out", args.out,
                            "--repeats", str(reps), "--child", str(i)], capture_output=True, text=True)
        if p.returncode:
            print(p.stderr[-1500:], file=sys.stderr)
            continue
        r = json.loads(p.stdout.strip().splitlines()[-1])
        res.append(r)
        print(f"{r['case']:<42} {r['mean_ms']:>9.1f} ms  p95 {r['p95_ms']:>9.1f}  {r['fps']:>6.2f} fps  rss {r['peak_rss_mb']:.0f} MB", flush=True)
    import os
    from citylens_vision import preprocess
    frame = cv2.imread(args.frame)
    prep = {}
    for name in ("clahe", "gamma", "lowlight", "local_contrast", "denoise"):
        f = preprocess.get(name)
        f(frame)
        t0 = time.perf_counter()
        for _ in range(10):
            f(frame)
        prep[name] = round((time.perf_counter() - t0) / 10 * 1e3, 1)
    print("preprocess ms per 1080p frame:", prep)
    Path(args.out).write_text(json.dumps({"cpu": os.cpu_count(), "results": res, "preprocess_ms_1080p": prep}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
