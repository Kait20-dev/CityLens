"""Produce local recovery tables after calibration; references never enter the solver."""

import argparse
import csv
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

import cv2 as cv
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "research/calibration"), str(Path(__file__).parent)]
from area import projected_area
from citylens_calib.camera import Camera
from citylens_calib.integration import normalized_to_ground
from citylens_calib.measure import mask_to_regions
from citylens_calib.viz import _ground_grid

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "--approved-scene",
    action="append",
    type=int,
    default=[],
    help="Explicitly reviewed reference region; never selected by fitting",
)
args = parser.parse_args()
out = ROOT / "dataset.local/geometry-final"
plan = json.loads((out / "visibility/plan.json").read_text())
source = out / "visibility/results-final.jsonl"
results = [json.loads(line) for line in source.read_text().splitlines()]
if len(results) != len(plan) or {r["name"] for r in results} != {
    r["name"] for r in plan
}:
    raise SystemExit("Visibility run incomplete; wait before creating final tables")
diagnostics = json.loads((out / "diagnostics.json").read_text())
references = {
    r["id"]: r["reference"]
    for r in json.loads((ROOT / "dataset.local/manifest.json").read_text())["scenes"]
}
geometry = []
matrices = {}
cameras = {}
for diag in diagnostics:
    n = diag["scene"]
    folder = out / f"scene-{n:02}"
    path = folder / "reference/calibration.json"
    report = json.loads(path.read_text()) if path.exists() else {}
    row = {
        **{
            key: diag.get(key)
            for key in ["scene", "camera_id", "person_tracks", "car_tracks", "segments"]
        },
        "mode": "organizer_defined_region_auto_calibration",
        "status": report.get("status", "not_optimized"),
        "method": report.get("method"),
        "reason": report.get("reason", diag["candidate_reason"]),
    }
    for kind in ("length_m", "width_m", "area_m2"):
        row[kind] = report.get("dimensions", {}).get(kind)
        bounds = report.get("ranges", {}).get(kind) or [None, None]
        row[kind + "_min"], row[kind + "_max"] = bounds
    ref = references[n]
    row["reference_length_m"] = ref.get("length_m")
    row["reference_width_m"] = ref.get("width_m")
    row["reference_rectangle_area_m2"] = ref.get("length_m", 0) * ref.get("width_m", 0)
    for kind in ("length_m", "width_m"):
        predicted = row[kind]
        target = ref.get(kind)
        row[kind + "_absolute_error"] = (
            abs(predicted - target) if predicted is not None and target else None
        )
        row[kind + "_relative_error_pct"] = (
            100 * abs(predicted - target) / target
            if predicted is not None and target
            else None
        )
    row["comparison_scope"] = (
        "reference drawn region; automatic principal-axis length; axis interpretation requires review"
    )
    row["candidate_methods"] = json.dumps(
        [
            {"method": c["method"], "status": c["status"], "reason": c.get("reason")}
            for c in report.get("candidates", [])
        ]
    )
    if report.get("status") in ("valid", "degraded") and report.get(
        "homography_image_to_ground"
    ):
        matrix = np.asarray(report["homography_image_to_ground"], float)
        mask = cv.imread(
            str(folder / "reference/occupancy-mask.png"), cv.IMREAD_GRAYSCALE
        )
        row["raster_area_m2"] = projected_area(mask > 127, matrix)
        row["contour_area_m2"] = row["area_m2"]
        ratio = row["raster_area_m2"] / row["contour_area_m2"]
        row["area_m2"] = row["raster_area_m2"]
        row["width_m"] = row["area_m2"] / row["length_m"]
        # Transfer relative bootstrap uncertainty to exact-mask measurement.
        # These are conditional ranges, not independently bootstrapped raster bounds.
        for kind in ("area_m2", "width_m"):
            row[kind + "_min"] *= ratio
            row[kind + "_max"] *= ratio
        row["range_note"] = (
            "contour bootstrap relative intervals transferred to raster area"
        )
        approved = n in args.approved_scene
        row["release_status"] = (
            "reviewed_reference_region" if approved else "research_only"
        )
        if approved:
            matrices[n] = matrix
        payload = json.loads((folder / "reference/geometry.json").read_text())
        for kind in ("area_m2", "length_m", "width_m"):
            payload[kind] = row[kind] if approved else None
        if not approved:
            payload.update(
                data_quality="unavailable", confidence=None, uncertainty=None
            )
        if approved and payload.get("uncertainty"):
            # Existing Backend expects ordered uncertainty magnitudes. Use a
            # conservative symmetric envelope; keep asymmetric ranges in CSV.
            envelope = max(payload["uncertainty"].values())
            payload["uncertainty"] = {
                "relative_min": envelope,
                "relative_max": envelope,
            }
        payload["space_type"] = "other"  # ROI type was not independently classified.
        (folder / "reference/backend-geometry.local.json").write_text(
            json.dumps(payload, indent=2)
        )
        row["rectangle_area_absolute_difference"] = abs(
            row["raster_area_m2"] - row["reference_rectangle_area_m2"]
        )
        row["rectangle_comparison_note"] = (
            "rectangle approximation; not useful-area ground truth"
        )
        camera = report["camera"]
        cam = Camera(
            camera["focal_px"],
            np.radians(camera["tilt_deg"]),
            np.radians(camera["roll_deg"]),
            camera["height_m"],
            camera["principal_point_px"][0],
            camera["principal_point_px"][1],
            *camera["image_size_px"],
        )
        if approved:
            cameras[n] = cam
        image = cv.imread(str(folder / "frame.jpg"))
        for a, b in _ground_grid(cam, mask_to_regions(mask > 127), 1.0):
            points = cam.project(np.array([a, b]))
            if np.isfinite(points).all() and np.abs(points).max() < 100000:
                cv.line(
                    image,
                    tuple(np.rint(points[0]).astype(int)),
                    tuple(np.rint(points[1]).astype(int)),
                    (0, 200, 255),
                    1,
                )
        cv.imwrite(str(folder / "reference/grid-1m.jpg"), image)
        config = {
            "id": diag["camera_id"],
            "image_to_ground": normalized_to_ground(matrix, diag["image_size"])
            .ravel()
            .tolist(),
            "calibration_status": report["status"] if approved else "unavailable",
            "research_only": not approved,
            "geometry_version": 2,
            "zone_id": diag["zone_id"],
            "mask_sha256": hashlib.sha256(
                (folder / "reference/occupancy-mask.png").read_bytes()
            ).hexdigest(),
            "counting_zone_ids": diag["counting_zone_ids"],
            "occupancy_mask": str(folder / "reference/occupancy-mask.png"),
            "provenance": "organizer_defined_region",
        }
        if not approved:
            config.pop("image_to_ground")
        (folder / "reference/camera-geometry.local.json").write_text(
            json.dumps(config, indent=2)
        )
    # Recompute comparisons for exact raster area / mean useful width.
    for kind in ("length_m", "width_m"):
        predicted, target = row[kind], ref.get(kind)
        row[kind + "_absolute_error"] = (
            abs(predicted - target) if predicted is not None and target else None
        )
        row[kind + "_relative_error_pct"] = (
            100 * abs(predicted - target) / target
            if predicted is not None and target
            else None
        )
    automatic = (
        cv.imread(diag["automatic_mask"], cv.IMREAD_GRAYSCALE)
        if diag.get("automatic_mask")
        else None
    )
    reference = cv.imread(diag["reference_mask"], cv.IMREAD_GRAYSCALE)
    if automatic is not None and reference is not None:
        automatic = (
            cv.resize(automatic, reference.shape[1::-1], interpolation=cv.INTER_NEAREST)
            > 127
        )
        reference = reference > 127
        row["automatic_reference_mask_iou"] = float(
            np.count_nonzero(automatic & reference)
            / max(1, np.count_nonzero(automatic | reference))
        )
        row["segmentation_comparison_note"] = (
            "different spatial extents: IoU is overlap diagnostic, not accuracy score"
        )
    # Count independent IDs with >=4 surviving observations, matching fitting.
    from citylens_calib.observations import (
        filter_people,
        filter_vehicles,
        load_tracks_jsonl,
    )

    boxes = load_tracks_jsonl(folder / "evidence.jsonl", diag["image_size"])
    for kind, selected in (
        ("person", filter_people(boxes, diag["image_size"])),
        ("car", filter_vehicles(boxes, diag["image_size"])),
    ):
        counts = Counter(b.track for b in selected)
        row[kind + "_stable_tracks"] = sum(v >= 4 for v in counts.values())
    geometry.append(row)


