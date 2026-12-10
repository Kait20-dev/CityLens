"""Independent scale from passenger cars.

Given a scale-free camera (f, tilt, roll known, height unknown), each moving car gives
an estimate of the camera height: the height s for which a cuboid with prior
dimensions, placed on the ground with the heading of its own trajectory, projects to a
box of the observed size. Ground positions and headings scale with s, so the estimate
is solved per box by a 1-D search. Tracks are summarised by their median, then by the
median over tracks. The spread over tracks and over sampled dimension priors gives the
range. Parked cars (no heading) are ignored.
"""

from __future__ import annotations

import math

import numpy as np
from scipy.optimize import minimize_scalar

from .camera import Camera
from .observations import Box, tracks_by_id
from .priors import VehiclePrior


def _cuboid(centre: np.ndarray, heading: np.ndarray, dims) -> np.ndarray:
    length, width, height = dims
    side = np.array([-heading[1], heading[0]])
    base = np.array([centre + a * length / 2 * heading + b * width / 2 * side
                     for a in (-1, 1) for b in (-1, 1)])
    zeros, tops = np.zeros((4, 1)), np.full((4, 1), height)
    return np.vstack((np.hstack((base, zeros)), np.hstack((base, tops))))


def _predicted_box(cam: Camera, foot_px: np.ndarray, heading: np.ndarray, dims) -> np.ndarray | None:
    target = cam.backproject_ground(foot_px[None])[0, :2]
    if not np.all(np.isfinite(target)):
        return None
    centre = target.copy()
    for _ in range(4):  # move the cuboid until its box bottom-centre lands on the observed one
        px = cam.project(_cuboid(centre, heading, dims))
        if not np.all(np.isfinite(px)):
            return None
        bottom = np.array([(px[:, 0].min() + px[:, 0].max()) / 2, px[:, 1].max()])
        landed = cam.backproject_ground(bottom[None])[0, :2]
        if not np.all(np.isfinite(landed)):
            return None
        centre = centre + (target - landed)
    px = cam.project(_cuboid(centre, heading, dims))
    return np.array([px[:, 0].min(), px[:, 1].min(), px[:, 0].max(), px[:, 1].max()])


def _heading(cam: Camera, samples: list[Box]) -> np.ndarray | None:
    feet = np.array([b.foot for b in samples])
    ground = cam.backproject_ground(feet)[:, :2]
    if not np.all(np.isfinite(ground)):
        return None
    delta = ground[-1] - ground[0]
    spread = np.linalg.norm(delta)
    if spread < 2.0 * cam.height_m / 10:  # less than ~2 m at a 10 m camera: parked or jitter
        return None
    return delta / spread


def height_from_box(cam_unit: Camera, box: Box, heading: np.ndarray, dims) -> float | None:
    observed = np.array([box.w, box.h])

    def loss(log_h: float) -> float:
        cam = cam_unit.with_height(math.exp(log_h))
        pred = _predicted_box(cam, box.foot, heading, dims)
        if pred is None:
            return 1e3
        size = np.array([pred[2] - pred[0], pred[3] - pred[1]])
        return float(np.sum(np.log(np.maximum(size, 1e-3) / observed) ** 2))

    result = minimize_scalar(loss, bounds=(math.log(1.0), math.log(80.0)), method="bounded",
                             options={"xatol": 1e-3})
    if not result.success or result.fun > 0.08:  # > ~20 % box-size mismatch: not a car-shaped fit
        return None
    return math.exp(result.x)


def vehicle_scale(cam_unit: Camera, cars: list[Box], prior: VehiclePrior = VehiclePrior(),
                  draws: int = 12, seed: int = 0, max_boxes_per_track: int = 4) -> dict:
    """Camera height implied by cars; returns estimate, range and track count."""
    rng = np.random.default_rng(seed)
    tracks = {k: v for k, v in tracks_by_id(cars).items() if len(v) >= 3}
    per_track: list[float] = []
    usable = []
    for samples in tracks.values():
        heading = _heading(cam_unit.with_height(10.0), samples)
        if heading is None:
            continue
        index = np.linspace(0, len(samples) - 1, min(max_boxes_per_track, len(samples))).round().astype(int)
        usable.append((heading, [samples[i] for i in np.unique(index)]))
    mean_dims = (prior.length_m[0], prior.width_m[0], prior.height_m[0])
    for heading, boxes in usable:
        values = [height_from_box(cam_unit, b, heading, mean_dims) for b in boxes]
        values = [v for v in values if v is not None]
        if values:
            per_track.append(float(np.median(values)))
    if len(per_track) < 3:
        return {"status": "unavailable", "reason": "insufficient_moving_car_tracks",
                "tracks_used": len(per_track)}
    sampled = []
    for _ in range(draws):
        dims = (rng.normal(*prior.length_m), rng.normal(*prior.width_m), rng.normal(*prior.height_m))
        pick = rng.choice(len(usable), len(usable), replace=True)
        values = []
        for i in pick:
            heading, boxes = usable[i]
            v = height_from_box(cam_unit, boxes[len(boxes) // 2], heading, dims)
            if v is not None:
                values.append(v)
        if len(values) >= 3:
            sampled.append(float(np.median(values)))
    estimate = float(np.median(per_track))
    low, high = (np.quantile(sampled, [0.05, 0.95]) if len(sampled) >= 5 else (np.nan, np.nan))
    return {
        "status": "ok",
        "camera_height_m": estimate,
        "range_m": [float(low), float(high)],
        "tracks_used": len(per_track),
        "track_relative_mad": float(np.median(np.abs(np.array(per_track) - estimate)) / estimate),
        "assumption": prior.describe(),
    }
