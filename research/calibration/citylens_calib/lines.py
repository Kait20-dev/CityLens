"""Structural line segments and vanishing-point families (Single View Metrology input).

Segments come from the LSD detector on a temporal median of frames (moving objects
vanish from the median). Families are found by sequential RANSAC on vanishing points.
Each family is labelled ``vertical`` or ``horizontal``; the labelling is only an
initialisation: the joint solver uses a robust loss so a wrong family cannot dominate.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2 as cv
import numpy as np


@dataclass(frozen=True)
class Family:
    role: str                 # "vertical" or "horizontal"
    segments: np.ndarray      # (N, 2, 2)
    vp: np.ndarray            # homogeneous VP from the RANSAC fit (diagnostic)
    support_px: float         # summed segment length


def background(frames: list[np.ndarray]) -> np.ndarray:
    if len(frames) == 1:
        return frames[0]
    return np.median(np.stack(frames[:15]), axis=0).astype(np.uint8)


def extract_segments(image: np.ndarray, min_length_fraction: float = 0.025) -> np.ndarray:
    gray = cv.cvtColor(image, cv.COLOR_BGR2GRAY) if image.ndim == 3 else image
    detector = cv.createLineSegmentDetector(cv.LSD_REFINE_STD)
    found = detector.detect(gray)[0]
    if found is None:
        return np.empty((0, 2, 2))
    segments = found.reshape(-1, 2, 2).astype(float)
    lengths = np.linalg.norm(segments[:, 1] - segments[:, 0], axis=1)
    minimum = max(18.0, min_length_fraction * gray.shape[1])
    return segments[lengths >= minimum]


def homogeneous_lines(segments: np.ndarray) -> np.ndarray:
    a = np.column_stack((segments[:, 0], np.ones(len(segments))))
    b = np.column_stack((segments[:, 1], np.ones(len(segments))))
    lines = np.cross(a, b)
    return lines / np.linalg.norm(lines[:, :2], axis=1, keepdims=True)


def segment_vp_error(segments: np.ndarray, vp: np.ndarray) -> np.ndarray:
    """Distance (px) of a segment endpoint to the line joining its midpoint and the VP."""
    mid = np.column_stack(((segments[:, 0] + segments[:, 1]) / 2, np.ones(len(segments))))
    joining = np.cross(mid, vp)
    norm = np.linalg.norm(joining[:, :2], axis=1)
    norm = np.where(norm < 1e-12, 1e-12, norm)
    end = np.column_stack((segments[:, 1], np.ones(len(segments))))
    return np.abs(np.sum(joining * end, axis=1)) / norm


def _ransac_vp(segments: np.ndarray, rng: np.random.Generator, iterations: int,
               tolerance_px: float) -> tuple[np.ndarray, np.ndarray]:
    lines = homogeneous_lines(segments)
    lengths = np.linalg.norm(segments[:, 1] - segments[:, 0], axis=1)
    best_score, best_vp, best_mask = -1.0, None, None
    for _ in range(iterations):
        i, j = rng.choice(len(segments), 2, replace=False, p=lengths / lengths.sum())
        vp = np.cross(lines[i], lines[j])
        if np.linalg.norm(vp) < 1e-12:
            continue
        vp = vp / np.linalg.norm(vp)
        inliers = segment_vp_error(segments, vp) < tolerance_px
        score = float(lengths[inliers].sum())
        if score > best_score:
            best_score, best_vp, best_mask = score, vp, inliers
    if best_vp is None:
        return np.zeros(3), np.zeros(len(segments), bool)
    # Least-squares refinement: VP minimising algebraic distance to inlier lines.
    support = lines[best_mask] * np.sqrt(lengths[best_mask])[:, None]
    _, _, vt = np.linalg.svd(support)
    vp = vt[-1]
    return vp, segment_vp_error(segments, vp) < tolerance_px


def _is_vertical_family(segments: np.ndarray, vp: np.ndarray, size: tuple[int, int]) -> bool:
    """Heuristic for a downward-looking camera: near-vertical image segments and a VP
    below the image centre (or at infinity). Ground directions converge above."""
    d = segments[:, 1] - segments[:, 0]
    angle_from_vertical = np.degrees(np.arctan2(np.abs(d[:, 0]), np.abs(d[:, 1])))
    if np.median(angle_from_vertical) > 20:
        return False
    if abs(vp[2]) < 1e-9:
        return True
    return vp[1] / vp[2] > size[1] / 2


def _extract_families(segments: np.ndarray, size: tuple[int, int], *, max_families: int = 4,
                  min_segments: int = 5, tolerance_px: float = 2.0, iterations: int = 1500,
                  seed: int = 0, max_per_family: int = 40) -> list[Family]:
    rng = np.random.default_rng(seed)
    remaining = segments.copy()
    families: list[Family] = []
    for _ in range(max_families):
        if len(remaining) < min_segments:
            break
        vp, inliers = _ransac_vp(remaining, rng, iterations, tolerance_px)
        if inliers.sum() < min_segments:
            break
        chosen = remaining[inliers]
        lengths = np.linalg.norm(chosen[:, 1] - chosen[:, 0], axis=1)
        offsets = chosen.mean(axis=1)
        # A family of collinear pieces of one edge carries no VP information.
        spread = np.ptp(np.abs(homogeneous_lines(chosen) @ np.array([0, 0, 1.0])))
        if spread < 15 or np.ptp(offsets[:, 0]) + np.ptp(offsets[:, 1]) < 30:
            remaining = remaining[~inliers]
            continue
        order = np.argsort(-lengths)[:max_per_family]
        role = "vertical" if _is_vertical_family(chosen, vp, size) else "horizontal"
        families.append(Family(role, chosen[order], vp, float(lengths.sum())))
        remaining = remaining[~inliers]
    # At most one vertical family is meaningful; keep the strongest, drop the others
    # (their role is ambiguous, so they are not used as horizon evidence either).
    verticals = [f for f in families if f.role == "vertical"]
    if len(verticals) > 1:
        keep = max(verticals, key=lambda f: f.support_px)
        families = [f for f in families if f.role != "vertical" or f is keep]
    return families


def find_families(segments: np.ndarray, size: tuple[int, int], *, max_families: int = 4,
                  min_segments: int = 5, tolerance_px: float = 2.0, iterations: int = 1500,
                  seed: int = 0, max_per_family: int = 40) -> list[Family]:
    """Retain independently supported vertical lines when road markings dominate RANSAC."""
    if max_families <= 0:
        return []
    options = dict(min_segments=min_segments, tolerance_px=tolerance_px, iterations=iterations,
                   seed=seed, max_per_family=max_per_family)
    families = _extract_families(segments, size, max_families=max_families, **options)
    if any(f.role == "vertical" for f in families) or not len(segments):
        return families
    delta = segments[:, 1] - segments[:, 0]
    upright = segments[np.abs(delta[:, 0]) <= np.tan(np.radians(20)) * np.abs(delta[:, 1])]
    if len(upright) < min_segments:
        return families
    candidates = _extract_families(upright, size, max_families=1, **options)
    if not candidates or candidates[0].role != "vertical":
        return families
    if len(families) >= max_families:
        weakest = min(range(len(families)), key=lambda i: families[i].support_px)
        families.pop(weakest)
    return [candidates[0], *families]
