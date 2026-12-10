"""Controlled distortions of real frames, with explicit ground-truth masks."""

import json
from pathlib import Path

import cv2 as cv
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
out = ROOT / "dataset.local/geometry-final/visibility"
out.mkdir(parents=True, exist_ok=True)
manifest = json.loads((ROOT / "dataset.local/manifest.json").read_text())
scenes = {s["id"]: s for s in manifest["scenes"]}
plan = []
for diag in json.loads((out.parent / "diagnostics.json").read_text()):
    number = diag["scene"]
    folder = out / f"scene-{number:02}"
    folder.mkdir(exist_ok=True)
    source = out.parent / f"scene-{number:02}/frame.jpg"
    image = cv.imread(str(source))
    mask = cv.imread(diag["reference_mask"], cv.IMREAD_GRAYSCALE)
    mask = cv.resize(mask, image.shape[1::-1], interpolation=cv.INTER_NEAREST)
    maskpath = folder / "roi.png"
    cv.imwrite(str(maskpath), mask)
    zones = [
        {
            "id": diag["zone_id"],
            "type": "polygon",
            "points": [
                {"x": 0, "y": 0},
                {"x": 1, "y": 0},
                {"x": 1, "y": 1},
                {"x": 0, "y": 1},
            ],
            "mask_path": str(maskpath),
        }
    ]
    for kind in ["normal_static", "dark", "glare", "blur", "occlusion", "shift"]:
        changed = image.copy()
        truth = np.zeros(mask.shape, np.uint8)
        ys, xs = np.where(mask > 0)
        if not len(xs):
            continue
        if kind == "dark":
            changed = (changed.astype(float) * 0.06).astype(np.uint8)
            truth[mask > 0] = 255
        elif kind == "blur":
            changed = cv.GaussianBlur(changed, (101, 101), 20)
            truth[mask > 0] = 255
        elif kind in ("glare", "occlusion"):
            x0, x1 = int(np.quantile(xs, 0.15)), int(np.quantile(xs, 0.75))
            y0, y1 = int(np.quantile(ys, 0.15)), int(np.quantile(ys, 0.85))
            changed[y0:y1, x0:x1] = 255 if kind == "glare" else 90
            truth[y0:y1, x0:x1] = 255
        elif kind == "shift":
            changed = cv.warpAffine(
                changed, np.float32([[1, 0, 45], [0, 1, 25]]), image.shape[1::-1]
            )
            truth[mask > 0] = 255
        path = folder / f"{kind}.jpg"
        cv.imwrite(str(path), changed)
        target = folder / f"{kind}-truth.png"
        cv.imwrite(str(target), truth)
        plan.append(
            {
                "name": f"scene-{number:02}-{kind}",
                "frames": [str(source)] * 8 + [str(path)] * 12,
                "truth": str(target),
                "zones": zones,
                "output": str(folder / f"{kind}-overlay.jpg"),
            }
        )
    # Four seconds of real motion, separate from repeated-frame controls.
    cap = cv.VideoCapture(str(Path(manifest["root"]) / scenes[number]["video"]))
    sequence = []
    for index in range(16):
        cap.set(cv.CAP_PROP_POS_MSEC, index * 250)
        ok, real = cap.read()
        if not ok:
            break
        target = folder / f"real-{index:02}.jpg"
        cv.imwrite(str(target), real)
        sequence.append(str(target))
    cap.release()
    if sequence:
        plan.append(
            {
                "name": f"scene-{number:02}-real_temporal",
                "frames": sequence,
                "zones": zones,
                "output": str(folder / "real-temporal-overlay.jpg"),
            }
        )
# Previously licensed Shibuya records remain local and serve independent normal-scene checks.
japan = ROOT / "dataset.local/akihabara"
for filename in ("shibuya.ogv", "shibuya-day.webm"):
    cap = cv.VideoCapture(str(japan / filename))
    # Day recording starts with a black fade-in; test actual scene content.
    if filename == "shibuya-day.webm":
        cap.set(cv.CAP_PROP_POS_MSEC, 15000)
    ok, im = cap.read()
    cap.release()
    if not ok:
        continue
    path = out / f"{filename}-frame.jpg"
    cv.imwrite(str(path), im)
    plan.append(
        {
            "name": filename,
            "frames": [str(path)] * 20,
            "zones": [
                {
                    "id": "full",
                    "type": "polygon",
                    "points": [
                        {"x": 0, "y": 0},
                        {"x": 1, "y": 0},
                        {"x": 1, "y": 1},
                        {"x": 0, "y": 1},
                    ],
                }
            ],
            "output": str(out / f"{filename}-overlay.jpg"),
        }
    )
(out / "plan.json").write_text(json.dumps(plan, indent=2))
