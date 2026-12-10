import numpy as np
from citylens_calib.integration import normalized_to_ground, preserve_counting_lines


def test_known_pixel_ground_conversion():
    pixel = np.diag([0.1, 0.2, 1])
    normalized = normalized_to_ground(pixel, (101, 51))
    np.testing.assert_allclose(normalized @ [0.5, 0.5, 1], [5, 5, 1])


def test_geometry_update_retains_lines():
    old = dict(camera_id="synthetic", zone_id="roi", version=1, counting_zone_ids=["line"])
    new = dict(camera_id="synthetic", zone_id="roi", version=2)
    assert preserve_counting_lines(new, old)["counting_zone_ids"] == ["line"]
