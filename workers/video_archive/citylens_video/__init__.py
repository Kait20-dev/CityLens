"""CityLens archive GPU worker: user videos -> existing Engine -> statistics -> Backend archive."""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
# Reused unchanged: ByteTrackDt pipeline, visibility and the metric calibration module.
for extra in (REPO / "research" / "advanced_vision", REPO / "research" / "calibration",
              REPO / "workers" / "live_stream"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))
