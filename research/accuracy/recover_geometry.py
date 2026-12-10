"""Keep assisted correspondence and annotation-free geometry as distinct local outputs."""

import argparse
import json
from pathlib import Path
import sys

import cv2 as cv
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dataset"))
from geometry import (
    Segmenter,
    export_overlay,
    guide_for,
    normalized,
    read_image,
    reduce,
    surface_profile,
)
from inventory import write_json
from survey import sample_frames

from automatic_geometry import auto_surface
from calibration_cascade import method_a, method_c, method_d, track_priors


def track_groups(trace, shape, usable):
    groups = {}
    points = []
    if not trace or not trace.exists():
        return groups, points
    h, w = shape[:2]
    for line in trace.read_text().splitlines():
        frame = json.loads(line)
        for t in frame["tracks"]:
            kind = t["class"]
            if kind not in {"person", "car"}:
                continue
            x, y, bw, bh = t["bbox"]
            foot_x, foot_y = (x + bw / 2) * (w - 1), (y + bh) * (h - 1)
            key = f"{frame['session']}:{t['id']}"
            if kind == "person":
                points.append((key, foot_x, foot_y))
            if not (0 <= foot_x < w and 0 <= foot_y < h):
                continue
            # Pedestrian scale comes from the same usable surface; cars are only a weak consistency check.
            if kind == "person" and not usable[int(foot_y), int(foot_x)]:
                continue
            groups.setdefault(key, []).append(
                (kind, t["score"], foot_x, y * (h - 1), foot_y)
            )
    return groups, points


