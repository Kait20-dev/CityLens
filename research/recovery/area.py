"""Exact homographic area of raster pixel footprints, including mask holes."""

import numpy as np


def projected_area(mask, image_to_ground):
    matrix = np.asarray(image_to_ground, dtype=float)
    if matrix.shape != (3, 3) or not np.isfinite(matrix).all():
        raise ValueError("Expected finite 3x3 pixel-to-ground matrix")
    if abs(np.linalg.det(matrix)) < 1e-12:
        raise ValueError("Singular image-to-ground matrix")
    y, x = np.nonzero(mask)
    if not len(x):
        return 0.0
    area = 0.0
    # Pixel centres are integer coordinates; footprints extend half a pixel each way.
    for start in range(0, len(x), 8192):
        xx = x[start : start + 8192]
        yy = y[start : start + 8192]
        points = np.stack(
            [
                np.column_stack((xx + dx, yy + dy, np.ones(len(xx))))
                for dx, dy in [(-0.5, -0.5), (0.5, -0.5), (0.5, 0.5), (-0.5, 0.5)]
            ],
            axis=1,
        )
        mapped = points @ matrix.T
        w = mapped[:, :, 2]
        if np.any(np.abs(w) < 1e-10) or np.any(w.min(axis=1) * w.max(axis=1) <= 0):
            raise ValueError("Pixel crosses homography horizon")
        xy = mapped[:, :, :2] / w[:, :, None]
        area += float(
            np.abs(
                np.sum(
                    xy[:, :, 0] * np.roll(xy[:, :, 1], -1, axis=1)
                    - xy[:, :, 1] * np.roll(xy[:, :, 0], -1, axis=1),
                    axis=1,
                )
            ).sum()
            / 2
        )
    if not np.isfinite(area):
        raise ValueError("Unbounded projected area")
    return area
