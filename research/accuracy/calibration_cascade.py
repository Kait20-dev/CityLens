"""Ground-plane calibration with explicit evidence and abstention."""

from collections import defaultdict
from itertools import combinations
import math

import cv2 as cv
import numpy as np

from calibration import camera_height, dimensions
from geometry import polygon_mask


def structural_lines(frames):
    edge_maps = [
        cv.Canny(cv.cvtColor(frame, cv.COLOR_BGR2GRAY), 55, 150) > 0 for frame in frames
    ]
    votes = np.sum(edge_maps, axis=0)
    persistent = (votes >= max(2, len(frames) // 2 + 1)).astype(np.uint8) * 255
    result = cv.HoughLinesP(
        persistent, 1, np.pi / 360, 23, minLineLength=25, maxLineGap=14
    )
    return (
        result.reshape(-1, 2, 2).astype(float)
        if result is not None
        else np.empty((0, 2, 2))
    )


def direction(a, b):
    delta = np.asarray(b) - a
    return delta / max(1e-8, np.linalg.norm(delta))


def line_candidates(segments, expected, center, width):
    """Sample finite VPs in homogeneous coordinates, then test model stability."""
    evidence = []
    for a, b in sorted(segments, key=lambda x: -np.linalg.norm(x[1] - x[0])):
        along = direction(a, b)
        mid = (a + b) / 2
        if abs(along @ expected) < 0.94 or np.linalg.norm(mid - center) > 0.67 * width:
            continue
        n = np.array([-along[1], along[0]])
        if n @ np.array([-expected[1], expected[0]]) < 0:
            n = -n
        intercept = n @ (mid - center)
        if any(
            abs(intercept - item[2]) < 8 and n @ item[1] > 0.999 for item in evidence
        ):
            continue
        evidence.append((mid - center, n, intercept, np.linalg.norm(a - b)))
        if len(evidence) == 40:
            break
    if len(evidence) < 4:
        return [], len(evidence)
    offsets, normals, intercepts, weights = map(np.asarray, zip(*evidence))
    lines = np.column_stack((normals, -intercepts / width))
    candidates = []
    for a, b in combinations(lines, 2):
        hit = np.cross(a, b)
        if abs(hit[2]) < 1e-5:
            continue
        point = hit[:2] / hit[2] * width
        if np.linalg.norm(point) > 1200 * width or np.linalg.norm(point) < 30:
            continue
        residual = np.abs(normals @ point - intercepts) / np.maximum(
            30, np.linalg.norm(point - offsets, axis=1)
        )
        inside = residual < 0.012
        if (
            inside.sum() < max(4, math.ceil(0.35 * len(lines)))
            or np.ptp(intercepts[inside]) < 22
        ):
            continue
        refined, _, rank, singular = np.linalg.lstsq(
            normals[inside], intercepts[inside], rcond=None
        )
        if rank < 2 or singular[-1] / singular[0] < 0.001:
            continue
        sensitivity = []
        # A VP fitted by many almost parallel lines is accepted only if it survives withholding one line.
        support = np.flatnonzero(inside)
        for omit in support:
            keep = support[support != omit]
            alt, _, _, _ = np.linalg.lstsq(normals[keep], intercepts[keep], rcond=None)
            sensitivity.append(
                np.linalg.norm(alt - refined) / max(width, np.linalg.norm(refined))
            )
        drift = float(np.median(sensitivity))
        if drift > 0.15:
            continue
        candidates.append(
            (
                float(weights[inside].sum()) / (1 + drift),
                refined + center,
                int(inside.sum()),
                drift,
            )
        )
    candidates.sort(key=lambda c: -c[0])
    unique = []
    for item in candidates:
        if all(
            np.linalg.norm(item[1] - previous[1])
            > 0.12 * max(width, np.linalg.norm(item[1] - center))
            for previous in unique
        ):
            unique.append(item)
        if len(unique) == 4:
            break
    return unique, len(evidence)


def track_priors(groups):
    """Vertical apparent scale by depth bands, with each session-local track counted once per band."""
    bands = defaultdict(list)
    slopes = {"person": [], "car": []}
    for _, samples in groups.items():
        by_band = defaultdict(list)
        for kind, _, _, top, foot in samples:
            if foot - top < 12:
                continue
            by_band[(kind, int(foot // 90))].append(foot - top)
        for (kind, band), heights in by_band.items():
            bands[(kind, band)].append(float(np.median(heights)))
        if len(samples) >= 4:
            pair_slopes = [
                ((q[4] - q[3]) - (p[4] - p[3])) / (q[4] - p[4])
                for p, q in combinations(samples[:: max(1, len(samples) // 16)], 2)
                if abs(q[4] - p[4]) >= 14
            ]
            if pair_slopes:
                slopes[samples[0][0]].append(float(np.median(pair_slopes)))
    details = []
    for (kind, band), values in sorted(bands.items()):
        prior = (1.55, 1.90) if kind == "person" else (1.40, 1.75)
        if len(values) >= 3:
            low, high = np.quantile(values, [0.2, 0.8])
            details.append(
                {
                    "class": kind,
                    "depth_band_px": [90 * band, 90 * (band + 1)],
                    "distinct_session_track_ids": len(values),
                    "vertical_m_per_image_px_range": [
                        prior[0] / float(high),
                        prior[1] / float(low),
                    ],
                }
            )
    return {
        "method": "B_track_priors",
        "status": "unavailable",
        "reason": "vertical_scale_does_not_identify_ground_metric",
        "vertical_scale_bands": details,
        "within_track_height_vs_depth_slopes": {
            kind: {
                "tracks": len(values),
                "median_height_px_per_foot_y_px": float(np.median(values))
                if values
                else None,
            }
            for kind, values in slopes.items()
        },
    }


def method_a(frames, axis, transverse, mask, groups):
    h, w = frames[0].shape[:2]
    principal = np.array([w / 2, h / 2])
    center = axis.mean(axis=0)
    lines = structural_lines(frames)
    motion_segments = []
    for samples in groups.values():
        if len(samples) >= 4:
            positions = np.array([[x, foot] for _, _, x, _, foot in samples])
            start, end = positions[[0, -1]]
            displacement = np.linalg.norm(end - start)
            if (
                displacement > 28
                and np.quantile(
                    np.abs(
                        (positions - start)
                        @ np.array([-(end - start)[1], (end - start)[0]])
                    )
                    / displacement,
                    0.8,
                )
                < 7
            ):
                motion_segments.append([start, end])
    if motion_segments:
        lines = np.concatenate((lines, np.asarray(motion_segments)))
    longitudinal, n1 = line_candidates(lines, direction(*axis), center, w)
    lateral, n2 = line_candidates(lines, direction(*transverse), center, w)
    base = {
        "method": "A_multiframe_vanishing_points",
        "status": "unavailable",
        "assumptions": [
            "locally_planar_ground",
            "orthogonal_ground_directions",
            "principal_point_at_image_center",
            "external_size_priors_not_excel",
        ],
        "frames": len(frames),
        "motion_line_candidates": len(motion_segments),
        "line_candidates": [n1, n2],
        "stable_vps": [len(longitudinal), len(lateral)],
    }
    if not longitudinal or not lateral:
        return {**base, "reason": "insufficient_stable_line_families"}
    combos = []
    for v1 in longitudinal:
        for v2 in lateral:
            focal2 = -float((v1[1] - principal) @ (v2[1] - principal))
            if (0.4 * w) ** 2 <= focal2 <= (4 * w) ** 2:
                combos.append((v1[0] + v2[0], v1, v2, math.sqrt(focal2)))
    if not combos:
        return {**base, "reason": "incompatible_intrinsics"}
    combos.sort(key=lambda item: -item[0])
    _, v1, v2, focal = combos[0]
    if len(combos) > 1 and combos[1][0] > 0.95 * combos[0][0]:
        return {**base, "reason": "multiple_plausible_ground_planes"}
    normal = np.cross(
        np.r_[(v1[1] - principal) / focal, 1], np.r_[(v2[1] - principal) / focal, 1]
    )
    normal /= np.linalg.norm(normal)
    if normal @ np.r_[(center - principal) / focal, 1] < 0:
        normal *= -1
    people, cars = [], []
    for samples in groups.values():
        person, car = camera_height(
            [
                (0 if k == "person" else 2, s, x, top, foot)
                for k, s, x, top, foot in samples
            ],
            principal,
            focal,
            normal,
        )
        if person:
            people.append(float(np.median(person)))
        if car:
            cars.append(float(np.median(car)))
    details = {
        **base,
        "vanishing_points_px": [v1[1].tolist(), v2[1].tolist()],
        "line_support": [v1[2], v2[2]],
        "vp_leave_one_out_median_drift": [v1[3], v2[3]],
        "focal_px": focal,
        "person_track_ids_used": len(people),
        "vehicle_track_ids_used": len(cars),
    }
    if len(people) < 5:
        return {**details, "reason": "insufficient_independent_person_tracks"}
    height = float(np.median(people))
    mad = float(np.median(np.abs(np.asarray(people) - height)) / height)
    details["relative_mad"] = mad
    if mad > 0.23 or (
        len(cars) >= 3 and abs(float(np.median(cars)) - height) / height > 0.45
    ):
        return {**details, "reason": "inconsistent_scale_estimates"}

    def project(pixels):
        rays = np.column_stack([(pixels - principal) / focal, np.ones(len(pixels))])
        scale = rays @ normal
        if np.any(scale < 0.035):
            raise ValueError("useful_ground_too_close_to_estimated_horizon")
        return height * rays / scale[:, None]

    if not np.any(mask):
        return {**details, "reason": "no_usable_surface"}
    try:
        measured = dimensions(project, axis, mask, full_area=True)
    except ValueError as exc:
        return {**details, "reason": str(exc)}
    low = float(np.quantile(people, 0.2)) / height * (1.55 / 1.70)
    high = float(np.quantile(people, 0.8)) / height * (1.90 / 1.70)
    ranges = {
        key: [
            value * low ** (2 if key == "area_m2" else 1),
            value * high ** (2 if key == "area_m2" else 1),
        ]
        for key, value in measured.items()
    }
    return {
        **details,
        "status": "automatic",
        "dimensions": measured,
        "prior_sensitivity_range": ranges,
        "range_scope": "size_prior_and_track_dispersion_only",
    }


def method_c(frame, mask, orientation, evidence):
    base = {
        "method": "C_structural_reference",
        "status": "unavailable",
        "assumptions": ["physical_size_requires_independent_local_measurement"],
    }
    if not evidence:
        from geometry import crossing_stripes

        _, stripes = crossing_stripes(frame, mask, orientation)
        return {
            **base,
            "reason": "no_independently_measured_structure",
            "image_stripe_candidates": stripes,
        }
    section = np.array(evidence["section_xy_px"], float)
    width_range = np.array(evidence["width_range_m"], float)
    if (
        section.shape != (2, 2)
        or width_range.shape != (2,)
        or not np.isfinite(section).all()
        or not np.isfinite(width_range).all()
        or not 0 < width_range[0] <= width_range[1]
        or not str(evidence.get("measurement_source", "")).strip()
        or evidence.get("kind") != "measured_control_section_width"
    ):
        raise ValueError("Structural width requires a measured section and provenance")
    if np.linalg.norm(section[1] - section[0]) < 8:
        return {**base, "reason": "structural_section_too_short"}
    points = np.rint(np.linspace(*section, 32)).astype(int)
    h, w = mask.shape
    if np.any(points < 0) or np.any(points[:, 0] >= w) or np.any(points[:, 1] >= h):
        return {**base, "reason": "structural_section_outside_image"}
    coverage = float(mask[points[:, 1], points[:, 0]].mean())
    if coverage < 0.8:
        return {
            **base,
            "reason": "structural_section_outside_usable_mask",
            "section_mask_coverage": coverage,
        }
    return {
        **base,
        "status": "assisted",
        "section_mask_coverage": coverage,
        "measurement_source": evidence["measurement_source"],
        "independent_structures": 1,
        "dimensions": {
            "length_m": None,
            "width_m": float(width_range.mean()),
            "area_m2": None,
        },
        "ranges": {"width_m": width_range.tolist()},
        "reason": "local_width_only_dimensions_not_extrapolated",
    }


def method_d(mask, axis, evidence):
    base = {"method": "D_operator_ground_control", "status": "unavailable"}
    if not evidence:
        return {**base, "reason": "no_independent_operator_control"}
    train_px = np.array(evidence["fit_image_xy_px"], float)
    train_m = np.array(evidence["fit_ground_xy_m"], float)
    test_px = np.array(evidence["check_image_xy_px"], float)
    test_m = np.array(evidence["check_ground_xy_m"], float)
    for pixels, real, minimum in ((train_px, train_m, 4), (test_px, test_m, 2)):
        if (
            pixels.ndim != 2
            or pixels.shape[1] != 2
            or pixels.shape != real.shape
            or len(pixels) < minimum
            or not np.isfinite(pixels).all()
            or not np.isfinite(real).all()
        ):
            raise ValueError("Invalid operator control points")
    if not str(evidence.get("measurement_source", "")).strip():
        raise ValueError(
            "Operator calibration requires independent measurement provenance"
        )
    if any(np.linalg.norm(train_px - point, axis=1).min() < 2 for point in test_px):
        raise ValueError(
            "Operator verification points must be separate from fit points"
        )
    hull = cv.convexHull(train_px.astype(np.float32))[:, 0]
    if not np.any(mask):
        return {**base, "reason": "no_usable_surface"}
    if (polygon_mask(mask.shape, hull) & mask).sum() / mask.sum() < 0.7:
        return {**base, "reason": "control_points_do_not_cover_usable_ground"}
    transform, inliers = cv.findHomography(train_px, train_m, cv.RANSAC, 0.20)
    if transform is None or sum(inliers.ravel()) < max(
        4, math.ceil(0.75 * len(train_px))
    ):
        return {**base, "reason": "degenerate_operator_control"}

    def project(pixels):
        rhs = np.column_stack((pixels, np.ones(len(pixels)))) @ transform.T
        if (
            np.any(np.abs(rhs[:, 2]) < 1e-7)
            or np.min(rhs[:, 2]) * np.max(rhs[:, 2]) <= 0
        ):
            raise ValueError("operator_projection_crosses_horizon")
        return np.column_stack((rhs[:, :2] / rhs[:, 2, None], np.zeros(len(pixels))))

    try:
        predicted = project(test_px)[:, :2]
        errors = np.linalg.norm(predicted - test_m, axis=1)
        check_length = np.linalg.norm(test_m[0] - test_m[1])
        if check_length < 1 or float(max(errors)) > min(0.35, 0.10 * check_length):
            return {
                **base,
                "reason": "operator_holdout_error_too_high",
                "holdout_error_m": errors.tolist(),
            }
        measured = dimensions(project, axis, mask, full_area=True)
    except ValueError as exc:
        return {**base, "reason": str(exc)}
    relative_error = max(0.02, float(max(errors)) / check_length)
    ranges = {
        key: [
            value * (1 - relative_error) ** (2 if key == "area_m2" else 1),
            value * (1 + relative_error) ** (2 if key == "area_m2" else 1),
        ]
        for key, value in measured.items()
    }
    return {
        **base,
        "status": "assisted",
        "dimensions": measured,
        "measurement_source": evidence["measurement_source"],
        "fit_points": int(sum(inliers.ravel())),
        "holdout_points": len(test_px),
        "holdout_error_m": errors.tolist(),
        "ranges": ranges,
        "range_scope": "holdout_residual_sensitivity",
    }
