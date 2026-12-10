"""Multi-object trackers bounded to one camera session.

ByteTrackDt — ByteTrack two-stage association (high / low confidence) with:
  * a Kalman filter driven by the real time between frames (dt from timestamps,
    never an assumed constant FPS), so skipped frames and Adaptive FPS are handled;
  * Mahalanobis gating in addition to IoU, which keeps small, fast or sparsely
    sampled objects associated when their boxes no longer overlap;
  * OC-SORT style observation-centric recovery: a lost track is re-matched against
    its last real observation, not only against the drifting prediction;
  * time-based track buffer (seconds) instead of a frame count;
  * class-group gating (a person never inherits a car's id).

IouTracker — greedy IoU matcher, a deliberately naive reference.

Track ids are anonymous integers local to the session; nothing is persisted and no
appearance features are extracted (no re-identification).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linear_sum_assignment

from .boxes import pairwise_iou
from .types import CLASS_ID, Detections

_GROUP = np.zeros(len(CLASS_ID), np.int32)
for _n in ("car", "bus", "truck"):
    _GROUP[CLASS_ID[_n]] = 1
for _n in ("bicycle", "motorcycle"):
    _GROUP[CLASS_ID[_n]] = 2
_GROUP[CLASS_ID["other"]] = 3
CHI2_2DOF_99 = 9.21
# cost = (1 - IoU) + 0.1 * normalised Mahalanobis; admissibility is decided by gating (inf)
GATED_MAX_COST = 1.1 + 1e-6


def xyxy_to_cxcywh(b: np.ndarray) -> np.ndarray:
    return np.array([(b[0] + b[2]) / 2, (b[1] + b[3]) / 2, b[2] - b[0], b[3] - b[1]], np.float64)


def cxcywh_to_xyxy(s: np.ndarray) -> np.ndarray:
    cx, cy, w, h = s[:4]
    return np.array([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], np.float32)


class KalmanCV:
    """Constant-velocity Kalman filter on (cx, cy, w, h) with continuous-time noise.

    Noise magnitudes scale with the box height, i.e. with apparent object size,
    which makes the same parameters work for near and far objects.
    """

    def __init__(self, box_xyxy: np.ndarray, accel_rel: float = 1.5, meas_rel: float = 0.06):
        z = xyxy_to_cxcywh(box_xyxy)
        self.x = np.concatenate([z, np.zeros(4)])
        h = max(z[3], 4.0)
        # a pedestrian walks ~0.8 body heights per second; 1.5 h/s std covers running and cyclists
        self.P = np.diag([(0.1 * h) ** 2] * 4 + [(1.5 * h) ** 2] * 2 + [(0.2 * h) ** 2] * 2)
        self.accel_rel = accel_rel  # acceleration std in box-heights / s^2
        self.meas_rel = meas_rel  # measurement std in box-heights

    def predict(self, dt: float) -> None:
        dt = max(dt, 1e-3)
        F = np.eye(8)
        F[:4, 4:] = np.eye(4) * dt
        h = max(self.x[3], 4.0)
        q = (self.accel_rel * h) ** 2
        qs = np.array([1.0, 1.0, 0.1, 0.1])  # size changes far slower than position
        Q = np.zeros((8, 8))
        for i in range(4):
            Q[i, i] = q * qs[i] * dt**4 / 4
            Q[i, i + 4] = Q[i + 4, i] = q * qs[i] * dt**3 / 2
            Q[i + 4, i + 4] = q * qs[i] * dt**2
        self.x = F @ self.x
        self.x[2:4] = np.maximum(self.x[2:4], 1.0)
        self.P = F @ self.P @ F.T + Q

    def _R(self) -> np.ndarray:
        h = max(self.x[3], 4.0)
        return np.diag([(self.meas_rel * h) ** 2] * 2 + [(2 * self.meas_rel * h) ** 2] * 2)

    def update(self, box_xyxy: np.ndarray) -> None:
        z = xyxy_to_cxcywh(box_xyxy)
        Hm = np.eye(4, 8)
        S = Hm @ self.P @ Hm.T + self._R()
        K = self.P @ Hm.T @ np.linalg.inv(S)
        self.x = self.x + K @ (z - Hm @ self.x)
        self.P = (np.eye(8) - K @ Hm) @ self.P

    def maha_center(self, centers: np.ndarray) -> np.ndarray:
        S = self.P[:2, :2] + self._R()[:2, :2]
        d = centers - self.x[:2]
        return np.einsum("ni,ij,nj->n", d, np.linalg.inv(S), d)

    def box(self) -> np.ndarray:
        return cxcywh_to_xyxy(self.x)


@dataclass
class Track:
    tid: int
    kf: KalmanCV
    cls_votes: np.ndarray
    last_box: np.ndarray
    last_t: float
    score: float
    hits: int = 1
    first_t: float = 0.0
    confirmed: bool = False
    history: deque = field(default_factory=lambda: deque(maxlen=120))  # (t, ground_x, ground_y)

    @property
    def cls(self) -> int:
        return int(self.cls_votes.argmax())


@dataclass
class TrackerConfig:
    high_thr: float = 0.45
    low_thr: float = 0.12
    new_track_thr: float = 0.5
    match_iou_min: float = 0.10  # below this IoU a pair needs a Mahalanobis pass
    low_match_iou: float = 0.4
    recover_iou: float = 0.3
    max_lost_s: float = 1.5
    confirm_hits: int = 2
    confirm_window_s: float = 1.0
    accel_rel: float = 1.5
    meas_rel: float = 0.06
    # physical gate: centre may move at most (max_jump_rel + max_speed_rel * time since last
    # observation) box heights; stops a long-lost track from grabbing a far-away detection
    max_speed_rel: float = 3.0
    max_jump_rel: float = 0.5
    max_reach_gap_s: float | None = None  # cap on the time term: a long-lost track may not reach arbitrarily far

    @staticmethod
    def from_dict(d: dict) -> "TrackerConfig":
        return TrackerConfig(**d)


@dataclass
class TrackOutput:
    tid: int
    cls: int
    score: float
    box: np.ndarray  # xyxy of the detection matched in this frame (never a pure prediction)


class ByteTrackDt:
    def __init__(self, cfg: TrackerConfig | None = None):
        self.cfg = cfg or TrackerConfig()
        self.tracks: list[Track] = []
        self._next_id = 1
        self._t: float | None = None

    def _cost(self, tracks: list[Track], boxes: np.ndarray, classes: np.ndarray, use_last: bool = False, now: float = 0.0):
        if not tracks or len(boxes) == 0:
            return np.zeros((len(tracks), len(boxes)))
        tb = np.stack([t.last_box if use_last else t.kf.box() for t in tracks])
        iou = pairwise_iou(tb, boxes).astype(np.float64)
        cost = 1.0 - iou
        if not use_last:
            centers = np.stack([(boxes[:, 0] + boxes[:, 2]) / 2, (boxes[:, 1] + boxes[:, 3]) / 2], 1)
            for i, t in enumerate(tracks):
                m = t.kf.maha_center(centers)
                ok = (iou[i] >= self.cfg.match_iou_min) | (m < CHI2_2DOF_99)
                lb = t.last_box
                h = max(float(lb[3] - lb[1]), 4.0)
                gap = max(now - t.last_t, 0.0)
                if self.cfg.max_reach_gap_s is not None:
                    gap = min(gap, self.cfg.max_reach_gap_s)
                reach = h * (self.cfg.max_jump_rel + self.cfg.max_speed_rel * gap)
                jump = np.hypot(centers[:, 0] - (lb[0] + lb[2]) / 2, centers[:, 1] - (lb[1] + lb[3]) / 2)
                ok &= jump <= reach
                cost[i] += 0.1 * np.minimum(m / CHI2_2DOF_99, 1.0)
                cost[i][~ok] = np.inf
        tg = np.array([_GROUP[t.cls] for t in tracks])
        cost[tg[:, None] != _GROUP[classes][None, :]] = np.inf
        return cost

    @staticmethod
    def _assign(cost: np.ndarray, max_cost: float):
        if cost.size == 0:
            return [], list(range(cost.shape[0])), list(range(cost.shape[1]))
        c = np.where(np.isfinite(cost), cost, 1e6)
        r, k = linear_sum_assignment(c)
        pairs = [(i, j) for i, j in zip(r, k) if c[i, j] <= max_cost]
        mr = {i for i, _ in pairs}
        mk = {j for _, j in pairs}
        return pairs, [i for i in range(cost.shape[0]) if i not in mr], [j for j in range(cost.shape[1]) if j not in mk]

    def _update(self, t: Track, box, score, cls, now):
        t.kf.update(box)
        t.last_box = box.astype(np.float32)
        t.last_t = now
        t.score = float(score)
        t.cls_votes[cls] += score
        t.hits += 1
        if not t.confirmed and t.hits >= self.cfg.confirm_hits:
            t.confirmed = True
        t.history.append((now, float((box[0] + box[2]) / 2), float(box[3])))

    def update(self, dets: Detections, timestamp_s: float) -> list[TrackOutput]:
        cfg = self.cfg
        dt = 0.0 if self._t is None else timestamp_s - self._t
        if dt < 0:
            raise ValueError("timestamps must be non-decreasing within a session")
        self._t = timestamp_s
        for t in self.tracks:
            t.kf.predict(dt)

        hi = np.where(dets.scores >= cfg.high_thr)[0]
        lo = np.where((dets.scores >= cfg.low_thr) & (dets.scores < cfg.high_thr))[0]
        out: list[TrackOutput] = []

        active = [t for t in self.tracks if t.confirmed]
        fresh = [t for t in self.tracks if not t.confirmed]

        # 1) confirmed tracks <-> high-confidence detections (IoU + Mahalanobis)
        pairs, um_t, um_d = self._assign(self._cost(active, dets.boxes[hi], dets.classes[hi], now=timestamp_s), GATED_MAX_COST)
        for i, j in pairs:
            d = hi[j]
            self._update(active[i], dets.boxes[d], dets.scores[d], dets.classes[d], timestamp_s)
        rest_hi = hi[um_d]
        rem = [active[i] for i in um_t]

        # 2) remaining tracks <-> low-confidence detections (occluded people score low)
        c = self._cost(rem, dets.boxes[lo], dets.classes[lo], now=timestamp_s)
        c[c > 1.0 - cfg.low_match_iou] = np.inf
        pairs, um_t2, _ = self._assign(c, 1.0 - cfg.low_match_iou)
        for i, j in pairs:
            d = lo[j]
            self._update(rem[i], dets.boxes[d], dets.scores[d], dets.classes[d], timestamp_s)
        rem = [rem[i] for i in um_t2]

        # 3) observation-centric recovery against last real box
        c = self._cost(rem, dets.boxes[rest_hi], dets.classes[rest_hi], use_last=True)
        pairs, _, um_d = self._assign(c, 1.0 - cfg.recover_iou)
        for i, j in pairs:
            d = rest_hi[j]
            self._update(rem[i], dets.boxes[d], dets.scores[d], dets.classes[d], timestamp_s)
        rest_hi = rest_hi[um_d]

        # 4) unconfirmed tracks <-> remaining high detections (gating already rejects implausible pairs)
        pairs, _, um_d = self._assign(self._cost(fresh, dets.boxes[rest_hi], dets.classes[rest_hi], now=timestamp_s), GATED_MAX_COST)
        for i, j in pairs:
            d = rest_hi[j]
            self._update(fresh[i], dets.boxes[d], dets.scores[d], dets.classes[d], timestamp_s)
        rest_hi = rest_hi[um_d]

        # 5) births
        for d in rest_hi:
            if dets.scores[d] < cfg.new_track_thr:
                continue
            votes = np.zeros(len(CLASS_ID))
            votes[dets.classes[d]] = dets.scores[d]
            box = dets.boxes[d]
            tr = Track(
                self._next_id,
                KalmanCV(box, cfg.accel_rel, cfg.meas_rel),
                votes,
                box.astype(np.float32),
                timestamp_s,
                float(dets.scores[d]),
                first_t=timestamp_s,
                confirmed=cfg.confirm_hits <= 1,
            )
            tr.history.append((timestamp_s, float((box[0] + box[2]) / 2), float(box[3])))
            self._next_id += 1
            self.tracks.append(tr)

        # 6) deaths: time-based buffer; unconfirmed tracks must confirm quickly
        alive = []
        for t in self.tracks:
            age_lost = timestamp_s - t.last_t
            if t.confirmed and age_lost <= cfg.max_lost_s:
                alive.append(t)
            elif not t.confirmed and timestamp_s - t.first_t <= cfg.confirm_window_s:
                alive.append(t)
        self.tracks = alive

        for t in self.tracks:
            if t.confirmed and t.last_t == timestamp_s:
                out.append(TrackOutput(t.tid, t.cls, t.score, t.last_box))
        return out


class IouTracker:
    """Naive greedy IoU tracker (frame-to-frame), used as the reference baseline."""

    def __init__(self, iou_thr: float = 0.3, max_lost_frames: int = 5, min_score: float = 0.3):
        self.iou_thr, self.max_lost, self.min_score = iou_thr, max_lost_frames, min_score
        self.tracks: dict[int, tuple[np.ndarray, int, int]] = {}  # id -> (box, cls, lost)
        self._next_id = 1

    def update(self, dets: Detections, timestamp_s: float) -> list[TrackOutput]:
        keep = dets.scores >= self.min_score
        boxes, scores, classes = dets.boxes[keep], dets.scores[keep], dets.classes[keep]
        ids = list(self.tracks)
        tb = np.stack([self.tracks[i][0] for i in ids]) if ids else np.zeros((0, 4), np.float32)
        iou = pairwise_iou(tb, boxes)
        used_t, out = set(), []
        for j in np.argsort(-scores):
            best, bi = self.iou_thr, None
            for k, tid in enumerate(ids):
                if tid in used_t or self.tracks[tid][1] != classes[j]:
                    continue
                if iou[k, j] > best:
                    best, bi = iou[k, j], tid
            if bi is None:
                bi = self._next_id
                self._next_id += 1
            used_t.add(bi)
            self.tracks[bi] = (boxes[j], int(classes[j]), 0)
            out.append(TrackOutput(bi, int(classes[j]), float(scores[j]), boxes[j]))
        for tid in ids:
            if tid not in used_t:
                b, c, lost = self.tracks[tid]
                if lost + 1 > self.max_lost:
                    del self.tracks[tid]
                else:
                    self.tracks[tid] = (b, c, lost + 1)
        return out
