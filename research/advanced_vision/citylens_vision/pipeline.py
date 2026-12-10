"""Profile-driven frame processor: preprocess -> tiled detection -> tracking -> statistics."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import preprocess
from .counting import ControlLine, Zone, ZoneCounter
from .detectors import load_detector
from .scheduler import MotionGate, MotionGateConfig
from .tiling import TilePlan, auto_input_size, run_plan
from .tracker import ByteTrackDt, IouTracker, TrackerConfig, TrackOutput
from .types import CLASS_ID, Detections


def load_profile(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as f:
        prof = json.load(f)
    for key in ("name", "detector", "tiling", "thresholds"):
        if key not in prof:
            raise ValueError(f"profile {path}: missing key {key!r}")
    return prof


def load_scene(path: str | Path | None, width: int, height: int) -> dict:
    """Scene file (per camera): zone polygon, control lines and detection ROI, in normalised
    0..1 coordinates so one file works for any decode resolution."""
    if path is None:
        return {"zones": [], "lines": [], "roi": None}
    with open(path, encoding="utf-8") as f:
        s = json.load(f)
    scale = np.array([width, height], np.float64)

    def px(p):
        return tuple((np.asarray(p, np.float64) * scale).tolist())

    zones = [Zone(z["name"], np.asarray(z["polygon"], np.float64) * scale) for z in s.get("zones", [])]
    lines = [ControlLine(l["name"], px(l["a"]), px(l["b"]), l.get("hysteresis_px", 6.0)) for l in s.get("lines", [])]
    roi = None
    if s.get("roi"):
        x0, y0, x1, y1 = s["roi"]
        roi = (int(x0 * width), int(y0 * height), int(x1 * width), int(y1 * height))
    elif zones:  # default ROI = bounding box of all zones
        allp = np.concatenate([z.polygon for z in zones])
        roi = (int(allp[:, 0].min()), int(allp[:, 1].min()), int(allp[:, 0].max()), int(allp[:, 1].max()))
    return {"zones": zones, "lines": lines, "roi": roi, "raw": s}


@dataclass
class StageTimer:
    samples: dict = field(default_factory=dict)

    def add(self, name: str, seconds: float) -> None:
        self.samples.setdefault(name, []).append(seconds)

    def summary(self) -> dict:
        return {
            k: {
                "n": len(v),
                "mean_ms": float(np.mean(v) * 1e3),
                "p50_ms": float(np.percentile(v, 50) * 1e3),
                "p95_ms": float(np.percentile(v, 95) * 1e3),
            }
            for k, v in self.samples.items()
        }


class FrameProcessor:
    def __init__(self, profile: dict, models_dir: str | Path, width: int, height: int, scene: dict, threads=None):
        self.profile = profile
        self.plan = TilePlan.from_dict(profile["tiling"])
        self.windows = self.plan.windows(width, height, scene["roi"])
        spec = dict(profile["detector"])
        if spec.get("input_size") == "auto":
            # size the network for the statistics window (largest non-full window), as measured
            inner = [w for w in self.windows if w != (0, 0, width, height)] or self.windows
            big = max(inner, key=lambda w: (w[2] - w[0]) * (w[3] - w[1]))
            spec["input_size"] = auto_input_size(big[2] - big[0], big[3] - big[1], **profile.get("auto_input", {}))
        self.input_size = spec["input_size"]
        self.detector = load_detector(spec, models_dir, threads)
        th = profile["thresholds"]
        self.conf, self.nms_iou = float(th["conf"]), float(th["nms_iou"])
        # optional stricter thresholds per class (e.g. vehicles), applied after detection
        self.class_conf = {CLASS_ID[k]: float(v) for k, v in th.get("class_conf", {}).items()}
        self.prep = preprocess.get(profile.get("preprocess", "none"))
        tcfg = profile.get("tracker", {})
        kind = tcfg.get("kind", "bytetrack_dt")
        if kind == "bytetrack_dt":
            self.tracker = ByteTrackDt(TrackerConfig.from_dict(tcfg.get("params", {})))
        elif kind == "iou":
            self.tracker = IouTracker(**tcfg.get("params", {}))
        else:
            raise ValueError(f"unknown tracker {kind!r}")
        self.zone_counters = [ZoneCounter(z, **profile.get("zone_counter", {})) for z in scene["zones"]]
        self.lines = scene["lines"]
        self.timer = StageTimer()
        gate_cfg = profile.get("scheduler", {}).get("motion_gate")
        self.gate = MotionGate(MotionGateConfig(**gate_cfg)) if gate_cfg is not None else None
        self.skipped = 0

    def detect(self, frame: np.ndarray) -> Detections:
        t0 = time.perf_counter()
        img = self.prep(frame)
        t1 = time.perf_counter()
        dets = run_plan(self.detector, img, self.windows, self.plan, self.conf, self.nms_iou)
        if self.class_conf and len(dets):
            thr = np.array([self.class_conf.get(int(c), self.conf) for c in dets.classes], np.float32)
            dets = dets.subset(dets.scores >= thr)
        t2 = time.perf_counter()
        self.timer.add("preprocess", t1 - t0)
        self.timer.add("detect", t2 - t1)
        return dets

    def step(self, frame: np.ndarray, t_s: float) -> tuple[Detections | None, list[TrackOutput], list[tuple]]:
        """Returns (None, [], []) when the motion gate skips the frame: nothing is drawn or counted."""
        if self.gate is not None:
            t0 = time.perf_counter()
            alive = len(getattr(self.tracker, "tracks", []))
            run = self.gate.should_run(frame, t_s, alive)
            self.timer.add("gate", time.perf_counter() - t0)
            if not run:
                self.skipped += 1
                return None, [], []
        dets = self.detect(frame)
        t0 = time.perf_counter()
        tracks = self.tracker.update(dets, t_s)
        events = []
        for zc in self.zone_counters:
            zc.update(tracks, t_s)
        for line in self.lines:
            for tr in tracks:
                gp = ((tr.box[0] + tr.box[2]) / 2, tr.box[3])
                d = line.update(tr.tid, tr.cls, gp)
                if d:
                    events.append((line.name, tr.tid, tr.cls, d, t_s))
        self.timer.add("track_count", time.perf_counter() - t0)
        return dets, tracks, events