def write_table(path, rows):
    fields = sorted({key for row in rows for key in row})
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


automatic_geometry = []
for diag in diagnostics:
    folder = out / f"scene-{diag['scene']:02}/automatic"
    if not (folder / "calibration.json").exists():
        continue
    report = json.loads((folder / "calibration.json").read_text())
    row = {
        "scene": diag["scene"],
        "mode": "fully_automatic",
        "status": report["status"],
        "release_status": "research_only",
        "method": report.get("method"),
        "reason": "automatic_mask_not_same_physical_reference_region",
        "comparison_scope": "no matched reference; reference dimensions deliberately omitted",
    }
    row.update(report.get("dimensions", {}))
    if row.get("area_m2"):
        mask = cv.imread(str(folder / "occupancy-mask.png"), cv.IMREAD_GRAYSCALE)
        row["contour_area_m2"] = row["area_m2"]
        row["area_m2"] = projected_area(
            mask > 127, report["homography_image_to_ground"]
        )
        row["width_m"] = row["area_m2"] / row["length_m"]
        ratio = row["area_m2"] / row["contour_area_m2"]
        for kind in ("area_m2", "length_m", "width_m"):
            low, high = report["ranges"][kind]
            row[kind + "_min"] = low * (ratio if kind != "length_m" else 1)
            row[kind + "_max"] = high * (ratio if kind != "length_m" else 1)
    automatic_geometry.append(row)
    # Never activate unreviewed full-scene masks by copying a fitting artifact.
    if (folder / "camera-geometry.local.json").exists():
        config = json.loads((folder / "camera-geometry.local.json").read_text())
        config.pop("image_to_ground", None)
        config.update(research_only=True, calibration_status="unavailable")
        (folder / "camera-geometry.local.json").write_text(json.dumps(config, indent=2))
