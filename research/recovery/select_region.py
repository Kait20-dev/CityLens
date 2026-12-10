"""Select a connected semantic-mask component explicitly (semi-automatic, not metric assistance)."""

import argparse
import json
from pathlib import Path

import cv2 as cv
import numpy as np


def select_component(mask, point):
    if len(point) != 2 or not all(0 <= v <= 1 for v in point):
        raise ValueError("Selection point must be normalized inside the image")
    count, labels = cv.connectedComponents(
        (mask > 127).astype(np.uint8), connectivity=8
    )
    x, y = np.rint(np.array(point) * (np.array(mask.shape[::-1]) - 1)).astype(int)
    label = int(labels[y, x])
    if label == 0:
        raise ValueError(
            "Selected point is outside the pedestrian mask; no nearest-region substitution"
        )
    return (labels == label).astype(np.uint8) * 255, {
        "mode": "semi_automatic_component_selection",
        "component": label,
        "components_available": count - 1,
        "selection_point_normalized": list(point),
        "metric_calibration": "separate; no scale provided by component selection",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mask", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--point", type=float, nargs=2, required=True)
    args = parser.parse_args()
    mask = cv.imread(str(args.mask), cv.IMREAD_GRAYSCALE)
    if mask is None:
        raise ValueError("Cannot read pedestrian mask")
    selected, provenance = select_component(mask, args.point)
    if args.output.exists():
        raise ValueError("Output exists; choose a fresh path")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if not cv.imwrite(str(args.output), selected):
        raise ValueError("Cannot write selection mask")
    args.output.with_suffix(".json").write_text(json.dumps(provenance, indent=2))


if __name__ == "__main__":
    main()
