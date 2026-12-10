#!/usr/bin/env python3
"""Offline tracking + counting on cached detections vs organiser ground truth (people / 15 min).

For each (detector cache, tracker variant, decimation) the gate crossings (both directions)
and unique zone visitors are compared with the hand count from the organisers' table.

  eval_counts.py --cache-dir C --scenes-dir S --gt gt_counts.json --variants configs/tracker_variants.json \
                 --split-file configs/org_split.json --out results.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citylens_vision.pipeline import load_scene  # noqa: E402
from citylens_vision.counting import ZoneCounter  # noqa: E402
from citylens_vision.tracker import ByteTrackDt, IouTracker, TrackerConfig  # noqa: E402
from citylens_vision.types import CLASS_ID, Detections  # noqa: E402

PERSON = CLASS_ID["person"]


def run(cache: dict, scene_path: Path, variant: dict, decimate: int) -> dict:
    W, H = (int(v) for v in cache["wh"])
    scene = load_scene(scene_path, W, H)
    kind = variant["kind"]
    params = variant.get("params", {})
    tracker = ByteTrackDt(TrackerConfig.from_dict(params)) if kind == "bytetrack_dt" else IouTracker(**params)
    conf = variant.get("det_conf", 0.1)
    zc = ZoneCounter(scene["zones"][0], **variant.get("zone_counter", {"min_obs": 2}))
    gate = scene["lines"][0]
    ts, frame, boxes, scores, classes = cache["t"], cache["frame"], cache["boxes"], cache["scores"], cache["classes"]
    order = np.argsort(frame, kind="stable")
    frame, boxes, scores, classes = frame[order], boxes[order], scores[order], classes[order]
    starts = np.searchsorted(frame, np.arange(len(ts) + 1))
    ids = set()
    for i in range(0, len(ts), decimate):
        sl = slice(starts[i], starts[i + 1])
        m = (classes[sl] == PERSON) & (scores[sl] >= conf)
        d = Detections(boxes[sl][m], scores[sl][m], classes[sl][m])
        tracks = tracker.update(d, float(ts[i]))
        zc.update(tracks, float(ts[i]))
        for tr in tracks:
            ids.add(tr.tid)
            gate.update(tr.tid, tr.cls, ((tr.box[0] + tr.box[2]) / 2, tr.box[3]))
    fwd = gate.counts["forward"].get(PERSON, 0)
    bwd = gate.counts["backward"].get(PERSON, 0)
    duration = float(ts[-1] - ts[0]) if len(ts) > 1 else 0.0
    return {"gate": fwd + bwd, "gate_fwd": fwd, "gate_bwd": bwd, "zone": zc.total(PERSON), "tracks": len(ids), "duration_s": round(duration, 1)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache-dir", required=True)
    ap.add_argument("--scenes-dir", required=True)
    ap.add_argument("--gt", required=True, help='{"video1": 40, ...}')
    ap.add_argument("--variants", required=True)
    ap.add_argument("--split-file", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--dets", nargs="*", help="detector cache names to evaluate (default: all)")
    args = ap.parse_args()

    gt = json.loads(Path(args.gt).read_text())
    split = json.loads(Path(args.split_file).read_text())
    variants = json.loads(Path(args.variants).read_text())
    rows = []
    caches = sorted(Path(args.cache_dir).glob("*__*.npz"))
    for cpath in caches:
        det_name, video = cpath.stem.split("__")
        if args.dets and det_name not in args.dets:
            continue
        cache = dict(np.load(cpath))
        scene_path = Path(args.scenes_dir) / f"{video}_roi.json"
        for v in variants:
            for dec in v.get("decimate", [1]):
                r = run(cache, scene_path, v, dec)
                for metric in ("gate", "zone"):
                    rows.append({
                        "detector": det_name, "tracker": v["name"], "decimate": dec, "eff_fps": round((len(cache["t"]) - 1) / max(r["duration_s"], 1e-9) / dec, 2),
                        "video": video, "split": "tune" if video in split["tune"] else "test", "metric": metric,
                        "pred": r[metric], "gt": gt[video], "abs_err": abs(r[metric] - gt[video]),
                        "rel_err": round(abs(r[metric] - gt[video]) / max(gt[video], 1), 4), "tracks": r["tracks"],
                        "duration_s": r["duration_s"],
                    })
    with open(args.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    # aggregate
    agg: dict = {}
    for r in rows:
        k = (r["detector"], r["tracker"], r["decimate"], r["metric"], r["split"])
        agg.setdefault(k, []).append(r)
    print(f"{'detector':<22}{'tracker':<22}{'dec':>4}{'metric':>7}{'split':>6}{'MAE':>8}{'MAPE':>8}{'sumPred':>9}{'sumGT':>7}")
    for k in sorted(agg):
        rs = agg[k]
        mae = np.mean([r["abs_err"] for r in rs])
        mape = np.mean([r["rel_err"] for r in rs])
        print(f"{k[0]:<22}{k[1]:<22}{k[2]:>4}{k[3]:>7}{k[4]:>6}{mae:>8.1f}{mape:>8.1%}{sum(r['pred'] for r in rs):>9}{sum(r['gt'] for r in rs):>7}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
