"""Agreement and speed of two detector profiles on the same frames (e.g. TensorRT FP16 vs CUDA FP32).

    python workers/live_stream/tools/compare_profiles.py frames_dir \
        --ref workers/live_stream/configs/live_cuda.json --test workers/live_stream/configs/live_trt.json \
        --scene workers/live_stream/configs/scene_rutube_live_01.json --models-dir <models>

Agreement: reference detections with score >= --min-score are matched one-to-one to
test detections of the same class (IoU >= 0.5, Hungarian). Reported per class:
matched share of reference boxes, test boxes without a reference match, mean IoU.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import linear_sum_assignment

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from citylens_live import gpu  # noqa: E402  (also puts the engine on sys.path)
from citylens_vision.boxes import pairwise_iou  # noqa: E402
from citylens_vision.pipeline import FrameProcessor, load_profile, load_scene  # noqa: E402
from citylens_vision.types import CLASS_NAMES  # noqa: E402


def run(profile_path: str, frames: list[np.ndarray], scene_path: str, models: str, work: Path):
    prof = load_profile(profile_path)
    gpu.prepare(prof["detector"].get("device", "cpu"), work / "trt-cache")
    h, w = frames[0].shape[:2]
    fp = FrameProcessor(prof, models, w, h, load_scene(scene_path, w, h))
    t = time.perf_counter()
    fp.detect(frames[0])  # warm-up / engine build
    build_s = time.perf_counter() - t
    for _ in range(3):
        fp.detect(frames[0])
    out, times = [], []
    for f in frames:
        t = time.perf_counter()
        out.append(fp.detect(f))
        times.append(time.perf_counter() - t)
    provider = fp.detector.session.get_providers()[0]
    return prof["name"], provider, out, times, build_s


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("frames_dir")
    ap.add_argument("--ref", required=True)
    ap.add_argument("--test", required=True)
    ap.add_argument("--scene", required=True)
    ap.add_argument("--models-dir", required=True)
    ap.add_argument("--min-score", type=float, default=0.25)
    ap.add_argument("--work-dir", default="dataset.local/live-stream")
    ap.add_argument("--json-out")
    a = ap.parse_args()
    paths = sorted(Path(a.frames_dir).glob("*.jpg"))
    frames = [cv2.imread(str(p)) for p in paths]
    if not frames:
        raise SystemExit("no *.jpg frames")
    work = Path(a.work_dir)
    ref = run(a.ref, frames, a.scene, a.models_dir, work)
    test = run(a.test, frames, a.scene, a.models_dir, work)
    stats: dict[str, dict] = {}
    for dr, dt in zip(ref[2], test[2]):
        for c in range(len(CLASS_NAMES)):
            r = dr.subset((dr.classes == c) & (dr.scores >= a.min_score))
            s = dt.subset((dt.classes == c) & (dt.scores >= a.min_score))
            if len(r) == 0 and len(s) == 0:
                continue
            st = stats.setdefault(CLASS_NAMES[c], {"ref": 0, "test": 0, "matched": 0, "iou_sum": 0.0})
            st["ref"] += len(r)
            st["test"] += len(s)
            if len(r) and len(s):
                iou = pairwise_iou(r.boxes, s.boxes)
                ri, si = linear_sum_assignment(-iou)
                ok = iou[ri, si] >= 0.5
                st["matched"] += int(ok.sum())
                st["iou_sum"] += float(iou[ri, si][ok].sum())
    report = {"frames": len(frames), "min_score": a.min_score, "classes": {}}
    for name, (pname, prov, _, times, build) in (("ref", ref), ("test", test)):
        report[name] = {"profile": pname, "provider": prov, "first_call_s": round(build, 1),
                        "detect_p50_ms": round(float(np.percentile(times, 50)) * 1e3, 1),
                        "detect_p95_ms": round(float(np.percentile(times, 95)) * 1e3, 1)}
    for cls, st in stats.items():
        report["classes"][cls] = {
            "ref_boxes": st["ref"], "test_boxes": st["test"],
            "ref_matched_share": round(st["matched"] / st["ref"], 4) if st["ref"] else None,
            "test_unmatched": st["test"] - st["matched"],
            "mean_iou_matched": round(st["iou_sum"] / st["matched"], 4) if st["matched"] else None,
        }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if a.json_out:
        Path(a.json_out).write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
