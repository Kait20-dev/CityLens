"""Unit tests of the camera model, polygon measurement and observation filters (synthetic)."""

import math

import numpy as np
import pytest

from citylens_calib.camera import Camera
from citylens_calib.measure import Region, mask_to_regions, measure, to_ground
from citylens_calib.observations import Box, drop_partial_boxes, load_tracks_jsonl, write_tracks_jsonl

CAM = Camera.centred(1800.0, math.radians(22), math.radians(2), 7.0, 1920, 1080)


def test_backprojection_inverts_projection():
    ground = np.array([[1.0, 12.0, 0.0], [-4.0, 25.0, 0.0], [3.0, 8.0, 0.0]])
    pixels = CAM.project(ground)
    assert np.allclose(CAM.backproject_ground(pixels), ground, atol=1e-6)


def test_homography_matches_projection():
    ground = np.array([[2.0, 10.0], [-3.0, 30.0]])
    h = CAM.ground_to_image() @ np.column_stack((ground, np.ones(2))).T
    assert np.allclose((h[:2] / h[2]).T, CAM.project(np.column_stack((ground, np.zeros(2)))), atol=1e-6)
    assert np.allclose(to_ground(CAM, CAM.project(np.column_stack((ground, np.zeros(2))))), ground, atol=1e-6)


def test_horizontal_vanishing_points_lie_on_horizon():
    horizon = CAM.horizon()
    for yaw in np.linspace(0, math.pi, 7):
        vp = CAM.horizontal_vp(yaw)
        assert abs(horizon @ vp) / np.linalg.norm(vp) < 1e-6


def test_vertical_lines_converge_to_vertical_vp():
    base = np.array([3.0, 15.0, 0.0])
    a, b = CAM.project(np.array([base, base + [0, 0, 5.0]]))
    line = np.cross(np.r_[a, 1], np.r_[b, 1])
    vp = CAM.vertical_vp()
    assert abs(line @ vp) / (np.linalg.norm(line[:2]) * abs(vp[2])) < 1e-6


def test_measure_rectangle_with_hole_is_exact():
    rect = np.array([[-3, 10, 0], [5, 10, 0], [5, 14, 0], [-3, 14, 0]], float)
    hole = np.array([[0, 11, 0], [1, 11, 0], [1, 12, 0], [0, 12, 0]], float)
    region = Region(CAM.project(rect), (CAM.project(hole),))
    axis = CAM.project(np.array([[-3, 12, 0], [5, 12, 0]], float))
    result = measure(CAM, [region], axis)
    assert result["area_m2"] == pytest.approx(32.0 - 1.0, rel=1e-6)
    assert result["length_m"] == pytest.approx(8.0, rel=1e-6)
    assert result["width_m"] == pytest.approx(31.0 / 8.0, rel=1e-6)
    assert result["clipped_image_fraction"] == pytest.approx(0.0, abs=1e-9)


def test_measure_scales_linearly_with_camera_height():
    rect = CAM.project(np.array([[-3, 10, 0], [5, 10, 0], [5, 14, 0], [-3, 14, 0]], float))
    a = measure(CAM, [Region(rect)])
    b = measure(CAM.with_height(2 * CAM.height_m), [Region(rect)])
    assert b["length_m"] == pytest.approx(2 * a["length_m"], rel=1e-9)
    assert b["area_m2"] == pytest.approx(4 * a["area_m2"], rel=1e-9)


def test_region_reaching_horizon_is_clipped():
    horizon_row = -CAM.horizon()[2] / CAM.horizon()[1]
    polygon = np.array([[100, horizon_row + 2], [1800, horizon_row + 2], [1800, 1000], [100, 1000]])
    result = measure(CAM, [Region(polygon)])
    assert result["clipped_image_fraction"] > 0
    assert math.isfinite(result["area_m2"])


def test_mask_to_regions_keeps_holes():
    mask = np.zeros((200, 300), np.uint8)
    mask[20:180, 30:270] = 1
    mask[80:120, 100:150] = 0
    regions = mask_to_regions(mask)
    assert len(regions) == 1 and len(regions[0].holes) == 1


def test_partial_boxes_are_removed():
    boxes = [Box("t", "person", 100, 300 - 0.25 * v, 130, v, frame=i) for i, v in enumerate(range(400, 700, 30))]
    occluded = boxes[4]
    boxes[4] = Box("t", "person", occluded.x0, occluded.y0, occluded.x1, occluded.y1 - 0.25 * occluded.h, frame=4)
    kept = drop_partial_boxes(boxes, 0.08)
    assert len(kept) == len(boxes) - 1 and boxes[4] not in kept


def test_tracks_jsonl_roundtrip(tmp_path):
    boxes = [Box("synthetic:1", "person", 10.0, 20.0, 40.0, 120.0, 0.9, 3)]
    path = tmp_path / "tracks.jsonl"
    write_tracks_jsonl(path, boxes, (640, 480))
    loaded = load_tracks_jsonl(path, (640, 480))
    assert loaded[0].track == "synthetic:1"
    assert np.allclose([loaded[0].x0, loaded[0].y0, loaded[0].x1, loaded[0].y1], [10, 20, 40, 120])
