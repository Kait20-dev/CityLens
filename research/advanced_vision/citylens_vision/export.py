"""Serialisation compatible with contracts/schemas/tracked_object.schema.json.

The research harness never changes the shared contract. Extra research fields
(ground point, frame timestamp) live in a separate envelope, not inside the
TrackedObject itself, so every `objects[]` item validates against the schema as is.
"""

from __future__ import annotations

import numpy as np

from .tracker import TrackOutput
from .types import CLASS_NAMES


def tracked_object(tr: TrackOutput, width: int, height: int, session_prefix: str) -> dict:
    x0, y0, x1, y1 = (float(v) for v in tr.box)
    x0, x1 = np.clip([x0, x1], 0, width)
    y0, y1 = np.clip([y0, y1], 0, height)
    return {
        "track_id": f"{session_prefix}{tr.tid}",
        "class": CLASS_NAMES[tr.cls],
        "confidence": round(float(np.clip(tr.score, 0, 1)), 4),
        "bbox": {
            "x": round(x0 / width, 6),
            "y": round(y0 / height, 6),
            "width": round((x1 - x0) / width, 6),
            "height": round((y1 - y0) / height, 6),
        },
        # Metric speed needs the calibration module; the research harness does not guess it.
        "speed_mps": None,
    }


def frame_record(frame_idx: int, t_s: float, tracks: list[TrackOutput], width: int, height: int, prefix: str) -> dict:
    return {
        "frame": frame_idx,
        "t_s": round(t_s, 4),
        "objects": [tracked_object(t, width, height, prefix) for t in tracks],
        "ground_points": {
            f"{prefix}{t.tid}": [round(float((t.box[0] + t.box[2]) / 2 / width), 6), round(float(t.box[3] / height), 6)]
            for t in tracks
        },
    }