write_table(out / "geometry-benchmark.csv", geometry + automatic_geometry)
visibility = []
source = out / "visibility/results-final.jsonl"
for line in source.read_text().splitlines():
    row = json.loads(line)
    row["scenario"] = (
        "controlled"
        if row["name"].startswith("scene-")
        and not row["name"].endswith("real_temporal")
        else "real"
    )
    if row["name"].startswith("scene-"):
        n = int(row["name"].split("-")[1])
        if n in matrices and not row["camera_shift"]:
            diag = diagnostics[n - 1]
            base = out / "visibility" / f"scene-{n:02}"
            mask = cv.imread(str(base / "roi.png"), cv.IMREAD_GRAYSCALE) > 0
            kind = row["name"][9:]
            overlay = base / (
                "real-temporal-overlay.jpg"
                if kind == "real_temporal"
                else f"{kind}-overlay.jpg"
            )
            bad = cv.imread(str(overlay) + ".mask.png", cv.IMREAD_GRAYSCALE)
            if bad is not None:
                total = projected_area(mask, matrices[n])
                lost = projected_area(mask & (bad > 0), matrices[n])
                row.update(
                    visible_ground_area_m2=total - lost,
                    problem_ground_area_m2=lost,
                    ground_fraction=1 - lost / total,
                )
                # Combined local visualization: same mask, metric grid and reasons.
                picture = cv.imread(str(overlay))
                for a, b in _ground_grid(cameras[n], mask_to_regions(mask), 1.0):
                    points = cameras[n].project(np.array([a, b]))
                    if np.isfinite(points).all() and np.abs(points).max() < 100000:
                        cv.line(
                            picture,
                            tuple(np.rint(points[0]).astype(int)),
                            tuple(np.rint(points[1]).astype(int)),
                            (0, 210, 255),
                            1,
                        )
                label = (
                    f"S={total:.2f}m2 usable={total - lost:.2f}m2 "
                    f"ground={1 - lost / total:.3f} pixel={row['visible_image_fraction']:.3f}"
                )
                cv.putText(
                    picture,
                    label,
                    (8, 48),
                    cv.FONT_HERSHEY_SIMPLEX,
                    0.6,
                    (255, 255, 255),
                    2,
                )
                cv.putText(
                    picture,
                    "issues=" + ",".join(row["issues"]),
                    (8, 72),
                    cv.FONT_HERSHEY_SIMPLEX,
                    0.6,
                    (255, 255, 255),
                    2,
                )
                cv.imwrite(str(overlay).replace(".jpg", "-metric.jpg"), picture)
    row["problem_polygons"] = json.dumps(row.get("problem_polygons", []))
    row["issues"] = json.dumps(row["issues"])
    visibility.append(row)
write_table(out / "visibility-benchmark.csv", visibility)
(out / "summary.json").write_text(
    json.dumps(
        {
            "geometry": geometry,
            "automatic_geometry": automatic_geometry,
            "visibility": visibility,
        },
        indent=2,
    )
)
success = sum(row["status"] in ("valid", "degraded") for row in geometry)
print(f"Metric results {success}/{len(geometry)}")
for row in geometry:
    print(row["scene"], row["status"], row["method"], row["reason"])
