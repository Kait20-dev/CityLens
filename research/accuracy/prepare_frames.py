"""Extract a fixed, private frame set and pixel-coordinate review crops."""

import argparse
import json
from pathlib import Path

import cv2 as cv
import numpy as np


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("cameras", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--sample", action="append", required=True, help="scene:seconds"
    )
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text())
    cameras = {
        x["camera"]["id"]: x for x in json.loads(args.cameras.read_text())["cameras"]
    }
    args.output.mkdir(parents=True, exist_ok=True)
    records = []
    for sample in args.sample:
        scene, time = sample.split(":")
        entry = next(x for x in manifest["scenes"] if x["id"] == int(scene))
        position = float(time)
        if not 0 <= position < entry["duration_seconds"]:
            parser.error(f"Sample outside video: {sample}")
        capture = cv.VideoCapture(str(Path(manifest["root"]) / entry["video"]))
        try:
            capture.set(cv.CAP_PROP_POS_MSEC, position * 1000)
            valid, frame = capture.read()
            actual = capture.get(cv.CAP_PROP_POS_MSEC) / 1000
            if not valid or abs(actual - position) > max(0.1, 2 / entry["fps"]):
                raise ValueError(f"Unable to decode requested sample: {sample}")
        finally:
            capture.release()
        name = f"scene-{int(scene):02}-{int(round(position * 1000)):07}"
        h, w = frame.shape[:2]
        roi = next(
            x["points"]
            for x in cameras[entry["camera_id"]]["zones"]
            if x["type"] == "polygon"
        )
        poly = np.array([(p["x"] * (w - 1), p["y"] * (h - 1)) for p in roi])
        points = np.rint(poly).astype(np.int32)
        x, y, width, height = cv.boundingRect(points)
        pad = max(30, round(0.16 * max(width, height)))
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1, y1 = min(w, x + width + pad), min(h, y + height + pad)
        marked = frame.copy()
        cv.polylines(marked, [points], True, (255, 215, 0), 2)
        crop = marked[y0:y1, x0:x1].copy()
        step = 50 if crop.shape[1] < 900 else 100
        for xpos in range(0, crop.shape[1], step):
            cv.line(crop, (xpos, 0), (xpos, crop.shape[0]), (60, 120, 60), 1)
            cv.putText(
                crop,
                str(xpos),
                (xpos + 2, 15),
                cv.FONT_HERSHEY_SIMPLEX,
                0.43,
                (0, 255, 255),
                1,
            )
        for ypos in range(step, crop.shape[0], step):
            cv.line(crop, (0, ypos), (crop.shape[1], ypos), (60, 120, 60), 1)
            cv.putText(
                crop,
                str(ypos),
                (2, ypos - 2),
                cv.FONT_HERSHEY_SIMPLEX,
                0.43,
                (0, 255, 255),
                1,
            )
        if not cv.imwrite(str(args.output / f"{name}.png"), frame):
            raise OSError("Unable to save frame")
        cv.imwrite(str(args.output / f"{name}-review.jpg"), crop)
        records.append(
            {
                "id": name,
                "scene": int(scene),
                "split": entry["split"],
                "timestamp_s": actual,
                "file": f"{name}.png",
                "review_origin_px": [x0, y0],
                "roi": roi,
                "label_status": "unreviewed",
            }
        )
    (args.output / "frames.json").write_text(json.dumps(records, indent=2) + "\n")


if __name__ == "__main__":
    main()
