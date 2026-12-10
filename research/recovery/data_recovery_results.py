"""Summarize recovery without promoting unvalidated measurements to public metrics."""

import csv
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[2]
local = ROOT / "dataset.local/calibration-data-recovery"
public = ROOT / "research/recovery/results"
manifest = json.loads((ROOT / "dataset.local/manifest.json").read_text())
refs = {s["id"]: s["reference"] for s in manifest["scenes"]}
baseline = json.loads((ROOT / "dataset.local/geometry-final/summary.json").read_text())[
    "geometry"
]
windows = []
candidates = []
for path in sorted(local.glob("scene-*/*/summary.json")):
    r = json.loads(path.read_text())
    row = {
        k: r[k]
        for k in [
            "scene",
            "start_s",
            "duration_s",
            "view",
            "sample_fps",
            "person_candidate_tracklets",
            "car_candidate_tracklets",
            "singleton_ids",
            "reappearance_gaps_same_id",
            "foot_interpolation_residual_median_bbox_heights",
        ]
    }
    row["model"] = Path(
        json.loads((path.parent / "engine.local.json").read_text())["detector"]["model"]
    ).stem
    row["scope"] = (
        "collection-only; IDs not verified unique objects; windows/views never pooled"
    )
    windows.append(row)
    for folder in [path.parent / "refit", path.parent / "refit-reviewed"]:
        if not (folder / "calibration.json").exists():
            continue
        report = json.loads((folder / "calibration.json").read_text())
        audit = json.loads((folder / "support-audit.local.json").read_text())
        c = {
            **row,
            "reviewed": folder.name == "refit-reviewed",
            "solver_status": report["status"],
            "method": report.get("method"),
            "solver_reason": report.get("reason"),
            "screening_version": audit.get("screening_version", 1),
            "screened_person_tracklets": audit["counts"].get("person", 0),
            "screened_car_tracklets": audit["counts"].get("car", 0),
            "release_status": "research_only_not_validated",
        }
        d = report.get("dimensions", {})
        c["length_m"] = d.get("length_m")
        c["area_m2"] = report.get("raster_area_m2")
        c["width_m"] = report.get("raster_mean_width_m")
        c["ranges"] = json.dumps(report.get("ranges", {}))
        c["range_note"] = "original contour bootstrap bounds; not raster bounds"
        for kind in ["length_m", "width_m"]:
            predicted, target = c[kind], refs[r["scene"]][kind]
            c[kind + "_absolute_error"] = (
                abs(predicted - target) if predicted is not None else None
            )
            c[kind + "_relative_error_pct"] = (
                100 * abs(predicted - target) / target
                if predicted is not None
                else None
            )
        c["comparison_caveat"] = (
            "semantic usable mask may differ from marked control extent; no scale tuning"
        )
        candidates.append(c)


def table(path, rows):
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


table(local / "geometry-benchmark.csv", candidates)
table(public / "observation-windows.csv", windows)
reasons = {
    1: "same recording as scene 2 verified by SHA256; no new externally validated camera calibration",
    2: "manual review found signs and repeated/changed IDs; new fit remains unvalidated and mask scope differs",
    3: "car-only calibration; reference length disagreement; classes not independently reviewed",
    4: "reference disagreement and semantic mask scope; classes not independently reviewed",
    5: "more pedestrians do not resolve scale/orientation; clipped control ROI and incomplete semantic mask",
    6: "repeatable car-only solution but width/region disagreement; no independent people check",
    7: "previously reviewed reference region retained; no new approval",
    8: "repeatable across windows and curated passenger cars, but reference disagreement persists",
    9: "curated sedans do not resolve orientation/scale; marked ground axes are skewed",
    10: "insufficient people and missing vertical/horizontal line families",
}
partial = next(
    r
    for r in json.loads((local / "region-audit.local.json").read_text())["axes"]
    if r["scene"] == 2
)
partial_report_path = local / "scene-02/0600s-60s-full/refit-reviewed/calibration.json"
partial_report = json.loads(partial_report_path.read_text())
partial_audit = json.loads(
    (partial_report_path.parent / "support-audit.local.json").read_text()
)
partial_ok = (
    partial_report["status"] == "valid"
    and partial_audit["counts"].get("person", 0) >= 8
    and abs(partial["axis_length_m"] / refs[2]["length_m"] - 1) <= 0.1
    and abs(partial["marked_cross_section_m"] / refs[2]["width_m"] - 1) <= 0.1
    and abs(partial["angle_deg"] - 90) <= 10
)
# These are external checks after fitting; they never modify the camera estimate.
section_rows = []
if partial_ok:
    section_rows.append(
        {
            "scene": 2,
            "mode": "organizer_marked_section_auto_calibration_reviewed_supports",
            "length_m": partial["axis_length_m"],
            "section_width_m": partial["marked_cross_section_m"],
            "length_absolute_error_m": abs(
                partial["axis_length_m"] - refs[2]["length_m"]
            ),
            "length_relative_error_pct": 100
            * abs(partial["axis_length_m"] / refs[2]["length_m"] - 1),
            "section_width_absolute_error_m": abs(
                partial["marked_cross_section_m"] - refs[2]["width_m"]
            ),
            "section_width_relative_error_pct": 100
            * abs(partial["marked_cross_section_m"] / refs[2]["width_m"] - 1),
            "area_m2": None,
            "mean_useful_width_m": None,
            "note": "section width is not mean useful width; incomplete semantic occupancy mask",
        }
    )
    release_dir = local / "release/scene-02/reference"
    release_dir.mkdir(parents=True, exist_ok=True)
    payload = json.loads((partial_report_path.parent / "geometry.json").read_text())
    payload.update(
        length_m=partial["axis_length_m"],
        width_m=None,
        area_m2=None,
        data_quality="degraded",
        uncertainty=None,
        version=2,
        counting_zone_ids=["control-line"],
    )
    (release_dir / "backend-geometry.local.json").write_text(
        json.dumps(payload, indent=2)
    )
    (release_dir / "camera-geometry.local.json").write_text(
        json.dumps(
            {
                "id": payload["camera_id"],
                "zone_id": payload["zone_id"],
                "counting_zone_ids": payload["counting_zone_ids"],
                "calibration_status": "unavailable",
                "note": "partial length only; do not activate metric occupancy or visibility",
            },
            indent=2,
        )
    )
