"""Pinhole camera above a planar ground.

World frame: Z up, ground plane Z = 0, camera centre at (0, 0, h), camera yaw fixed
to zero (the ground-plane yaw is unobservable from a single view and irrelevant for
lengths and areas). Camera frame: x right, y down, z forward (OpenCV convention).

Free parameters: focal length f (px), tilt (rad, downward positive), roll (rad),
height h (m). Principal point is assumed at the image centre and lens distortion is
ignored; both assumptions are reported by the pipeline.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import math

import numpy as np

# world -> camera before tilt/roll: world +Y (forward) -> cam +z, world +Z (up) -> cam -y
_BASE = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]])


def rotation(tilt: float, roll: float) -> np.ndarray:
    """World-to-camera rotation for given tilt (down positive) and roll."""
    ct, st = math.cos(tilt), math.sin(tilt)
    cr, sr = math.cos(roll), math.sin(roll)
    rx = np.array([[1.0, 0.0, 0.0], [0.0, ct, -st], [0.0, st, ct]])
    rz = np.array([[cr, -sr, 0.0], [sr, cr, 0.0], [0.0, 0.0, 1.0]])
    return rz @ rx @ _BASE


@dataclass(frozen=True)
class Camera:
    focal_px: float
    tilt_rad: float
    roll_rad: float
    height_m: float
    cx: float
    cy: float
    width: int
    height: int

    @classmethod
    def centred(cls, focal_px: float, tilt_rad: float, roll_rad: float, height_m: float,
                width: int, height: int) -> "Camera":
        return cls(focal_px, tilt_rad, roll_rad, height_m, (width - 1) / 2, (height - 1) / 2,
                   width, height)

    def with_height(self, height_m: float) -> "Camera":
        return replace(self, height_m=height_m)

    @property
    def K(self) -> np.ndarray:
        return np.array([[self.focal_px, 0.0, self.cx], [0.0, self.focal_px, self.cy],
                         [0.0, 0.0, 1.0]])

    @property
    def R(self) -> np.ndarray:
        return rotation(self.tilt_rad, self.roll_rad)

    @property
    def centre(self) -> np.ndarray:
        return np.array([0.0, 0.0, self.height_m])

    def project(self, points: np.ndarray) -> np.ndarray:
        """Project world points (N,3) to pixels (N,2). Points behind the camera give NaN."""
        points = np.atleast_2d(np.asarray(points, float))
        cam = (points - self.centre) @ self.R.T
        z = cam[:, 2]
        with np.errstate(divide="ignore", invalid="ignore"):
            u = self.focal_px * cam[:, 0] / z + self.cx
            v = self.focal_px * cam[:, 1] / z + self.cy
        out = np.column_stack((u, v))
        out[z <= 1e-9] = np.nan
        return out

    def ground_to_image(self) -> np.ndarray:
        """Homography mapping ground (X, Y, 1) in metres to homogeneous pixels."""
        r = self.R
        return self.K @ np.column_stack((r[:, 0], r[:, 1], -self.height_m * r[:, 2]))

    def image_to_ground(self) -> np.ndarray:
        return np.linalg.inv(self.ground_to_image())

    def pixel_rays(self, pixels: np.ndarray) -> np.ndarray:
        """Ray directions in the world frame for pixels (N,2) (not normalised)."""
        pixels = np.atleast_2d(np.asarray(pixels, float))
        cam = np.column_stack(((pixels[:, 0] - self.cx) / self.focal_px,
                               (pixels[:, 1] - self.cy) / self.focal_px,
                               np.ones(len(pixels))))
        return cam @ self.R  # R^T applied row-wise

    def depression_deg(self, pixels: np.ndarray) -> np.ndarray:
        """Angle of each pixel ray below the horizon (deg). <= 0 never meets the ground."""
        rays = self.pixel_rays(pixels)
        return np.degrees(np.arcsin(-rays[:, 2] / np.linalg.norm(rays, axis=1)))

    def backproject_ground(self, pixels: np.ndarray) -> np.ndarray:
        """Intersect pixel rays with the ground. Rays above the horizon give NaN."""
        rays = self.pixel_rays(pixels)
        with np.errstate(divide="ignore", invalid="ignore"):
            t = -self.height_m / rays[:, 2]
        points = self.centre + rays * t[:, None]
        points[~(t > 0)] = np.nan
        return points

    def vertical_vp(self) -> np.ndarray:
        """Homogeneous vertical vanishing point."""
        return self.K @ self.R[:, 2]

    def horizon(self) -> np.ndarray:
        """Homogeneous image line of the horizon (vanishing line of the ground)."""
        line = np.linalg.inv(self.K).T @ self.R[:, 2]
        return line / np.linalg.norm(line[:2])

    def horizontal_vp(self, yaw: float) -> np.ndarray:
        return self.K @ self.R @ np.array([math.cos(yaw), math.sin(yaw), 0.0])

    def to_dict(self) -> dict:
        return {
            "focal_px": self.focal_px,
            "tilt_deg": math.degrees(self.tilt_rad),
            "roll_deg": math.degrees(self.roll_rad),
            "height_m": self.height_m,
            "principal_point_px": [self.cx, self.cy],
            "image_size_px": [self.width, self.height],
            "horizontal_fov_deg": math.degrees(2 * math.atan(self.width / 2 / self.focal_px)),
        }
