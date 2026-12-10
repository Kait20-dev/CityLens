"""Compare full-frame and control-area crop detections at identical local timestamps."""

import argparse
import json
from pathlib import Path

import cv2 as cv
import numpy as np

from calibration import Anchors
from inventory import write_json
from survey import sample_frames


def compare(model, frames, zone):
    results = {"full_person_roi": 0, "crop_person_roi": 0,
               "full_small_person_roi": 0, "crop_small_person_roi": 0}
    for frame in frames:
        h, w = frame.shape[:2]
        polygon = np.array([(p["x"]*(w-1), p["y"]*(h-1)) for p in zone["points"]], np.float32)
        x, y, width, height = cv.boundingRect(polygon)
        pad = max(15, round(.20*max(width, height)))
        x0, y0 = max(0, x-pad), max(0, y-pad)
        crop = frame[y0:min(h, y+height+pad), x0:min(w, x+width+pad)]
        for label, image, dx, dy in (("full", frame, 0, 0), ("crop", crop, x0, y0)):
            for kind, _, cx, top, bottom in model.detect(image):
                if kind != 0 or cv.pointPolygonTest(polygon, (cx+dx, bottom+dy), False) < 0:
                    continue
                results[f"{label}_person_roi"] += 1
                results[f"{label}_small_person_roi"] += bottom-top < 32
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("camera_import", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text())
    zones = {item["camera"]["id"]: next((z for z in item["zones"] if z["type"]=="polygon"), None)
             for item in json.loads(args.camera_import.read_text())["cameras"]}
    model = Anchors(args.model)
    pairs = []
    for scene in manifest["scenes"]:
        zone = zones[scene["camera_id"]]
        if scene["split"] != "validation" or zone is None:
            continue
        frames = sample_frames(Path(manifest["root"])/scene["video"], scene["duration_seconds"], 3)
        pairs.append({"scene": scene["id"], "common_frames": len(frames),
                      **compare(model, frames, zone)})
    write_json(args.output, {"method": "paired_still_frame_detection_counts_without_ground_truth", "scenes": pairs})


if __name__ == "__main__":
    main()
