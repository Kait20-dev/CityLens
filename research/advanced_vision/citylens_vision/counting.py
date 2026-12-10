"""Zone statistics and control-line counting on tracked ground points.

The ground point of a box is its bottom centre: it is the point that lies on the
road/sidewalk plane, so zone membership and line crossing are evaluated on it,
not on the box centre (which floats above the ground and shifts with perspective).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from .tracker import TrackOutput


def ground_point(box: np.ndarray) -> tuple[float, float]:
    return float((box[0] + box[2]) / 2), float(box[3])


@dataclass
class Zone:
    name: str
    polygon: np.ndarray  # (K,2) pixels

    def contains(self, pt: tuple[float, float]) -> bool:
        return cv2.pointPolygonTest(self.polygon.astype(np.float32), pt, False) >= 0


@dataclass
class ControlLine:
    """Directed segment a->b. Positive direction = from the right side to the left side of a->b
    (image coordinates). A crossing is counted once per track and direction, and only after
    the ground point moved at least `hysteresis_px` past the line, so jitter on the line and
    a track wobbling back and forth do not produce repeated counts."""

    name: str
    a: tuple[float, float]
    b: tuple[float, float]
    hysteresis_px: float = 6.0
    counts: dict = field(default_factory=lambda: {"forward": {}, "backward": {}})
    _side: dict = field(default_factory=dict)
    _counted: set = field(default_factory=set)

    def _signed(self, p) -> float:
        ax, ay = self.a
        bx, by = self.b
        length = max(np.hypot(bx - ax, by - ay), 1e-9)
        return ((bx - ax) * (p[1] - ay) - (by - ay) * (p[0] - ax)) / length

    def _within_segment(self, p, q) -> bool:
        ax, ay = self.a
        bx, by = self.b
        d = np.array([bx - ax, by - ay])
        L2 = float(d @ d) or 1e-9
        mid = ((p[0] + q[0]) / 2 - ax, (p[1] + q[1]) / 2 - ay)
        t = (mid[0] * d[0] + mid[1] * d[1]) / L2
        return -0.05 <= t <= 1.05

    def update(self, tid: int, cls: int, pt: tuple[float, float]) -> str | None:
        s = self._signed(pt)
        if abs(s) < self.hysteresis_px:
            return None  # inside the dead band: keep the previous stable side
        side = 1 if s > 0 else -1
        prev = self._side.get(tid)
        self._side[tid] = (side, pt)
        if prev is None or prev[0] == side:
            return None
        if not self._within_segment(prev[1], pt):
            return None
        direction = "forward" if side > 0 else "backward"
        key = (tid, direction)
        if key in self._counted:
            return None
        self._counted.add(key)
        self.counts[direction][cls] = self.counts[direction].get(cls, 0) + 1
        return direction


@dataclass
class ZoneCounter:
    """Unique tracks observed inside a zone. A track counts once it has `min_obs`
    observations inside and its ground point moved at least `min_travel_px` there —
    this rejects a flickering false positive and a parked object."""

    zone: Zone
    min_obs: int = 3
    min_travel_px: float = 0.0
    _obs: dict = field(default_factory=dict)  # tid -> [n, first_pt, max_dist, cls]
    counted: dict = field(default_factory=dict)  # tid -> (cls, t)

    def update(self, tracks: list[TrackOutput], t: float) -> None:
        for tr in tracks:
            pt = ground_point(tr.box)
            if not self.zone.contains(pt):
                continue
            rec = self._obs.setdefault(tr.tid, [0, pt, 0.0, tr.cls])
            rec[0] += 1
            rec[2] = max(rec[2], float(np.hypot(pt[0] - rec[1][0], pt[1] - rec[1][1])))
            rec[3] = tr.cls
            if tr.tid not in self.counted and rec[0] >= self.min_obs and rec[2] >= self.min_travel_px:
                self.counted[tr.tid] = (tr.cls, t)

    def total(self, cls: int | None = None, t0: float = -np.inf, t1: float = np.inf) -> int:
        return sum(1 for c, t in self.counted.values() if (cls is None or c == cls) and t0 <= t < t1)

    def inside_now(self, tracks: list[TrackOutput], cls: int | None = None) -> int:
        return sum(
            1 for tr in tracks if (cls is None or tr.cls == cls) and self.zone.contains(ground_point(tr.box))
        )
