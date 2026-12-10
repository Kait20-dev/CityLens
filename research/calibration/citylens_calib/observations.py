"""Reference observations used by the calibration: pedestrians, vehicles, line segments.

All pixel coordinates are in the full-resolution frame. Loaders accept the
``tracks.jsonl`` format written by the CityLens vision benchmark (one JSON object per
frame with ``session`` and ``tracks`` = [{class, id, score, bbox:[x,y,w,h] normalised}]).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import json
from pathlib import Path

import numpy as np

PERSON_CLASSES = {"person"}
VEHICLE_CLASSES = {"car"}


@dataclass(frozen=True)
class Box:
    """Axis-aligned detection box in pixels."""

    track: str
    kind: str
    x0: float
    y0: float
    x1: float
    y1: float
    score: float = 1.0
    frame: int = 0

    @property
    def foot(self) -> np.ndarray:
        return np.array([(self.x0 + self.x1) / 2, self.y1])

    @property
    def h(self) -> float:
        return self.y1 - self.y0

    @property
    def w(self) -> float:
        return self.x1 - self.x0


@dataclass
class Observations:
    image_size: tuple[int, int]  # (width, height)
    boxes: list[Box] = field(default_factory=list)
    segments: np.ndarray = field(default_factory=lambda: np.empty((0, 2, 2)))
    provenance: dict = field(default_factory=dict)

    def people(self) -> list[Box]:
        return [b for b in self.boxes if b.kind in PERSON_CLASSES]

    def vehicles(self) -> list[Box]:
        return [b for b in self.boxes if b.kind in VEHICLE_CLASSES]


@dataclass(frozen=True)
class BoxFilter:
    min_score: float = 0.4
    min_height_px: float = 18.0
    border_px: float = 2.0
    person_aspect: tuple[float, float] = (1.6, 5.0)  # h / w of a standing pedestrian
    max_per_track: int = 12
    partial_tolerance: float = 0.08  # relative deviation from the track's height-vs-row line


def _inside(box: Box, size: tuple[int, int], border: float) -> bool:
    w, h = size
    return box.x0 > border and box.y0 > border and box.x1 < w - 1 - border and box.y1 < h - 1 - border


def filter_people(boxes: list[Box], size: tuple[int, int], rules: BoxFilter = BoxFilter()) -> list[Box]:
    """Keep complete, upright pedestrian boxes; thin each track to spatially distinct samples.

    Boxes touching the frame are truncated and would bias the height. Each track keeps at
    most ``max_per_track`` detections spread along its foot trajectory, so that long tracks
    do not dominate the fit (independence is counted per track, not per detection).
    """
    by_track: dict[str, list[Box]] = defaultdict(list)
    for b in boxes:
        if b.kind not in PERSON_CLASSES or b.score < rules.min_score or b.h < rules.min_height_px:
            continue
        if not _inside(b, size, rules.border_px) or b.w <= 0:
            continue
        lo, hi = rules.person_aspect
        if not lo <= b.h / b.w <= hi:
            continue
        by_track[b.track].append(b)
    kept: list[Box] = []
    for samples in by_track.values():
        samples.sort(key=lambda b: b.frame)
        samples = drop_partial_boxes(samples, rules.partial_tolerance)
        if len(samples) > rules.max_per_track:
            index = np.linspace(0, len(samples) - 1, rules.max_per_track).round().astype(int)
            samples = [samples[i] for i in np.unique(index)]
        kept.extend(samples)
    return kept


def drop_partial_boxes(samples: list[Box], tolerance: float) -> list[Box]:
    """Remove boxes of one track that violate the ground-plane height law.

    For an upright object of fixed height on a plane, the image height is (to first order,
    exactly for zero roll) an affine function of the foot row: h_px = k (v_foot - v_horizon).
    A box whose feet are hidden or whose top is cut is shorter than this line predicts.
    The line is fitted robustly (Theil-Sen) per track, so no camera model is needed.
    """
    if len(samples) < 4:
        return samples
    rows = np.array([b.y1 for b in samples])
    heights = np.array([b.h for b in samples])
    slopes = [(heights[j] - heights[i]) / (rows[j] - rows[i])
              for i in range(len(rows)) for j in range(i + 1, len(rows)) if abs(rows[j] - rows[i]) > 2]
    slope = float(np.median(slopes)) if slopes else 0.0
    intercept = float(np.median(heights - slope * rows))
    predicted = intercept + slope * rows
    keep = np.abs(heights / np.maximum(predicted, 1e-6) - 1) <= tolerance
    return [b for b, k in zip(samples, keep) if k]


def filter_vehicles(boxes: list[Box], size: tuple[int, int], rules: BoxFilter = BoxFilter()) -> list[Box]:
    return [b for b in boxes if b.kind in VEHICLE_CLASSES and b.score >= rules.min_score
            and b.h >= rules.min_height_px and _inside(b, size, rules.border_px)]


def tracks_by_id(boxes: list[Box]) -> dict[str, list[Box]]:
    groups: dict[str, list[Box]] = defaultdict(list)
    for b in boxes:
        groups[b.track].append(b)
    for samples in groups.values():
        samples.sort(key=lambda b: b.frame)
    return dict(groups)


def straight_trajectories(boxes: list[Box], min_length_px: float = 40.0,
                          max_deviation_px: float = 4.0) -> np.ndarray:
    """Foot trajectories that are close to a straight image line.

    A straight ground path projects to a straight image line, so such trajectories are
    horizontal 3D lines and constrain the horizon like structural lines do.
    """
    segments = []
    for samples in tracks_by_id(boxes).values():
        if len(samples) < 4:
            continue
        feet = np.array([b.foot for b in samples])
        start, end = feet[0], feet[-1]
        length = np.linalg.norm(end - start)
        if length < min_length_px:
            continue
        direction = (end - start) / length
        normal = np.array([-direction[1], direction[0]])
        deviation = np.abs((feet - start) @ normal)
        if np.quantile(deviation, 0.9) <= max_deviation_px:
            segments.append([start, end])
    return np.asarray(segments, float).reshape(-1, 2, 2)


def load_tracks_jsonl(path: Path, image_size: tuple[int, int]) -> list[Box]:
    """Read CityLens tracks.jsonl. Tracks from different sessions get different ids."""
    w, h = image_size
    boxes: list[Box] = []
    with Path(path).open(encoding="utf-8") as handle:
        for index, line in enumerate(handle):
            if not line.strip():
                continue
            frame = json.loads(line)
            session = frame.get("session", "s")
            number = int(frame.get("frame", index))
            for t in frame.get("tracks", []):
                x, y, bw, bh = (float(v) for v in t["bbox"])
                boxes.append(Box(
                    track=f"{session}:{t['id']}", kind=str(t["class"]),
                    x0=x * (w - 1), y0=y * (h - 1), x1=(x + bw) * (w - 1), y1=(y + bh) * (h - 1),
                    score=float(t.get("score", 1.0)), frame=number,
                ))
    return boxes


def write_tracks_jsonl(path: Path, boxes: list[Box], image_size: tuple[int, int],
                       session: str = "synthetic") -> None:
    """Write boxes in the CityLens tracks.jsonl layout (used for synthetic scenes)."""
    w, h = image_size
    frames: dict[int, list[dict]] = defaultdict(list)
    for b in boxes:
        track_id = b.track.split(":", 1)[-1]
        frames[b.frame].append({
            "class": b.kind, "id": track_id, "score": b.score,
            "bbox": [b.x0 / (w - 1), b.y0 / (h - 1), (b.x1 - b.x0) / (w - 1), (b.y1 - b.y0) / (h - 1)],
        })
    with Path(path).open("w", encoding="utf-8") as handle:
        for number in sorted(frames):
            handle.write(json.dumps({"session": session, "frame": number, "tracks": frames[number]}) + "\n")
