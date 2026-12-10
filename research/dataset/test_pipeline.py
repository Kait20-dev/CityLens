import unittest

import numpy as np

from benchmark import aggregate, compare_devices, error_pair
from calibration import dimensions
from geometry import polygon_mask, surface_profile, usable_space


class GeometryTest(unittest.TestCase):
    def test_mask_excludes_permanent_obstacle_and_produces_axis(self):
        shape = (150, 300)
        frame = np.zeros((*shape, 3), np.uint8)
        guide = np.array([[30, 45], [270, 45], [270, 100], [30, 100]])
        labels = polygon_mask(shape, guide)
        labels[50:60, 110:130] = 8
        mask, _ = usable_space([frame]*3, [labels]*3, guide, np.array([[150,45],[150,100]]), "sidewalk")
        self.assertEqual(int(mask[53, 117]), 0)
        self.assertEqual(int(mask[80, 175]), 1)
        axis, width, line = surface_profile(mask, np.array([[30,70],[270,70]]),
                                            np.array([[150,45],[150,100]]))
        self.assertGreater(len(axis), 10)
        self.assertGreater(width, 45)
        self.assertIsNotNone(line)

    def test_metric_projection_with_independent_scale(self):
        mask = np.zeros((60, 110), np.uint8)
        mask[10:30, 10:90] = 1

        def projection(px):
            return np.column_stack((px*.1, np.ones(len(px))))

        result = dimensions(projection, np.array([[10, 20], [90, 20]]), mask)
        self.assertAlmostEqual(result["length_m"], 7.9)
        self.assertAlmostEqual(result["area_m2"], 16)
        self.assertAlmostEqual(result["width_m"], 16/7.9)


class BenchmarkTest(unittest.TestCase):
    def test_metrics_and_unavailable_values(self):
        rows = [{"reference_length": 4, "measured_length": 6, "length_comparable": True},
                {"reference_length": 6, "measured_length": 5, "length_comparable": True},
                {"reference_length": 100, "measured_length": None, "length_comparable": False}]
        metrics = aggregate(rows, "length")
        self.assertEqual(metrics["n"], 2)
        self.assertEqual(metrics["mae"], 1.5)
        self.assertAlmostEqual(metrics["rmse"], 2.5**.5)
        self.assertAlmostEqual(metrics["wape"], .3)
        self.assertEqual(aggregate(rows[-1:], "length")["mae"], None)
        self.assertEqual(error_pair(0, 2), (2, None))

    def test_gpu_fallback_is_not_comparable_as_gpu(self):
        cpu = {"id": 1, "window_start_s": 0, "window_duration_s": 45, "sampling_target_fps": 2,
               "frames_inferred": 90, "media_sha256": "video", "actual_device": "CPU",
               "model_sha256": "model", "zone_config_sha256": "zone", "status": "processed", "inference_fps": 10}
        baseline = {"scenes": [cpu]}
        self.assertFalse(compare_devices(baseline, [{**cpu, "requested_device": "cuda"}])[0]["comparable"])
        gpu = {**cpu, "actual_device": "CUDA", "inference_fps": 20}
        self.assertEqual(compare_devices(baseline, [gpu])[0]["inference_throughput_ratio"], 2)
        self.assertFalse(compare_devices(baseline, [{**gpu, "model_sha256": "changed"}])[0]["comparable"])


if __name__ == "__main__":
    unittest.main()
