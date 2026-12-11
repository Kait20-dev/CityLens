"""Debug visualisations: calibrated overlay and rectified bird's-eye view."""

from __future__ import annotations

from pathlib import Path

import cv2 as cv
import numpy as np

from .camera import Camera
from .lines import Family
from .measure import Region, clip_half_plane, measurable_line, to_ground
from .observations import Box
from .solver import implied_heights

FAMILY_COLOURS = [(255, 160, 0), (0, 200, 255), (255, 0, 200), (120, 255, 120), (0, 120, 255)]


def _line_in_image(line: np.ndarray, size: tuple[int, int]):
    w, h = size
    if abs(line[1]) < 1e-9:
        return None
    ys = [-(line[0] * x + line[2]) / line[1] for x in (0, w - 1)]
    return (0, int(round(ys[0]))), (w - 1, int(round(ys[1])))


def _measurable(cam: Camera, regions: list[Region]) -> list[Region]:
    """Regions clipped to the part of the image that maps to finite ground points."""
    limit = measurable_line(cam)
    clipped = [Region(clip_half_plane(r.outer, limit)) for r in regions]
    clipped = [r for r in clipped if len(r.outer) >= 3]
    if not clipped:
        raise ValueError("region_entirely_near_or_above_horizon")
    return clipped


def _ground_grid(cam: Camera, regions: list[Region], step: float) -> list[tuple[np.ndarray, np.ndarray]]:
    points = np.vstack([to_ground(cam, r.outer) for r in _measurable(cam, regions)])
    lo = np.floor(points.min(axis=0) / step) * step - step
    hi = np.ceil(points.max(axis=0) / step) * step + step
    lines = []
    for x in np.arange(lo[0], hi[0] + step / 2, step):
        lines.append((np.array([x, lo[1], 0]), np.array([x, hi[1], 0])))
    for y in np.arange(lo[1], hi[1] + step / 2, step):
        lines.append((np.array([lo[0], y, 0]), np.array([hi[0], y, 0])))
    return lines


def overlay(image: np.ndarray, report: dict, regions: list[Region], people: list[Box],
            families: list[Family], axis_px: np.ndarray | None = None) -> np.ndarray:
    out = image.copy()
    size = (out.shape[1], out.shape[0])
    cam: Camera | None = report.get("_camera")
    for index, family in enumerate(families):
        colour = FAMILY_COLOURS[index % len(FAMILY_COLOURS)]
        for a, b in family.segments:
            cv.line(out, tuple(np.rint(a).astype(int)), tuple(np.rint(b).astype(int)), colour, 2, cv.LINE_AA)
    for region in regions:
        cv.polylines(out, [np.rint(region.outer).astype(np.int32)], True, (0, 255, 0), 2, cv.LINE_AA)
        for hole in region.holes:
            cv.polylines(out, [np.rint(hole).astype(np.int32)], True, (0, 0, 255), 2, cv.LINE_AA)
    if axis_px is not None:
        a, b = np.rint(axis_px).astype(int)
        cv.arrowedLine(out, tuple(a), tuple(b), (255, 255, 0), 2, cv.LINE_AA)
    if cam is not None:
        extent = report["dimensions"].get("length_m") or 10
        step = 1.0 if extent < 25 else 5.0
        try:
            grid = _ground_grid(cam, regions, step)
        except ValueError:
            grid = []
        for a, b in grid:
            t = np.linspace(0, 1, 60)[:, None]
            px = cam.project(a + t * (b - a))
            ok = np.isfinite(px).all(axis=1) & (cam.depression_deg(np.nan_to_num(px)) > 1.0)
            pts = np.rint(px[ok]).astype(np.int32)
            if len(pts) > 1:
                cv.polylines(out, [pts], False, (200, 200, 200), 1, cv.LINE_AA)
        for line, colour in ((cam.horizon(), (0, 255, 255)), (measurable_line(cam), (0, 140, 255))):
            ends = _line_in_image(line, size)
            if ends:
                cv.line(out, *ends, colour, 2, cv.LINE_AA)
        if people:
            heights = implied_heights(cam, np.array([b.foot for b in people]), np.array([b.y0 for b in people]))
            for box, h in zip(people, heights):
                good = np.isfinite(h) and 1.45 <= h <= 2.0
                colour = (0, 220, 0) if good else (0, 0, 255)
                cv.rectangle(out, (int(box.x0), int(box.y0)), (int(box.x1), int(box.y1)), colour, 1)
                if np.isfinite(h):
                    cv.putText(out, f"{h:.2f}", (int(box.x0), int(box.y0) - 2), cv.FONT_HERSHEY_SIMPLEX,
                               0.4, colour, 1, cv.LINE_AA)
    _panel(out, report)
    return out


