"""End-to-end tests on SYNTHETIC scenes with known camera and dimensions."""

from dataclasses import replace
import math

import numpy as np
import pytest

from citylens_calib.export import geometry_contract, validate_geometry
from citylens_calib.lines import extract_segments, find_families
from citylens_calib.measure import Region
from citylens_calib.observations import Observations, filter_people, filter_vehicles
from citylens_calib.pipeline import Settings, calibrate
from citylens_calib.solver import Problem, multistart
from citylens_calib.synthetic import SceneConfig, make_scene
from citylens_calib.vehicles import vehicle_scale

FAST = Settings(bootstrap=8)


def _run(config: SceneConfig):
    scene = make_scene(config)
    size = (config.width, config.height)
    obs = Observations(size, scene.boxes, extract_segments(scene.image))
    regions = [Region(scene.space_image, tuple(scene.obstacles_image))]
    return scene, calibrate(obs, regions, scene.axis_image, settings=FAST)


def test_noise_free_people_recover_camera():
    config = SceneConfig(box_noise_fraction=0.0, person_height_sd_m=0.0, seed=4)
    scene = make_scene(config)
    size = (config.width, config.height)
    best = multistart(Problem(size, filter_people(scene.boxes, size), []))[0].camera
    assert best.height_m == pytest.approx(config.camera_height_m, rel=0.05)
    # Pedestrians alone constrain focal length / tilt only weakly (they trade off), and the
    # body-depth model is deliberately not identical to the generator: a few degrees remain.
    assert math.degrees(best.tilt_rad) == pytest.approx(config.tilt_deg, abs=4.0)


def test_structural_lines_recover_orientation_without_scale():
    config = SceneConfig(people=0, vehicles=0, seed=5)
    scene = make_scene(config)
    size = (config.width, config.height)
    families = find_families(extract_segments(scene.image), size)
    assert any(f.role == "vertical" for f in families)
    best = multistart(Problem(size, [], families, use_people=False))[0].camera
    assert math.degrees(best.tilt_rad) == pytest.approx(config.tilt_deg, abs=1.5)
    assert best.focal_px == pytest.approx(scene.camera.focal_px, rel=0.08)


def test_vehicles_give_independent_scale():
    config = SceneConfig(people=0, vehicles=15, camera_height_m=8, tilt_deg=20, seed=6)
    scene = make_scene(config)
    size = (config.width, config.height)
    result = vehicle_scale(scene.camera.with_height(1.0), filter_vehicles(scene.boxes, size))
    assert result["status"] == "ok"
    assert result["camera_height_m"] == pytest.approx(8.0, rel=0.10)


def test_baseline_scene_is_measured_with_truth_in_range():
    scene, report = _run(SceneConfig(seed=0))
    assert report["status"] in {"valid", "degraded"}
    truth = scene.truth
    for key in ("length_m", "width_m", "area_m2"):
        assert report["dimensions"][key] == pytest.approx(truth[key], rel=0.12)
        low, high = report["ranges"][key]
        assert low <= report["dimensions"][key] <= high


def test_insufficient_references_abstain_with_nulls():
    _, report = _run(SceneConfig(people=3, vehicles=0, structural_lines=False, seed=1))
    assert report["status"] == "unavailable"
    assert all(report["dimensions"][k] is None for k in ("length_m", "width_m", "area_m2"))
    assert report["reason"]


def test_robust_to_wrong_lines_and_occlusion():
    scene, report = _run(SceneConfig(wrong_lines=30, occluded_fraction=0.25, seed=2))
    assert report["status"] in {"valid", "degraded"}
    assert report["dimensions"]["area_m2"] == pytest.approx(scene.truth["area_m2"], rel=0.2)


def test_spurious_line_family_does_not_give_confident_wrong_answer():
    """Regression: 40 random segments formed a fake vanishing-point family; greedy family
    removal dropped the true family and returned a 'valid' area off by -61 %."""
    scene, report = _run(SceneConfig(wrong_lines=40, seed=1))
    if report["status"] == "unavailable":
        return  # abstaining is acceptable; a confident wrong answer is not
    low, high = report["ranges"]["area_m2"]
    assert low <= scene.truth["area_m2"] <= high


@pytest.mark.parametrize("available", [True, False])
def test_geometry_contract_validates(available):
    config = SceneConfig(seed=0) if available else SceneConfig(people=3, vehicles=0, structural_lines=False)
    scene, report = _run(config)
    geometry = geometry_contract(report, camera_id="synthetic-camera", zone_id="synthetic-zone",
                                 space_type="sidewalk", polygon_px=scene.space_image,
                                 image_size=(config.width, config.height))
    assert validate_geometry(geometry) == []
    assert (geometry["area_m2"] is not None) == available
    if not available:
        assert geometry["data_quality"] == "unavailable" and geometry["confidence"] is None


def test_calibration_never_reads_truth():
    """The pipeline input has no field for reference dimensions; changing the truth of a
    scene (space size) changes nothing but the polygon - guard against leakage by API."""
    import inspect
    parameters = set(inspect.signature(calibrate).parameters)
    assert parameters == {"obs", "regions", "axis_px", "priors", "settings"}


def test_tall_population_shifts_scale_proportionally():
    base = SceneConfig(seed=3, box_noise_fraction=0.0)
    _, a = _run(base)
    _, b = _run(replace(base, person_height_mean_m=1.70 * 1.06))
    # The prior is fixed, so a 6 % taller crowd must make the camera look ~6 % lower:
    # the scale error is proportional to the prior error (this is why it is in the range).
    ratio = a["camera"]["height_m"] / b["camera"]["height_m"]
    assert ratio == pytest.approx(1.06, abs=0.03)
    assert np.isfinite(ratio)
