"""Metric dimensions of an arbitrary image polygon (with holes) on the ground plane.

A plane-to-plane homography maps straight image edges to straight ground edges, so the
area of the projected polygon is exact for a correct homography (no per-pixel
metres-per-pixel approximation). Length is the extent along the space axis; width is
reported both as mean usable width (area / length) and as a cross-section profile.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2 as cv
import numpy as np

from .camera import Camera

MIN_DEPRESSION_DEG = 1.5  # rays closer to the horizon are not measured (unbounded error)


@dataclass(frozen=True)
class Region:
    outer: np.ndarray                 # (N,2) image px
    holes: tuple[np.ndarray, ...] = ()


def shoelace(poly: np.ndarray) -> float:
    x, y = poly[:, 0], poly[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def mask_to_regions(mask: np.ndarray, epsilon_px: float = 1.0, min_area_px: float = 30.0) -> list[Region]:
    """Polygons with holes from a binary mask (outer contours with their child holes)."""
    contours, hierarchy = cv.findContours((mask > 0).astype(np.uint8), cv.RETR_CCOMP, cv.CHAIN_APPROX_SIMPLE)
    if hierarchy is None:
        return []
    hierarchy = hierarchy[0]
    regions = []
    for i, contour in enumerate(contours):
        if hierarchy[i][3] != -1 or cv.contourArea(contour) < min_area_px:
            continue
        outer = cv.approxPolyDP(contour, epsilon_px, True)[:, 0].astype(float)
        holes = []
        child = hierarchy[i][2]
        while child != -1:
            if cv.contourArea(contours[child]) >= min_area_px:
                holes.append(cv.approxPolyDP(contours[child], epsilon_px, True)[:, 0].astype(float))
            child = hierarchy[child][0]
        if len(outer) >= 3:
            regions.append(Region(outer, tuple(holes)))
    return regions


def clip_half_plane(poly: np.ndarray, line: np.ndarray) -> np.ndarray:
    """Sutherland-Hodgman clip keeping points with line . (x, y, 1) >= 0."""
    out = []
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        fa, fb = line @ np.r_[a, 1], line @ np.r_[b, 1]
        if fa >= 0:
            out.append(a)
        if (fa >= 0) != (fb >= 0):
            t = fa / (fa - fb)
            out.append(a + t * (b - a))
    return np.array(out).reshape(-1, 2)


def measurable_line(cam: Camera, min_depression_deg: float = MIN_DEPRESSION_DEG) -> np.ndarray:
    """Image line parallel to the horizon below which, inside the frame, every ray has
    at least ``min_depression_deg`` depression.

    The constant-depression locus is a conic. Along a line parallel to the horizon the
    depression is largest on the principal vertical and decreases towards the frame
    edges, so the line is placed using the worst point that lies inside the image
    (conservative: slightly more is clipped than strictly necessary).
    """
    # For l = K^-T R e_z, l.x has the sign of the ray's vertical component (x in front of
    # the camera), so the ground side is l.x < 0 for any tilt: negate to make it positive.
    horizon = -cam.horizon()
    centre = np.array([cam.cx, cam.cy, 1.0])
    foot = centre[:2] - (horizon @ centre) * horizon[:2]
    along = np.array([-horizon[1], horizon[0]])
    w, h = cam.width - 1, cam.height - 1

    def worst(distance: float) -> float:
        # depression is monotone away from the principal vertical, so its minimum over the
        # visible part of the line is at the frame-border crossings
        base = foot + distance * horizon[:2]
        points = [base]
        for axis, bound in ((0, 0.0), (0, w), (1, 0.0), (1, h)):
            if abs(along[axis]) > 1e-12:
                p = base + (bound - base[axis]) / along[axis] * along
                if -1e-6 <= p[0] <= w + 1e-6 and -1e-6 <= p[1] <= h + 1e-6:
                    points.append(p)
        return float(cam.depression_deg(np.array(points)).min())

    lo, hi = 0.0, 4.0 * max(cam.width, cam.height)
    for _ in range(50):
        mid = (lo + hi) / 2
        if worst(mid) < min_depression_deg:
            lo = mid
        else:
            hi = mid
    shifted = horizon.copy()
    shifted[2] -= hi
    return shifted


def check_measurable(cam: Camera, pixels: np.ndarray, min_depression_deg: float = MIN_DEPRESSION_DEG) -> None:
    if np.any(~(cam.depression_deg(np.asarray(pixels, float)) > min_depression_deg)):
        raise ValueError("point_near_or_above_horizon")


def to_ground(cam: Camera, pixels: np.ndarray) -> np.ndarray:
    homogeneous = np.column_stack((pixels, np.ones(len(pixels)))) @ cam.image_to_ground().T
    return homogeneous[:, :2] / homogeneous[:, 2:3]


def measure(cam: Camera, regions: list[Region], axis_px: np.ndarray | None = None,
            min_depression_deg: float = MIN_DEPRESSION_DEG, profile: bool = True) -> dict:
    if not regions:
        raise ValueError("empty_region")
    limit = measurable_line(cam, min_depression_deg)
    image_area = sum(abs(shoelace(r.outer)) for r in regions)
    grounds, kept_image_area = [], 0.0
    for region in regions:
        outer = clip_half_plane(region.outer, limit)
        if len(outer) < 3:
            continue
        kept_image_area += abs(shoelace(outer))
        holes = [clip_half_plane(h, limit) for h in region.holes]
        grounds.append((to_ground(cam, outer), [to_ground(cam, h) for h in holes if len(h) >= 3]))
    if not grounds:
        raise ValueError("region_entirely_near_or_above_horizon")
    # Holes are assumed to lie inside their outer contour (true for mask_to_regions and for
    # obstacle masks subtracted before contour extraction, see cli.load_regions).
    area = sum(abs(shoelace(o)) - sum(abs(shoelace(h)) for h in hs) for o, hs in grounds)
    points = np.vstack([o for o, _ in grounds])
    if axis_px is not None:
        check_measurable(cam, axis_px, min_depression_deg)
        axis = to_ground(cam, np.asarray(axis_px, float))
        direction = axis[1] - axis[0]
    else:
        (_, _), (w, h), angle = cv.minAreaRect(points.astype(np.float32))
        theta = np.radians(angle if w >= h else angle + 90)
        direction = np.array([np.cos(theta), np.sin(theta)])
    direction = direction / np.linalg.norm(direction)
    along = points @ direction
    length = float(along.max() - along.min())
    if length <= 0 or area <= 0:
        raise ValueError("degenerate_ground_polygon")
    result = {
        "length_m": length,
        "width_m": area / length,
        "area_m2": float(area),
        "clipped_image_fraction": float(1 - kept_image_area / image_area) if image_area else 0.0,
        "max_distance_m": float(np.linalg.norm(points, axis=1).max()),
    }
    if profile:
        result["width_profile_m"] = _width_profile(grounds, direction, length)
    return result


def _width_profile(grounds, direction: np.ndarray, length: float) -> dict:
    normal = np.array([-direction[1], direction[0]])
    basis = np.column_stack((direction, normal))
    all_points = np.vstack([o @ basis for o, _ in grounds])
    origin = all_points.min(axis=0)
    cell = max(0.05, length / 600)
    size = np.ceil((all_points.max(axis=0) - origin) / cell).astype(int) + 2
    if size.prod() > 4e7:
        return {}
    raster = np.zeros((size[1], size[0]), np.uint8)
    for outer, holes in grounds:
        cv.fillPoly(raster, [np.rint((outer @ basis - origin) / cell).astype(np.int32)], 1)
        for hole in holes:
            cv.fillPoly(raster, [np.rint((hole @ basis - origin) / cell).astype(np.int32)], 0)
    widths = raster.sum(axis=0) * cell
    widths = widths[widths > 0]
    if len(widths) < 5:
        return {}
    trim = widths[int(0.05 * len(widths)):max(int(0.95 * len(widths)), int(0.05 * len(widths)) + 1)]
    p10, p50, p90 = np.quantile(trim, [0.1, 0.5, 0.9])
    return {"p10": float(p10), "median": float(p50), "p90": float(p90), "cell_m": cell}
