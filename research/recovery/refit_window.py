"""Refit a single observation window with existing gates; no cross-window identity pooling."""

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import cv2 as cv
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "research/calibration"))
import itertools

from area import projected_area
from citylens_calib.cli import run_calibration
from citylens_calib.export import write_json
from citylens_calib.measure import mask_to_regions
from citylens_calib.observations import (
    filter_people,
    filter_vehicles,
    load_tracks_jsonl,
)
from citylens_calib.pipeline import Settings


def screen_tracklets(boxes, size):
    groups = defaultdict(list)
    for box in filter_people(boxes, size) + filter_vehicles(boxes, size):
        groups[box.track].append(box)
    groups = {
        k: sorted(v, key=lambda b: b.frame) for k, v in groups.items() if len(v) >= 4
    }
    rejected = {}
    for key, chain in groups.items():
        jumps = [
            np.linalg.norm(b.foot - a.foot) / max(1, min(a.h, b.h))
            for a, b in itertools.pairwise(chain)
            if b.frame - a.frame <= 2
        ]
        if jumps and max(jumps) > (0.8 if chain[0].kind == "person" else 2.0):
            rejected[key] = "abrupt_motion_possible_id_switch"
    for key, chain in groups.items():
        if chain[0].kind == "car":
            displacement = np.linalg.norm(chain[-1].foot - chain[0].foot)
            if displacement < np.median([b.h for b in chain]):
                rejected[key] = "stationary_or_jittering_car_no_independent_heading"
    # Ambiguous continuation: discard both tracklets rather than count as two supports.
    for ka, a in groups.items():
        for kb, b in groups.items():
            if ka == kb or a[0].kind != b[0].kind:
                continue
            gap = b[0].frame - a[-1].frame
            if 0 <= gap <= 6 and np.linalg.norm(a[-1].foot - b[0].foot) < max(
                a[-1].h, b[0].h
            ):
                rejected[ka] = rejected[kb] = "possible_fragmented_same_object"
    return [b for k, v in groups.items() if k not in rejected for b in v], rejected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("window", type=Path)
    parser.add_argument("--reviewed-supports", type=Path)
    args = parser.parse_args()
    summary = json.loads((args.window / "summary.json").read_text())
    n = summary["scene"]
    diag = json.loads(
        (
            ROOT / f"dataset.local/geometry-final/scene-{n:02}/diagnostic.json"
        ).read_text()
    )
    metadata = json.loads((args.window / "sampling.json").read_text())
    size = tuple(metadata["image_size"])
    boxes = load_tracks_jsonl(args.window / "tracks.jsonl", size)
    boxes, rejected = screen_tracklets(boxes, size)
    if args.reviewed_supports:
        review = json.loads(args.reviewed_supports.read_text())
        if review["window"] != args.window.name:
            raise ValueError("Review belongs to another window")
        boxes = [b for b in boxes if b.track in review["accepted_track_ids"]]
    counts = Counter(b.kind for b in {b.track: b for b in boxes}.values())
    out = args.window / ("refit-reviewed" if args.reviewed_supports else "refit")
    out.mkdir(exist_ok=True)
    write_json(
        out / "support-audit.local.json",
        {
            "counts": dict(counts),
            "screening_version": 2,
            "rejected": rejected,
            "reviewed": bool(args.reviewed_supports),
            "independence": "single window; conservative geometric screening; manual verification still required",
        },
    )
    if counts["person"] < 8 and counts["car"] < 3:
        write_json(
            out / "calibration.json",
            {
                "status": "unavailable",
                "reason": "insufficient_screened_supports",
                "dimensions": {},
                "ranges": {},
            },
        )
        print(
            n,
            args.window.name,
            "insufficient_screened_supports",
            dict(counts),
            flush=True,
        )
        return
    cap = cv.VideoCapture(str(args.window / "sampled.avi"))
    frames = []
    for frame_index in np.linspace(0, len(metadata["source_times_s"]) - 1, 9).astype(
        int
    ):
        cap.set(cv.CAP_PROP_POS_FRAMES, int(frame_index))
        ok, im = cap.read()
        if ok:
            frames.append(im)
    cap.release()
    mask = cv.imread(diag["reference_mask"], cv.IMREAD_GRAYSCALE)
    mask = cv.resize(mask, size, interpolation=cv.INTER_NEAREST)
    regions = mask_to_regions(mask > 127)
    cv.imwrite(str(out / "occupancy-mask.png"), mask)
    report = run_calibration(
        frames,
        boxes,
        regions,
        max(regions, key=lambda r: cv.contourArea(r.outer.astype(np.float32))).outer,
        None,
        out,
        camera_id=diag["camera_id"],
        zone_id=diag["zone_id"],
        space_type="other",
        settings=Settings(bootstrap=30),
    )
    if report["status"] in {"valid", "degraded"}:
        report["raster_area_m2"] = projected_area(
            mask > 127, report["homography_image_to_ground"]
        )
        report["raster_mean_width_m"] = (
            report["raster_area_m2"] / report["dimensions"]["length_m"]
        )
    report["release_status"] = (
        "research_only_pending_external_and_independent_support_review"
    )
    report["evidence_window"] = {
        "start_s": summary["start_s"],
        "duration_s": summary["duration_s"],
        "fps": summary["sample_fps"],
    }
    write_json(out / "calibration.json", report)
    print(
        n,
        args.window.name,
        report["status"],
        report.get("method"),
        report.get("dimensions"),
        flush=True,
    )


if __name__ == "__main__":
    main()
