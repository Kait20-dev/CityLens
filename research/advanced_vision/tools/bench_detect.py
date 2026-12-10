#!/usr/bin/env python3
"""Detection benchmark on annotated crops: one experiment per process (clean peak RSS).

  bench_detect.py --experiments configs/experiments.json --gt-root GT --split test \
      --video shibuya=/path/shibuya_1080.mp4 --models-dir models --out results.csv [--only NAME ...]

Every experiment sees exactly the same frames. Detection runs on the FULL frame with the
experiment's window plan (as in production); scoring is restricted to the annotated crops.
Latency is the detect stage (preprocess + all windows + merge) per full frame.
"""

from __future__ import annotations

import argparse
import csv
import json
import resource
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citylens_vision import preprocess  # noqa: E402
from citylens_vision.detectors import load_detector  # noqa: E402
from citylens_vision.metrics import match_points, prf  # noqa: E402
from citylens_vision.tiling import TilePlan, run_plan  # noqa: E402
from citylens_vision.types import CLASS_ID  # noqa: E402

PERSON = CLASS_ID["person"]


def load_gt(root: Path, split: str) -> list[dict]:
    items = []
    for d in sorted(root.iterdir()):
        f = d / "gt.json"
        if f.is_file() and (split == "all" or f"_{split}_" in d.name):
            g = json.loads(f.read_text())
            g["name"] = d.name
            items.append(g)
    if not items:
        raise SystemExit(f"no gt.json for split {split!r} under {root}")
    return items


def read_frame(path: str, t: float, prep_crop: str | None) -> np.ndarray:
    cap = cv2.VideoCapture(path)
    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
    ok, f = cap.read()
    cap.release()
    if not ok:
        raise RuntimeError(f"cannot read {path}@{t}")
    if prep_crop:
        x, y, w, h = (int(v) for v in prep_crop.split(","))
        f = cv2.resize(f[y : y + h, x : x + w], (1920, 1080), interpolation=cv2.INTER_AREA)
    return f


