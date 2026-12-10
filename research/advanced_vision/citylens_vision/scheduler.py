"""Inference gating compatible with Adaptive FPS (engine/scheduler/inference_scheduler.hpp).

MotionGate decides per frame whether the detector must run. It never fabricates output:
a skipped frame simply produces no tracker update, and the tracker's real-dt Kalman
prediction handles the gap. Detection is forced while tracks are alive, and at least
every `max_skip_s` seconds, so a person who stands still and then walks is not missed.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass
class MotionGateConfig:
    downscale: int = 160  # analysis width, px
    pixel_thr: int = 18  # grey-level change counted as motion
    area_frac: float = 0.0015  # fraction of changed pixels that triggers detection
    max_skip_s: float = 2.0


class MotionGate:
    def __init__(self, cfg: MotionGateConfig | None = None):
        self.cfg = cfg or MotionGateConfig()
        self._ref: np.ndarray | None = None
        self._last_run_t = -1e9

    def _small(self, frame: np.ndarray) -> np.ndarray:
        h, w = frame.shape[:2]
        s = self.cfg.downscale / max(w, 1)
        g = cv2.cvtColor(cv2.resize(frame, (self.cfg.downscale, max(1, int(h * s))), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        return cv2.GaussianBlur(g, (3, 3), 0)

    def should_run(self, frame: np.ndarray, t_s: float, active_tracks: int) -> bool:
        small = self._small(frame)
        run = (
            self._ref is None
            or active_tracks > 0
            or t_s - self._last_run_t >= self.cfg.max_skip_s
            or (cv2.absdiff(small, self._ref) > self.cfg.pixel_thr).mean() >= self.cfg.area_frac
        )
        if run:
            self._ref = small
            self._last_run_t = t_s
        return run
