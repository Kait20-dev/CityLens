"""Synthetic 3D street scenes with known camera, ground plane, pedestrians and cars.

Everything produced here is SYNTHETIC and labelled so in the outputs. It is used to
check that the calibration recovers known dimensions and to measure failure modes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math

import cv2 as cv
import numpy as np

from .camera import Camera
from .observations import Box


@dataclass(frozen=True)
class SceneConfig:
    width: int = 1920
    height: int = 1080
    focal_fraction: float = 1.1          # f / image width
    tilt_deg: float = 25.0
    roll_deg: float = 0.0
    camera_height_m: float = 6.0
    space_length_m: float = 15.0
    space_width_m: float = 4.0
    space_yaw_deg: float = 35.0           # 0 = across the view, 90 = away from the camera
    space_anchor: tuple[float, float] = (0.5, 0.68)  # image point (fraction) of space centre
    obstacles: int = 1                    # permanent obstacles (e.g. kiosk) inside the space
    people: int = 40
    person_height_mean_m: float = 1.70
    person_height_sd_m: float = 0.09
    frames_per_track: int = 10
    box_noise_fraction: float = 0.02      # sd of each box edge, fraction of box height
    occluded_fraction: float = 0.0        # boxes whose bottom is hidden by 10-35 %
    vehicles: int = 8
    structural_lines: bool = True
    wrong_lines: int = 0
    seed: int = 0


@dataclass
class SyntheticScene:
    config: SceneConfig
    camera: Camera
    space_ground: np.ndarray               # (4,2) metres
    obstacles_ground: list[np.ndarray]
    space_image: np.ndarray                # (4,2) px
    obstacles_image: list[np.ndarray]
    axis_image: np.ndarray                 # (2,2) px, along the space
    boxes: list[Box] = field(default_factory=list)
    segments: np.ndarray = field(default_factory=lambda: np.empty((0, 2, 2)))
    image: np.ndarray | None = None

    @property
    def truth(self) -> dict:
        length = self.config.space_length_m
        area = length * self.config.space_width_m
        area -= sum(abs(_shoelace(o)) for o in self.obstacles_ground)
        # width_m follows the module definition: mean usable width = usable area / length
        return {"length_m": length, "width_m": area / length, "gross_width_m": self.config.space_width_m,
                "area_m2": area, "synthetic": True}


def _shoelace(poly: np.ndarray) -> float:
    x, y = poly[:, 0], poly[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def _rect(centre: np.ndarray, direction: np.ndarray, length: float, width: float) -> np.ndarray:
    normal = np.array([-direction[1], direction[0]])
    return np.array([centre + s * length / 2 * direction + t * width / 2 * normal
                     for s, t in ((-1, -1), (1, -1), (1, 1), (-1, 1))])


def _in_frame(px: np.ndarray, cam: Camera, margin: float = 4.0) -> bool:
    return bool(np.all(np.isfinite(px)) and np.all(px[:, 0] > margin) and np.all(px[:, 1] > margin)
                and np.all(px[:, 0] < cam.width - 1 - margin) and np.all(px[:, 1] < cam.height - 1 - margin))


def _ground(points_xy: np.ndarray, z: float = 0.0) -> np.ndarray:
    return np.column_stack((points_xy, np.full(len(points_xy), z)))


def make_scene(config: SceneConfig) -> SyntheticScene:
    rng = np.random.default_rng(config.seed)
    cam = Camera.centred(config.focal_fraction * config.width, math.radians(config.tilt_deg),
                         math.radians(config.roll_deg), config.camera_height_m,
                         config.width, config.height)
    anchor = np.array([config.space_anchor[0] * config.width, config.space_anchor[1] * config.height])
    centre = cam.backproject_ground(anchor)[0, :2]
    if not np.all(np.isfinite(centre)):
        raise ValueError("space anchor above the horizon")
    # space_yaw_deg is measured from the ground direction of an image row at the anchor
    across = cam.backproject_ground((anchor + [50.0, 0.0])[None])[0, :2] - centre
    base = math.atan2(across[1], across[0])
    yaw = base + math.radians(config.space_yaw_deg)
    direction = np.array([math.cos(yaw), math.sin(yaw)])
    length, width = config.space_length_m, config.space_width_m
    for _ in range(200):
        polygon = _rect(centre, direction, length, width)
        if _in_frame(cam.project(_ground(polygon)), cam, 8):
            break
        length *= 0.95
        width = min(width, length)
    else:
        raise ValueError("space does not fit into the frame")
    config = _replace(config, space_length_m=length, space_width_m=width)
    obstacles = []
    for k in range(config.obstacles):
        offset = (k + 1) / (config.obstacles + 1) - 0.5
        obstacles.append(_rect(centre + offset * length * direction * 0.8, direction,
                               min(2.0, 0.15 * length), 0.3 * width))
    scene = SyntheticScene(config, cam, polygon, obstacles, cam.project(_ground(polygon)),
                           [cam.project(_ground(o)) for o in obstacles],
                           cam.project(_ground(np.array([centre - length / 2 * direction,
                                                         centre + length / 2 * direction]))))
    scene.boxes = _people(scene, rng) + _vehicles(scene, rng, centre, direction)
    scene.segments = _segments(scene, rng, centre, direction)
    scene.image = render(scene, rng)
    return scene


def _replace(config: SceneConfig, **changes) -> SceneConfig:
    from dataclasses import replace
    return replace(config, **changes)


def _box_of(cam: Camera, corners: np.ndarray) -> np.ndarray | None:
    px = cam.project(corners)
    if not np.all(np.isfinite(px)):
        return None
    return np.array([px[:, 0].min(), px[:, 1].min(), px[:, 0].max(), px[:, 1].max()])


_RING = np.column_stack((np.cos(np.linspace(0, 2 * np.pi, 16, endpoint=False)),
                         np.sin(np.linspace(0, 2 * np.pi, 16, endpoint=False))))


def _person_corners(foot: np.ndarray, height: float, heading: np.ndarray) -> np.ndarray:
    """Walking pedestrian: feet spread along the heading (stride), narrower head."""
    side = np.array([-heading[1], heading[0]])
    feet = foot + np.outer(_RING[:, 0], 0.30 * heading) + np.outer(_RING[:, 1], 0.12 * side)
    head = foot + 0.10 * _RING
    return np.vstack((_ground(feet), _ground(head, height)))


def _people(scene: SyntheticScene, rng: np.random.Generator) -> list[Box]:
    cfg, cam = scene.config, scene.camera
    poly = scene.space_ground
    u_dir = (poly[1] - poly[0]) / np.linalg.norm(poly[1] - poly[0])
    n_dir = (poly[3] - poly[0]) / np.linalg.norm(poly[3] - poly[0])
    boxes: list[Box] = []
    for k in range(cfg.people):
        height = float(np.clip(rng.normal(cfg.person_height_mean_m, cfg.person_height_sd_m), 1.2, 2.1))
        sign = rng.choice([-1, 1])
        heading = sign * u_dir + rng.normal(0, 0.05) * n_dir
        heading /= np.linalg.norm(heading)
        start = poly[0] + rng.uniform(0, 1) * cfg.space_length_m * u_dir + rng.uniform(0.1, 0.9) * cfg.space_width_m * n_dir
        step = rng.uniform(0.5, 0.8)  # metres between sampled frames
        first = rng.integers(0, 200)
        for i in range(cfg.frames_per_track):
            foot = start + i * step * heading
            box = _box_of(cam, _person_corners(foot, height, heading))
            if box is None:
                continue
            noise = rng.normal(0, cfg.box_noise_fraction * (box[3] - box[1]), 4)
            box = box + noise
            if rng.random() < cfg.occluded_fraction:
                box[3] -= rng.uniform(0.10, 0.35) * (box[3] - box[1])
            boxes.append(Box(f"synthetic:p{k}", "person", *box, score=0.9, frame=int(first + i)))
    return boxes


def _vehicles(scene: SyntheticScene, rng: np.random.Generator, centre: np.ndarray,
              direction: np.ndarray) -> list[Box]:
    cfg, cam = scene.config, scene.camera
    normal = np.array([-direction[1], direction[0]])
    lane = centre + normal * (cfg.space_width_m / 2 + 3.5)
    boxes: list[Box] = []
    for k in range(cfg.vehicles):
        dims = (rng.normal(4.5, 0.3), rng.normal(1.8, 0.07), rng.normal(1.52, 0.12))
        sign = rng.choice([-1, 1])
        start = lane + normal * rng.uniform(-1.5, 1.5) + direction * rng.uniform(-25, 25)
        first = rng.integers(0, 200)
        for i in range(6):
            position = start + sign * direction * i * 2.5
            corners = _cuboid(position, sign * direction, dims)
            box = _box_of(cam, corners)
            if box is None:
                continue
            box = box + rng.normal(0, cfg.box_noise_fraction * (box[3] - box[1]), 4)
            boxes.append(Box(f"synthetic:v{k}", "car", *box, score=0.9, frame=int(first + i)))
    return boxes


def _cuboid(centre: np.ndarray, heading: np.ndarray, dims: tuple[float, float, float]) -> np.ndarray:
    length, width, height = dims
    side = np.array([-heading[1], heading[0]])
    base = [centre + a * length / 2 * heading + b * width / 2 * side for a in (-1, 1) for b in (-1, 1)]
    return np.vstack((_ground(np.array(base)), _ground(np.array(base), height)))


def _segments(scene: SyntheticScene, rng: np.random.Generator, centre: np.ndarray,
              direction: np.ndarray) -> np.ndarray:
    cfg, cam = scene.config, scene.camera
    if not cfg.structural_lines:
        lines3d = []
    else:
        normal = np.array([-direction[1], direction[0]])
        lines3d = []
        half = cfg.space_length_m / 2
        for offset in (-cfg.space_width_m / 2, cfg.space_width_m / 2, cfg.space_width_m / 2 + 7.0):
            a, b = centre + offset * normal - half * direction, centre + offset * normal + half * direction
            lines3d.append((np.r_[a, 0], np.r_[b, 0]))           # curbs / lane edges
        for t in np.arange(-half, half, 1.5):                      # paving joints across the space
            a = centre + t * direction - cfg.space_width_m / 2 * normal
            b = centre + t * direction + cfg.space_width_m / 2 * normal
            lines3d.append((np.r_[a, 0], np.r_[b, 0]))
        wall = -cfg.space_width_m / 2 - 1.0
        for z in (2.5, 5.0, 7.5):                                  # facade courses
            a, b = centre + wall * normal - half * direction, centre + wall * normal + half * direction
            lines3d.append((np.r_[a, z], np.r_[b, z]))
        for t in np.linspace(-half, half, 7):                      # poles / facade edges
            base = centre + t * direction + (cfg.space_width_m / 2 + 0.3) * normal
            lines3d.append((np.r_[base, 0.2], np.r_[base, 4.5]))
    segments = []
    for a, b in lines3d:
        segment = _clip_segment(cam, a, b)
        if segment is not None:
            segments.append(segment)
    for _ in range(cfg.wrong_lines):
        a = rng.uniform([0, 0], [cfg.width, cfg.height])
        angle = rng.uniform(0, math.pi)
        b = a + rng.uniform(40, 300) * np.array([math.cos(angle), math.sin(angle)])
        segments.append(np.array([a, b]))
    return np.asarray(segments, float).reshape(-1, 2, 2)


def _clip_segment(cam: Camera, a: np.ndarray, b: np.ndarray, samples: int = 200) -> np.ndarray | None:
    t = np.linspace(0, 1, samples)
    px = cam.project(a[None] + t[:, None] * (b - a)[None])
    ok = np.isfinite(px).all(axis=1) & (px[:, 0] >= 0) & (px[:, 0] < cam.width) & (px[:, 1] >= 0) & (px[:, 1] < cam.height)
    if ok.sum() < 2:
        return None
    index = np.flatnonzero(ok)
    segment = np.array([px[index[0]], px[index[-1]]])
    return segment if np.linalg.norm(segment[1] - segment[0]) > 25 else None


def render(scene: SyntheticScene, rng: np.random.Generator) -> np.ndarray:
    """A crude grey rendering: ground, space, obstacles and structural lines (no people)."""
    cam = scene.camera
    image = np.full((cam.height, cam.width, 3), 95, np.uint8)
    horizon = cam.horizon()
    if abs(horizon[1]) > 1e-9:
        ys = [-(horizon[0] * x + horizon[2]) / horizon[1] for x in (0, cam.width - 1)]
        sky = np.array([[0, 0], [cam.width - 1, 0], [cam.width - 1, ys[1]], [0, ys[0]]])
        cv.fillPoly(image, [np.rint(sky).astype(np.int32)], (170, 160, 150))
    cv.fillPoly(image, [np.rint(scene.space_image).astype(np.int32)], (135, 135, 135))
    for obstacle in scene.obstacles_image:
        cv.fillPoly(image, [np.rint(obstacle).astype(np.int32)], (60, 70, 80))
    for a, b in scene.segments:
        cv.line(image, tuple(np.rint(a).astype(int)), tuple(np.rint(b).astype(int)), (220, 220, 220), 2, cv.LINE_AA)
    noise = rng.normal(0, 4, image.shape)
    return np.clip(image + noise, 0, 255).astype(np.uint8)