def run_one(exp: dict, gts: list[dict], videos: dict, models_dir: str, threads: int | None, repeats: int) -> dict:
    det = load_detector(exp["detector"], models_dir, threads)
    plan = TilePlan.from_dict(exp["tiling"])
    prep = preprocess.get(exp.get("preprocess", "none"))
    conf, nms_iou = exp["conf"], exp["nms_iou"]
    sweep = sorted(set(exp.get("conf_sweep", [0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5]) + [conf]))
    infer_conf = min(sweep)
    frames: dict[tuple, list[dict]] = {}
    for g in gts:
        m = g["meta"]
        frames.setdefault((m["video"], m["t"], m.get("prep_crop")), []).append(g)
    lat, tot = [], np.zeros(3, int)
    abs_err, rows = [], []
    sweep_rows: list[dict] = []
    warm = True
    for (vname, t, pc), crops in frames.items():
        key = vname.split(".")[0] if vname.split(".")[0] in videos else next(k for k in videos if videos[k].endswith(vname))
        frame = read_frame(videos[key], t, pc)
        H, W = frame.shape[:2]
        windows = plan.windows(W, H, None)
        if warm:
            run_plan(det, prep(frame), windows, plan, infer_conf, nms_iou)
            warm = False
        for _ in range(repeats):
            t0 = time.perf_counter()
            dets = run_plan(det, prep(frame), windows, plan, infer_conf, nms_iou)
            lat.append(time.perf_counter() - t0)
        for g in crops:
            g["_dets"] = dets
    # Inference runs once at the lowest threshold and the sweep filters by score afterwards.
    # Greedy NMS never lets a lower box suppress a higher one, so the kept set is identical;
    # the only difference vs. re-running at a higher threshold is that low-score members may
    # have shifted a merged tile box slightly (score-weighted, so the effect is small).
    for c in sweep:
        tp = fp = fn = 0
        errs = []
        for g in gts:
            d = g["_dets"]
            pb = d.boxes[(d.classes == PERSON) & (d.scores >= c)]
            cx, cy, cw, ch = g["meta"]["crop"]
            gxy = np.array([p["xy"] for p in g["points"] if p["class"] == "person"], np.float64).reshape(-1, 2)
            mt = match_points(pb - np.array([cx, cy, cx, cy], np.float32), gxy, (cw, ch), g.get("ignore", []))
            tp, fp, fn = tp + mt.tp, fp + mt.fp, fn + mt.fn
            errs.append(abs(mt.n_pred - mt.n_gt))
        p_, r_, f_ = prf(tp, fp, fn)
        sweep_rows.append({"conf": c, "precision": round(p_, 4), "recall": round(r_, 4), "f1": round(f_, 4), "count_mae": round(float(np.mean(errs)), 2)})
    for (vname, t, pc), crops in frames.items():
        for g in crops:
            d = g.pop("_dets")
            persons = d.boxes[(d.classes == PERSON) & (d.scores >= conf)]
            cx, cy, cw, ch = g["meta"]["crop"]
            pb = persons - np.array([cx, cy, cx, cy], np.float32)
            gxy = np.array([p["xy"] for p in g["points"] if p["class"] == "person"], np.float64).reshape(-1, 2)
            mt = match_points(pb, gxy, (cw, ch), g.get("ignore", []))
            tot += [mt.tp, mt.fp, mt.fn]
            abs_err.append(abs(mt.n_pred - mt.n_gt))
            rows.append({"crop": g["name"], "tp": mt.tp, "fp": mt.fp, "fn": mt.fn, "n_gt": mt.n_gt, "n_pred": mt.n_pred})
    p, r, f = prf(*tot)
    return {
        "experiment": exp["name"],
        "crops": len(rows),
        "frames": len(frames),
        "windows": len(plan.windows(1920, 1080, None)),
        "tp": int(tot[0]),
        "fp": int(tot[1]),
        "fn": int(tot[2]),
        "precision": round(p, 4),
        "recall": round(r, 4),
        "f1": round(f, 4),
        "count_mae": round(float(np.mean(abs_err)), 2),
        "count_mape": round(float(np.sum(abs_err) / max(1, sum(x["n_gt"] for x in rows))), 4),
        "detect_mean_ms": round(float(np.mean(lat) * 1e3), 1),
        "detect_p95_ms": round(float(np.percentile(lat, 95) * 1e3), 1),
        "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
        "per_crop": rows,
        "sweep": sweep_rows,
        "best_f1": max(sweep_rows, key=lambda r: r["f1"]) if sweep_rows else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--experiments", required=True)
    ap.add_argument("--gt-root", required=True)
    ap.add_argument("--split", default="test", choices=["tune", "test", "all"])
    ap.add_argument("--video", action="append", required=True, help="key=path; key = video file stem")
    ap.add_argument("--models-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--threads", type=int, default=None)
    ap.add_argument("--repeats", type=int, default=2)
    ap.add_argument("--child", help=argparse.SUPPRESS)
    args = ap.parse_args()

    videos = dict(v.split("=", 1) for v in args.video)
    exps = json.loads(Path(args.experiments).read_text())
    gts = load_gt(Path(args.gt_root), args.split)
    if args.child:
        exp = next(e for e in exps if e["name"] == args.child)
        print(json.dumps(run_one(exp, gts, videos, args.models_dir, args.threads, args.repeats)))
        return 0

    out = Path(args.out)
    results = []
    for exp in exps:
        if args.only and exp["name"] not in args.only:
            continue
        cmd = [sys.executable, __file__, "--child", exp["name"]] + [a for a in sys.argv[1:] if a != "--only" and a not in (args.only or [])]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            print(f"[{exp['name']}] FAILED\n{proc.stderr[-2000:]}", file=sys.stderr)
            continue
        res = json.loads(proc.stdout.strip().splitlines()[-1])
        res["split"] = args.split
        results.append(res)
        print(f"{res['experiment']:<34} P={res['precision']:.3f} R={res['recall']:.3f} F1={res['f1']:.3f} "
              f"cMAE={res['count_mae']:.1f} det={res['detect_mean_ms']:.0f}/{res['detect_p95_ms']:.0f}ms rss={res['peak_rss_mb']:.0f}MB", flush=True)
    keys = [k for k in results[0] if k != "per_crop"] if results else []
    write_header = not out.exists()
    with open(out, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        if write_header:
            w.writeheader()
        for r in results:
            w.writerow({k: r[k] for k in keys})
    with open(out.with_suffix(".jsonl"), "a") as f:
        for r in results:
            f.write(json.dumps(r) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
