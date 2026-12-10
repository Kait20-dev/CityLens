"""Export only aggregate benchmark tables and plots; private frames stay local."""

import csv
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

root = Path(__file__).resolve().parents[2]
local = root / "dataset.local/geometry-final"
dest = root / "research/recovery/results"
dest.mkdir(parents=True, exist_ok=True)
s = json.loads((local / "summary.json").read_text())
cols = [
    "scene",
    "mode",
    "status",
    "release_status",
    "method",
    "person_stable_tracks",
    "car_stable_tracks",
    "segments",
    "length_m",
    "length_m_min",
    "length_m_max",
    "width_m",
    "width_m_min",
    "width_m_max",
    "area_m2",
    "area_m2_min",
    "area_m2_max",
    "contour_area_m2",
    "reference_length_m",
    "reference_width_m",
    "reference_rectangle_area_m2",
    "length_m_absolute_error",
    "length_m_relative_error_pct",
    "width_m_absolute_error",
    "width_m_relative_error_pct",
    "automatic_reference_mask_iou",
    "comparison_scope",
    "reason",
    "candidate_methods",
]
with (dest / "geometry-benchmark.csv").open("w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    w.writerows(s["geometry"] + s["automatic_geometry"])
cols = [
    "name",
    "scenario",
    "status",
    "mask_pixels",
    "problem_pixels",
    "visible_image_fraction",
    "problem_image_fraction",
    "issues",
    "camera_shift",
    "iou",
    "mask_recall",
    "visible_ground_area_m2",
    "problem_ground_area_m2",
    "ground_fraction",
]
with (dest / "visibility-benchmark.csv").open("w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    w.writerows(s["visibility"])
labels = ["dark", "glare", "blur", "occlusion", "shift"]
means = []
old = []
before = [
    json.loads(line)
    for line in (local / "visibility/results.jsonl").read_text().splitlines()
]
for label in labels:
    vals = [
        r["iou"]
        for r in s["visibility"]
        if r["name"].endswith("-" + label) and r.get("iou") is not None
    ]
    means.append(sum(vals) / len(vals))
    vals = [
        r["iou"]
        for r in before
        if r["name"].endswith("-" + label) and r.get("iou") is not None
    ]
    old.append(sum(vals) / len(vals))
fig, ax = plt.subplots(figsize=(8, 4))
x = list(range(len(labels)))
ax.bar([v - 0.18 for v in x], old, 0.36, label="Before")
ax.bar([v + 0.18 for v in x], means, 0.36, label="After")
ax.set(
    xticks=x,
    xticklabels=labels,
    ylim=(0, 1.08),
    ylabel="Mean problem-mask IoU",
    title="Controlled distortions of 10 real scenes (CPU)",
)
ax.legend()
fig.tight_layout()
fig.savefig(dest / "visibility-iou.png", dpi=150)
plt.close(fig)
fig, ax = plt.subplots(figsize=(7, 4))
r = [r for r in s["geometry"] if r["method"]]
x = list(range(len(r)))
ax.bar(
    [v - 0.18 for v in x],
    [r["length_m_relative_error_pct"] for r in r],
    0.36,
    label="Length",
)
ax.bar(
    [v + 0.18 for v in x],
    [r["width_m_relative_error_pct"] for r in r],
    0.36,
    label="Mean useful width",
)
ax.set(
    xticks=x,
    xticklabels=["Scene " + str(r["scene"]) for r in r],
    ylabel="Absolute relative difference (%)",
    title="Reference ROI comparison; axis interpretation provisional",
)
ax.legend()
fig.tight_layout()
fig.savefig(dest / "geometry-error.png", dpi=150)
rows = []
for r in s["geometry"]:
    fmt = lambda key, row=r: "—" if row.get(key) is None else f"{row[key]:.2f}"
    rows.append(
        f"| {r['scene']} | {r['person_stable_tracks']}/{r['car_stable_tracks']} | {r['method'] or 'не запускался'} | {r['status']} | {fmt('length_m')} | {fmt('width_m')} | {fmt('area_m2')} | {fmt('length_m_relative_error_pct')}/{fmt('width_m_relative_error_pct')} |"
    )
(local / "geometry-table.md").write_text("\n".join(rows))
