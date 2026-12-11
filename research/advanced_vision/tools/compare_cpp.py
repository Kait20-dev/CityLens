#!/usr/bin/env python3
"""Parity check: C++ adapter (cpp/tools/detect_frame) vs Python harness on the same frame.

Reports how many detections match one-to-one (same class, IoU >= 0.9) and the max score
difference. Small differences are expected only where resizing happens (fixed-point vs
double rounding); with tiles equal to the network input there is no resize at all.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import linear_sum_assignment

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citylens_vision.boxes import pairwise_iou  # noqa: E402
from citylens_vision.detectors import YoloxDetector  # noqa: E402
from citylens_vision.tiling import Band, TilePlan, run_plan  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--image", required=True)
    ap.add_argument("--input", type=int, default=640)
    ap.add_argument("--tile", type=int, default=640, help="0 = full frame")
    ap.add_argument("--overlap", type=float, default=0.25)
    ap.add_argument("--full-pass", type=int, default=1)
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--nms", type=float, default=0.5)
    ap.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    args = ap.parse_args()

    bgr = cv2.imread(args.image)
    H, W = bgr.shape[:2]
    with tempfile.NamedTemporaryFile(suffix=".rgb") as f:
        f.write(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB).tobytes())
        f.flush()
        cmd = [args.bin, args.model, f.name, str(W), str(H), str(args.input), str(args.tile), str(args.overlap), str(args.full_pass), str(args.conf), str(args.nms)]
        if args.device == "cuda":
            cmd.append("cuda")
        proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    cpp = np.array([[float(v) for v in l.split(",")] for l in proc.stdout.strip().splitlines()]) if proc.stdout.strip() else np.zeros((0, 6))
    print("cpp:", proc.stderr.strip())

    det = YoloxDetector(args.model, input_size=args.input, device=args.device)
    plan = TilePlan("tiles", [Band(0, 1, args.tile, args.overlap)], full_frame_pass=bool(args.full_pass)) if args.tile else TilePlan("full")
    py = run_plan(det, bgr, plan.windows(W, H, None), plan, args.conf, args.nms)
    print(f"python: detections={len(py)}")

    iou = pairwise_iou(py.boxes, cpp[:, :4].astype(np.float32)) if len(py) and len(cpp) else np.zeros((len(py), len(cpp)))
    same_cls = py.classes[:, None] == cpp[None, :, 5].astype(int) if len(cpp) else np.zeros_like(iou, bool)
    cost = np.where(same_cls, -iou, 0)
    r, c = linear_sum_assignment(cost) if iou.size else (np.array([], int), np.array([], int))
    ok = (iou[r, c] >= 0.9) & same_cls[r, c] if len(r) else np.array([], bool)
    matched = int(ok.sum())
    dscore = float(np.abs(py.scores[r[ok]] - cpp[c[ok], 4]).max()) if matched else 0.0
    print(f"matched {matched} / python {len(py)} / cpp {len(cpp)}; max |score diff| {dscore:.2e}; min IoU of matches {float(iou[r[ok], c[ok]].min()) if matched else 0:.4f}")
    return 0 if matched == len(py) == len(cpp) else 1


if __name__ == "__main__":
    sys.exit(main())
