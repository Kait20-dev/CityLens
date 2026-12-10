"""Sensitivity ranges by track-level bootstrap and Monte Carlo over size priors.

What the range covers:
* resampling of independent reference objects (pedestrian tracks, line segments) -
  sampling variability of the camera fit, including weakly identified focal length;
* the systematic uncertainty of the size prior (population mean stature or car size),
  which scales every ground length linearly;
* alternative local minima of the fit whose cost is statistically indistinguishable.

What it does NOT cover: non-planar ground, lens distortion, a wrong principal point,
segmentation boundary errors. The range is therefore called a "sensitivity range"
(5th-95th percentile of the simulated distribution), not a confidence interval.
"""

from __future__ import annotations

from dataclasses import replace
import math

import numpy as np
from scipy.stats import chi2

from .camera import Camera
from .lines import Family
from .measure import Region, measure
from .solver import Problem, Solution, refit

KEYS = ("length_m", "width_m", "area_m2")
INDISTINGUISHABLE_COST = 0.5 * chi2.ppf(0.95, 4)


def resample(problem: Problem, rng: np.random.Generator) -> Problem:
    people = []
    if problem.n_tracks:
        tracks = problem.track_ids
        by_track: dict[str, list] = {}
        for b in problem.people:
            by_track.setdefault(b.track, []).append(b)
        for copy, i in enumerate(rng.integers(0, len(tracks), len(tracks))):
            people += [replace(b, track=f"{b.track}#{copy}") for b in by_track[tracks[i]]]
    families = []
    for f in problem.families:
        pick = rng.integers(0, len(f.segments), len(f.segments))
        families.append(Family(f.role, f.segments[pick], f.vp, f.support_px))
    return Problem(problem.size, people, families, problem.priors, problem.use_people)


def bootstrap_cameras(problem: Problem, best: Solution, samples: int, seed: int) -> tuple[list[Camera], int]:
    rng = np.random.default_rng(seed)
    cameras, failures = [], 0
    for _ in range(samples):
        try:
            solution = refit(resample(problem, rng), best)
        except (ValueError, np.linalg.LinAlgError):
            failures += 1
            continue
        if not solution.success and solution.cost > 10 * best.cost + 10:
            failures += 1
            continue
        cameras.append(solution.camera)
    return cameras, failures


def scale_factors(relative_sd: float, count: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed + 7919)
    return np.clip(rng.normal(1.0, relative_sd, count), 0.5, 1.5)


def measured_distribution(cameras: list[Camera], factors: np.ndarray, regions: list[Region],
                          axis_px: np.ndarray | None) -> dict[str, np.ndarray]:
    """Dimensions for each sampled camera, rescaled by an independent prior-scale draw."""
    values = {k: [] for k in KEYS}
    for cam, factor in zip(cameras, factors):
        try:
            m = measure(cam, regions, axis_px, profile=False)
        except ValueError:
            continue
        values["length_m"].append(m["length_m"] * factor)
        values["width_m"].append(m["width_m"] * factor)
        values["area_m2"].append(m["area_m2"] * factor ** 2)
    return {k: np.asarray(v) for k, v in values.items()}


def alternative_minima(solutions: list[Solution]) -> list[Solution]:
    best = solutions[0].cost
    return [s for s in solutions[1:] if s.cost <= best + INDISTINGUISHABLE_COST]


def summarise(estimate: dict, distribution: dict[str, np.ndarray], extra: list[dict]) -> dict:
    """5-95 % range of the distribution, widened to contain the estimate and alternatives."""
    ranges = {}
    for key in KEYS:
        values = distribution.get(key, np.array([]))
        if len(values) >= 5:
            low, high = (float(v) for v in np.quantile(values, [0.05, 0.95]))
        else:
            low = high = float(estimate[key])
        candidates = [estimate[key]] + [e[key] for e in extra]
        ranges[key] = [min([low] + candidates), max([high] + candidates)]
    return ranges


def relative_half_width(value: float, interval: list[float]) -> float:
    if not value or not math.isfinite(value):
        return math.inf
    return max(value - interval[0], interval[1] - value) / value
