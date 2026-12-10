"""Inventory existing real-scene evidence before any camera optimization."""

import json
import sys
from pathlib import Path

import cv2 as cv
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "research/calibration"))
from citylens_calib.export import write_json
from citylens_calib.lines import background, extract_segments, find_families
from citylens_calib.observations import (
    filter_people,
    filter_vehicles,
    load_tracks_jsonl,
    straight_trajectories,
)

out = ROOT / "dataset.local/geometry-final"
out.mkdir(exist_ok=True, parents=True)
manifest = json.loads((ROOT / "dataset.local/manifest.json").read_text())
plans = json.loads((ROOT / "dataset.local/accuracy/debug-plan.json").read_text())
rows = []
for scene in manifest["scenes"]:
    number = scene["id"]
    folder = out / f"scene-{number:02}"
    folder.mkdir(exist_ok=True)
    if (folder / "diagnostic.json").exists():
        rows.append(json.loads((folder / "diagnostic.json").read_text()))
        continue
    source = Path(manifest["root"]) / scene["video"]
    trace = (
        ROOT
        / f"dataset.local/accuracy/debug-videos/scene-{number:02}-debug-5s/tracks.jsonl"
    )
    if number in (5, 7):
        trace = (
            ROOT
            / f"dataset.local/accuracy/full-{number:02}/scene-{number:02}-roi-5-900s/tracks.jsonl"
        )
    raw = (
        [json.loads(line) for line in trace.read_text().splitlines()]
        if trace.exists()
        else []
    )
    raw = [r for r in raw if r["time_s"] <= 60]
    copied = folder / "evidence.jsonl"
    copied.write_text("".join(json.dumps(r) + "\n" for r in raw))
    cap = cv.VideoCapture(str(source))
    frames = []
    last = raw[-1]["time_s"] if raw else 5
    for t in np.linspace(0, last, 9):
        cap.set(cv.CAP_PROP_POS_MSEC, float(t) * 1000)
        ok, im = cap.read()
        if ok:
            frames.append(im)
    cap.release()
    if not frames:
        rows.append({"scene": number, "available": False})
        continue
    still = background(frames)
    cv.imwrite(str(folder / "frame.jpg"), still)
    size = still.shape[1], still.shape[0]
    boxes = load_tracks_jsonl(copied, size)
    people = filter_people(boxes, size)
    cars = filter_vehicles(boxes, size)
    segments = extract_segments(still)
    trajectories = straight_trajectories(cars)
    pool = np.concatenate([segments, trajectories]) if len(trajectories) else segments
    families = find_families(pool, size)
    config = plans[number - 1]["config"]
    zone = next(z for z in config["zones"] if z["type"] == "polygon")
    reference = Path(zone.get("mask_path", folder / "reference-mask.png"))
    if "mask_path" not in zone:
        mask = np.zeros(still.shape[:2], np.uint8)
        points = np.array(
            [[p["x"] * (size[0] - 1), p["y"] * (size[1] - 1)] for p in zone["points"]],
            np.int32,
        )
        cv.fillPoly(mask, [points], 255)
        cv.imwrite(str(reference), mask)
    automatic = (
        ROOT
        / f"dataset.local/accuracy/geometry-no-annotations/scene-{number:02}/auto-occupancy-mask.png"
    )
    row = {
        "scene": number,
        "available": True,
        "image_size": list(size),
        "evidence_source": str(trace.relative_to(ROOT)),
        "duration_s": last,
        "person_tracks": len({b.track for b in people}),
        "person_boxes": len(people),
        "car_tracks": len({b.track for b in cars}),
        "car_trajectories": len(trajectories),
        "segments": len(segments),
        "line_families": [
            {"role": f.role, "segments": len(f.segments)} for f in families
        ],
        "reference_mask": str(reference),
        "automatic_mask": str(automatic) if automatic.exists() else None,
        "camera_id": scene["camera_id"],
        "zone_id": zone["id"],
        "counting_zone_ids": [z["id"] for z in config["zones"] if z["type"] == "line"],
        "box_count": len(boxes),
    }
    row["candidate_reason"] = (
        "enough_person_tracks"
        if row["person_tracks"] >= 8
        else "insufficient_independent_person_tracks"
    )
    write_json(folder / "diagnostic.json", row)
    rows.append(row)
    write_json(out / "diagnostics.json", rows)
    print(number, row["person_tracks"], row["car_tracks"], len(families), flush=True)
