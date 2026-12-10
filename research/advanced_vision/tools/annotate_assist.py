#!/usr/bin/env python3
"""Assisted manual annotation: propose -> review image -> manual decisions -> ground truth.

propose:  run a strong, slow detector union on a crop, write candidates.json and a 2x review
          image with numbered boxes (persons green, vehicles orange, umbrellas magenta as hints).
apply:    read decisions.json written by the annotator (see apply()) and write gt.json
          with one point per object plus ignore regions.

The detector only proposes. Every final point is an explicit annotator decision (kept or
added). `ignore` regions (unresolvable blobs, reflections) are excluded from scoring in
both GT and predictions, the standard crowd-benchmark convention.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citylens_vision.boxes import merge_duplicates  # noqa: E402
from citylens_vision.detectors import YoloxDetector  # noqa: E402
from citylens_vision.tiling import Band, TilePlan, run_plan  # noqa: E402
from citylens_vision.types import CLASS_ID, CLASS_NAMES, Detections  # noqa: E402

UMBRELLA_COCO = 25


def read_frame(video: str, t: float) -> np.ndarray:
    cap = cv2.VideoCapture(video)
    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
    ok, f = cap.read()
    cap.release()
    if not ok:
        raise RuntimeError(f"cannot read {video} at {t}s")
    return f


def umbrellas(det: YoloxDetector, img: np.ndarray, conf: float) -> np.ndarray:
    """Raw umbrella boxes for the reviewer (not a detector output class)."""
    canvas, r = det._prep(img)
    raw = det.session.run(None, {det.input_name: canvas[None]})[0][0]
    grid, stride = det._grid(*det.info.input_size)
    score = raw[:, 4] * raw[:, 5 + UMBRELLA_COCO]
    k = score >= conf
    xy = (raw[k, :2] + grid[k]) * stride[k]
    wh = np.exp(raw[k, 2:4]) * stride[k]
    b = np.concatenate([xy - wh / 2, xy + wh / 2], 1) / r
    xywh = np.c_[b[:, :2], b[:, 2:] - b[:, :2]].tolist()
    keep = cv2.dnn.NMSBoxes(xywh, score[k].tolist(), conf, 0.4)
    return b[np.array(keep, int).reshape(-1)] if len(keep) else np.zeros((0, 4))


def propose(args) -> None:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    frame = read_frame(args.video, args.t)
    if args.prep_crop:
        x, y, w, h = (int(v) for v in args.prep_crop.split(","))
        frame = cv2.resize(frame[y : y + h, x : x + w], (1920, 1080), interpolation=cv2.INTER_AREA)
    cx, cy, cw, ch = (int(v) for v in args.crop.split(","))
    margin = 64
    X0, Y0 = max(0, cx - margin), max(0, cy - margin)
    X1, Y1 = min(frame.shape[1], cx + cw + margin), min(frame.shape[0], cy + ch + margin)
    region = frame[Y0:Y1, X0:X1]
    parts = []
    for model, tile in ((args.models_dir + "/yolox_x_dyn.onnx", 320), (args.models_dir + "/yolox_x_dyn.onnx", 480), (args.models_dir + "/yolox_l_dyn.onnx", 640)):
        d = YoloxDetector(model, input_size=640)
        plan = TilePlan("tiles", [Band(0, 1, tile, 0.3)], full_frame_pass=True)
        wins = plan.windows(region.shape[1], region.shape[0], None)
        parts.append(run_plan(d, region, wins, plan, args.conf, 0.5))
    cand = merge_duplicates(Detections.concat(parts), 0.5, 0.85)
    shift = np.array([X0 - cx, Y0 - cy] * 2, np.float32)
    boxes = cand.boxes + shift
    inside = (boxes[:, 2] > 0) & (boxes[:, 3] > 0) & (boxes[:, 0] < cw) & (boxes[:, 1] < ch)
    cand = Detections(boxes[inside], cand.scores[inside], cand.classes[inside])
    um = umbrellas(YoloxDetector(args.models_dir + "/yolox_x_dyn.onnx", input_size=640), frame[cy : cy + ch, cx : cx + cw], 0.15)

    crop = frame[cy : cy + ch, cx : cx + cw].copy()
    cv2.imwrite(str(out / "crop.png"), crop)
    z = 2
    vis = cv2.resize(crop, None, fx=z, fy=z, interpolation=cv2.INTER_CUBIC)
    for x in range(0, cw, 50):
        cv2.line(vis, (x * z, 0), (x * z, 6), (255, 255, 255), 1)
        cv2.putText(vis, str(x), (x * z + 2, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1)
    for y in range(0, ch, 50):
        cv2.line(vis, (0, y * z), (6, y * z), (255, 255, 255), 1)
        cv2.putText(vis, str(y), (8, y * z + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1)
    for b in um:
        cv2.rectangle(vis, tuple((b[:2] * z).astype(int)), tuple((b[2:] * z).astype(int)), (255, 0, 255), 1)
    items = []
    for i, (b, s, c) in enumerate(zip(cand.boxes, cand.scores, cand.classes)):
        col = (0, 255, 0) if c == CLASS_ID["person"] else (0, 140, 255)
        cv2.rectangle(vis, tuple((b[:2] * z).astype(int)), tuple((b[2:] * z).astype(int)), col, 1)
        cv2.putText(vis, str(i), (int(b[0] * z), int(b[1] * z) - 2), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 255), 1)
        items.append({"id": i, "class": CLASS_NAMES[c], "score": round(float(s), 3), "box": [round(float(v), 1) for v in b]})
    cv2.imwrite(str(out / "review.jpg"), vis, [cv2.IMWRITE_JPEG_QUALITY, 90])
    meta = {"video": Path(args.video).name, "t": args.t, "prep_crop": args.prep_crop, "crop": [cx, cy, cw, ch]}
    (out / "candidates.json").write_text(json.dumps({"meta": meta, "items": items}, indent=1))
    print(f"{len(items)} candidates, {len(um)} umbrella hints -> {out}")


def apply(args) -> None:
    """Decisions file (crop pixels, 1x):
    {"drop": [ids], "relabel": {"id": "car"},
     "add": [["person", x, y], ...],            # one point per missed object (body centre)
     "ignore": [[x0, y0, x1, y1], ...],          # unresolvable areas, excluded from scoring
     "annotator": "...", "note": "..."}
    Every kept candidate contributes its box centre as a GT point. Points are used because
    in a blurred dense crowd a person can be located reliably, its exact box cannot."""
    d = Path(args.dir)
    cand = json.loads((d / "candidates.json").read_text())
    dec = json.loads((d / "decisions.json").read_text())
    drop = set(dec.get("drop", []))
    relabel = {int(k): v for k, v in dec.get("relabel", {}).items()}
    pts = []
    for it in cand["items"]:
        if it["id"] in drop:
            continue
        x0, y0, x1, y1 = it["box"]
        pts.append({"class": relabel.get(it["id"], it["class"]), "xy": [round((x0 + x1) / 2, 1), round((y0 + y1) / 2, 1)], "origin": "kept"})
    for cls, x, y in dec.get("add", []):
        if cls not in CLASS_NAMES:
            raise ValueError(f"bad class {cls}")
        pts.append({"class": cls, "xy": [x, y], "origin": "added"})
    cw, ch = cand["meta"]["crop"][2:]
    pts = [p for p in pts if 0 <= p["xy"][0] < cw and 0 <= p["xy"][1] < ch]
    out = {"meta": cand["meta"], "points": pts, "ignore": dec.get("ignore", []), "annotator": dec.get("annotator", "unknown"), "note": dec.get("note", "")}
    (d / "gt.json").write_text(json.dumps(out, indent=1))
    n = {o: sum(1 for g in pts if g["origin"] == o) for o in ("kept", "added")}
    print(f"{len(pts)} gt points {n}, dropped {len(drop)}, ignore {len(out['ignore'])}")


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("propose")
    p.add_argument("video")
    p.add_argument("--t", type=float, required=True)
    p.add_argument("--crop", required=True, help="x,y,w,h in (prepared) frame pixels")
    p.add_argument("--prep-crop", help="x,y,w,h applied to the raw frame then resized to 1920x1080")
    p.add_argument("--models-dir", default="models")
    p.add_argument("--conf", type=float, default=0.15)
    p.add_argument("--out", required=True)
    a = sub.add_parser("apply")
    a.add_argument("dir")
    args = ap.parse_args()
    propose(args) if args.cmd == "propose" else apply(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
