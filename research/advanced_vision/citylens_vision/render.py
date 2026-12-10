"""Demo overlay. Draws only what the pipeline actually produced in this frame."""

from __future__ import annotations

from collections import defaultdict, deque

import cv2
import numpy as np

from .counting import ControlLine, ZoneCounter
from .tracker import TrackOutput
from .types import CLASS_NAMES

# BGR, colour-blind-safe-ish distinct hues
COLORS = {
    "person": (80, 220, 80),
    "car": (255, 160, 40),
    "bus": (40, 170, 255),
    "truck": (40, 90, 230),
    "bicycle": (230, 80, 230),
    "motorcycle": (200, 200, 60),
    "other": (180, 180, 180),
}


class Renderer:
    def __init__(self, trail_len: int = 15):
        self.trails: dict[int, deque] = defaultdict(lambda: deque(maxlen=trail_len))
        self.last_seen: dict[int, int] = {}
        self.frame_no = 0

    def draw(
        self,
        img: np.ndarray,
        tracks: list[TrackOutput],
        zone_counters: list[ZoneCounter],
        lines: list[ControlLine],
        header: str,
    ) -> np.ndarray:
        self.frame_no += 1
        out = img.copy()
        # zone mask
        if zone_counters:
            overlay = out.copy()
            for zc in zone_counters:
                cv2.fillPoly(overlay, [zc.zone.polygon.astype(np.int32)], (255, 200, 0))
            out = cv2.addWeighted(overlay, 0.18, out, 0.82, 0)
            for zc in zone_counters:
                cv2.polylines(out, [zc.zone.polygon.astype(np.int32)], True, (255, 200, 0), 2, cv2.LINE_AA)
        # control lines with direction arrow (forward = from right side to left side of a->b)
        for ln in lines:
            a = tuple(int(v) for v in ln.a)
            b = tuple(int(v) for v in ln.b)
            cv2.line(out, a, b, (0, 0, 255), 2, cv2.LINE_AA)
            mid = np.array([(a[0] + b[0]) / 2, (a[1] + b[1]) / 2])
            d = np.array([b[0] - a[0], b[1] - a[1]], np.float64)
            n = np.array([d[1], -d[0]]) / (np.linalg.norm(d) + 1e-9)
            cv2.arrowedLine(out, tuple((mid - n * 25).astype(int)), tuple((mid + n * 25).astype(int)), (0, 0, 255), 2, tipLength=0.4)
            fwd = sum(ln.counts["forward"].values())
            bwd = sum(ln.counts["backward"].values())
            cv2.putText(out, f"{ln.name}: +{fwd} / -{bwd}", (a[0], a[1] - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2, cv2.LINE_AA)

        # trajectories
        alive = {t.tid for t in tracks}
        for t in tracks:
            self.trails[t.tid].append((int((t.box[0] + t.box[2]) / 2), int(t.box[3])))
            self.last_seen[t.tid] = self.frame_no
        for tid in [k for k, f in self.last_seen.items() if self.frame_no - f > 30]:
            self.trails.pop(tid, None)
            self.last_seen.pop(tid, None)
        for tid, trail in self.trails.items():
            if len(trail) > 1 and tid in alive:
                cv2.polylines(out, [np.array(trail, np.int32)], False, (0, 255, 255), 1, cv2.LINE_AA)

        # boxes, ids, ground points
        per_class: dict[str, int] = {}
        for t in tracks:
            name = CLASS_NAMES[t.cls]
            per_class[name] = per_class.get(name, 0) + 1
            c = COLORS[name]
            x0, y0, x1, y1 = (int(v) for v in t.box)
            cv2.rectangle(out, (x0, y0), (x1, y1), c, 1 if name == "person" else 2, cv2.LINE_AA)
            cv2.circle(out, ((x0 + x1) // 2, y1), 3, (0, 0, 255), -1, cv2.LINE_AA)
            cv2.putText(out, str(t.tid), (x0, max(10, y0 - 3)), cv2.FONT_HERSHEY_SIMPLEX, 0.4, c, 1, cv2.LINE_AA)

        # HUD
        rows = [header] + [f"{k}: {v}" for k, v in sorted(per_class.items())]
        for zc in zone_counters:
            rows.append(f"zone '{zc.zone.name}': now {zc.inside_now(tracks, 0)} ppl, total {zc.total(0)} ppl")
        h = 22 * len(rows) + 10
        cv2.rectangle(out, (8, out.shape[0] - h - 8), (430, out.shape[0] - 8), (0, 0, 0), -1)
        for i, r in enumerate(rows):
            cv2.putText(out, r, (16, out.shape[0] - h + 14 + 22 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
        return out
