import numpy as np
from area import projected_area


def test_projected_raster_preserves_holes():
    mask = np.ones((10, 20), dtype=np.uint8)
    mask[2:4, 3:8] = 0
    assert abs(projected_area(mask, np.diag([0.2, 0.3, 1])) - 190 * 0.06) < 1e-9


def test_perspective_has_spatially_varying_scale():
    matrix = np.array([[1.0, 0, 0], [0, 1, 0], [0, 0.02, 1]])
    near = np.zeros((20, 20), np.uint8)
    near[:5, :5] = 1
    far = np.zeros_like(near)
    far[-5:, :5] = 1
    assert projected_area(near, matrix) > projected_area(far, matrix)


def test_invalid_or_horizon_crossing_projection_is_rejected():
    import pytest

    with pytest.raises(ValueError):
        projected_area(np.ones((2, 2)), np.zeros((3, 3)))
    with pytest.raises(ValueError):
        projected_area(
            np.ones((2, 2)), np.array([[1.0, 0, 0], [0, 1, 0], [0, 1, 0.25]])
        )


def test_empty_mask_is_zero_area():
    assert projected_area(np.zeros((2, 2)), np.eye(3)) == 0
