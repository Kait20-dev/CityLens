"""Synthetic accuracy sweep. All numbers produced here are SYNTHETIC."""

from __future__ import annotations

import csv
from dataclasses import replace
from pathlib import Path
import time

import numpy as np

from .export import write_json
from .lines import extract_segments
from .measure import Region
from .observations import Observations
from .pipeline import Settings, calibrate
from .synthetic import SceneConfig, make_scene

BASE = SceneConfig()

SCENARIOS: dict[str, SceneConfig] = {
    "baseline": BASE,
    "height_3.5m": replace(BASE, camera_height_m=3.5, tilt_deg=20),
    "height_10m": replace(BASE, camera_height_m=10),
    "height_15m": replace(BASE, camera_height_m=15, tilt_deg=30),
    "tilt_8deg": replace(BASE, tilt_deg=8, camera_height_m=5, space_anchor=(0.5, 0.75)),
    "tilt_15deg": replace(BASE, tilt_deg=15),
    "tilt_45deg": replace(BASE, tilt_deg=45, camera_height_m=8),
    "wide_lens": replace(BASE, focal_fraction=0.6),
    "tele_lens": replace(BASE, focal_fraction=2.2, camera_height_m=10, tilt_deg=15),
    "roll_4deg": replace(BASE, roll_deg=4.0),
    "box_noise_5pct": replace(BASE, box_noise_fraction=0.05),
    "short_population_1.62": replace(BASE, person_height_mean_m=1.62),
    "tall_population_1.78": replace(BASE, person_height_mean_m=1.78),
    "few_people_12": replace(BASE, people=12),
    "very_few_people_5": replace(BASE, people=5),
    "occlusion_30pct": replace(BASE, occluded_fraction=0.3),
    "wrong_lines_40": replace(BASE, wrong_lines=40),
    "no_structural_lines": replace(BASE, structural_lines=False),
    "vehicles_only": replace(BASE, people=0, vehicles=20, camera_height_m=8, tilt_deg=20),
}

KEYS = ("length_m", "width_m", "area_m2")


def run_one(name: str, config: SceneConfig, bootstrap: int) -> dict:
    scene = make_scene(config)
    size = (config.width, config.height)
    obs = Observations(size, scene.boxes, extract_segments(scene.image))
    regions = [Region(scene.space_image, tuple(scene.obstacles_image))]
    start = time.perf_counter()
    report = calibrate(obs, regions, scene.axis_image, settings=Settings(bootstrap=bootstrap, seed=config.seed))
    elapsed = time.perf_counter() - start
    truth = scene.truth
    row = {"scenario": name, "seed": config.seed, "status": report["status"], "method": report["method"],
           "reason": report.get("reason"), "seconds": round(elapsed, 2),
           "person_tracks": report["references"]["person_tracks"],
           "true_height_m": config.camera_height_m, "true_tilt_deg": config.tilt_deg}
    for key in KEYS:
        row[f"true_{key}"] = truth[key]
        value = report["dimensions"][key]
        row[f"est_{key}"] = value
        if value is None:
            row[f"err_{key}"] = None
            row[f"covered_{key}"] = None
            continue
        low, high = report["ranges"][key]
        row[f"low_{key}"], row[f"high_{key}"] = low, high
        row[f"err_{key}"] = value / truth[key] - 1
        row[f"covered_{key}"] = bool(low <= truth[key] <= high)
    if report.get("camera"):
        row["est_height_m"] = report["camera"]["height_m"]
        row["est_tilt_deg"] = report["camera"]["tilt_deg"]
    return row


def summarise(rows: list[dict]) -> dict:
    summary = {}
    for name in dict.fromkeys(r["scenario"] for r in rows):
        group = [r for r in rows if r["scenario"] == name]
        measured = [r for r in group if r["err_area_m2"] is not None]
        entry = {"runs": len(group), "measured": len(measured),
                 "statuses": sorted({r["status"] for r in group}),
                 "methods": sorted({str(r.get("method")) for r in group})}
        for key in KEYS:
            errors = [abs(r[f"err_{key}"]) for r in measured]
            entry[f"median_abs_rel_error_{key}"] = float(np.median(errors)) if errors else None
            entry[f"max_abs_rel_error_{key}"] = float(np.max(errors)) if errors else None
            entry[f"truth_in_range_{key}"] = (sum(r[f"covered_{key}"] for r in measured) / len(measured)
                                              if measured else None)
        summary[name] = entry
    return summary


def plot(rows: list[dict], path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    names = list(dict.fromkeys(r["scenario"] for r in rows))
    fig, ax = plt.subplots(figsize=(10, 0.42 * len(names) + 1.5))
    for i, name in enumerate(names):
        for r in [r for r in rows if r["scenario"] == name]:
            if r["err_area_m2"] is None:
                ax.plot(0, i, marker="x", color="#999999")
                continue
            truth = r["true_area_m2"]
            ax.plot([r["low_area_m2"] / truth - 1, r["high_area_m2"] / truth - 1], [i, i], color="#4a7ab7", lw=2)
            ax.plot(r["err_area_m2"], i, marker="o", color="#1f3b63")
    ax.axvline(0, color="#333333", lw=1)
    ax.set_yticks(range(len(names)), names)
    ax.set_xlabel("relative area error (estimate and sensitivity range); x = abstained")
    ax.set_title("SYNTHETIC scenes: area relative to ground truth")
    ax.set_xlim(-0.6, 0.6)
    ax.grid(axis="x", alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


def run_sweep(out: Path, quick: bool = False, bootstrap: int = 20) -> list[dict]:
    out.mkdir(parents=True, exist_ok=True)
    seeds = [0] if quick else [0, 1, 2]
    rows = []
    for name, config in SCENARIOS.items():
        for seed in seeds:
            try:
                row = run_one(name, replace(config, seed=seed), bootstrap)
            except ValueError as error:
                row = {"scenario": name, "seed": seed, "status": "failed", "reason": str(error),
                       **{f"err_{k}": None for k in KEYS}}
            rows.append(row)
            err = row.get("err_area_m2")
            print(f"{name:24s} seed={seed} {row['status']:11s} {str(row.get('method')):20s} "
                  f"area_err={'-' if err is None else f'{err:+.1%}'} {row.get('reason') or ''}", flush=True)
    fields = sorted({k for r in rows for k in r}, key=lambda k: (k not in ("scenario", "seed"), k))
    with (out / "synthetic_results.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    write_json(out / "synthetic_summary.json", {"note": "SYNTHETIC scenes only", "summary": summarise(rows)})
    plot(rows, out / "synthetic_area_errors.png")
    return rows


__all__ = ["run_sweep", "SCENARIOS"]
