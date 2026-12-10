"""Box utilities: IoU, class-aware NMS and duplicate merging for tiled inference."""

from __future__ import annotations

import numpy as np

from .types import Detections


def area(b: np.ndarray) -> np.ndarray:
    return np.clip(b[:, 2] - b[:, 0], 0, None) * np.clip(b[:, 3] - b[:, 1], 0, None)


def pairwise_inter(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    lt = np.maximum(a[:, None, :2], b[None, :, :2])
    rb = np.minimum(a[:, None, 2:], b[None, :, 2:])
    wh = np.clip(rb - lt, 0, None)
    return wh[..., 0] * wh[..., 1]


def pairwise_iou(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    if len(a) == 0 or len(b) == 0:
        return np.zeros((len(a), len(b)), np.float32)
    inter = pairwise_inter(a, b)
    union = area(a)[:, None] + area(b)[None, :] - inter
    return (inter / np.maximum(union, 1e-9)).astype(np.float32)


def pairwise_ios(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Intersection over the smaller box: catches a truncated tile box inside a full one."""
    if len(a) == 0 or len(b) == 0:
        return np.zeros((len(a), len(b)), np.float32)
    inter = pairwise_inter(a, b)
    smaller = np.minimum(area(a)[:, None], area(b)[None, :])
    return (inter / np.maximum(smaller, 1e-9)).astype(np.float32)


def nms(dets: Detections, iou_thr: float, ios_thr: float | None = None) -> Detections:
    """Greedy class-aware NMS. With ios_thr a box mostly contained in a kept box is dropped too."""
    n = len(dets)
    if n == 0:
        return dets
    order = np.argsort(-dets.scores, kind="stable")
    boxes, classes = dets.boxes, dets.classes
    suppressed = np.zeros(n, bool)
    keep: list[int] = []
    for pos, i in enumerate(order):
        if suppressed[i]:
            continue
        keep.append(i)
        rest = order[pos + 1 :]
        rest = rest[~suppressed[rest] & (classes[rest] == classes[i])]
        if rest.size == 0:
            continue
        iou = pairwise_iou(boxes[i : i + 1], boxes[rest])[0]
        kill = iou > iou_thr
        if ios_thr is not None:
            kill |= pairwise_ios(boxes[i : i + 1], boxes[rest])[0] > ios_thr
        suppressed[rest[kill]] = True
    return dets.subset(np.array(keep, dtype=np.int64))


def merge_duplicates(dets: Detections, iou_thr: float, ios_thr: float) -> Detections:
    """Non-maximum merging for overlapping tiles.

    Clusters same-class boxes around the highest score (IoU > iou_thr or IoS > ios_thr),
    replaces the cluster by a score-weighted average box and keeps the max score.
    Averaging instead of plain NMS removes the jitter when one person is seen
    by two tiles with slightly different boxes; the score is not inflated.
    """
    n = len(dets)
    if n == 0:
        return dets
    order = np.argsort(-dets.scores, kind="stable")
    used = np.zeros(n, bool)
    out_b, out_s, out_c = [], [], []
    for pos, i in enumerate(order):
        if used[i]:
            continue
        rest = order[pos + 1 :]
        rest = rest[~used[rest] & (dets.classes[rest] == dets.classes[i])]
        members = [i]
        if rest.size:
            b = dets.boxes[i : i + 1]
            hit = (pairwise_iou(b, dets.boxes[rest])[0] > iou_thr) | (
                pairwise_ios(b, dets.boxes[rest])[0] > ios_thr
            )
            members += rest[hit].tolist()
        used[members] = True
        w = dets.scores[members][:, None]
        cluster = dets.boxes[members]
        # Keep the leader's extent when a member is a truncated fragment (much smaller):
        # averaging a half-body fragment into a full body would shrink the box.
        big = area(cluster) >= 0.6 * area(cluster[:1])
        merged = (cluster[big] * w[big]).sum(0) / w[big].sum()
        out_b.append(merged)
        out_s.append(dets.scores[i])
        out_c.append(dets.classes[i])
    return Detections(
        np.asarray(out_b, np.float32), np.asarray(out_s, np.float32), np.asarray(out_c, np.int32)
    )
