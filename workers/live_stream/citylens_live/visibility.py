"""Observation quality for the live camera, mapped to contracts/schemas/visibility.schema.json.

Reuses the engine's VisibilityDebug (a Python port of the OpenCvVisibility thresholds
in research/advanced_vision) for per-cell low light / glare / occlusion / blur, and adds
frozen-frame and signal-loss detection. Coverage is measured over the configured
pedestrian zones only: a dark sky above the street is not a loss of observation.
"""

from __future__ import annotations

import cv2
import numpy as np

from citylens_vision.debug_layers import VisibilityDebug

GRID_W, GRID_H = 288, 192  # VisibilityDebug works on this size, 12x8 cells of 24 px
CELL = 24
ISSUE_MAP = {"low light": "low_light", "glare": "overexposure", "occlusion": "occlusion", "blur": "blur"}
FROZEN_DIFF = 0.6  # mean abs grey difference below which two frames are identical
FROZEN_AFTER_S = 3.0


class LiveVisibility:
    def __init__(self, zone_polygons_norm: list[np.ndarray]):
        self.core = VisibilityDebug()
        self.zone_mask = np.zeros((GRID_H, GRID_W), np.uint8)
        for poly in zone_polygons_norm:
            pts = (np.asarray(poly, np.float64) * [GRID_W, GRID_H]).astype(np.int32)
            cv2.fillPoly(self.zone_mask, [pts], 255)
        if not self.zone_mask.any():
            self.zone_mask[:] = 255
        self._prev = None
        self._same_since = None

    def assess(self, frame: np.ndarray, media_t: float) -> dict:
        """Returns status, coverage, issues and blind zones (normalised polygons)."""
        mask, reasons = self.core.assess(frame, media_t)
        issues = sorted({ISSUE_MAP[r] for r in reasons if r in ISSUE_MAP})
        small = cv2.cvtColor(cv2.resize(frame, (GRID_W, GRID_H), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        if self._prev is not None and float(np.mean(cv2.absdiff(small, self._prev))) < FROZEN_DIFF:
            self._same_since = self._same_since if self._same_since is not None else media_t
        else:
            self._same_since = None
        self._prev = small
        frozen = self._same_since is not None and media_t - self._same_since >= FROZEN_AFTER_S
        if frozen:
            issues = sorted(set(issues) | {"frozen_frame"})
        zone = self.zone_mask > 0
        bad = (mask > 0) & zone
        if not bad.any():  # problems only outside the observed zones (e.g. night sky)
            issues = [i for i in issues if i == "frozen_frame"]
        coverage = 0.0 if frozen else round(1.0 - float(bad.sum()) / float(zone.sum()), 4)
        if frozen or coverage < 0.5:
            status = "blind"
        elif coverage < 0.9 or issues:
            status = "degraded"
        else:
            status = "healthy"
        return {"status": status, "coverage": coverage, "issues": issues, "blind_zones": blind_polygons(bad)}


def blind_polygons(bad: np.ndarray, max_polys: int = 16) -> list[list[dict]]:
    contours, _ = cv2.findContours(bad.astype(np.uint8) * 255, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    contours = sorted(contours, key=cv2.contourArea, reverse=True)[:max_polys]
    out = []
    for c in contours:
        c = cv2.approxPolyDP(c, 2.0, True).reshape(-1, 2)
        if len(c) < 3:
            continue
        out.append([{"x": round(min(max(x / GRID_W, 0.0), 1.0), 4), "y": round(min(max(y / GRID_H, 0.0), 1.0), 4)}
                    for x, y in c.tolist()])
    return out


def signal_lost() -> dict:
    return {"status": "offline", "coverage": None, "issues": ["signal_lost"], "blind_zones": []}
