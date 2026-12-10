"""Regression tests for edge cases found in code review (synthetic data only)."""

import argparse
import math

import cv2 as cv
import numpy as np
import pytest

from citylens_calib.camera import Camera
from citylens_calib.cli import load_regions
from citylens_calib.measure import Region, measurable_line, measure

WIDE = Camera.centred(0.6 * 1920, math.radians(20), 0.0, 6.0, 1920, 1080)


def test_measurable_line_respects_depression_at_frame_edges():
    line = measurable_line(WIDE, 1.5)
    w, h = WIDE.width, WIDE.height
    xs = np.linspace(0, w - 1, 200)
    ys = -(line[0] * xs + line[2]) / line[1]
    inside = (ys >= 0) & (ys <= h - 1)
    points = np.column_stack((xs[inside], ys[inside]))
    assert len(points) > 0
    assert WIDE.depression_deg(points).min() >= 1.5 - 1e-3


def test_measurable_line_ground_side_for_upward_camera():
    upward = Camera.centred(1500.0, math.radians(-5), 0.0, 6.0, 1920, 1080)
    line = measurable_line(upward, 1.5)
    ground_pixel = upward.project(np.array([[0.0, 8.0, 0.0]]))[0]
    assert line @ np.r_[ground_pixel, 1.0] > 0


def test_axis_above_horizon_is_rejected():
    rect = WIDE.project(np.array([[-3, 10, 0], [5, 10, 0], [5, 14, 0], [-3, 14, 0]], float))
    axis = np.array([[100.0, 5.0], [900.0, 5.0]])  # far above the horizon
    with pytest.raises(ValueError):
        measure(WIDE, [Region(rect)], axis)


def test_obstacles_outside_region_do_not_reduce_area(tmp_path):
    size = (400, 300)
    region = np.zeros((300, 400), np.uint8)
    region[100:250, 50:350] = 255
    obstacles = np.zeros_like(region)
    obstacles[10:60, 10:60] = 255        # outside the region
    obstacles[230:280, 300:380] = 255    # straddles the border
    cv.imwrite(str(tmp_path / "r.png"), region)
    cv.imwrite(str(tmp_path / "o.png"), obstacles)
    args = argparse.Namespace(region_mask=tmp_path / "r.png", region_json=None, obstacles_mask=tmp_path / "o.png")
    regions, _ = load_regions(args, size)
    image_area = sum(abs(cv.contourArea(r.outer.astype(np.float32))) - sum(
        abs(cv.contourArea(h.astype(np.float32))) for h in r.holes) for r in regions)
    expected = 150 * 300 - 20 * 50  # only the overlapping part of the straddling obstacle
    assert image_area == pytest.approx(expected, rel=0.03)


def test_unreadable_obstacles_mask_is_a_clear_error(tmp_path):
    region = np.full((300, 400), 255, np.uint8)
    cv.imwrite(str(tmp_path / "r.png"), region)
    args = argparse.Namespace(region_mask=tmp_path / "r.png", region_json=None,
                              obstacles_mask=tmp_path / "missing.png")
    with pytest.raises(ValueError):
        load_regions(args, (400, 300))
