"""Produce local segmentation masks, calibration diagnostics and reviewed camera/zone inputs."""

import argparse
import json
from pathlib import Path

import cv2 as cv
import numpy as np

from calibration import Anchors, calibrate, dimensions
from geometry import (Segmenter, export_overlay, guide_for, normalized, polygon_mask,
                      read_image, reduce, surface_profile, usable_space)
from inventory import write_json


def sample_frames(path, duration, count):
    capture = cv.VideoCapture(str(path))
    try:
        frames = []
        for seconds in np.linspace(min(30, duration/5), min(90, duration*.8), count):
            capture.set(cv.CAP_PROP_POS_MSEC, seconds*1000)
            valid, frame = capture.read()
            if valid:
                frames.append(reduce(frame))
        if not frames:
            raise ValueError("No reference frames decoded")
        return frames
    finally:
        capture.release()


def camera_config(scene, root, kind, guide=None, counting=None, frame=None):
    camera = {"id": scene["camera_id"], "name": f"DriveHack {scene['id']:02}",
              "source": {"type": "file", "uri": str(root / scene["video"])},
              "location": scene["location"], "enabled": True, "target_fps": 2, "adaptive_fps": False}
    zones = []
    if guide is not None:
        for name, points, zone_type in [("control-roi", guide, "polygon"), ("control-line", counting, "line")]:
            zones.append({"id": name, "name": name, "type": zone_type, "camera_id": camera["id"],
                          "enabled": True, "points": normalized(points, frame.shape)})
    return {"camera": camera, "zones": zones, "space_type": kind}


def survey(args):
    manifest = json.loads(args.manifest.read_text())
    root = Path(manifest["root"])
    notes = json.loads(args.notes.read_text()) if args.notes else {}
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    segmenter = Segmenter(args.segmentation_model)
    anchors = Anchors(args.vision_model)
    results, cameras = [], []
    for scene in manifest["scenes"]:
        number = scene["id"]
        note = notes.get(str(number), {})
        kind = note.get("type", "sidewalk")
        row = {"id": number, "space_type": kind, "scene_notes": note.get("notes"),
               "geometry": None, "geometry_status": "unavailable",
               "calibration": {"quality": "unavailable"}}
        config = camera_config(scene, root, kind)
        try:
            frames = sample_frames(root / scene["video"], scene["duration_seconds"], args.samples)
            frame = frames[0]
            annotation = reduce(read_image(root / scene["annotation"]))
            axis, width, guide, alignment = guide_for(annotation, frame, note.get("frame_axes"))
            row["reference_alignment"] = alignment
            labels = [segmenter.detect(item) for item in frames]
            mask, stripe_count = usable_space(frames, labels, guide, width, kind)
            centerline, width_px, counting = surface_profile(mask, axis, width)
            candidate_counting = counting if counting is not None else width
            config = camera_config(scene, root, kind, guide, candidate_counting, frame)
            row["counting_line_method"] = "usable_mask_midpoint" if counting is not None else "reviewed_scope_reference"
            corridor = polygon_mask(frame.shape, guide)
            row["usable_image_fraction"] = float(mask.sum()/corridor.sum())
            row["crosswalk_stripe_support"] = stripe_count if kind == "crosswalk" else None
            row["centerline"] = normalized(centerline, frame.shape) if centerline else []
            row["width_image_px_at_960"] = width_px
            row["usable_area_image_px_at_960"] = int(mask.sum())
            row["mask_file"] = f"scene-{number:02}-mask.png"
            cv.imwrite(str(output / row["mask_file"]), mask * 255)
            export_overlay(frame, output/f"scene-{number:02}-overlay.jpg", axis, width, guide, mask, candidate_counting)
            detections = [box for item in frames for box in anchors.detect(item)]
            row["vision_sample"] = {"frames": len(frames),
                                    "person_detections": sum(box[0] == 0 for box in detections),
                                    "small_person_detections_lt_32px_at_960": sum(
                                        box[0] == 0 and box[4]-box[3] < 32 for box in detections)}
            row["calibration"], projector = calibrate(frame, axis, width, detections)
            if centerline and mask.sum() >= 0.10 * corridor.sum():
                row["geometry_status"] = "image_space"
                row["geometry"] = {"length_m": None, "width_m": None, "area_m2": None}
                if projector is not None:
                    try:
                        row["geometry"] = dimensions(projector, axis, mask)
                        row["geometry_status"] = "metric_provisional"
                    except ValueError as exc:
                        row["calibration"].update(quality="unavailable", reason=str(exc))
            else:
                row["geometry_failure"] = "insufficient_useful_surface"
        except (ValueError, RuntimeError, cv.error) as exc:
            row["geometry_failure"] = str(exc)
        results.append(row)
        cameras.append(config)
        write_json(output / "geometry.json", results)
        write_json(output / "camera-import.json", {"benchmark_only": True, "cameras": cameras})
        print(number, row["geometry_status"], row["calibration"].get("reason"), flush=True)
    by_number = {row["id"]: row for row in results}
    for scene in manifest["scenes"]:
        row = by_number[scene["id"]]
        scene.update(space_type=row["space_type"], scene_notes=row["scene_notes"],
                     reference_alignment=row.get("reference_alignment"),
                     geometry_status=row["geometry_status"])
    write_json(output / "survey-manifest.json", manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--segmentation-model", type=Path, required=True)
    parser.add_argument("--vision-model", type=Path, required=True)
    parser.add_argument("--notes", type=Path, help="Local scene labels and optional normalized frame_axes")
    parser.add_argument("--samples", type=int, default=3, choices=range(3, 10))
    survey(parser.parse_args())


if __name__ == "__main__":
    main()
