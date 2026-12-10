"""CityLens LIVE streaming worker: public live stream -> vision engine -> HLS + REST ingest."""

import sys
from pathlib import Path

# The vision engine (citylens_vision) lives in research/advanced_vision and is used unchanged.
ENGINE_DIR = Path(__file__).resolve().parents[3] / "research" / "advanced_vision"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))
