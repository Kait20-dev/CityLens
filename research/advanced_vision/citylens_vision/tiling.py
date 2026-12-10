"""Inference strategies over a frame: full frame, ROI crop, overlapping tiles (SAHI-like).

A *plan* is a list of windows (x0, y0, x1, y1) in frame pixels. Every window is resized
by the detector to its network input, so a 480 px window fed to a 640 px network is a
1.33x zoom: that is how far, small pedestrians become detectable.

Detections outside the statistics zone are kept on purpose: visualisation needs every
person, statistics filter by zone later (see counting.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .boxes import merge_duplicates, nms
from .types import Detections
from .umbrella import UMBRELLA, fuse

Window = tuple[int, int, int, int]


def _axis_starts(lo: int, hi: int, size: int, overlap: float) -> list[int]:
    length = hi - lo
    if length <= size:
        return [lo]
    step = max(1, int(round(size * (1.0 - overlap))))
    starts = list(range(lo, hi - size, step))
    starts.append(hi - size)  # last tile flush with the edge instead of a thin sliver
    return sorted(set(starts))


def grid_windows(region: Window, tile: int, overlap: float) -> list[Window]:
    x0, y0, x1, y1 = region
    tw, th = min(tile, x1 - x0), min(tile, y1 - y0)
    return [
        (x, y, x + tw, y + th)
        for y in _axis_starts(y0, y1, th, overlap)
        for x in _axis_starts(x0, x1, tw, overlap)
    ]


@dataclass
class Band:
    """Horizontal band of the region (fractions of its height) tiled with its own tile size.

    Bands let the far (upper) part of a perspective view use smaller tiles = more zoom,
    while the near part uses large tiles and costs little.
    """

    y0: float
    y1: float
    tile: int
    overlap: float = 0.25


@dataclass
class TilePlan:
    mode: str = "full"  # full | roi | tiles
    bands: list[Band] = field(default_factory=list)
    full_frame_pass: bool = True  # coarse pass for large objects (buses, near cars)
    roi_margin: float = 0.05
    restrict_to_roi: bool = False  # tiles mode: tile only the ROI (cheaper) instead of the whole frame
    merge_iou: float = 0.55
    merge_ios: float = 0.80

    @staticmethod
    def from_dict(d: dict) -> "TilePlan":
        bands = [Band(**b) for b in d.get("bands", [])]
        kw = {k: v for k, v in d.items() if k != "bands"}
        return TilePlan(bands=bands, **kw)

    def windows(self, width: int, height: int, roi: Window | None) -> list[Window]:
        full = (0, 0, width, height)
        region = full
        if roi is not None and (self.mode == "roi" or (self.mode == "tiles" and self.restrict_to_roi)):
            x0, y0, x1, y1 = roi
            mx, my = int(self.roi_margin * width), int(self.roi_margin * height)
            region = (max(0, x0 - mx), max(0, y0 - my), min(width, x1 + mx), min(height, y1 + my))
        if self.mode == "full":
            return [full]
        if self.mode == "roi":
            wins = [region]
        elif self.mode == "tiles":
            wins = []
            rx0, ry0, rx1, ry1 = region
            rh = ry1 - ry0
            for b in self.bands or [Band(0.0, 1.0, 640, 0.25)]:
                by0 = ry0 + int(b.y0 * rh)
                by1 = ry0 + int(b.y1 * rh)
                # A band shorter than its tile is still covered by one full-size tile row.
                if by1 - by0 < b.tile:
                    by1 = min(ry1, by0 + b.tile)
                    by0 = max(ry0, by1 - b.tile)
                wins += grid_windows((rx0, by0, rx1, by1), b.tile, b.overlap)
        else:
            raise ValueError(f"unknown tiling mode {self.mode!r}")
        if self.full_frame_pass:
            wins = [full] + wins
        # de-duplicate identical windows while keeping order
        return list(dict.fromkeys(wins))


def _drop_cut_boxes(d: Detections, win: Window, frame_wh: tuple[int, int], edge: int, max_side: int) -> Detections:
    """Drop small boxes touching an inner window edge: with enough overlap they are seen
    whole by the neighbouring window, and the fragment would only add a duplicate."""
    if len(d) == 0:
        return d
    x0, y0, x1, y1 = win
    W, H = frame_wh
    b = d.boxes
    cut = np.zeros(len(d), bool)
    if x0 > 0:
        cut |= b[:, 0] <= x0 + edge
    if y0 > 0:
        cut |= b[:, 1] <= y0 + edge
    if x1 < W:
        cut |= b[:, 2] >= x1 - edge
    if y1 < H:
        cut |= b[:, 3] >= y1 - edge
    small = np.maximum(b[:, 2] - b[:, 0], b[:, 3] - b[:, 1]) < max_side
    return d.subset(~(cut & small))


def run_plan(detector, frame: np.ndarray, windows: list[Window], plan: TilePlan, conf: float, nms_iou: float) -> Detections:
    H, W = frame.shape[:2]
    crops = [frame[y0:y1, x0:x1] for (x0, y0, x1, y1) in windows]
    per_window = detector(crops, conf)
    parts = []
    for win, d in zip(windows, per_window):
        if len(d) == 0:
            continue
        d = Detections(d.boxes + np.array([win[0], win[1], win[0], win[1]], np.float32), d.scores, d.classes)
        np.clip(d.boxes[:, 0::2], 0, W, out=d.boxes[:, 0::2])
        np.clip(d.boxes[:, 1::2], 0, H, out=d.boxes[:, 1::2])
        if win != (0, 0, W, H):
            ov = _overlap_px(win, windows)
            if ov > 0:
                d = _drop_cut_boxes(d, win, (W, H), edge=3, max_side=ov)
        parts.append(nms(d, nms_iou))
    merged = Detections.concat(parts)
    if len(windows) > 1:
        merged = merge_duplicates(merged, plan.merge_iou, plan.merge_ios)
    if (merged.classes == UMBRELLA).any():
        merged = fuse(merged)
    return merged


def _overlap_px(win: Window, windows: list[Window]) -> int:
    """Smallest positive overlap between this window and any other non-full window."""
    best = 0
    x0, y0, x1, y1 = win
    for o in windows:
        if o == win:
            continue
        ox = min(x1, o[2]) - max(x0, o[0])
        oy = min(y1, o[3]) - max(y0, o[1])
        if ox > 0 and oy > 0:
            ov = min(ox if ox < (x1 - x0) else 10**9, oy if oy < (y1 - y0) else 10**9)
            if ov < 10**9:
                best = ov if best == 0 else min(best, ov)
    return best


def auto_input_size(w: int, h: int, max_side: int = 1024, min_side: int = 320, small: int = 400, mid: int = 640) -> list[int]:
    """Network input for a single ROI window: zoom small ROIs (2x below `small` px, 1.5x below
    `mid`), never exceed `max_side`; multiples of 32, aspect preserved."""
    long_side = max(w, h)
    zoom = 2.0 if long_side < small else 1.5 if long_side < mid else 1.0
    s = min(max_side / long_side, zoom)
    def r32(v):
        return int(max(min_side if v == max(w, h) else 32, round(v * s / 32) * 32))
    return [max(32, r32(h)), max(32, r32(w))]
