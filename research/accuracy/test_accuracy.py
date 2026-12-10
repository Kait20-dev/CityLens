import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dataset"))
from automatic_geometry import filtered_components
from calibration_cascade import line_candidates, method_c, method_d, track_priors
from detections import Detection, predict_frame, score
from tracking import audit_trace, event_match


class AccuracyTests(unittest.TestCase):
    def test_crop_translation_and_overlap_nms(self):
        class Fixture:
            def __init__(self):
                self.calls = 0

            def predict(self, frame):
                # Same box in the first two overlapping horizontal tiles.
                self.calls += 1
                if self.calls == 1:
                    return [Detection((44, 47, 55, 54), 0.9)]
                if self.calls == 2:
                    return [Detection((44, 9, 55, 16), 0.6)]
                return []

        frame = np.zeros((100, 100, 3), np.uint8)
        roi = np.array([[0, 0], [99, 0], [99, 99], [0, 99]], np.float32)
        detections = predict_frame(Fixture(), frame, roi, "tile")
        self.assertEqual(len(detections), 1)
        self.assertEqual(detections[0].box, (44, 47, 55, 54))
        self.assertEqual(score(detections, [(44, 47, 55, 54)], 0.5), (1, 0, 0))

    def test_detection_matching_does_not_double_count(self):
        candidates = [
            Detection((10, 20, 30, 40), 0.9),
            Detection((10, 20, 30, 40), 0.8),
        ]
        self.assertEqual(score(candidates, [(10, 20, 30, 40)], 0.5), (1, 1, 0))
        self.assertEqual(score(candidates, [], 0.5, [(10, 20, 30, 40)]), (0, 0, 0))

    def test_far_vanishing_point_and_parallel_ambiguity(self):
        point = np.array([12000.0, 500.0])
        starts = np.array([[295.0, y] for y in range(90, 490, 48)])
        converging = np.array(
            [[start, start + 0.02 * (point - start)] for start in starts]
        )
        candidates, support = line_candidates(
            converging, np.array([1.0, 0.0]), np.array([480.0, 270.0]), 960
        )
        self.assertGreaterEqual(support, 4)
        self.assertLess(float(np.linalg.norm(candidates[0][1] - point)), 1.0)
        parallel = np.array(
            [[start, start + np.array([200.0, 0.0])] for start in starts]
        )
        self.assertEqual(
            line_candidates(
                parallel, np.array([1.0, 0.0]), np.array([480.0, 270.0]), 960
            )[0],
            [],
        )

    def test_control_points_and_holdout_produce_metric_mask_area(self):
        mask = np.zeros((100, 140), np.uint8)
        mask[20:70, 20:120] = 1
        mask[35:55, 55:85] = 0
        fit = np.array([[15, 15], [125, 15], [125, 75], [15, 75]], float)
        check = np.array([[30, 40], [100, 65]], float)
        control = {
            "fit_image_xy_px": fit,
            "fit_ground_xy_m": fit * 0.1,
            "check_image_xy_px": check,
            "check_ground_xy_m": check * 0.1,
            "measurement_source": "synthetic fixture with independent controls",
        }
        axis = np.array([[20, 45], [119, 45]], float)
        result = method_d(mask, axis, control)
        self.assertEqual(result["status"], "assisted")
        self.assertAlmostEqual(result["dimensions"]["area_m2"], 44.0, places=5)
        broken = {**control, "check_ground_xy_m": check * 0.1 + np.array([2, 0])}
        self.assertEqual(
            method_d(mask, axis, broken)["reason"], "operator_holdout_error_too_high"
        )
        self.assertEqual(method_d(mask, axis, None)["status"], "unavailable")

    def test_partial_width_does_not_infer_length_or_area(self):
        mask = np.ones((100, 140), np.uint8)
        orientation = np.array([[70, 10], [70, 80]])
        field = {
            "section_xy_px": orientation,
            "width_range_m": [1.8, 2.2],
            "measurement_source": "synthetic independent tape",
            "kind": "measured_control_section_width",
        }
        result = method_c(np.zeros((100, 140, 3), np.uint8), mask, orientation, field)
        self.assertEqual(
            result["dimensions"], {"width_m": 2.0, "area_m2": None, "length_m": None}
        )

    def test_auto_mask_preserves_holes_and_components(self):
        mask = np.zeros((80, 100), np.uint8)
        mask[5:40, 5:45] = 1
        mask[10:20, 10:20] = 0
        mask[45:75, 65:90] = 1
        result, details = filtered_components(mask, [("person", 70, 60)])
        self.assertEqual(len(details), 2)
        self.assertEqual(details[0]["observed_track_ids"], 1)
        self.assertEqual(result[12, 12], 0)
        self.assertEqual(int(result.sum()), 2050)

    def test_vertical_prior_uses_distinct_tracks(self):
        groups = {
            str(i): [("person", 0.9, 100, 20 + j, 60 + j) for j in range(10)]
            for i in range(3)
        }
        inferred = track_priors(groups)
        self.assertEqual(inferred["status"], "unavailable")
        self.assertEqual(
            inferred["vertical_scale_bands"][0]["distinct_session_track_ids"], 3
        )

    def test_manual_line_matching_checks_direction(self):
        cross = lambda t, forward: {"time_s": t, "forward": forward, "zone": "line"}
        self.assertEqual(
            event_match(
                [cross(1, True), cross(3, False)], [cross(1.25, True), cross(3, True)]
            ),
            {"tp": 1, "fp": 1, "fn": 1, "tolerance_s": 0.55},
        )
        self.assertEqual(audit_trace([])["person_track_ids"], 0)


if __name__ == "__main__":
    unittest.main()
