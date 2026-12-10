"""CityLens advanced vision: detection, tiling, tracking and counting experiments.

The package is a research harness. Production inference lives in the C++ engine;
everything here is written so that each stage maps onto an ONNX Runtime call or
a small deterministic routine that can be ported 1:1 (see docs/ADVANCED_VISION.md).
"""

from .types import CLASS_NAMES, Detections

__all__ = ["CLASS_NAMES", "Detections"]
