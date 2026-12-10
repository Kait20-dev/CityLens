"""Joint robust estimation of camera focal length, tilt, roll and height.

Unknowns x = [log f, tilt, roll, log h, yaw_1..yaw_J, H_1..H_K]

* yaw_j   - ground direction of horizontal line family j (nuisance)
* H_k     - bbox height (m) of pedestrian track k (latent, with population prior)

Residuals (all dimensionless, scaled by their noise level):

1. pedestrian head:  v(project(G(foot) + H_k e_z)) - v_top,  sigma = max(1 px, 3 % box height)
   where G(foot) is the ground intersection of the box bottom-centre ray. Only the
   vertical image coordinate is used: axis-aligned boxes carry no information about the
   slant of the person.
2. height prior:     (H_k - mu) / sigma_individual
3. line families:    endpoint distance (px) to the line joining the segment midpoint with
   the family vanishing point (vertical VP or horizontal VP of yaw_j), sigma = 2 px.

A pure-geometry solve (no pedestrians) fixes h = 1 and recovers only the scale-free
part (f, tilt, roll). The scale always comes from a size prior; ground lengths are
proportional to it, which the uncertainty analysis exploits.

The problem is non-convex, therefore it is solved from a grid of initial (f, tilt) and
all distinct local minima are kept for the identifiability check.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math

import numpy as np
from scipy.optimize import least_squares
from scipy.sparse import lil_matrix

from .camera import Camera, rotation
from .lines import Family, segment_vp_error
from .observations import Box
from .priors import Priors

LINE_SIGMA_PX = 2.0
HEAD_SIGMA_FRACTION = 0.03
ROBUST_SCALE = 2.0  # residual (in sigmas) at which soft-L1 starts down-weighting


@dataclass
class Problem:
    size: tuple[int, int]
    people: list[Box] = field(default_factory=list)
    families: list[Family] = field(default_factory=list)
    priors: Priors = field(default_factory=Priors)
    use_people: bool = True

    def __post_init__(self) -> None:
        tracks = sorted({b.track for b in self.people}) if self.use_people else []
        self.track_ids = tracks
        index = {t: i for i, t in enumerate(tracks)}
        people = self.people if self.use_people else []
        self.box_track = np.array([index[b.track] for b in people], int)
        self.foot = np.array([b.foot for b in people], float).reshape(-1, 2)
        self.top = np.array([b.y0 for b in people], float)
        self.sigma_head = np.maximum(1.0, HEAD_SIGMA_FRACTION * np.array([b.h for b in people], float))
        self.vertical = [f for f in self.families if f.role == "vertical"]
        self.horizontal = [f for f in self.families if f.role == "horizontal"]

    @property
    def n_tracks(self) -> int:
        return len(self.track_ids)

    @property
    def n_yaw(self) -> int:
        return len(self.horizontal)

    def unpack(self, x: np.ndarray) -> tuple[Camera, np.ndarray, np.ndarray]:
        w, h = self.size
        height = math.exp(x[3]) if self.n_tracks else 1.0
        cam = Camera.centred(math.exp(x[0]), x[1], x[2], height, w, h)
        yaws = x[4:4 + self.n_yaw]
        heights = x[4 + self.n_yaw:]
        return cam, yaws, heights

    # ------------------------------------------------------------------ residuals
    def residuals(self, x: np.ndarray) -> np.ndarray:
        cam, yaws, heights = self.unpack(x)
        parts = []
        if self.n_tracks:
            parts.append(self._people_residuals(cam, heights))
            prior = self.priors.person
            parts.append((heights - prior.mean_m) / prior.individual_sd_m)
        vp_vertical = cam.vertical_vp()
        for family in self.vertical:
            parts.append(segment_vp_error(family.segments, vp_vertical) / LINE_SIGMA_PX)
        for family, yaw in zip(self.horizontal, yaws):
            parts.append(segment_vp_error(family.segments, cam.horizontal_vp(yaw)) / LINE_SIGMA_PX)
        return np.concatenate(parts) if parts else np.zeros(1)

    def _people_residuals(self, cam: Camera, heights: np.ndarray) -> np.ndarray:
        rays = cam.pixel_rays(self.foot)
        down = np.maximum(-rays[:, 2], 1e-4)  # rays above the horizon are pushed far away
        near = cam.centre + rays * (cam.height_m / down)[:, None]
        near[:, 2] = 0.0
        heads = body_top(near, heights[self.box_track], self.priors.person)
        kr = cam.K @ cam.R
        p = (heads - cam.centre) @ kr.T
        v = p[:, 1] / np.where(np.abs(p[:, 2]) < 1e-9, 1e-9, p[:, 2])
        return (v - self.top) / self.sigma_head

    def sparsity(self) -> lil_matrix:
        n_people = len(self.top) if self.n_tracks else 0
        n_lines = sum(len(f.segments) for f in self.families)
        rows = n_people + self.n_tracks + n_lines
        cols = 4 + self.n_yaw + self.n_tracks
        pattern = lil_matrix((max(rows, 1), cols), dtype=int)
        row = 0
        for i in range(n_people):
            pattern[row, :4] = 1
            pattern[row, 4 + self.n_yaw + self.box_track[i]] = 1
            row += 1
        for k in range(self.n_tracks):
            pattern[row, 4 + self.n_yaw + k] = 1
            row += 1
        for family in self.vertical:
            for _ in range(len(family.segments)):
                pattern[row, :3] = 1
                row += 1
        for j, family in enumerate(self.horizontal):
            for _ in range(len(family.segments)):
                pattern[row, :3] = 1
                pattern[row, 4 + j] = 1
                row += 1
        return pattern

    def bounds(self) -> tuple[np.ndarray, np.ndarray]:
        w = self.size[0]
        p = self.priors
        lo = [math.log(p.focal_range_fraction_of_width[0] * w), math.radians(p.tilt_range_deg[0]),
              math.radians(p.roll_range_deg[0]), math.log(p.height_range_m[0])]
        hi = [math.log(p.focal_range_fraction_of_width[1] * w), math.radians(p.tilt_range_deg[1]),
              math.radians(p.roll_range_deg[1]), math.log(p.height_range_m[1])]
        lo += [-np.inf] * self.n_yaw + [0.8] * self.n_tracks
        hi += [np.inf] * self.n_yaw + [2.4] * self.n_tracks
        return np.array(lo), np.array(hi)

    # ------------------------------------------------------------------ initialisation
    def initial(self, focal: float, tilt: float, roll: float = 0.0) -> np.ndarray | None:
        w, h = self.size
        cam = Camera.centred(focal, tilt, roll, 1.0, w, h)
        yaws = [_yaw_from_vp(cam, f.vp) for f in self.horizontal]
        if not self.n_tracks:
            return np.array([math.log(focal), tilt, roll, 0.0, *yaws])
        unit = implied_heights(cam, self.foot, self.top)
        valid = np.isfinite(unit) & (unit > 0)
        if valid.sum() < 3:
            return None
        scale = self.priors.person.mean_m / float(np.median(unit[valid]))
        lo, hi = self.priors.height_range_m
        height = float(np.clip(scale, lo * 1.01, hi * 0.99))
        per_box = np.clip(np.nan_to_num(unit * height, nan=self.priors.person.mean_m), 0.81, 2.39)
        per_track = np.array([np.median(per_box[self.box_track == k]) for k in range(self.n_tracks)])
        return np.array([math.log(focal), tilt, roll, math.log(height), *yaws, *per_track])


def body_top(near_foot: np.ndarray, heights: np.ndarray, prior) -> np.ndarray:
    """Farthest head point of a cylinder whose nearest foot point is ``near_foot``.

    The camera stands above the origin, so "away from the camera" is the horizontal
    direction of the ground point itself.
    """
    planar = near_foot[:, :2]
    away = planar / np.maximum(np.linalg.norm(planar, axis=1, keepdims=True), 1e-6)
    top = planar + away * (prior.foot_radius_m + prior.head_radius_m)
    return np.column_stack((top, heights))


def _yaw_from_vp(cam: Camera, vp: np.ndarray) -> float:
    direction = cam.R.T @ np.linalg.solve(cam.K, vp)
    return math.atan2(direction[1], direction[0])


def implied_heights(cam: Camera, foot: np.ndarray, top: np.ndarray) -> np.ndarray:
    """Height (m) of the vertical segment standing on G(foot) whose top projects to row ``top``."""
    rays = cam.pixel_rays(foot)
    with np.errstate(divide="ignore", invalid="ignore"):
        t = -cam.height_m / rays[:, 2]
        ground = cam.centre + rays * t[:, None]
        ground[:, 2] = 0
        kr = cam.K @ cam.R
        p0 = (ground - cam.centre) @ kr.T
        q = kr[:, 2]
        z = (top * p0[:, 2] - p0[:, 1]) / (q[1] - top * q[2])
    z[~(t > 0)] = np.nan
    return z


@dataclass
class Solution:
    camera: Camera
    yaws: np.ndarray
    track_heights: np.ndarray
    cost: float
    x: np.ndarray
    jac: np.ndarray
    residuals: np.ndarray
    success: bool

    def param_sd(self) -> dict:
        """Gauss-Newton standard deviations of (log f, tilt, roll, log h) - diagnostic only."""
        jtj = self.jac.T @ self.jac
        try:
            cov = np.linalg.pinv(jtj)
        except np.linalg.LinAlgError:
            return {}
        sd = np.sqrt(np.clip(np.diag(cov)[:4], 0, None))
        eig = np.linalg.eigvalsh(jtj[:4, :4]) if jtj.shape[0] >= 4 else np.array([0.0])
        return {
            "focal_relative_sd": float(sd[0]),
            "tilt_sd_deg": float(math.degrees(sd[1])),
            "roll_sd_deg": float(math.degrees(sd[2])),
            "height_relative_sd_given_prior_mean": float(sd[3]),
            "normal_matrix_condition": float(eig.max() / max(eig.min(), 1e-15)),
        }


def solve_from(problem: Problem, x0: np.ndarray, max_nfev: int = 300) -> Solution:
    lo, hi = problem.bounds()
    x0 = np.clip(x0, lo + 1e-9, hi - 1e-9)
    free = np.ones(len(x0), bool)
    if not problem.n_tracks:
        free[3] = False  # scale-free solve: height fixed to 1
    fixed = x0.copy()

    def fun(z: np.ndarray) -> np.ndarray:
        full = fixed.copy()
        full[free] = z
        return problem.residuals(full)

    sparsity = problem.sparsity()[:, np.flatnonzero(free)]
    result = least_squares(fun, x0[free], bounds=(lo[free], hi[free]), loss="soft_l1",
                           f_scale=ROBUST_SCALE, jac_sparsity=sparsity, x_scale="jac",
                           max_nfev=max_nfev, method="trf")
    x = fixed.copy()
    x[free] = result.x
    cam, yaws, heights = problem.unpack(x)
    jac = result.jac.toarray() if hasattr(result.jac, "toarray") else np.asarray(result.jac)
    full_jac = np.zeros((jac.shape[0], len(x)))
    full_jac[:, free] = jac
    return Solution(cam, np.asarray(yaws), np.asarray(heights), float(result.cost), x, full_jac,
                    result.fun, bool(result.success))


def multistart(problem: Problem, focal_fractions=(0.6, 1.0, 1.6, 2.6),
               tilts_deg=(6.0, 15.0, 28.0, 45.0, 65.0)) -> list[Solution]:
    """Solve from a grid of initial focal lengths and tilts; return distinct minima by cost."""
    w = problem.size[0]
    solutions: list[Solution] = []
    for ff in focal_fractions:
        for tilt in tilts_deg:
            x0 = problem.initial(ff * w, math.radians(tilt))
            if x0 is None:
                continue
            try:
                solutions.append(solve_from(problem, x0))
            except (ValueError, np.linalg.LinAlgError, FloatingPointError):
                continue
    solutions.sort(key=lambda s: s.cost)
    distinct: list[Solution] = []
    for s in solutions:
        if not np.isfinite(s.cost):
            continue
        if all(not _same(s, d) for d in distinct):
            distinct.append(s)
    return distinct


def _same(a: Solution, b: Solution) -> bool:
    ca, cb = a.camera, b.camera
    return (abs(math.log(ca.focal_px / cb.focal_px)) < 0.04
            and abs(ca.tilt_rad - cb.tilt_rad) < math.radians(1.0)
            and abs(ca.roll_rad - cb.roll_rad) < math.radians(1.0)
            and abs(math.log(ca.height_m / cb.height_m)) < 0.04)


def family_residuals(problem: Problem, solution: Solution) -> list[float]:
    """Median normalised residual of each line family at a solution (order of problem.families)."""
    cam, yaws, _ = problem.unpack(solution.x)
    yaw_of = {id(f): y for f, y in zip(problem.horizontal, yaws)}
    medians = []
    for family in problem.families:
        vp = cam.vertical_vp() if family.role == "vertical" else cam.horizontal_vp(yaw_of[id(family)])
        medians.append(float(np.median(segment_vp_error(family.segments, vp) / LINE_SIGMA_PX)))
    return medians


def refit(problem: Problem, start: Solution) -> Solution:
    """Re-solve a resampled problem starting from a previous solution (for bootstrap)."""
    x0 = problem.initial(start.camera.focal_px, start.camera.tilt_rad, start.camera.roll_rad)
    if x0 is None:
        raise ValueError("insufficient_observations_in_resample")
    if problem.n_tracks:
        x0[3] = math.log(start.camera.height_m)
    return solve_from(problem, x0, max_nfev=150)


__all__ = ["Problem", "Solution", "multistart", "refit", "solve_from", "implied_heights", "rotation"]
