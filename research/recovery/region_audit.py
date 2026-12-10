import json
import sys
from pathlib import Path

import cv2 as cv
import numpy as np

sys.path[:0] = ["research/calibration", "research/recovery", "research/dataset"]
from citylens_calib.camera import Camera
from citylens_calib.measure import mask_to_regions, to_ground
from citylens_calib.viz import _ground_grid
from geometry import guide_for, read_image, reduce

m = json.loads(Path("dataset.local/manifest.json").read_text())
notes = json.loads(Path("dataset.local/scene-notes.json").read_text())
out = Path("dataset.local/calibration-data-recovery")
rows = []
for n in [2, 5, 6, 8, 9]:
    p = out / f"scene-{n:02}/0060s-60s-full/refit/calibration.json"
    reviewed = {
        2: out / "scene-02/0600s-60s-full/refit-reviewed/calibration.json",
        5: out / "scene-05/0060s-60s-full/refit-reviewed/calibration.json",
        8: out / "scene-08/0060s-60s-full/refit-reviewed/calibration.json",
        9: out / "scene-09/0360s-60s-full/refit-reviewed/calibration.json",
    }.get(n)
    if reviewed is not None and reviewed.exists():
        p = reviewed
    if not p.exists():
        continue
    r = json.loads(p.read_text())
    if not r.get("camera"):
        continue
    c = r["camera"]
    cam = Camera(
        c["focal_px"],
        np.radians(c["tilt_deg"]),
        np.radians(c["roll_deg"]),
        c["height_m"],
        *c["principal_point_px"],
        *c["image_size_px"],
    )
    frame = cv.imread(f"dataset.local/geometry-final/scene-{n:02}/frame.jpg")
    # Registration only uses image pixels, never reference dimensions.
    try:
        axis, width, guide, alignment = guide_for(
            reduce(read_image(Path(m["root"]) / m["scenes"][n - 1]["annotation"])),
            reduce(frame),
            notes.get(str(n), {}).get("frame_axes"),
        )
        scale = np.array(c["image_size_px"]) - 1
        axis = axis / np.array([959, 539]) * scale
        width = width / np.array([959, 539]) * scale
        a, b = to_ground(cam, axis), to_ground(cam, width)
        v = a[1] - a[0]
        w = b[1] - b[0]
        if n == 2:
            picture = frame.copy()
            mask = cv.imread(str(p.parent / "occupancy-mask.png"), cv.IMREAD_GRAYSCALE)
            if mask is not None:
                picture[mask > 127] = (picture[mask > 127] * 0.6 + [0, 70, 70]).astype(
                    np.uint8
                )
                for aa, bb in _ground_grid(cam, mask_to_regions(mask > 127), 1.0):
                    pixels = cam.project(np.array([aa, bb]))
                    if np.isfinite(pixels).all() and np.abs(pixels).max() < 100000:
                        cv.line(
                            picture,
                            tuple(np.rint(pixels[0]).astype(int)),
                            tuple(np.rint(pixels[1]).astype(int)),
                            (0, 200, 255),
                            1,
                        )
            for points, color in [(axis, (0, 0, 255)), (width, (0, 255, 0))]:
                cv.line(
                    picture,
                    tuple(np.rint(points[0]).astype(int)),
                    tuple(np.rint(points[1]).astype(int)),
                    color,
                    3,
                )
            cv.putText(
                picture,
                f"PARTIAL: L={np.linalg.norm(v):.2f}m section W={np.linalg.norm(w):.2f}m; useful area UNKNOWN",
                (10, 45),
                cv.FONT_HERSHEY_SIMPLEX,
                0.6,
                (255, 255, 255),
                2,
            )
            cv.imwrite(str(out / "scene-02-partial-metric.jpg"), picture)
        rows.append(
            {
                "scene": n,
                "calibration_artifact": str(p),
                "axis_length_m": float(np.linalg.norm(v)),
                "marked_cross_section_m": float(np.linalg.norm(w)),
                "angle_deg": float(
                    np.degrees(
                        np.arccos(
                            np.clip(
                                abs(v @ w) / (np.linalg.norm(v) * np.linalg.norm(w)),
                                -1,
                                1,
                            )
                        )
                    )
                ),
                "alignment": alignment,
                "comparison": "marked image axes, not mean useful width; no solver refit or scale target",
            }
        )
    except (ValueError, OSError, KeyError, cv.error) as e:
        rows.append({"scene": n, "error": str(e)})
p = Path("dataset.local/accuracy/geometry-no-annotations/scene-07")
a = cv.imread(str(p / "auto-occupancy-mask.png"), 0) > 127
b = cv.imread(str(p / "auto-stripe-candidates.png"), 0) > 127
ref = (
    cv.resize(
        cv.imread(
            "dataset.local/geometry-final/scene-07/reference/occupancy-mask.png", 0
        ),
        a.shape[::-1],
        interpolation=cv.INTER_NEAREST,
    )
    > 127
)
result = {
    "axes": rows,
    "scene7": {
        "sidewalk_overlap_pixels": int(np.count_nonzero(a & ref)),
        "stripe_candidate_overlap_pixels": int(np.count_nonzero(b & ref)),
        "reference_pixels": int(np.count_nonzero(ref)),
        "reason": "auto_surface includes sidewalk class1, excludes road class0; stripe candidates intentionally separate and unconfirmed",
    },
}
(out / "region-audit.local.json").write_text(json.dumps(result, indent=2))
print(json.dumps(result))