def choose(attempts):
    # Independent ground control supersedes a prior-derived solution; partial C never wins over a full plane.
    for index in (3, 0, 2):
        result = attempts[index]
        if result["status"] in {"automatic", "assisted"}:
            return result
    return {
        "status": "unavailable",
        "method": None,
        "dimensions": {"width_m": None, "length_m": None, "area_m2": None},
        "reason": "no_supported_ground_scale",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("survey", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--segmentation-model", type=Path, required=True)
    parser.add_argument("--notes", type=Path)
    parser.add_argument("--automatic-only", action="store_true")
    parser.add_argument("--tracks", type=Path)
    parser.add_argument("--operator-evidence", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(args.manifest.read_text())
    root = Path(manifest["root"])
    notes = json.loads(args.notes.read_text()) if args.notes else {}
    evidence = (
        json.loads(args.operator_evidence.read_text()) if args.operator_evidence else {}
    )
    baseline = (
        {}
        if args.automatic_only
        else {
            row["id"]: row
            for row in json.loads((args.survey / "geometry.json").read_text())
        }
    )
    configs = (
        {}
        if args.automatic_only
        else {
            row["camera"]["id"]: row
            for row in json.loads((args.survey / "camera-import.json").read_text())[
                "cameras"
            ]
        }
    )
    segmenter = Segmenter(args.segmentation_model)
    results, local_configs = [], []
    for scene in manifest["scenes"]:
        number = scene["id"]
        scene_dir = args.output / f"scene-{number:02}"
        scene_dir.mkdir(exist_ok=True)
        old = baseline.get(number, {})
        row = {
            "scene": number,
            "camera_id": scene["camera_id"],
            "baseline_geometry": old.get("geometry_status"),
            "baseline_calibration": old.get("calibration"),
            "reference_scope": {
                "status": "not_requested" if args.automatic_only else "unavailable"
            },
            "annotation_free": {"status": "unavailable"},
        }
        local_config = {
            "camera_id": scene["camera_id"],
            "reference_zones": [],
            "automatic_zones": [],
        }
        try:
            frames = sample_frames(root / scene["video"], scene["duration_seconds"], 4)
            frame = frames[0]
            labels = [segmenter.detect(item) for item in frames]
            trace = (
                args.tracks / f"scene-{number:02}-roi-10/tracks.jsonl"
                if args.tracks
                else None
            )
            _, points = track_groups(
                trace, frame.shape, np.ones(frame.shape[:2], dtype=np.uint8)
            )
            auto, stripes, details = auto_surface(frames, labels, points)
            cv.imwrite(str(scene_dir / "auto-occupancy-mask.png"), auto * 255)
            cv.imwrite(str(scene_dir / "auto-stripe-candidates.png"), stripes * 255)
            overlay = frame.copy()
            overlay[auto > 0] = (overlay[auto > 0] * 0.5 + [10, 110, 15]).astype(
                np.uint8
            )
            overlay[stripes > 0] = (overlay[stripes > 0] * 0.5 + [110, 40, 5]).astype(
                np.uint8
            )
            cv.imwrite(str(scene_dir / "auto-overlay.jpg"), overlay)
            row["annotation_free"] = {
                **details,
                "status": "image_space" if np.any(auto) else "unavailable",
                "occupancy_geometry": "auto-occupancy-mask.png",
            }
            if np.any(auto):
                local_config["automatic_zones"] = [
                    {
                        "id": "automatic-roi",
                        "type": "polygon",
                        "points": [
                            {"x": 0, "y": 0},
                            {"x": 1, "y": 0},
                            {"x": 1, "y": 1},
                            {"x": 0, "y": 1},
                        ],
                        "mask_path": str(
                            (scene_dir / "auto-occupancy-mask.png").resolve()
                        ),
                    }
                ]
            if not args.automatic_only:
                annotation = reduce(read_image(root / scene["annotation"]))
                axis, width, guide, alignment = guide_for(
                    annotation, frame, notes.get(str(number), {}).get("frame_axes")
                )
                mask = (read_image(args.survey / old["mask_file"])[:, :, 0] > 0).astype(
                    np.uint8
                )
                groups, _ = track_groups(trace, frame.shape, mask)
                # Full support of the same pixels is used by both metric dimensions and runtime occupancy.
                cv.imwrite(str(scene_dir / "reference-occupancy-mask.png"), mask * 255)
                centerline, image_width, line = surface_profile(mask, axis, width)
                attempts = [
                    method_a(frames, axis, width, mask, groups),
                    track_priors(groups),
                    method_c(
                        frame,
                        mask,
                        width,
                        evidence.get(str(number), {}).get("structure"),
                    ),
                    method_d(mask, axis, evidence.get(str(number), {}).get("operator")),
                ]
                row["reference_scope"] = {
                    "status": "image_space" if centerline else "unavailable",
                    "guide_alignment": alignment,
                    "metric": choose(attempts),
                    "attempts": attempts,
                    "centerline": normalized(centerline, frame.shape)
                    if centerline
                    else [],
                    "section_width_image_px": image_width,
                    "usable_image_px": int(mask.sum()),
                    "reference_stroke_candidate_line": normalized(width, frame.shape),
                    "baseline_counting_line": next(
                        (
                            zone["points"]
                            for zone in configs[scene["camera_id"]]["zones"]
                            if zone["type"] == "line"
                        ),
                        None,
                    ),
                    "occupancy_geometry": "reference-occupancy-mask.png",
                }
                export_overlay(
                    frame,
                    scene_dir / "reference-overlay.jpg",
                    axis,
                    width,
                    guide,
                    mask,
                    line,
                )
                export_overlay(
                    frame,
                    scene_dir / "reference-gate-review.jpg",
                    axis,
                    width,
                    guide,
                    mask,
                    width,
                )
                reference_zones = (
                    [
                        {
                            **zone,
                            **(
                                {
                                    "mask_path": str(
                                        (
                                            scene_dir / "reference-occupancy-mask.png"
                                        ).resolve()
                                    )
                                }
                                if zone["type"] == "polygon"
                                else {}
                            ),
                        }
                        for zone in configs[scene["camera_id"]]["zones"]
                    ]
                    if np.any(mask)
                    else []
                )
                local_config["reference_zones"] = reference_zones
        except (ValueError, RuntimeError, cv.error, KeyError) as error:
            row["failure"] = str(error)
        local_configs.append(local_config)
        results.append(row)
        write_json(args.output / "geometry-recovery.json", results)
        write_json(
            args.output / "engine-zones.json",
            {
                "schema_version": 1,
                "local_only": True,
                "coordinate_space": "normalized_frame",
                "cameras": local_configs,
            },
        )
        state = (
            row["reference_scope"]
            .get("metric", {})
            .get("status", row["annotation_free"]["status"])
        )
        print(number, row.get("failure") or state, flush=True)


if __name__ == "__main__":
    main()
