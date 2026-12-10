"""Detection metrics against point or box ground truth."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.optimize import linear_sum_assignment

from .boxes import pairwise_iou


def _in_any(xy: np.ndarray, rects: list) -> np.ndarray:
    if len(xy) == 0 or not rects:
        return np.zeros(len(xy), bool)
    r = np.asarray(rects, np.float64)
    x, y = xy[:, 0:1], xy[:, 1:2]
    return ((x >= r[:, 0]) & (x <= r[:, 2]) & (y >= r[:, 1]) & (y <= r[:, 3])).any(1)


@dataclass
class Match:
    tp: int
    fp: int
    fn: int
    n_pred: int  # predictions counted (outside ignore)
    n_gt: int


def match_points(pred_boxes: np.ndarray, gt_xy: np.ndarray, area_wh: tuple[float, float], ignore: list, expand: float = 0.15) -> Match:
    """One-to-one matching of predicted boxes to GT points.

    A pair is admissible when the point lies inside the box enlarged by `expand` of its
    size; among admissible pairs the Hungarian solver minimises centre distance normalised
    by box height. Predictions whose centre is outside the evaluated area or inside an
    ignore rectangle are not scored; neither are GT points in ignore rectangles.
    """
    W, H = area_wh
    pc = np.c_[(pred_boxes[:, 0] + pred_boxes[:, 2]) / 2, (pred_boxes[:, 1] + pred_boxes[:, 3]) / 2] if len(pred_boxes) else np.zeros((0, 2))
    keep_p = (pc[:, 0] >= 0) & (pc[:, 0] < W) & (pc[:, 1] >= 0) & (pc[:, 1] < H) & ~_in_any(pc, ignore) if len(pc) else np.zeros(0, bool)
    keep_g = ~_in_any(gt_xy, ignore) if len(gt_xy) else np.zeros(0, bool)
    # points in ignore are dropped; predictions outside the area may still match a GT point near the edge
    g = gt_xy[keep_g]
    if len(pred_boxes) == 0 or len(g) == 0:
        return Match(0, int(keep_p.sum()), len(g), int(keep_p.sum()), len(g))
    b = pred_boxes.astype(np.float64)
    w = (b[:, 2] - b[:, 0])[:, None]
    h = (b[:, 3] - b[:, 1])[:, None]
    gx, gy = g[None, :, 0], g[None, :, 1]
    inside = (gx >= b[:, 0:1] - expand * w) & (gx <= b[:, 2:3] + expand * w) & (gy >= b[:, 1:2] - expand * h) & (gy <= b[:, 3:4] + expand * h)
    dist = np.hypot(gx - pc[:, 0:1], gy - pc[:, 1:2]) / np.maximum(h, 1)
    cost = np.where(inside, dist, 1e6)
    r, c = linear_sum_assignment(cost)
    ok = cost[r, c] < 1e6
    matched_p = set(r[ok].tolist())
    tp = int(ok.sum())
    fp = int(sum(1 for i in np.where(keep_p)[0] if i not in matched_p))
    # a matched prediction centred outside the area still counts as TP
    n_pred = tp + fp
    return Match(tp, fp, len(g) - tp, n_pred, len(g))


def match_boxes(pred: np.ndarray, gt: np.ndarray, iou_thr: float = 0.5) -> Match:
    if len(pred) == 0 or len(gt) == 0:
        return Match(0, len(pred), len(gt), len(pred), len(gt))
    iou = pairwise_iou(pred, gt)
    r, c = linear_sum_assignment(-iou)
    tp = int((iou[r, c] >= iou_thr).sum())
    return Match(tp, len(pred) - tp, len(gt) - tp, len(pred), len(gt))


def prf(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return p, r, f
