#!/usr/bin/env python3
"""Build a scene file (zone + control line) from an organiser screenshot with red markup.

The screenshot is a zoomed/cropped view of the camera with two red segments drawn on it:
the segment LENGTH (along the walking direction) and the segment WIDTH (a short cross line).
Steps:
  1. register the screenshot to a video frame (SIFT + RANSAC similarity transform);
  2. extract red strokes (HSV) and fit the two longest straight segments (Hough);
  3. map them into frame coordinates, write normalised scene JSON:
       zone  = parallelogram: the length segment swept by +-half the width vector,
       line  = the width segment ("gate"), extended by `--gate-extend` on each side,
     plus a debug overlay for visual verification.
The longer segment in screenshot pixels is taken as the length; the overlay must be
checked by a person, and --swap fixes a wrong assignment.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np


def red_mask(img: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    m1 = cv2.inRange(hsv, (0, 150, 150), (8, 255, 255))
    m2 = cv2.inRange(hsv, (172, 150, 150), (180, 255, 255))
    return cv2.morphologyEx(m1 | m2, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))


def fit_segments(mask: np.ndarray, min_len: int) -> list[np.ndarray]:
    lines = cv2.HoughLinesP(mask, 1, np.pi / 360, threshold=60, minLineLength=min_len, maxLineGap=12)
    if lines is None:
        return []
    segs = sorted((l.astype(np.float64) for l in lines.reshape(-1, 4)), key=lambda s: -np.hypot(s[2] - s[0], s[3] - s[1]))
    picked: list[np.ndarray] = []
    for s in segs:
        ang = np.arctan2(s[3] - s[1], s[2] - s[0])
        dup = False
        for p in picked:
            pa = np.arctan2(p[3] - p[1], p[2] - p[0])
            dang = abs((ang - pa + np.pi / 2) % np.pi - np.pi / 2)
            # same stroke: nearly parallel and close
            mid = (s[:2] + s[2:]) / 2
            u, v = p[2:] - p[:2], mid - p[:2]
            d = abs(u[0] * v[1] - u[1] * v[0]) / (np.linalg.norm(u) + 1e-9)
            if dang < np.deg2rad(8) and d < 15:
                dup = True
                break
        if not dup:
            picked.append(s)
        if len(picked) == 2:
            break
    return picked


def register(shot: np.ndarray, frame: np.ndarray) -> np.ndarray:
    sift = cv2.SIFT_create(nfeatures=8000)
    g1 = cv2.cvtColor(shot, cv2.COLOR_BGR2GRAY)
    g2 = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    # red markup must not create features
    g1 = g1.copy()
    g1[cv2.dilate(red_mask(shot), np.ones((9, 9), np.uint8)) > 0] = 0
    k1, d1 = sift.detectAndCompute(g1, None)
    k2, d2 = sift.detectAndCompute(g2, None)
    matches = cv2.BFMatcher(cv2.NORM_L2).knnMatch(d1, d2, k=2)
    good = [m for m, n in (p for p in matches if len(p) == 2) if m.distance < 0.75 * n.distance]
    if len(good) < 20:
        raise RuntimeError(f"registration failed: {len(good)} good matches")
    src = np.float32([k1[m.queryIdx].pt for m in good])
    dst = np.float32([k2[m.trainIdx].pt for m in good])
    A, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=4.0, maxIters=5000)
    if A is None or inl.sum() < 15:
        raise RuntimeError("registration failed: no consistent similarity transform")
    print(f"matches {len(good)}, inliers {int(inl.sum())}, scale {np.hypot(A[0,0], A[1,0]):.3f}")
    return A


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("screenshot")
    ap.add_argument("video")
    ap.add_argument("--t", type=float, default=5.0)
    ap.add_argument("--name", required=True)
    ap.add_argument("--length-m", type=float, required=True)
    ap.add_argument("--width-m", type=float, required=True)
    ap.add_argument("--gate-extend", type=float, default=0.25, help="fraction of gate length added at each end")
    ap.add_argument("--swap", action="store_true", help="the longer red stroke is the WIDTH")
    ap.add_argument("--gate-at", choices=["middle", "stroke"], default="middle",
                    help="middle: gate across the axis midpoint (counts traversals of the segment); "
                         "stroke: where the organisers drew the width mark (often at the segment end)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--debug", required=True)
    args = ap.parse_args()

    shot = cv2.imread(args.screenshot)
    cap = cv2.VideoCapture(args.video)
    cap.set(cv2.CAP_PROP_POS_MSEC, args.t * 1000)
    ok, frame = cap.read()
    cap.release()
    if shot is None or not ok:
        print("cannot read inputs", file=sys.stderr)
        return 2
    H, W = frame.shape[:2]
    segs = fit_segments(red_mask(shot), min_len=max(40, shot.shape[1] // 25))
    if len(segs) != 2:
        print(f"expected 2 red strokes, found {len(segs)}", file=sys.stderr)
        return 1
    length, width = (segs[1], segs[0]) if args.swap else (segs[0], segs[1])
    A = register(shot, frame)

    def tf(p):
        return A @ np.array([p[0], p[1], 1.0])

    L0, L1 = tf(length[:2]), tf(length[2:])
    G0, G1 = tf(width[:2]), tf(width[2:])
    # orient the gate so that it straddles the length axis: half-width vector from gate
    gv = G1 - G0
    half = gv / 2
    gmid = (G0 + G1) / 2
    # Zone: length segment swept by the gate's half-vector, centred on the axis
    axis_dir = (L1 - L0) / (np.linalg.norm(L1 - L0) + 1e-9)
    # perpendicular component of the gate wrt the axis is what defines the width
    perp = half - axis_dir * (half @ axis_dir)
    if np.linalg.norm(perp) < 1:
        perp = half
    zone = [L0 - perp, L1 - perp, L1 + perp, L0 + perp]
    # gate: across the middle of the segment by default. The organisers' width mark is a
    # measurement annotation and is frequently drawn at one end, where people turn off the
    # path (crosswalks) and do not cross it.
    if args.gate_at == "middle":
        t = 0.5
    else:
        t = np.clip(((gmid - L0) @ axis_dir) / (np.linalg.norm(L1 - L0) + 1e-9), 0, 1)
    c = L0 + (L1 - L0) * t
    ext = 1 + 2 * args.gate_extend
    ga, gb = c - perp * ext, c + perp * ext

    scene = {
        "name": args.name,
        "source": {"screenshot": Path(args.screenshot).name, "video_t_s": args.t},
        "segment_m": {"length": args.length_m, "width": args.width_m},
        "zones": [{"name": "segment", "polygon": [[float(p[0] / W), float(p[1] / H)] for p in zone]}],
        "lines": [{"name": "gate", "a": [float(ga[0] / W), float(ga[1] / H)], "b": [float(gb[0] / W), float(gb[1] / H)]}],
        "axis": {"a": [float(L0[0] / W), float(L0[1] / H)], "b": [float(L1[0] / W), float(L1[1] / H)]},
        "gate_at": args.gate_at,
        "note": "generated by tools/scene_from_screenshot.py; verify the debug overlay",
    }
    Path(args.out).write_text(json.dumps(scene, indent=1))
    dbg = frame.copy()
    cv2.polylines(dbg, [np.int32(zone)], True, (255, 200, 0), 2)
    cv2.line(dbg, tuple(np.int32(L0)), tuple(np.int32(L1)), (0, 0, 255), 2)
    cv2.line(dbg, tuple(np.int32(ga)), tuple(np.int32(gb)), (0, 255, 255), 3)
    warped = cv2.warpAffine(shot, A, (W, H))
    m = cv2.warpAffine(red_mask(shot), A, (W, H)) > 0
    dbg[m] = (0, 0, 255)
    edge = cv2.Canny(cv2.cvtColor(warped, cv2.COLOR_BGR2GRAY), 80, 160) > 0
    dbg[edge] = (0, 255, 0)  # registration check: screenshot edges over the frame
    cv2.imwrite(args.debug, cv2.resize(dbg, (1280, int(1280 * H / W))))
    print(f"scene -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
