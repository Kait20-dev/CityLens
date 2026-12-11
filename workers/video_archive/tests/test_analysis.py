"""Synthetic trace (marked synthetic, not a measurement) -> layout and analysis."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from citylens_video import analysis, layout  # noqa: E402

SIZE = (640, 360)


def synthetic_trace():
    """Two people walk left to right along y≈0.7 for 4 s at 10 fps; one car is ignored."""
    frames = []
    for step in range(40):
        t = step / 10
        tracks = [
            {"id": 1, "class": "person", "score": 0.9, "bbox": [0.1 + 0.02 * step, 0.55, 0.03, 0.15]},
            {"id": 2, "class": "person", "score": 0.8, "bbox": [0.12 + 0.02 * step, 0.58, 0.03, 0.14]},
            {"id": 7, "class": "car", "score": 0.9, "bbox": [0.5, 0.1, 0.2, 0.1]},
        ]
        frames.append({"session": "synthetic", "frame": step, "time_s": t, "tracks": tracks,
                       "visibility": {"status": "healthy"}})
    return frames


def test_auto_layout_and_counts(tmp_path):
    frames = synthetic_trace()
    plan = layout.auto_layout(frames, tmp_path / "none.mp4", None, 4.0, SIZE, tmp_path)
    assert plan["zones"] and plan["zones"][0]["method"] == "trajectory_density"
    line = plan["lines"][0]
    assert abs(line["a"][0] - line["b"][0]) < 0.2  # vertical-ish line across horizontal flow
    doc = analysis.build(frames, plan, SIZE, 4.0, {})
    zone = plan["zones"][0]["id"]
    observed = [s for s in doc["samples"] if s["observed"]]
    assert len(doc["samples"]) == 4 and len(observed) == 4
    assert max(s["zones"][zone]["max"] for s in observed) <= 2  # the car never counts
    assert len(doc["crossings"]) == 2  # each person once
    assert doc["zones"][0]["geometry_quality"] == "unavailable"
    assert observed[0]["visibility"] == "healthy"


def test_manual_layout_counts_people_not_ids():
    frames = synthetic_trace()
    plan = {"zones": [{"id": "z", "points": [[0, 0], [1, 0], [1, 1], [0, 1]]}],
            "lines": [{"id": "l", "zone_id": "z", "a": [0.5, 0.0], "b": [0.5, 1.0]}]}
    doc = analysis.build(frames, plan, SIZE, 5.0, {})
    assert doc["samples"][0]["zones"]["z"] == {"mean": 2.0, "max": 2}
    assert doc["samples"][-1]["observed"] is False  # second 4..5 has no frames
    assert len(doc["crossings"]) == 2
    assert len({c["direction"] for c in doc["crossings"]}) == 1
