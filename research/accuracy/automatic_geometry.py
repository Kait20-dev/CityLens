"""Image-space geometry with temporal semantic votes and separately reported stripe candidates."""

from collections import defaultdict

import cv2 as cv
import numpy as np


def filtered_components(surface, points=(), minimum=160):
    count, labels, stats, _ = cv.connectedComponentsWithStats(surface.astype(np.uint8))
    support = defaultdict(set)
    h, w = surface.shape
    for identity, x, y in points:
        if 0 <= x < w and 0 <= y < h:
            support[int(labels[int(y), int(x)])].add(identity)
    components = []
    keep = np.zeros(count, dtype=np.uint8)
    for label in range(1, count):
        size = int(stats[label, cv.CC_STAT_AREA])
        if size < minimum:
            continue
        keep[label] = 1
        components.append(
            {"area_image_px": size, "observed_track_ids": len(support[label])}
        )
    return keep[labels], sorted(
        components, key=lambda x: (-x["observed_track_ids"], -x["area_image_px"])
    )


def stripe_candidates(frames, road):
    """Report a separate candidate mask, never silently merge road paint into sidewalk."""
    gray = np.median(
        [cv.cvtColor(frame, cv.COLOR_BGR2GRAY) for frame in frames], axis=0
    ).astype(np.uint8)
    white = cv.morphologyEx(
        gray, cv.MORPH_TOPHAT, cv.getStructuringElement(cv.MORPH_RECT, (17, 17))
    )
    features = ((white > 21) & (gray > 140) & (road > 0)).astype(np.uint8)
    features = cv.morphologyEx(features, cv.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    contours, _ = cv.findContours(features, cv.RETR_EXTERNAL, cv.CHAIN_APPROX_SIMPLE)
    parts = []
    for contour in contours:
        if cv.contourArea(contour) < 22:
            continue
        rect = cv.minAreaRect(contour)
        x, y = rect[0]
        w, h = rect[1]
        if min(w, h) < 1.6 or max(w, h) < 2.7 * min(w, h):
            continue
        angle = np.deg2rad(rect[2] + (90 if h > w else 0))
        parts.append(
            (
                np.array([x, y]),
                np.array([np.cos(angle), np.sin(angle)]),
                max(w, h),
                contour,
            )
        )
    best = []
    for seed, axis, length, _ in parts:
        normal = np.array([-axis[1], axis[0]])
        cluster = sorted(
            [
                (float((point - seed) @ normal), contour)
                for point, axis2, length2, contour in parts
                if abs(axis @ axis2) > 0.93
                and 0.35 * length < length2 < 2.8 * length
                and abs((point - seed) @ axis) < 0.75 * length
                and abs((point - seed) @ normal) < 220
            ],
            key=lambda x: x[0],
        )
        if len(cluster) < 5:
            continue
        spacing = np.diff([item[0] for item in cluster])
        if (
            np.any(spacing < 4)
            or np.median(spacing) > 45
            or np.std(spacing) > 0.42 * np.mean(spacing)
        ):
            continue
        if len(cluster) > len(best):
            best = cluster
    result = np.zeros_like(road, dtype=np.uint8)
    if best:
        hull = cv.convexHull(np.concatenate([contour for _, contour in best]))
        cv.fillPoly(result, [hull], 1)
        if (result * road).sum() < 0.80 * result.sum():
            return np.zeros_like(road, dtype=np.uint8), 0
        result &= road
    return result, len(best)


def auto_surface(frames, labels, foot_points):
    votes = np.stack(labels)
    majority = len(labels) // 2 + 1
    permanent = np.sum(np.isin(votes, [2, 3, 4, 5, 6, 7, 8, 9]), axis=0) >= majority
    road = (np.sum(votes == 0, axis=0) >= majority).astype(np.uint8)
    sidewalk = (
        (np.sum(votes == 1, axis=0) >= majority) & ~permanent & ~road.astype(bool)
    )
    mask, components = filtered_components(sidewalk, foot_points)
    stripes, n = stripe_candidates(frames, road)
    return (
        mask,
        stripes,
        {
            "components": components,
            "usable_image_px": int(mask.sum()),
            "unconfirmed_stripe_candidates": n,
            "stripe_candidate_image_px": int(stripes.sum()),
            "mode": "automatic_image_space",
            "stripe_candidates_in_occupancy": False,
        },
    )