table(public / "marked-section-checks.csv", section_rows)
release = []
for n in range(1, 11):
    old = next(r for r in baseline if r["scene"] == n)
    rows = [r for r in candidates if r["scene"] == n]
    reviewed = [r for r in rows if r["reviewed"]]
    latest = (reviewed or rows or [{}])[-1]
    approved = n == 7
    release.append(
        {
            "scene": n,
            "status": "retained_previous_review" if approved else "unavailable",
            "method": old.get("method") if approved else latest.get("method"),
            "length_m": old["length_m"] if approved else None,
            "width_m": old["width_m"] if approved else None,
            "area_m2": old["area_m2"] if approved else None,
            "length_relative_error_pct": old["length_m_relative_error_pct"]
            if approved
            else None,
            "width_relative_error_pct": old["width_m_relative_error_pct"]
            if approved
            else None,
            "reason": reasons[n],
        }
    )
if partial_ok:
    row = next(r for r in release if r["scene"] == 2)
    row.update(
        status="partial_marked_length",
        method=partial_report["method"],
        length_m=partial["axis_length_m"],
        length_relative_error_pct=section_rows[0]["length_relative_error_pct"],
        reason="reviewed marked length; section width separately validated; mean useful width and area unavailable",
    )
table(public / "calibration-data-recovery.csv", release)
(local / "summary.json").write_text(
    json.dumps(
        {"windows": windows, "candidates": candidates, "release": release}, indent=2
    )
)
numbers = [2, 6, 8, 10, 3, 4, 5, 9]
fig, axes = plt.subplots(2, 1, figsize=(9, 7), sharex=True)
for ax, kind in zip(axes, ["person", "car"], strict=True):
    before = [
        next(r for r in baseline if r["scene"] == n).get(kind + "_stable_tracks", 0)
        for n in numbers
    ]
    after = [
        max(
            [r[kind + "_candidate_tracklets"] for r in windows if r["scene"] == n],
            default=0,
        )
        for n in numbers
    ]
    x = list(range(len(numbers)))
    ax.bar([i - 0.18 for i in x], before, 0.36, label="Before: filtered IDs")
    ax.bar(
        [i + 0.18 for i in x],
        after,
        0.36,
        label="After: best single-window candidate count",
    )
    ax.set_ylabel(kind + " tracklets")
    ax.legend(fontsize=8)
axes[0].set_title(
    "Calibration evidence collection: candidate IDs are not independent objects"
)
axes[1].set_xticks(x, [str(n) for n in numbers])
axes[1].set_xlabel("Scene")
fig.tight_layout()
fig.savefig(public / "calibration-support-recovery.png", dpi=150)
plt.close(fig)
print(
    f"{len(windows)} windows, {len(candidates)} saved fits; complete L/W/S retained 1/10; new partial marked section: {int(partial_ok)}"
)
