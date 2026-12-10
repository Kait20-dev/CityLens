"""Local-only first/middle/last support crops for visual class and continuity review."""

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

import cv2 as cv
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "research/calibration"))
from citylens_calib.observations import load_tracks_jsonl
from refit_window import screen_tracklets

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("window", type=Path)
parser.add_argument("--kind", choices=["person", "car"], default="person")
args = parser.parse_args()
metadata = json.loads((args.window / "sampling.json").read_text())
boxes, _ = screen_tracklets(
    load_tracks_jsonl(args.window / "tracks.jsonl", metadata["image_size"]),
    metadata["image_size"],
)
groups = defaultdict(list)
for b in boxes:
    if b.kind == args.kind:
        groups[b.track].append(b)
cap = cv.VideoCapture(str(args.window / "sampled.avi"))
rows = []
index = []
for identity, chain in sorted(groups.items()):
    row = np.zeros((110, 540, 3), np.uint8)
    for i, b in enumerate([chain[0], chain[len(chain) // 2], chain[-1]]):
        cap.set(cv.CAP_PROP_POS_FRAMES, b.frame)
        ok, im = cap.read()
        if not ok:
            continue
        h, w = im.shape[:2]
        pad = 8
        crop = im[
            max(0, int(b.y0) - pad) : min(h, int(b.y1) + pad),
            max(0, int(b.x0) - pad) : min(w, int(b.x1) + pad),
        ]
        if not crop.size:
            continue
        scale = min(170 / crop.shape[1], 85 / crop.shape[0])
        thumb = cv.resize(
            crop,
            (max(1, int(crop.shape[1] * scale)), max(1, int(crop.shape[0] * scale))),
        )
        row[: thumb.shape[0], i * 180 : i * 180 + thumb.shape[1]] = thumb
    short = identity.rsplit(":", 1)[-1]
    cv.putText(
        row,
        f"{args.kind} {short} n={len(chain)} frames={chain[0].frame}-{chain[-1].frame}",
        (5, 103),
        cv.FONT_HERSHEY_SIMPLEX,
        0.45,
        (255, 255, 255),
        1,
    )
    rows.append(row)
    index.append(identity)
cap.release()
for page in range(0, len(rows), 12):
    cv.imwrite(
        str(args.window / f"{args.kind}-supports-{page // 12:02}.jpg"),
        np.vstack(rows[page : page + 12]),
    )
(args.window / f"{args.kind}-support-index.local.json").write_text(
    json.dumps(index, indent=2)
)
print(
    args.window.name,
    args.kind,
    len(groups),
    "screened candidate IDs; manual review required",
)
