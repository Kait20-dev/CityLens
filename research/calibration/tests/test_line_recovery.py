import numpy as np
from citylens_calib.lines import find_families


def test_vertical_evidence_survives_dominant_ground_directions():
    segments = []
    for angle in (0, 15, 30, 45):
        direction = np.array([np.cos(np.radians(angle)), np.sin(np.radians(angle))])
        for offset in range(10):
            start = np.array([40 + offset * 16, 60 + offset * 35], float)
            segments.append([start, start + direction * 300])
    for offset in range(8):
        start = np.array([500 + offset * 20, 80], float)
        segments.append([start, start + [0, 90]])
    families = find_families(np.array(segments), (1000, 700), iterations=500)
    assert len(families) <= 4
    assert any(f.role == "vertical" and len(f.segments) >= 5 for f in families)
