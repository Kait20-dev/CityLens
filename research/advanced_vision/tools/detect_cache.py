#!/usr/bin/env python3
"""Run one detector configuration over a clip and cache raw detections (+ timestamps, latency).

Detections are stored down to a low confidence so tracker experiments (ByteTrack's
low-score stage, threshold sweeps, frame-rate decimation) run offline without re-inference.

  detect_cache.py CLIP --exp-file configs/experiments_counts.json --exp NAME --models-dir M --out X.npz
"""

from __future__ import annotations

import argparse
import json
import resource
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citylens_vision import preprocess  # noqa: E402
from citylens_vision.detectors import load_detector  # noqa: E402
from citylens_vision.tiling import TilePlan, auto_input_size, run_plan  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("clip")
    ap.add_argument("--exp-file", required=True)
    ap.add_argument("--exp", required=True)
    ap.add_argument("--models-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--threads", type=int, default=None)
    ap.add_argument("--store-conf", type=float, default=0.10)
    ap.add_argument("--stride", type=int, default=1, help="process every N-th frame of the clip")
    args = ap.parse_args()

    exp = next(e for e in json.loads(Path(args.exp_file).read_text()) if e["name"] == args.exp)
    cap = cv2.VideoCapture(args.clip)
    W, H = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    spec = dict(exp["detector"])
    if spec.get("input_size") == "auto":
        spec["input_size"] = auto_input_size(W, H, **exp.get("auto_input", {}))
    det = load_detector(spec, args.models_dir, args.threads)
    plan = TilePlan.from_dict(exp["tiling"])
    prep = preprocess.get(exp.get("preprocess", "none"))
    windows = plan.windows(W, H, None)
    ts, lat, fidx, boxes, scores, classes = [], [], [], [], [], []
    i = 0
    n_read = -1
    while True:
        n_read += 1
        if n_read % args.stride:
            if not cap.grab():
                break
            continue
        ok, frame = cap.read()
        if not ok:
            break
        t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
        t0 = time.perf_counter()
        d = run_plan(det, prep(frame), windows, plan, min(args.store_conf, exp["conf"]), exp["nms_iou"])
        lat.append(time.perf_counter() - t0)
        ts.append(t)
        fidx.append(np.full(len(d), i, np.int32))
        boxes.append(d.boxes)
        scores.append(d.scores)
        classes.append(d.classes)
        i += 1
    cap.release()
    np.savez_compressed(
        args.out,
        t=np.asarray(ts, np.float64),
        latency_s=np.asarray(lat, np.float32),
        frame=np.concatenate(fidx) if fidx else np.zeros(0, np.int32),
        boxes=np.concatenate(boxes) if boxes else np.zeros((0, 4), np.float32),
        scores=np.concatenate(scores) if scores else np.zeros(0, np.float32),
        classes=np.concatenate(classes) if classes else np.zeros(0, np.int32),
        wh=np.array([W, H]),
        windows=np.array(windows),
        meta=json.dumps({"exp": exp, "input_size": spec.get("input_size"), "stride": args.stride, "clip": Path(args.clip).name, "peak_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024}),
    )
    lat_ms = np.asarray(lat) * 1e3
    print(f"{args.exp} {Path(args.clip).name}: {i} frames, detect mean {lat_ms.mean():.1f} ms p95 {np.percentile(lat_ms, 95):.1f} ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
