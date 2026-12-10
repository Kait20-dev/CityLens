"""Run the existing calibration cascade on inventoried evidence, preserving local artifacts."""

import argparse
import json
import sys
from pathlib import Path

import cv2 as cv
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "research/calibration"))
from collections import Counter

from area import projected_area
from citylens_calib.cli import run_calibration
from citylens_calib.integration import normalized_to_ground
from citylens_calib.measure import mask_to_regions
from citylens_calib.observations import (
    filter_people,
    filter_vehicles,
    load_tracks_jsonl,
)
from citylens_calib.pipeline import Settings

parser = argparse.ArgumentParser()
parser.add_argument("scene", type=int)
parser.add_argument("--bootstrap", type=int, default=30)
parser.add_argument(
    "--mask-mode", choices=["reference", "automatic"], default="reference"
)
args = parser.parse_args()
folder = ROOT / f"dataset.local/geometry-final/scene-{args.scene:02}"
diag = json.loads((folder / "diagnostic.json").read_text())
frame = cv.imread(str(folder / "frame.jpg"))
size = frame.shape[1], frame.shape[0]
mask_path = (
    diag["reference_mask"] if args.mask_mode == "reference" else diag["automatic_mask"]
)
if not mask_path:
    raise ValueError("No mask for requested mode")
mask = cv.imread(mask_path, cv.IMREAD_GRAYSCALE)
mask = cv.resize(mask, size, interpolation=cv.INTER_NEAREST)
regions = mask_to_regions(mask > 127)
if not regions:
    raise ValueError("Mask has no usable area")
raw_boxes = load_tracks_jsonl(folder / "evidence.jsonl", size)
people = filter_people(raw_boxes, size)
cars = filter_vehicles(raw_boxes, size)
counts = Counter((b.kind, b.track) for b in people + cars)
boxes = [b for b in people + cars if counts[(b.kind, b.track)] >= 4]
out = folder / args.mask_mode
out.mkdir(exist_ok=True)
cv.imwrite(str(out / "occupancy-mask.png"), mask)
report = run_calibration(
    [frame],
    boxes,
    regions,
    max(regions, key=lambda r: cv.contourArea(r.outer.astype(np.float32))).outer,
    None,
    out,
    camera_id=diag["camera_id"],
    zone_id=diag["zone_id"],
    space_type="other",
    settings=Settings(bootstrap=args.bootstrap),
)
if report["status"] in {"valid", "degraded"}:
    matrix = np.asarray(report["homography_image_to_ground"], dtype=float)
    exact_area = projected_area(mask > 127, matrix)
    approximation = report["dimensions"]["area_m2"]
    report["raster_area_m2"] = exact_area
    report["contour_area_m2"] = approximation
    report["raster_contour_relative_difference"] = abs(exact_area / approximation - 1)
    report["raster_area_note"] = (
        "Exact pixel-footprint projection; calibration ranges refer to contour approximation."
    )
    config = {
        "id": diag["camera_id"],
        "image_to_ground": normalized_to_ground(matrix, size).tolist(),
        "coverage_basis": "ground",
        "calibration_status": report["status"],
        "counting_zone_ids": diag["counting_zone_ids"],
        "occupancy_mask": str(out / "occupancy-mask.png"),
        "image_size": size,
        "provenance": args.mask_mode,
    }
    # Engine expects a flat row-major homography.
    config["image_to_ground"] = np.asarray(config["image_to_ground"]).ravel().tolist()
    (out / "candidate-projection.local.json").write_text(json.dumps(config, indent=2))
    from citylens_calib.export import write_json

    write_json(out / "calibration.json", report)
geometry = json.loads((out / "geometry.json").read_text())
geometry["counting_zone_ids"] = diag["counting_zone_ids"]
geometry["version"] = 2
(out / "geometry.json").write_text(json.dumps(geometry, indent=2))
print(
    json.dumps(
        {
            k: report.get(k)
            for k in [
                "status",
                "method",
                "reason",
                "dimensions",
                "ranges",
                "candidates",
            ]
        },
        default=str,
    ),
    flush=True,
)
