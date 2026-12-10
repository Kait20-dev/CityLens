"""Coordinate conversion at the boundary between Calibration and Visibility."""
import numpy as np


def normalized_to_ground(pixel_to_ground, image_size):
    """H maps (x_px,y_px,1) to ground. Output maps normalized [0,1] coordinates."""
    width, height = image_size
    matrix = np.asarray(pixel_to_ground, dtype=float)
    if width < 2 or height < 2 or matrix.shape != (3, 3):
        raise ValueError("Expected 3x3 homography and image dimensions >= 2")
    if not np.isfinite(matrix).all() or abs(np.linalg.det(matrix)) < 1e-12:
        raise ValueError("Homography must be finite and invertible")
    return matrix @ np.diag([width - 1, height - 1, 1])


def preserve_counting_lines(geometry, previous):
    """Keep operator line associations when replacing a metric geometry version."""
    if geometry["camera_id"] != previous["camera_id"] or geometry["zone_id"] != previous["zone_id"]:
        raise ValueError("Geometry identity changed")
    if geometry["version"] <= previous["version"]:
        raise ValueError("Geometry version must increase")
    result = dict(geometry)
    result["counting_zone_ids"] = list(previous.get("counting_zone_ids", []))
    return result
