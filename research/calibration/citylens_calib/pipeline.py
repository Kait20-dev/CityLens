"""Calibration cascade: candidate methods, cross-checks, selection and abstention.

Candidates (all fully automatic, no reference dimensions are read):

* ``joint_people_lines``  - pedestrians + structural/trajectory line families (A + B)
* ``people``              - pedestrians only (B)
* ``lines_vehicles``      - orientation from line families, scale from moving cars (A + C)

Cars are additionally used as an independent check of a pedestrian-based scale.
Selection follows the order above among candidates that pass their gates: the joint
model uses the most independent evidence; it is degraded when the people-only and
joint solutions disagree beyond their ranges.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
import math

import numpy as np

from .camera import Camera
from .lines import find_families, segment_vp_error
from .measure import Region, measure
from .observations import Observations, filter_people, filter_vehicles, straight_trajectories
from .priors import Priors
from .solver import LINE_SIGMA_PX, Problem, family_residuals, multistart

FAMILY_OUTLIER_SIGMA = 1.5  # median endpoint residual of a family, in units of LINE_SIGMA_PX
from .uncertainty import (KEYS, alternative_minima, bootstrap_cameras, measured_distribution,
                          relative_half_width, scale_factors, summarise)
from .vehicles import vehicle_scale

RANGE_DEFINITION = ("5th-95th percentile of track-level bootstrap x size-prior Monte Carlo, widened to "
                    "include statistically indistinguishable alternative minima; a sensitivity range, "
                    "not a statistical confidence interval")


@dataclass(frozen=True)
class Settings:
    bootstrap: int = 30
    seed: int = 0
    min_person_tracks: int = 8
    valid_half_width: float = 0.25     # relative half-width of the area range
    degraded_half_width: float = 0.60
    vehicle_ratio_tolerance: float = 0.25
    min_depth_spread_fraction: float = 0.12  # foot rows must span this fraction of the image


def _people_problem(size, people, families, priors, use_lines: bool) -> Problem:
    return Problem(size, people, families if use_lines else [], priors, use_people=True)


def consistent_families(size, people, families, priors, use_people: bool,
                        threshold: float = FAMILY_OUTLIER_SIGMA) -> tuple[list, list[dict]]:
    """Select the subset of line families that the rest of the evidence supports.

    A family whose vanishing point is a RANSAC artefact (e.g. unrelated segments that
    happen to intersect) biases the horizon for every segment in it, which a per-segment
    robust loss cannot fix. Greedy worst-first removal can drop the *true* family when a
    spurious one dominates the fit, so all subsets (at most 2^4 - 1) are solved and
    scored by consensus, RANSAC-style: the number of segments of ALL families and of
    pedestrian boxes that the subset's camera explains within 2 sigma. Only subsets whose
    own families are internally consistent are eligible.
    """
    if not families:
        return [], []
    all_families = list(families)
    best_key, best_subset = None, []
    for size_k in range(len(all_families), 0, -1):
        for subset in combinations(range(len(all_families)), size_k):
            chosen = [all_families[i] for i in subset]
            problem = Problem(size, people, chosen, priors, use_people=use_people)
            solutions = multistart(problem)
            if not solutions:
                continue
            if max(family_residuals(problem, solutions[0])) > threshold:
                continue
            score = _consensus(problem, solutions[0], all_families)
            # ties are common (the inlier band is generous): prefer keeping more independent
            # evidence, and only then a lower cost (cost always drops with fewer residuals)
            key = (score, len(subset), -solutions[0].cost)
            if best_key is None or key > best_key:
                best_key, best_subset = key, list(subset)
    kept = [all_families[i] for i in best_subset]
    dropped = [{"role": f.role, "segments": int(len(f.segments)), "support_px": round(f.support_px, 1)}
               for i, f in enumerate(all_families) if i not in best_subset]
    return kept, dropped


def _consensus(problem: Problem, solution, all_families) -> int:
    """Inlier count (|residual| < 2 sigma) of every family segment and pedestrian box."""
    cam = solution.camera
    inliers = 0
    for family in all_families:
        if family.role == "vertical":
            vp = cam.vertical_vp()
        else:
            vp = cam.horizontal_vp(_best_yaw(cam, family))
        inliers += int(np.sum(segment_vp_error(family.segments, vp) < 2 * LINE_SIGMA_PX))
    if problem.n_tracks:
        _, _, heights = problem.unpack(solution.x)
        inliers += int(np.sum(np.abs(problem._people_residuals(cam, heights)) < 2.0))
    return inliers


def _best_yaw(cam: Camera, family) -> float:
    """Yaw of a horizontal family under a given camera: scan, then pick the best median."""
    yaws = np.linspace(-math.pi / 2, math.pi / 2, 361)
    errors = [np.median(segment_vp_error(family.segments, cam.horizontal_vp(y))) for y in yaws]
    return float(yaws[int(np.argmin(errors))])


def _estimate(cam: Camera, regions, axis_px) -> dict:
    return measure(cam, regions, axis_px)


def _candidate(name: str, problem: Problem, regions, axis_px, settings: Settings, priors: Priors,
               scale_override: dict | None = None) -> dict:
    solutions = multistart(problem)
    if not solutions:
        return {"method": name, "status": "unavailable", "reason": "optimisation_failed"}
    best = solutions[0]
    camera = best.camera
    if scale_override is not None:
        camera = camera.with_height(scale_override["camera_height_m"])
    try:
        estimate = _estimate(camera, regions, axis_px)
    except ValueError as error:
        return {"method": name, "status": "unavailable", "reason": str(error), "camera": camera.to_dict()}
    cameras, failures = bootstrap_cameras(problem, best, settings.bootstrap, settings.seed)
    if scale_override is None:
        rel_sd = priors.person.mean_sd_m / priors.person.mean_m
        factors = scale_factors(rel_sd, len(cameras), settings.seed)
    else:
        low, high = scale_override["range_m"]
        h = scale_override["camera_height_m"]
        sd = (high - low) / (2 * 1.645 * h) if math.isfinite(low) and math.isfinite(high) else 0.15
        factors = scale_factors(max(sd, 0.05), len(cameras), settings.seed) * h
    distribution = measured_distribution(cameras, factors, regions, axis_px)
    alternatives = []
    for alt in alternative_minima(solutions):
        cam = alt.camera if scale_override is None else alt.camera.with_height(scale_override["camera_height_m"])
        try:
            alternatives.append({**measure(cam, regions, axis_px, profile=False), "camera": cam.to_dict(),
                                 "cost": alt.cost})
        except ValueError:
            continue
    ranges = summarise(estimate, distribution, alternatives)
    return {
        "method": name,
        "status": "ok",
        "camera": camera,
        "solution": best,
        "estimate": estimate,
        "ranges": ranges,
        "bootstrap_samples": len(cameras),
        "bootstrap_failures": failures,
        "alternative_minima": alternatives,
        "local_minima_found": len(solutions),
        "parameter_sd": best.param_sd(),
        "cost": best.cost,
        "bootstrap_camera_spread": _camera_spread(cameras),
    }


def _camera_spread(cameras: list[Camera]) -> dict:
    if len(cameras) < 3:
        return {}
    def q(values):
        return [float(v) for v in np.quantile(values, [0.05, 0.5, 0.95])]
    return {
        "focal_px": q([c.focal_px for c in cameras]),
        "tilt_deg": q([math.degrees(c.tilt_rad) for c in cameras]),
        "roll_deg": q([math.degrees(c.roll_rad) for c in cameras]),
        "height_m": q([c.height_m for c in cameras]),
    }


def _at_bound(solution, priors: Priors, margin: float = 0.02) -> bool:
    cam = solution.camera
    checks = [
        (math.log(cam.focal_px / cam.width), [math.log(v) for v in priors.focal_range_fraction_of_width]),
        (math.degrees(cam.tilt_rad), list(priors.tilt_range_deg)),
        (math.degrees(cam.roll_rad), list(priors.roll_range_deg)),
    ]
    if solution.track_heights.size:
        checks.append((math.log(cam.height_m), [math.log(v) for v in priors.height_range_m]))
    return any(abs(value - lo) <= margin * (hi - lo) or abs(hi - value) <= margin * (hi - lo)
               for value, (lo, hi) in checks)


def _gate(candidate: dict, settings: Settings, priors: Priors) -> dict:
    if candidate["status"] != "ok":
        return candidate
    est, ranges = candidate["estimate"], candidate["ranges"]
    half = relative_half_width(est["area_m2"], ranges["area_m2"])
    notes = []
    if candidate["bootstrap_samples"] < 0.7 * (candidate["bootstrap_samples"] + candidate["bootstrap_failures"]):
        return {**candidate, "status": "unavailable", "reason": "unstable_bootstrap_refits"}
    if _at_bound(candidate["solution"], priors):
        # e.g. f -> max, tilt -> 0: the affine (weak-perspective) degeneracy of pedestrian-only fits
        return {**candidate, "status": "unavailable", "reason": "solution_at_search_bound_degenerate"}
    if half > settings.degraded_half_width:
        return {**candidate, "status": "unavailable", "reason": "scale_or_orientation_not_identifiable",
                "area_relative_half_width": half}
    quality = "valid" if half <= settings.valid_half_width else "degraded"
    if est.get("clipped_image_fraction", 0) > 0.05:
        quality = "degraded"
        notes.append("part_of_region_near_horizon_not_measured")
    if candidate["alternative_minima"]:
        notes.append("multiple_indistinguishable_minima_range_widened")
    return {**candidate, "quality": quality, "area_relative_half_width": half, "notes": notes}


def calibrate(obs: Observations, regions: list[Region], axis_px: np.ndarray | None = None,
              priors: Priors = Priors(), settings: Settings = Settings()) -> dict:
    size = obs.image_size
    people = filter_people(obs.boxes, size)
    cars = filter_vehicles(obs.boxes, size)
    # Only car trajectories: lanes make them parallel families. Each pedestrian walks in
    # its own direction, so pedestrian paths do not form vanishing-point families.
    trajectories = straight_trajectories(cars)
    pool = np.concatenate([obs.segments.reshape(-1, 2, 2), trajectories]) if len(trajectories) else obs.segments
    families = find_families(pool, size, seed=settings.seed) if len(pool) else []
    tracks = sorted({b.track for b in people})
    references = {
        "person_tracks": len(tracks),
        "person_boxes": len(people),
        "moving_car_tracks_seen": len({b.track for b in cars}),
        "line_families": [{"role": f.role, "segments": int(len(f.segments)),
                           "support_px": round(f.support_px, 1)} for f in families],
        "trajectory_lines": int(len(trajectories)),
    }
    warnings = []
    if people:
        rows = np.array([b.y1 for b in people])
        if np.ptp(rows) < settings.min_depth_spread_fraction * size[1]:
            warnings.append("pedestrian_feet_span_little_depth_focal_length_weakly_identified")
    candidates = []
    if len(tracks) >= settings.min_person_tracks:
        joint_families, dropped = consistent_families(size, people, families, priors, True)
        references["line_families_rejected_joint"] = dropped
        if joint_families:
            candidates.append(_candidate("joint_people_lines",
                                         _people_problem(size, people, joint_families, priors, True),
                                         regions, axis_px, settings, priors))
        candidates.append(_candidate("people", _people_problem(size, people, families, priors, False),
                                     regions, axis_px, settings, priors))
    else:
        candidates.append({"method": "people", "status": "unavailable",
                           "reason": "insufficient_independent_person_tracks", "tracks": len(tracks)})
    line_families, dropped = consistent_families(size, [], families, priors, False)
    references["line_families_rejected_lines_only"] = dropped
    lines_problem = Problem(size, [], line_families, priors, use_people=False)
    has_vertical = any(f.role == "vertical" for f in line_families)
    has_horizontal = any(f.role == "horizontal" for f in line_families)
    unit = None
    if has_vertical and has_horizontal:
        line_solutions = multistart(lines_problem)
        unit = line_solutions[0].camera if line_solutions else None
    if unit is not None:
        cars_scale = vehicle_scale(unit, cars, priors.vehicle, seed=settings.seed)
        low_h, high_h = priors.height_range_m
        if cars_scale["status"] == "ok" and not low_h <= cars_scale["camera_height_m"] <= high_h:
            # a car-implied mount height outside the plausible CCTV range signals a wrong
            # orientation (spurious line families) rather than an unusual camera
            cars_scale = {**cars_scale, "status": "unavailable", "reason": "implausible_vehicle_scale"}
        if cars_scale["status"] == "ok":
            candidates.append(_candidate("lines_vehicles", lines_problem, regions, axis_px, settings,
                                         priors, scale_override=cars_scale))
        else:
            candidates.append({"method": "lines_vehicles", **cars_scale})
    else:
        candidates.append({"method": "lines_vehicles", "status": "unavailable",
                           "reason": "need_vertical_and_horizontal_line_families"})
    candidates = [_gate(c, settings, priors) for c in candidates]
    for c in candidates:
        if c["status"] == "ok" and c["method"] != "lines_vehicles":
            c["vehicle_check"] = _vehicle_check(c["camera"], cars, priors, settings)
    report = _select(candidates, references, warnings, priors, settings, regions)
    # private keys (leading underscore) are used by visualisation and never exported
    return {**report, "_families": families, "_people": people}


def _vehicle_check(camera: Camera, cars, priors: Priors, settings: Settings) -> dict:
    check = vehicle_scale(camera.with_height(1.0), cars, priors.vehicle, seed=settings.seed)
    if check["status"] != "ok":
        return check
    ratio = check["camera_height_m"] / camera.height_m
    return {**check, "ratio_to_selected_height": ratio,
            "consistent": abs(math.log(ratio)) <= math.log(1 + settings.vehicle_ratio_tolerance)}


def _overlap(a: list[float], b: list[float]) -> bool:
    return a[0] <= b[1] and b[0] <= a[1]


def _select(candidates, references, warnings, priors: Priors, settings: Settings, regions) -> dict:
    usable = [c for c in candidates if c["status"] == "ok"]
    report = {
        "status": "unavailable",
        "method": None,
        "dimensions": {k: None for k in KEYS},
        "ranges": {k: None for k in KEYS},
        "range_definition": RANGE_DEFINITION,
        "references": references,
        "warnings": warnings,
        "candidates": [_public(c) for c in candidates],
        "assumptions": [
            "single_planar_ground_in_measured_region",
            "principal_point_at_image_centre_no_lens_distortion",
            "zero_skew_square_pixels",
            "upright_pedestrians_bbox_bottom_on_ground",
            priors.person.describe(),
            priors.vehicle.describe(),
        ],
    }
    if not usable:
        reasons = sorted({c.get("reason", "unknown") for c in candidates})
        return {**report, "reason": ";".join(reasons)}
    chosen = usable[0]
    notes = list(chosen.get("notes", []))
    quality = chosen["quality"]
    ranges = {k: list(v) for k, v in chosen["ranges"].items()}
    others = usable[1:]
    disagreeing = [o for o in others if not _overlap(chosen["ranges"]["area_m2"], o["ranges"]["area_m2"])]
    agreeing = [o for o in others if o not in disagreeing]
    for other in disagreeing:
        if agreeing:
            # Another method with a different scale or orientation source supports the chosen
            # one: the disagreeing candidate is treated as a failed (outvoted) solution.
            notes.append(f"outvoted_{other['method']}")
            continue
        notes.append(f"disagrees_with_{other['method']}")
        quality = "degraded"
        for k in KEYS:
            ranges[k] = [min(ranges[k][0], other["ranges"][k][0]), max(ranges[k][1], other["ranges"][k][1])]
    if agreeing:
        notes.append("confirmed_by_" + "+".join(o["method"] for o in agreeing))
    check = chosen.get("vehicle_check", {})
    if check.get("status") == "ok" and not check.get("consistent", True):
        notes.append("vehicle_scale_inconsistent")
        quality = "degraded"
    camera: Camera = chosen["camera"]
    half = relative_half_width(chosen["estimate"]["area_m2"], ranges["area_m2"])
    if half > settings.degraded_half_width:
        return {**report, "reason": "candidate_methods_disagree", "notes": notes,
                "area_relative_half_width": half}
    confidence = max(0.0, min(1.0, 1 - half / settings.degraded_half_width)) * (1.0 if quality == "valid" else 0.8)
    return {
        **report,
        "status": quality,
        "method": chosen["method"],
        "dimensions": {**{k: chosen["estimate"][k] for k in KEYS},
                       "width_profile_m": chosen["estimate"].get("width_profile_m", {}),
                       "clipped_image_fraction": chosen["estimate"].get("clipped_image_fraction", 0.0)},
        "ranges": ranges,
        "area_relative_half_width": half,
        "confidence": confidence,
        "confidence_definition": "heuristic 1 - half_width/0.6 (x0.8 if degraded); not a probability",
        "notes": notes,
        "camera": camera.to_dict(),
        "homography_image_to_ground": (camera.image_to_ground() / camera.image_to_ground()[2, 2]).tolist(),
        "homography_ground_to_image": (camera.ground_to_image() / camera.ground_to_image()[2, 2]).tolist(),
        "_camera": camera,
    }


def _public(candidate: dict) -> dict:
    out = {k: v for k, v in candidate.items() if k not in {"camera", "solution"}}
    if isinstance(candidate.get("camera"), Camera):
        out["camera"] = candidate["camera"].to_dict()
    elif "camera" in candidate:
        out["camera"] = candidate["camera"]
    return out