def _panel(out: np.ndarray, report: dict) -> None:
    dims, ranges = report.get("dimensions", {}), report.get("ranges", {})
    lines = [f"status: {report.get('status')}  method: {report.get('method')}"]
    for key, unit in (("length_m", "m"), ("width_m", "m"), ("area_m2", "m2")):
        if dims.get(key) is not None:
            lo, hi = ranges[key]
            lines.append(f"{key[:-2] if unit == 'm' else 'area'}: {dims[key]:.1f} {unit} [{lo:.1f}..{hi:.1f}]")
    if report.get("camera"):
        c = report["camera"]
        lines.append(f"f={c['focal_px']:.0f}px tilt={c['tilt_deg']:.1f} roll={c['roll_deg']:.1f} h={c['height_m']:.2f}m")
    if report.get("reason"):
        lines.append(f"reason: {report['reason'][:80]}")
    cv.rectangle(out, (0, 0), (620, 22 * len(lines) + 10), (0, 0, 0), -1)
    for i, text in enumerate(lines):
        cv.putText(out, text, (8, 24 + 22 * i), cv.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1, cv.LINE_AA)


def birdseye(image: np.ndarray, cam: Camera, regions: list[Region], metres_per_px: float | None = None,
             margin_m: float = 2.0, grid_m: float | None = None) -> np.ndarray:
    """Rectified top view of the measured region (north = ground +Y)."""
    regions = _measurable(cam, regions)
    points = np.vstack([to_ground(cam, r.outer) for r in regions])
    lo, hi = points.min(axis=0) - margin_m, points.max(axis=0) + margin_m
    extent = hi - lo
    scale = metres_per_px or max(extent) / 900
    size = np.ceil(extent / scale).astype(int)
    to_px = np.array([[1 / scale, 0, -lo[0] / scale], [0, -1 / scale, hi[1] / scale], [0, 0, 1]])
    transform = to_px @ cam.image_to_ground()
    top = cv.warpPerspective(image, transform, (int(size[0]), int(size[1])))
    if grid_m is not None:
        for x in np.arange(np.ceil(lo[0]/grid_m)*grid_m, hi[0], grid_m):
            column = round((x-lo[0])/scale)
            cv.line(top, (column, 0), (column, top.shape[0]-1), (160,160,160), 1)
        for y in np.arange(np.ceil(lo[1]/grid_m)*grid_m, hi[1], grid_m):
            row = round((hi[1]-y)/scale)
            cv.line(top, (0, row), (top.shape[1]-1, row), (160,160,160), 1)
    for region in regions:
        ground = to_ground(cam, region.outer)
        px = np.column_stack((ground, np.ones(len(ground)))) @ to_px.T
        cv.polylines(top, [np.rint(px[:, :2]).astype(np.int32)], True, (0, 255, 0), 2, cv.LINE_AA)
    bar = int(round((5.0 if max(extent) > 20 else 1.0) / scale))
    cv.line(top, (10, top.shape[0] - 15), (10 + bar, top.shape[0] - 15), (255, 255, 255), 3)
    cv.putText(top, "5 m" if max(extent) > 20 else "1 m", (12, top.shape[0] - 22), cv.FONT_HERSHEY_SIMPLEX,
               0.5, (255, 255, 255), 1, cv.LINE_AA)
    return top


def save(path: Path, image: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not cv.imwrite(str(path), image):
        raise OSError(f"cannot write {path.name}")
