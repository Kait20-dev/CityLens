"""Automatic pedestrian zones and control lines for a video of any resolution.

Primary source: a Mapillary ground layer (sidewalk + crosswalk masks) when the node has
the Mapillary model and `research/advanced_vision/tools/cache_mapillary.py` can run.
Fallback: where people actually walk, from the foot points of tracked persons. The
method is recorded for every zone, and manual zones from the operator replace both.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

from . import REPO

GRID = (160, 90)  # occupancy grid (w, h) for trajectory density
MAX_ZONES = 3
MIN_ZONE_SHARE = 0.01  # of the frame


def foot_points(frames: list[dict]) -> list[tuple[str, float, float, float]]:
    """(track key, time, x, y) of person ground points, normalised."""
    points = []
    for frame in frames:
        session = frame.get("session", "s")
        for track in frame.get("tracks", []):
            if track.get("class") != "person":
                continue
            x, y, w, h = (float(v) for v in track["bbox"])
            points.append((f"{session}:{track['id']}", float(frame["time_s"]), x + w / 2, y + h))
    return points


def _polygons(mask: np.ndarray, method: str, kind: str) -> list[dict]:
    h, w = mask.shape
    contours, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL,
                                   cv2.CHAIN_APPROX_SIMPLE)
    zones = []
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:MAX_ZONES]:
        if cv2.contourArea(contour) < MIN_ZONE_SHARE * w * h:
            continue
        epsilon = 0.004 * cv2.arcLength(contour, True)
        approx = cv2.approxPolyDP(contour, epsilon, True)[:, 0, :]
        while len(approx) > 32:
            epsilon *= 1.5
            approx = cv2.approxPolyDP(contour, epsilon, True)[:, 0, :]
        if len(approx) < 3:
            continue
        points = [[round(float(x) / (w - 1), 4), round(float(y) / (h - 1), 4)] for x, y in approx]
        zones.append({"points": points, "method": method, "kind": kind})
    return zones


def trajectory_zones(points) -> list[dict]:
    if len({p[0] for p in points}) < 2:
        return []
    gw, gh = GRID
    heat = np.zeros((gh, gw), np.float32)
    for _, _, x, y in points:
        heat[min(gh - 1, max(0, int(y * gh))), min(gw - 1, max(0, int(x * gw)))] += 1
    heat = cv2.GaussianBlur(heat, (0, 0), sigmaX=3)
    mask = (heat >= 0.12 * float(heat.max())).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))
    return _polygons(mask, "trajectory_density", "pedestrian_zone")


def mapillary_zones(video: Path, model: Path | None, duration: float, out: Path,
                    size: tuple[int, int]) -> list[dict]:
    """Runs the existing Mapillary layer tool; returns [] when the model is unavailable."""
    if model is None or not model.is_dir():
        return []
    target = out / "mapillary-ground.npz"
    samples = ",".join(f"{duration * k:.2f}" for k in (0.2, 0.5, 0.8))
    tool = REPO / "research" / "advanced_vision" / "tools" / "cache_mapillary.py"
    result = subprocess.run([sys.executable, str(tool), str(video), "--model", str(model),
                             "--output", str(target), "--crop", f"0,0,{size[0]},{size[1]}",
                             "--samples", samples], capture_output=True, timeout=1800)
    if result.returncode != 0 or not target.is_file():
        return []
    layers = np.load(target)
    walkable = (layers["sidewalk"] > 0) | (layers["crosswalk_candidates"] > 0)
    walkable = cv2.morphologyEx(walkable.astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    return _polygons(walkable, "mapillary_ground", "sidewalk")


def _direction(points, polygon: np.ndarray) -> np.ndarray | None:
    """Dominant walking direction inside the zone (sign-free principal axis of motion)."""
    tracks: dict[str, list[tuple[float, float, float]]] = {}
    for key, t, x, y in points:
        if cv2.pointPolygonTest(polygon, (x, y), False) >= 0:
            tracks.setdefault(key, []).append((t, x, y))
    moves = []
    for samples in tracks.values():
        samples.sort()
        (_, x0, y0), (_, x1, y1) = samples[0], samples[-1]
        if np.hypot(x1 - x0, y1 - y0) > 0.02:
            moves.append((x1 - x0, y1 - y0))
    if len(moves) < 2:
        return None
    vectors = np.array(moves, np.float64)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    _, _, vt = np.linalg.svd(vectors, full_matrices=False)
    return vt[0]


def control_line(zone_id: str, polygon: np.ndarray, points) -> dict:
    """Line through the zone centre, across the dominant direction of movement."""
    moments = cv2.moments(polygon)
    centre = np.array([moments["m10"] / moments["m00"], moments["m01"] / moments["m00"]]) \
        if moments["m00"] else polygon.mean(axis=0)
    direction = _direction(points, polygon)
    if direction is None:  # no movement: cut across the longer side of the zone
        (_, _), (w, h), angle = cv2.minAreaRect(polygon)
        theta = np.deg2rad(angle if w >= h else angle + 90)
        direction = np.array([np.cos(theta), np.sin(theta)])
    normal = np.array([-direction[1], direction[0]])
    half = 0.5 * float(np.ptp(polygon @ normal))
    a = np.clip(centre - normal * half * 0.9, 0, 1)
    b = np.clip(centre + normal * half * 0.9, 0, 1)
    return {"id": f"{zone_id}-line", "name": "Контрольная линия", "zone_id": zone_id,
            "a": [round(float(a[0]), 4), round(float(a[1]), 4)],
            "b": [round(float(b[0]), 4), round(float(b[1]), 4)], "method": "auto_flow_axis"}


def auto_layout(frames: list[dict], video: Path, mapillary_model: Path | None, duration: float,
                size: tuple[int, int], out: Path) -> dict:
    points = foot_points(frames)
    zones = mapillary_zones(video, mapillary_model, duration, out, size) or trajectory_zones(points)
    if not zones:
        zones = [{"points": [[0, 0.35], [1, 0.35], [1, 1], [0, 1]], "method": "fallback_lower_frame",
                  "kind": "pedestrian_zone"}]
    layout = {"zones": [], "lines": []}
    for index, zone in enumerate(zones, start=1):
        zone_id = f"zone-{index}"
        layout["zones"].append({"id": zone_id, "name": f"Пешеходная зона {index}", **zone})
        polygon = np.array(zone["points"], np.float32)
        layout["lines"].append(control_line(zone_id, polygon, points))
    return layout


def zone_mask(points: list[list[float]], size: tuple[int, int]) -> np.ndarray:
    w, h = size
    mask = np.zeros((h, w), np.uint8)
    polygon = np.rint(np.array(points, np.float64) * [w - 1, h - 1]).astype(np.int32)
    cv2.fillPoly(mask, [polygon], 255)
    return mask
